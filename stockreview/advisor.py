"""Short, evidence-grounded suggestions with immutable point-in-time inputs."""
from __future__ import annotations

import copy
from datetime import datetime,timedelta,timezone
import json
import math
from pathlib import Path
import re
import threading

from . import storage,decisions,advisor_model
from .config import DATA_DIR

CN=timezone(timedelta(hours=8))


def as_of_time(value=None,now=None):
    now=now or datetime.now(CN)
    if value in (None,''): return now
    if not isinstance(value,str): raise ValueError('回看时间格式错误')
    try: result=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError as exc: raise ValueError('请填写有效的回看日期和时间') from exc
    if result.tzinfo is None: result=result.replace(tzinfo=CN)
    result=result.astimezone(CN)
    if result>now+timedelta(seconds=60): raise ValueError('不能用未来时间请求当时行情')
    return result


def normalize_request(data,max_symbols=12):
    if not isinstance(data,dict): raise ValueError('请求格式错误')
    mode=data.get('mode','review')
    if mode not in ('review','buy','trade'): raise ValueError('请选择复盘建议或交易前核对')
    result={'mode':mode}
    for key,limit in (('journal_text',30000),('question',3000),('review_id',100)):
        value=data.get(key,'')
        if value is None: value=''
        if not isinstance(value,str) or len(value)>limit: raise ValueError(key+' 过长或格式不正确')
        result[key]=value.strip()
    if mode in ('buy','trade') and not result['question']: raise ValueError('先写下想核对的交易与当前想法')
    if mode=='review' and not result['journal_text'] and not result['review_id']: raise ValueError('请粘贴复盘或选择已有记录')
    result['as_of']=as_of_time(data.get('as_of')).isoformat(timespec='seconds')
    result['explicit_as_of']=bool(data.get('as_of'))
    for key in ('symbols','comparison_symbols'):
        values=data.get(key,[])
        if not isinstance(values,list) or len(values)>max_symbols: raise ValueError(f'每组最多{max_symbols}个证券代码')
        parsed=[]
        for value in values:
            sym=decisions.symbol(value)
            if not re.fullmatch(r'(sh|sz|bj)\d{6}',sym): raise ValueError('证券代码格式错误')
            if sym not in parsed: parsed.append(sym)
        result[key]=parsed
    return result


def clean_source_text(text,review,cutoff):
    # A previous walkthrough appended a Monday observation to the Sunday text.
    # It is a distinct section, never evidence available before that day.
    source_day=review.get('source_authored_date') if review else None
    if source_day and cutoff.date().isoformat()<=source_day:
        text=text.split('\n盘中问题补充',1)[0]
    return text


def model_market_snapshot(market,compact=False):
    """Bound the transmitted history while keeping full source data locally."""
    result=copy.deepcopy(market)
    for item in result.get('items',[]):
        bars=item.get('prior_daily_bars',[])
        closes=[b['close'] for b in bars if isinstance(b.get('close'),(int,float))]
        item['prior_daily_sma']={str(n):round(sum(closes[-n:])/n,4) for n in (5,10,20,60) if len(closes)>=n}
        item['prior_daily_sma_through']=bars[-1]['date'] if bars else None
        item['prior_daily_bars']=bars[-(10 if compact else 20):]
        item['recent_points']=item.get('recent_points',[])[-(4 if compact else 8):]
    result['context_window']=('展示最近10个已结束交易日和4个已完成分钟' if compact else '展示最近20个已结束交易日和8个已完成分钟')+'；均线仅使用判断日之前日线，完整原始行情保存在本地'
    return result


def apply_data_guards(output,context):
    """A positive model opinion cannot override unavailable execution evidence."""
    result=copy.deepcopy(output)
    market=context.get('market',{})
    items=market.get('items',[])
    if isinstance(items,dict): items=list(items.values())
    facts={item.get('symbol'):item for item in items}
    point=as_of_time(market['as_of']) if market.get('as_of') else None
    too_early=point is not None and point.hour*60+point.minute<=570
    snapshot=context.get('monitor_snapshot')
    live_facts={q.get('symbol'):q for q in snapshot.get('quotes',[])} if snapshot else {}
    def insufficient(symbol):
        item=facts.get(symbol,{})
        if snapshot:
            quote=live_facts.get(symbol,{})
            try:
                reference=datetime.fromisoformat(snapshot['observed_at'])
                stamp=datetime.fromisoformat(quote['market_time'])
                price=quote.get('price')
                fresh=(quote.get('status')=='live' and not quote.get('error')
                    and isinstance(price,(int,float)) and not isinstance(price,bool) and math.isfinite(price) and price>0
                    and -2<=(reference-stamp).total_seconds()<=15)
            except (ValueError,TypeError,KeyError):fresh=False
            if not fresh:return True
        return too_early or item.get('price') is None or item.get('status') in ('unavailable','stale','error','closed')
    changed=False
    for card in result['cards']:
        for alternative in card.get('alternatives',[]):
            if insufficient(alternative['symbol']):
                alternative['assessment']='仅列为观察对象，等待有效交易时点的行情'
                alternative['reason']='当前为休市、首分钟或缺少有效行情，无法据此支持立即买入；需在可交易时点重新比较买点。'
                alternative['data_guard']='缺少立即执行的行情依据'
        symbols=card.get('symbols',[])
        if card['verdict'] in ('consider','reduce') and (not symbols or any(insufficient(s) for s in symbols)):
            changed=True
            card['verdict']='wait'
            card['title']='先观察，等待有效买点证据'
            card['judgment']='先观察，当前证据不足以支持这笔立即交易。'
            card['reason']='当前为休市、首分钟或缺少有效行情，原观点仅可用于准备观察计划，不能当作立即执行信号。'
            card['condition']='补齐当时有效行情和实际承接后再判断；开盘或更低价格本身不构成放行。'
            card['data_guard']='缺失/过期数据或首分钟不足，已将正向参与意见限制为观察'
    if changed:
        result['title']='当前时点的观察建议'
        result['summary']='当前证据不足以支持立即交易，先按下方条件观察；有效行情出现后再重新判断。'
    return result


