"""Browser-driven quote monitoring; no autonomous background polling or orders."""
from __future__ import annotations

import copy
from datetime import datetime
import math
import threading
import time

from . import market,storage
from .monitor_events import EventDetector


class MonitorService:
    def __init__(self,app,client=None,clock=None,monotonic=None,detector=None):
        self.app=app
        self.clock=clock or (lambda:datetime.now(market.CHINA))
        self.monotonic=monotonic or time.monotonic
        self.client=client or market.TencentClient(quote_ttl=2.5,min_interval=2.5)
        self.detector=detector or EventDetector()
        self.lock=threading.RLock();self.tick_lock=threading.Lock()
        saved=app.get('settings','monitor_config') or {}
        self.config={'symbols':saved.get('symbols',[]),'review_id':saved.get('review_id',''),
                     'auto_advice':saved.get('auto_advice',True),'ideas':saved.get('ideas',[])}
        self.config_revision=saved.get('version',0)
        self.session_id=None;self.running=False;self.state='stopped';self.quotes=[]
        self.events=[];self.latest_report=None;self.last_checked_at=None;self.warning=''
        self.next_poll_ms=3000;self.failures=0;self.pending=False;self.pending_events=[]
        self.job=None;self.job_session=None;self.job_revision=None;self.last_auto=float('-inf')
        self.last_tick=None;self.auto_cooldown=120

    def _poll_job(self):
        if not self.job or self.job.get('status') not in ('pending','running'):return
        current=self.app.advisor.get_job(self.job['id'])
        if not current:return
        self.job={k:current.get(k) for k in ('id','status','stage','error')}
        current_configuration=self.job_session==self.session_id and self.job_revision==self.config_revision
        if current['status']=='completed' and current_configuration:
            report=current.get('result')
            self.latest_report=dict(copy.deepcopy(report),monitor_config_revision=self.job_revision) if isinstance(report,dict) else None
        elif current['status']=='failed' and current_configuration:
            self.warning='模型分析未完成：'+str(current.get('error','请稍后重试'))

    def _save_config(self,config):
        saved=self.app.put('settings','monitor_config',config,self.config_revision)
        self.config=copy.deepcopy(config);self.config_revision=saved['version']

    def _current_ideas(self,now):
        selected=set(self.config['symbols']);result=[]
        for idea in self.config['ideas']:
            try:
                updated=datetime.fromisoformat(idea['updated_at'])
                if updated.tzinfo is None:continue
                current=updated.astimezone(market.CHINA).date()==now.astimezone(market.CHINA).date()
            except (KeyError,TypeError,ValueError):
                continue
            if current and idea.get('symbol') in selected:
                result.append(copy.deepcopy(idea))
        return result

    def status(self,new_event_ids=None):
        with self.lock:
            self._poll_job()
            delayed=bool(self.running and self.last_tick is not None and self.monotonic()-self.last_tick>90)
            return copy.deepcopy({'session_id':self.session_id,'running':self.running,
                'status':'waiting_for_page' if delayed else self.state,'polling_delayed':delayed,
                'config':self.config,'config_revision':self.config_revision,
                'watchlist':(self.app.get('settings','watchlist') or {}).get('items',[]),
                'quotes':self._checked_quotes(self.quotes,self.clock()),'events':self.events[-60:],'new_event_ids':new_event_ids or [],
                'advisor_job':dict(self.job,config_revision=self.job_revision) if self.job else None,
                'latest_report':self.latest_report,'last_checked_at':self.last_checked_at,
                'next_poll_ms':self.next_poll_ms,
                'warning':'网页刷新已延迟，等待页面恢复；最后报价需核对时间' if delayed else self.warning,
                'pending_reassessment':self.pending,
                'model_cooldown_seconds':self.auto_cooldown,
                'model_available_in_seconds':math.ceil(max(0,self.auto_cooldown-(self.monotonic()-self.last_auto)))})

    def start(self,data):
        if not isinstance(data,dict):raise ValueError('盯盘配置格式错误')
        raw=data.get('symbols',[])
        if not isinstance(raw,list) or not 1<=len(raw)<=20:raise ValueError('请选择1至20只关注股')
        symbols=list(dict.fromkeys(market.normalize_symbol(s) for s in raw))
        review_id=data.get('review_id','') or ''
        if not isinstance(review_id,str) or len(review_id)>100:raise ValueError('复盘编号格式错误')
        if review_id and not self.app.get('reviews',review_id):raise ValueError('关联复盘不存在')
        auto=data.get('auto_advice',True)
        if not isinstance(auto,bool):raise ValueError('自动建议开关格式错误')
        with self.lock:
            self._poll_job()
            config={'symbols':symbols,'review_id':review_id,'auto_advice':auto,
                    'ideas':copy.deepcopy(self.config['ideas'])}
            self._save_config(config)
            self.session_id=storage.new_id('monitor_');self.running=True;self.state='running'
            self.quotes=[];self.events=[];self.latest_report=None;self.pending=True;self.pending_events=[]
            self.last_tick=self.monotonic();self.last_checked_at=None;self.failures=0;self.next_poll_ms=3000
            self.warning='';self.detector.reset()
            return self.status()

    def stop(self,session_id):
        with self.lock:
            if session_id!=self.session_id:raise storage.ConflictError('盯盘会话已变化，请刷新页面')
            self.running=False;self.state='stopped';self.pending=False;self.pending_events=[]
            self.detector.reset()
            return self.status()

    def add_watch(self,symbol):
        symbol=market.normalize_symbol(symbol)
        rows=(self.app.get('settings','watchlist') or {}).get('items',[])
        existing=next((r for r in rows if r.get('symbol')==symbol),None)
        if existing:return {'item':existing,'items':rows,'watchlist':rows}
        result=self.client.fetch_quotes([symbol])
        quote=next((q for q in result.get('quotes',[]) if q.get('symbol')==symbol),{})
        if not quote.get('name') or quote.get('price') is None:raise ValueError('未取得该代码的有效名称，请核对代码或稍后重试')
        with self.lock:
            setting=self.app.get('settings','watchlist') or {}
            rows=setting.get('items',[])
            if not any(r.get('symbol')==symbol for r in rows):
                rows=rows+[{'symbol':symbol,'name':quote['name'],'sector':''}]
                self.app.put('settings','watchlist',dict(setting,items=rows))
            return {'item':{'symbol':symbol,'name':quote['name']},'items':rows,'watchlist':rows}

    def upsert_idea(self,data):
        if not isinstance(data,dict):raise ValueError('盯盘想法格式错误')
        symbol=market.normalize_symbol(data.get('symbol'))
        logic=data.get('logic')
        if not isinstance(logic,str) or not 1<=len(logic.strip())<=1000:
            raise ValueError('请填写1至1000字的买入逻辑')
        logic=logic.strip();expected=data.get('expected_revision');session=data.get('session_id')
        if isinstance(expected,bool) or not isinstance(expected,int) or expected<0:
            raise storage.ConflictError('缺少有效的盯盘配置版本，请刷新后重试')
        with self.lock:
            self._check_idea_edit(expected,session)
            captured=(self.session_id,self.running,self.config_revision)
            base=self.config['symbols']
            if 'base_symbols' in data:
                if self.running:raise ValueError('运行中只能追加股票，不能重写当前关注范围')
                raw=data['base_symbols']
                if not isinstance(raw,list) or len(raw)>20:raise ValueError('关注范围格式错误，最多20只')
                base=[market.normalize_symbol(value) for value in raw]
            symbols=list(dict.fromkeys(base+[symbol]))
            if len(symbols)>20:
                raise ValueError('每批最多关注20只，请先调整关注范围')
        result=self.client.fetch_quotes([symbol])
        quote=next((q for q in result.get('quotes',[]) if q.get('symbol')==symbol),{})
        price=quote.get('price');name=quote.get('name')
        if (not isinstance(name,str) or not name.strip() or isinstance(price,bool)
                or not isinstance(price,(int,float)) or not math.isfinite(price) or price<=0 or quote.get('error')):
            raise ValueError('未取得该代码的有效名称，请核对代码或稍后重试')
        with self.lock:
            self._check_idea_edit(expected,session)
            if captured!=(self.session_id,self.running,self.config_revision):
                raise storage.ConflictError('盯盘状态已变化，请刷新后重新加入')
            now=self.clock().astimezone(market.CHINA).isoformat(timespec='seconds')
            existing=next((row for row in self.config['ideas'] if row.get('symbol')==symbol),None)
            idea={'symbol':symbol,'name':name.strip(),'logic':logic,
                  'created_at':existing['created_at'] if existing else now,'updated_at':now}
            ideas=[idea if row.get('symbol')==symbol else row for row in self.config['ideas']]
            if existing is None:ideas.append(idea)
            config=dict(self.config,symbols=symbols,ideas=ideas)
            setting=self.app.get('settings','watchlist') or {};rows=setting.get('items',[])
            if not any(row.get('symbol')==symbol for row in rows):
                self.app.put('settings','watchlist',dict(setting,items=rows+[
                    {'symbol':symbol,'name':name.strip(),'sector':''}]),setting.get('version',0))
            self._save_config(config)
            self.latest_report=None;self.pending=True;self.pending_events=[]
            return self.status()

    def _check_idea_edit(self,expected,session):
        if expected!=self.config_revision:
            raise storage.ConflictError('盯盘配置已更新，请刷新后重试；本次想法尚未保存')
        if ((self.running and session!=self.session_id)
                or (not self.running and session is not None and session!=self.session_id)):
            raise storage.ConflictError('盯盘会话已变化，请刷新后重新加入')

    def remove_watch(self,symbol):
        symbol=market.normalize_symbol(symbol)
        with self.lock:
            if self.running:
                raise storage.ConflictError('请先停止盯盘，再删除股票')
            setting=self.app.get('settings','watchlist') or {}
            rows=setting.get('items',[])
            remaining=[row for row in rows if row.get('symbol')!=symbol]
            if len(remaining)!=len(rows):
                self.app.put('settings','watchlist',dict(setting,items=remaining),setting.get('version',0))
            symbols=[value for value in self.config['symbols'] if value!=symbol]
            ideas=[row for row in self.config['ideas'] if row.get('symbol')!=symbol]
            if symbols!=self.config['symbols'] or ideas!=self.config['ideas']:
                config=dict(self.config,symbols=symbols,ideas=ideas)
                self._save_config(config)
                # A pending result belongs to the old selection, not this list.
                self.job_session=None;self.latest_report=None
            self.quotes=[row for row in self.quotes if row.get('symbol')!=symbol]
            self.events=[row for row in self.events if row.get('symbol')!=symbol]
            self.pending_events=[row for row in self.pending_events if row.get('symbol')!=symbol]
            return self.status()

    def _checked_quotes(self,quotes,now):
        result=[]
        minute=now.hour*60+now.minute
        continuous=now.weekday()<5 and (570<=minute<690 or 780<=minute<897)
        for original in quotes:
            q=copy.deepcopy(original)
            if q.get('status')=='live':
                if not continuous:
                    q['status']='closed';q['warning']='当前不在连续竞价时段，盯盘暂停事件判断'
                    result.append(q);continue
                try:
                    stamp=datetime.fromisoformat(q['market_time'])
                    age=(now-stamp).total_seconds()
                    if q.get('error') or not -2<=age<=15 or not math.isfinite(float(q['price'])) or q['price']<=0:
                        raise ValueError('stale')
                except (ValueError,TypeError,KeyError):
                    q['status']='stale';q['warning']='盯盘要求报价时间在15秒以内，当前不触发价格提醒'
            result.append(q)
        return result

    def _maybe_analyze(self,now):
        if not self.config['auto_advice']:return
        ideas=self._current_ideas(now)
        if not self.pending and not (ideas and self.monotonic()-self.last_auto>=300):return
        if self.job and self.job.get('status') in ('pending','running'):return
        if self.monotonic()-self.last_auto<self.auto_cooldown:return
        fresh=[q for q in self.quotes if q.get('status')=='live' and not q.get('error')]
        if not fresh:return
        if not self.app.advisor.status()['consent']:
            self.warning='行情提醒已开启；尚未授权模型用途，自动建议暂不生成。可在复盘建议页授权。'
            return
        snapshot={'session_id':self.session_id,'observed_at':now.isoformat(timespec='seconds'),
                  'quotes':copy.deepcopy(self.quotes),'selected_symbols':list(self.config['symbols']),
                  'events':copy.deepcopy(self.pending_events[-12:]),
                  'config_revision':self.config_revision,'ideas':ideas}
        names='、'.join(str(q.get('name') or q['symbol']) for q in fresh)
        question=('自动盯盘：关注'+names+'。结合关联复盘、前一交易日及此前行情和精选历史经验，'
                  '简短核对持仓该留还是考虑减仓、新开应等待还是值得继续观察。'
                  '如果原文描述高潮次日或买不到核心，不得仅为参与而改追后排。'
                  '价格提醒只是需要复核，不能自动证明高潮、题材地位或买卖条件已发生。')
        try:
            self.job=self.app.advisor.start({'mode':'trade','review_id':self.config['review_id'],
                'question':question,'symbols':self.config['symbols']},monitor_snapshot=snapshot)
            self.job_session=self.session_id;self.job_revision=self.config_revision
            self.pending=False;self.pending_events=[]
        except (ValueError,RuntimeError) as exc:
            self.warning='自动建议暂未开始：'+str(exc)
        finally:
            self.last_auto=self.monotonic()

    def tick(self,session_id):
        with self.lock:
            if session_id!=self.session_id:raise storage.ConflictError('盯盘会话已变化，请刷新页面')
        if not self.tick_lock.acquire(blocking=False):
            result=self.status();result['warning']='上一批报价仍在返回，本次不重复请求';return result
        try:
            with self.lock:
                if session_id!=self.session_id:raise storage.ConflictError('盯盘会话已变化，请刷新页面')
                if not self.running:return self.status()
                tick_time=self.monotonic()
                previous_tick=self.last_tick
                continuity_broken=previous_tick is not None and tick_time-previous_tick>15
                if continuity_broken:
                    # Browser suspension breaks continuity without an error response.
                    # Keep event cooldowns, but reassess only the returning snapshot.
                    self.pending_events=[];self.detector.update([],self.clock())
                    self.pending=self.config['auto_advice']
                config=copy.deepcopy(self.config);revision=self.config_revision;self.last_tick=tick_time
            try:
                result=self.client.fetch_quotes(config['symbols'])
            except Exception:
                result={'quotes':[],'errors':['报价服务暂时不可用']}
            now=self.clock()
            with self.lock:
                if session_id!=self.session_id:raise storage.ConflictError('盯盘会话已变化，请刷新页面')
                if not self.running:return self.status()
                if revision!=self.config_revision:return self.status()
                tick_time=self.monotonic()
                if not continuity_broken and previous_tick is not None and tick_time-previous_tick>15:
                    # A slow provider response can also interrupt observation.
                    self.pending_events=[];self.detector.update([],now)
                    self.pending=self.config['auto_advice']
                self._poll_job();self.last_tick=tick_time
                self.quotes=self._checked_quotes(result.get('quotes',[]),now)
                self.last_checked_at=now.isoformat(timespec='seconds')
                live=[q for q in self.quotes if q.get('status')=='live' and not q.get('error')]
                new=[]
                if live:
                    self.state='running';self.failures=0;self.next_poll_ms=3000
                    self.warning='；'.join((str(e.get('symbol',''))+'：'+str(e.get('error','报价失败'))) if isinstance(e,dict) else str(e) for e in result.get('errors',[]))
                    new=self.detector.update(self.quotes,now)
                    self.events.extend(new);self.events=self.events[-100:]
                    for event in new:self.app.put('monitor_events',event['id'],dict(event,session_id=self.session_id))
                    if new:self.pending=True;self.pending_events=(self.pending_events+new)[-12:]
                    self._maybe_analyze(now)
                elif self.quotes and all(q.get('status')=='closed' for q in self.quotes):
                    self.state='closed';self.next_poll_ms=60000;self.detector.update([],now)
                    self.pending_events=[];self.pending=self.config['auto_advice']
                    self.warning='当前非连续交易时段；展示最近报价，约60秒检查一次，不生成盘中交易提醒。'
                else:
                    self.failures+=1;self.state='degraded';self.next_poll_ms=min(60000,3000*(2**min(self.failures,5)))
                    self.detector.update([],now);self.pending_events=[];self.pending=self.config['auto_advice']
                    self.warning='报价缺失或不够新鲜，暂停事件判断；正在退避重试。'
                return self.status([e['id'] for e in new])
        finally:self.tick_lock.release()