class AdvisorService:
    def __init__(self,app,model_runner=None,market_builder=None,context_builder=None):
        self.app=app; self.db_path=app.db_path
        self.model_runner=model_runner or advisor_model.generate
        self.market_builder=market_builder
        self.context_builder=context_builder
        self.lock=threading.Lock(); self.jobs={}
        # In-flight work is not a real running task after a process restart.
        for old in app.records('advisor_jobs'):
            if old.get('status') in ('pending','running'):
                app.put('advisor_jobs',old['id'],dict(old,status='failed',stage='服务重启',error='上次生成随服务重启中断，原复盘未改变，可重新生成'))

    def status(self):
        consent=self.app.get('settings','advisor_consent') or {}
        return dict(advisor_model.status(),consent=consent.get('enabled') is True,
                    transmission='仅发送本次复盘、所选证券行情和少量历史摘录到现有 OpenAI 服务；不会发送整个资料库')

    def consent(self,enabled):
        if not isinstance(enabled,bool): raise ValueError('授权状态必须为布尔值')
        return self.app.put('settings','advisor_consent',{'enabled':enabled,'authorized_at':storage.now(),
            'scope':'current_review_selected_market_and_history_excerpts','provider':'OpenAI via locally signed-in Codex'})

    def _persist(self,job,**changes):
        with self.lock:
            job.update(changes)
            stored=self.app.put('advisor_jobs',job['id'],job)
            job.update(stored)

    def start(self,data,monitor_snapshot=None):
        if not self.status()['consent']: raise ValueError('尚未授权模型读取本次复盘与精选摘录，请先确认数据用途')
        request=normalize_request(data,max_symbols=20 if monitor_snapshot is not None else 12)
        if monitor_snapshot is not None:
            if request['explicit_as_of']:raise ValueError('历史回放不能混入当前盯盘报价')
            request['monitor_snapshot']=copy.deepcopy(monitor_snapshot)
        review=self.app.get('reviews',request['review_id']) if request['review_id'] else None
        if request['review_id'] and not review: raise ValueError('选择的复盘不存在')
        if not request['journal_text'] and review: request['journal_text']=str(review.get('journal_text',''))[:30000]
        # No silent truncation of user-entered text. Historical snapshots are bounded above.
        with self.lock:
            active=[j for j in self.jobs.values() if j['status'] in ('pending','running')]
            if len(active)>=2: raise ValueError('已有两份建议正在生成，请等其中一份完成后再提交')
            job={'id':storage.new_id('advice_job_'),'status':'pending','stage':'准备本次资料','created_at':storage.now(),'request':request}
            self.jobs[job['id']]=job
            self.app.put('advisor_jobs',job['id'],job)
        threading.Thread(target=self._run,args=(job,request,copy.deepcopy(review)),daemon=True,name=job['id']).start()
        return {k:job[k] for k in ('id','status','stage','created_at')}

    def get_job(self,identifier):
        with self.lock: job=copy.deepcopy(self.jobs.get(identifier))
        job=job or self.app.get('advisor_jobs',identifier)
        if not job: return None
        return {k:v for k,v in job.items() if k!='request'}

    def reports(self):
        fields=('id','mode','title','summary','as_of','created_at','engine','request','cards')
        return [{k:r.get(k) for k in fields} for r in self.app.records('advisor_reports')[:50]]

    def _run(self,job,request,review):
        try:
            self._persist(job,status='running',stage='整理正文和历史依据')
            from .advisor_context import build_advisor_context
            from .market_context import build_market_context
            cutoff=as_of_time(request['as_of'])
            text=clean_source_text(request['journal_text'],review,cutoff)
            # Never send later helper notes, past model conclusions or outcomes.
            safe_review={k:review.get(k) for k in ('id','date','source_authored_date','holdings','candidates')} if review else {}
            for key in ('holdings','candidates'):
                safe_review[key]=[{k:c.get(k) for k in ('symbol','name','sector')} for c in safe_review.get(key,[]) or []]
            build=self.context_builder or build_advisor_context
            selected=build(text,question=request['question'],review=safe_review,as_of=request['as_of'],db_path=self.db_path)
            entities=selected.get('entities',[])
            known={e['symbol'] for e in entities if e.get('symbol')}
            watchlist=self.app.get('settings','watchlist') or {}
            names={i.get('symbol'):i.get('name') for i in watchlist.get('items',[])}
            for sym in request['symbols']+request['comparison_symbols']:
                if sym not in known:
                    entities.append({'symbol':sym,'name':names.get(sym,sym),'role':'comparison' if sym in request['comparison_symbols'] else 'target','source':'user_explicit_code','sector':''}); known.add(sym)
            limit=20 if request.get('monitor_snapshot') else 18
            if request.get('monitor_snapshot'):
                priority={s:n for n,s in enumerate(request['symbols'])}
                entities.sort(key=lambda e:priority.get(e['symbol'],100))
            if len(entities)>limit:
                entities=entities[:limit]; selected.setdefault('limitations',[]).append(f'证券超过{limit}个，仅分析优先列出的{limit}个，请缩小候选范围')
            self._persist(job,stage='获取指定时点行情与同组候选')
            builder=self.market_builder or build_market_context
            market=builder([e['symbol'] for e in entities if e.get('symbol')],as_of=request['as_of'])
            # Keep the exact captured click time without labelling a normal
            # current request as a historical replay merely because it is fixed.
            if not request['explicit_as_of']:
                market['replay']=False
                for item in market.get('items',[]):
                    if item.get('status')=='historical': item['status']='live'
            # Identity metadata can be refreshed, but price comparisons come only from market.
            item_names={i.get('symbol'):i.get('name') for i in market.get('items',[]) if i.get('name')}
            for entity in entities:
                if not entity.get('name') or entity['name']==entity['symbol']:
                    entity['name']=item_names.get(entity['symbol'],entity['symbol'])
            portfolio={'holdings':[],'profile':self.app.get('settings','profile') or {},'time_verified':False,
                       'note':'用户参考快照；未核实它是否等于回放时点的持仓，不据此声称已触发当时账户硬边界'}
            if review:
                portfolio['holdings']=[{k:h.get(k) for k in ('symbol','name','weight_pct')} for h in review.get('holdings',[])]
            profile=portfolio['profile']
            portfolio['profile']={k:profile.get(k) for k in ('max_positions','max_exposure_pct','max_daily_loss_pct')}
            context={'mode':request['mode'],'journal_text':text,'question':request['question'],
                     'as_of':request['as_of'],'entities':entities,'unresolved':selected.get('unresolved',[]),
                     'portfolio':portfolio,'evidence':selected.get('evidence',[]),'market':model_market_snapshot(market,compact=bool(request.get('monitor_snapshot'))),
                     'context_limitations':selected.get('limitations',[])}
            if request.get('monitor_snapshot'):
                snapshot=request['monitor_snapshot']
                snapshot['quotes']=[q for q in snapshot.get('quotes',[]) if q.get('symbol') in {e['symbol'] for e in entities}]
                context['monitor_snapshot']=snapshot
                context['context_limitations'].append('实时快照和已完成分钟轨迹分别保留时点；价格异动只触发复核，不证明高潮或题材后排。')
            # Only context-selected source content, not local filesystem locations, leaves the machine.
            for evidence in context['evidence']: evidence.pop('path',None)
            self.app.put('advisor_inputs',job['id'],context)
            if not self.status()['consent']: raise ValueError('生成前模型授权已撤回，资料未发送')
            self._persist(job,stage='Codex 正在比较行情、原计划和历史经验')
            runtime=(Path(self.db_path).parent if self.db_path else DATA_DIR)/'advisor-runtime'
            output,metadata=self.model_runner(context,directory=runtime)
            advisor_model.validate_output(output,context)
            output=apply_data_guards(output,context)
            report=dict(output,id=storage.new_id('advice_'),mode=request['mode'],as_of=request['as_of'],
                        engine='codex',created_at=storage.now(),evidence=context['evidence'],market=market,
                        input_summary={'journal_characters':len(text),'question':request['question'],
                                       'entities':entities,'portfolio':portfolio,'unresolved':context['unresolved']},
                        request={k:v for k,v in request.items() if k not in ('journal_text','monitor_snapshot')},model_metadata=metadata,
                        input_id=job['id'])
            if context.get('monitor_snapshot'):report['monitor_snapshot']=context['monitor_snapshot']
            report['limitations']=list(dict.fromkeys(output.get('limitations',[])+context['context_limitations']+market.get('limitations',[])))
            saved=self.app.put('advisor_reports',report['id'],report)
            self.app.event('advisor_generated',saved['id'],{'input_id':job['id'],'as_of':request['as_of'],'engine':'codex'})
            self._persist(job,status='completed',stage='建议已生成并保存',result=saved,finished_at=storage.now())
        except Exception as exc:
            self._persist(job,status='failed',stage='本次建议未生成',error=str(exc),finished_at=storage.now())
