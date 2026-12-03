"""Loopback-only API and static application server."""
import argparse
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import secrets
import sys
import threading
import traceback
from urllib.parse import urlparse, parse_qs, unquote

from . import __version__, storage, decisions
from .config import WEB_DIR, DEFAULT_SOURCES, DEFAULT_PROFILE

MAX_BODY = 8 * 1024 * 1024


class AsyncServerLog:
    """Bounded diagnostics: a blocked console/pipe cannot block HTTP workers."""
    def __init__(self,capacity=256,writer=None):
        if isinstance(capacity,bool) or not isinstance(capacity,int) or capacity<1:
            raise ValueError('Log queue capacity must be a positive integer')
        self.queue=queue.Queue(maxsize=capacity)
        self.closed=threading.Event()
        self.writer=writer or self._write
        self.thread=threading.Thread(target=self._run,name='stockreview-http-log',daemon=True)
        self.thread.start()

    def emit(self,message,error=False):
        if self.closed.is_set():return False
        try:self.queue.put_nowait((str(message)[:16384],bool(error)))
        except queue.Full:return False
        return True

    @staticmethod
    def _write(message,error):
        stream=sys.stderr if error else sys.stdout
        # Do not acquire TextIO's buffered-write lock: an abandoned PIPE can
        # otherwise also deadlock/fail interpreter shutdown in a daemon thread.
        # Unavailable descriptors and sink failures are dropped, never printed.
        descriptor=stream.fileno()
        remaining=(message+'\n').encode(stream.encoding or 'utf-8',errors='replace')
        while remaining:
            written=os.write(descriptor,remaining)
            if written<=0:return
            remaining=remaining[written:]

    def _run(self):
        while not self.closed.is_set():
            item=self.queue.get()
            if item is None or self.closed.is_set():return
            try:self.writer(*item)
            except Exception:pass

    def close(self):
        # No flush/join or descriptor close: the daemon may be blocked inside
        # the OS writer. Pending diagnostic lines may be discarded on close.
        self.closed.set()
        try:self.queue.put_nowait(None)
        except queue.Full:pass


class Application:
    def __init__(self, db_path=None):
        self.db_path=db_path
        self.token=secrets.token_urlsafe(32)
        self.jobs={}
        self.job_lock=threading.Lock()
        storage.initialize(db_path)
        from . import knowledge, seed_rules
        knowledge.initialize(db_path)
        seed_rules.initialize(db_path)
        if not storage.get_record('settings','profile',db_path):
            storage.put_record('settings','profile',DEFAULT_PROFILE,db_path)
        if not storage.get_record('settings','sources',db_path):
            storage.put_record('settings','sources',{'paths':DEFAULT_SOURCES},db_path)
        if not storage.get_record('settings','watchlist',db_path):
            storage.put_record('settings','watchlist',{'items':[]},db_path)
        from .advisor import AdvisorService
        self.advisor=AdvisorService(self)
        from .monitor import MonitorService
        self.monitor=MonitorService(self)

    def get(self,kind,id): return storage.get_record(kind,id,self.db_path)
    def put(self,kind,id,value,expected=None): return storage.put_record(kind,id,value,self.db_path,expected)
    def records(self,kind): return storage.list_records(kind,self.db_path)
    def event(self,kind,id,data): return storage.add_event(kind,id,data,self.db_path)

    def start_import(self, paths=None):
        with self.job_lock:
            active=next((j for j in self.jobs.values() if j['status'] in ('pending','running')),None)
            if active: return dict(active)
            roots=paths or self.get('settings','sources').get('paths',[])
            if not isinstance(roots,list) or not roots: raise ValueError('请配置至少一个本地资料目录')
            roots=[str(Path(p).expanduser().resolve()) for p in roots]
            configured={str(Path(p).expanduser().resolve()).casefold() for p in self.get('settings','sources').get('paths',[])}
            if any(p.casefold() not in configured for p in roots): raise ValueError('请先在设置中保存要导入的资料目录')
            if any(not Path(p).is_dir() for p in roots): raise ValueError('资料目录不存在，请检查设置')
            job={'id':storage.new_id('import_'),'status':'pending','processed':0,'total':0,'errors':[],'started_at':storage.now()}
            self.jobs[job['id']]=job
        def task():
            from . import knowledge, seed_rules
            try:
                with self.job_lock: job['status']='running'
                def progress(update):
                    with self.job_lock:
                        job.update({k:v for k,v in update.items() if k not in ('id','status')})
                result=knowledge.import_corpus(roots,db_path=self.db_path,progress=progress)
                seed_rules.refresh_evidence(db_path=self.db_path)
                with self.job_lock:
                    job.update(result); job['status']='completed_with_errors' if result.get('errors') else 'completed'; job['finished_at']=storage.now()
                self.put('settings','last_import',dict(job))
                self.event('import',job['id'],dict(job))
            except Exception as exc:
                with self.job_lock:
                    job['status']='failed'; job['error']=str(exc); job['finished_at']=storage.now()
                self.event('import',job['id'],dict(job))
                logger=getattr(self,'request_log',None)
                if logger is not None:logger.emit(traceback.format_exc(),error=True)
        threading.Thread(target=task,daemon=True,name=job['id']).start()
        return dict(job)

    def latest_job(self):
        with self.job_lock:
            return dict(list(self.jobs.values())[-1]) if self.jobs else self.get('settings','last_import')

    def quotes(self,symbols):
        from . import market
        parsed=[decisions.symbol(s) for s in symbols if s]
        result=market.fetch_quotes(parsed)
        result=dict(result)
        quotes=[]
        for q in result.get('quotes',[]):
            manual=self.get('manual_quotes',q.get('symbol',''))
            # A manual observation can fill a missing quote. It never masks a valid remote quote.
            if q.get('price') is None and manual:
                q=dict(manual,remote_error=q.get('error'),fallback=True)
            quotes.append(q)
        result['quotes']=quotes
        return result

    def analyze_review(self,review,use_quotes=False):
        from . import knowledge
        syms=list(dict.fromkeys(c['symbol'] for c in review.get('candidates',[])+review.get('holdings',[])))
        quotes=self.quotes(syms).get('quotes',[]) if use_quotes and syms else []
        if not use_quotes:
            quotes=[q for s in syms if (q:=self.get('manual_quotes',s))]
        def cases(**kwargs):
            query=kwargs.get('q','')
            cutoff=review.get('date','9999-12-31')
            result=knowledge.search_cases(db_path=self.db_path,**dict(kwargs,limit=40,before_date=cutoff))
            items=result.get('items',[])
            if len(items)<4:
                # Broaden by explicit trading concepts, not stock-name similarity alone.
                concepts=[word for word in ('低吸','追高','打板','接力','防守','分歧','退潮','修复','反包','止损','退出','仓位') if word in query]
                for word in concepts[:3]:
                    items.extend(dict(c,retrieval_reason='原文包含交易概念：'+word) for c in knowledge.search_cases(q=word,limit=15,before_date=cutoff,db_path=self.db_path).get('items',[]))
            unique={c['id']:c for c in items}
            # Do not silently retrieve future-dated case narratives for an older review.
            result['items']=list(unique.values())[:kwargs.get('limit',4)]
            return result
        analysis=decisions.analyze(review,self.get('settings','profile'),self.records('rules'),quotes,case_search=cases)
        self.event('analysis',review['id'],{'input':review,'profile':self.get('settings','profile'),'output':analysis})
        review=dict(review,analysis=analysis)
        self.put('reviews',review['id'],review,review['version'])
        return analysis


class Handler(BaseHTTPRequestHandler):
    server_version='StockReview/'+__version__

    @property
    def app(self): return self.server.app

    def log_message(self,fmt,*args):
        # No request bodies, keys or private diary content in logs.
        self.server.request_log.emit('[http] '+fmt%args)

    def send_bytes(self,body,status=200,content_type='application/json; charset=utf-8',filename=None):
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'")
        if filename: self.send_header('Content-Disposition','attachment; filename="'+filename+'"')
        self.end_headers()
        self.wfile.write(body)

    def json(self,data,status=200,filename=None):
        self.send_bytes(json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8'),status,filename=filename)

    def fail(self,status,error,detail='',code=None):
        self.json({'error':error,'detail':detail,**({'code':code} if code else {})},status)

    def host_allowed(self):
        host=self.headers.get('Host','')
        return host in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}

    def check_write(self):
        if not self.host_allowed(): self.fail(403,'只允许本机访问'); return False
        origin=self.headers.get('Origin')
        if origin and origin not in {f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'}:
            self.fail(403,'不接受跨站写入'); return False
        if not secrets.compare_digest(self.headers.get('X-StockReview-Token',''),self.app.token):
            self.fail(403,'本地会话已更新，请刷新页面',code='session_expired'); return False
        return True

    def read_json(self):
        length=int(self.headers.get('Content-Length','0'))
        if length<0 or length>MAX_BODY: raise ValueError('请求内容过大')
        if length and not self.headers.get('Content-Type','').startswith('application/json'):
            raise ValueError('请求需使用 application/json')
        def invalid_constant(value): raise ValueError('数值不能为 '+value)
        data=json.loads(self.rfile.read(length).decode('utf-8') or '{}',parse_constant=invalid_constant)
        if not isinstance(data,dict): raise ValueError('请求必须是JSON对象')
        return data

    def route(self,method):
        if not self.host_allowed(): return self.fail(403,'只允许本机访问')
        parsed=urlparse(self.path); path=unquote(parsed.path)
        query={k:v[0] for k,v in parse_qs(parsed.query).items()}
        if method!='GET' and not self.check_write(): return
        data=self.read_json() if method!='GET' else {}
        from . import knowledge, market, research
        app=self.app; db_path=app.db_path
        if path=='/api/health': return self.json({'status':'ok','application':'StockReview','version':__version__})
        if path=='/api/session' and method=='GET': return self.json({'token':app.token})
        if path=='/api/bootstrap':
            stats=knowledge.summary_stats(db_path)
            profile=app.get('settings','profile')
            reviews=app.records('reviews')
            latest=app.latest_job()
            return self.json({'app':{'name':'知行 · StockReview','version':__version__,'mode':'本地规则核对与案例研究'},
                'token':app.token,'stats':stats,'profile':profile,'watchlist':app.get('settings','watchlist'),
                'reviews':reviews,'rules':app.records('rules'),'import_job':latest,'sources':app.get('settings','sources'),
                'readiness':[{'label':'资料导入','ready':bool(stats.get('articles') or stats.get('article_count') or stats.get('total_articles'))},
                             {'label':'交易边界','ready':all(profile.get(k) is not None for k in ('max_positions','max_exposure_pct','max_daily_loss_pct'))},
                             {'label':'首份计划','ready':bool(reviews)},
                             {'label':'经验复核','ready':any(r.get('status')=='active' for r in app.records('rules'))}]})
        if path=='/api/plan/extract' and method=='POST':
            from . import planning
            text=data.get('journal_text','')
            if not isinstance(text,str) or len(text)>150000: raise ValueError('复盘文字格式错误或过长')
            return self.json(planning.extract_plan(text,watchlist=app.get('settings','watchlist').get('items',[])))
        if path=='/api/monitor' and method=='GET':return self.json(app.monitor.status())
        if path=='/api/monitor/start' and method=='POST':return self.json(app.monitor.start(data))
        if path=='/api/monitor/tick' and method=='POST':return self.json(app.monitor.tick(data.get('session_id')))
        if path=='/api/monitor/stop' and method=='POST':return self.json(app.monitor.stop(data.get('session_id')))
        if path=='/api/monitor/watch' and method=='POST':return self.json(app.monitor.add_watch(data.get('symbol')))
        if path=='/api/monitor/ideas' and method=='POST':return self.json(app.monitor.upsert_idea(data))
        if path=='/api/monitor/watch/remove' and method=='POST':return self.json(app.monitor.remove_watch(data.get('symbol')))
        if path=='/api/creed/latest' and method=='GET':return self.json(app.advisor.latest_creed())
        if path=='/api/advisor/status' and method=='GET':
            return self.json(app.advisor.status())
        if path=='/api/advisor/consent' and method=='POST':
            return self.json(app.advisor.consent(data.get('enabled')))
        if path=='/api/advisor/jobs' and method=='POST':
            return self.json(app.advisor.start(data),202)
        if path.startswith('/api/advisor/jobs/') and method=='GET':
            job=app.advisor.get_job(path.rsplit('/',1)[-1])
            return self.json(job) if job else self.fail(404,'建议任务不存在')
        if path=='/api/advisor/reports' and method=='GET':
            return self.json({'items':app.advisor.reports()})
        if path.startswith('/api/advisor/reports/') and method=='GET':
            report=app.get('advisor_reports',path.rsplit('/',1)[-1])
            return self.json(report) if report else self.fail(404,'建议记录不存在')
        if path=='/api/symbols' and method=='GET':
            from . import planning
            return self.json(planning.search_symbols(query.get('q','')))
        if path=='/api/library/stats' and method=='GET': return self.json(knowledge.stats(db_path))
        if path=='/api/library':
            return self.json(knowledge.search_articles(q=query.get('q',''),source=query.get('source',''),year=query.get('year',''),page=max(1,int(query.get('page',1))),limit=min(100,max(1,int(query.get('limit',20)))),db_path=db_path))
        if path.startswith('/api/articles/'):
            segments=path.split('/'); article=knowledge.get_article(segments[3],db_path,content_hash=query.get('content_hash'))
            if not article: return self.fail(404,'原文不存在')
            if len(segments)>4:
                if len(segments)!=6 or segments[4]!='images': return self.fail(404,'路径不存在')
                index=int(segments[5]); images=article.get('images',[])
                if index<0 or index>=len(images): return self.fail(404,'图片不存在')
                file=Path(images[index]['path']).resolve()
                source_file=Path(article['path']).resolve()
                roots=[Path(p).resolve() for p in app.get('settings','sources').get('paths',[])]
                if not any(file.is_relative_to(r) and source_file.is_relative_to(r) for r in roots): return self.fail(403,'图片超出资料目录')
                if not file.is_file(): return self.fail(404,'原始图片缺失')
                mime=mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
                if mime not in ('image/png','image/jpeg','image/gif','image/webp','image/bmp'): return self.fail(415,'该图片格式不支持预览')
                return self.send_bytes(file.read_bytes(),content_type=mime)
            return self.json(article)
        if path=='/api/cases': return self.json(knowledge.search_cases(q=query.get('q',''),theme=query.get('theme',''),limit=min(100,max(1,int(query.get('limit',20)))),db_path=db_path))
        if path=='/api/rules' and method=='GET': return self.json({'items':app.records('rules')})
        if path=='/api/rules' and method=='POST' or path.startswith('/api/rules/') and method=='PUT':
            id=path.split('/')[3] if method=='PUT' else storage.new_id('rule_')
            old=app.get('rules',id) or {}
            if method=='PUT' and not old: return self.fail(404,'经验不存在')
            rule=dict(old,**data)
            if not str(rule.get('title','')).strip(): raise ValueError('经验标题不能为空')
            if rule.get('level') not in ('道','法','术'): raise ValueError('请选择道、法或术')
            if rule.get('status','candidate') not in ('candidate','active','paused','archived'): raise ValueError('经验状态不正确')
            for field in ('conditions','invalidations','actions','evidence'):
                if not isinstance(rule.get(field,[]),list): raise ValueError(field+' 必须是列表')
            rule['user_edited']=True
            saved=app.put('rules',id,rule,data.get('expected_version',old.get('version',0)))
            app.event('rule_change',id,{'before':old,'after':saved,'note':data.get('review_note','')})
            return self.json(saved)
        if path.startswith('/api/rules/') and path.endswith('/history'):
            return self.json({'items':storage.revisions('rules',path.split('/')[3],db_path)})
        if path.startswith('/api/rules/') and method=='GET':
            rule=app.get('rules',path.split('/')[3]); return self.json(rule) if rule else self.fail(404,'经验不存在')
        if path=='/api/import/start' and method=='POST': return self.json(app.start_import(data.get('paths')))
        if path.startswith('/api/jobs/'):
            with app.job_lock: job=app.jobs.get(path.split('/')[3])
            if not job:
                job=app.get('settings','last_import')
                if job and job.get('id')!=path.split('/')[3]: job=None
            return self.json(job) if job else self.fail(404,'导入任务不存在')
        if path in ('/api/settings/profile','/api/settings/sources','/api/watchlist'):
            id={'/api/settings/profile':'profile','/api/settings/sources':'sources','/api/watchlist':'watchlist'}[path]
            if method=='GET': return self.json(app.get('settings',id))
            old=app.get('settings',id); payload=dict(old,**data)
            if id=='profile':
                for field,upper in [('max_positions',100),('max_exposure_pct',100),('max_daily_loss_pct',100),('observation_max_age_minutes',240)]:
                    raw=payload.get(field)
                    if raw in ('',None): payload[field]=None; continue
                    val=decisions.number(raw)
                    if val is None or val<=0 or val>upper: raise ValueError(field+' 数值超出范围')
                    if field=='max_positions' and val!=int(val): raise ValueError('最大持仓数量应为整数')
                    payload[field]=val
            elif id=='sources':
                if not isinstance(payload.get('paths'),list) or len(payload['paths'])>10: raise ValueError('资料目录格式错误，最多10个')
                payload['paths']=[str(Path(p).expanduser().resolve()) for p in payload['paths'] if str(p).strip()]
                if any(not Path(p).is_dir() for p in payload['paths']): raise ValueError('一个或多个资料目录不存在')
            else:
                if 'expected_version' not in data and 'version' not in data:
                    raise storage.ConflictError('自选编辑页版本过旧，请刷新页面后再保存，避免覆盖刚修改的名单')
                if not isinstance(payload.get('items'),list) or len(payload['items'])>100: raise ValueError('自选列表格式错误')
                for item in payload['items']:
                    item['symbol']=decisions.symbol(item.get('symbol'))
                    if not __import__('re').fullmatch(r'(sh|sz|bj)\d{6}',item['symbol']): raise ValueError('自选代码不正确')
            return self.json(app.put('settings',id,payload,data.get('expected_version',data.get('version',old['version']))))
        if path=='/api/market' and method=='GET':
            symbols=query.get('symbols','sh000001,sz399006').split(',')
            if len(symbols)>100: raise ValueError('一次最多查询100个代码')
            return self.json(app.quotes(symbols))
        if path=='/api/market/manual' and method=='POST':
            quote=market.manual_quote(dict(data,symbol=decisions.symbol(data.get('symbol'))))
            saved=app.put('manual_quotes',quote['symbol'],quote)
            app.event('manual_quote',quote['symbol'],quote)
            return self.json(saved)
        if path=='/api/market/history':
            return self.json(market.fetch_history(decisions.symbol(query.get('symbol','')),min(1500,max(1,int(query.get('limit',120))))))
        if path=='/api/reviews' and method=='GET': return self.json({'items':app.records('reviews')})
        if path=='/api/reviews/capture' and method=='POST':
            from .review_capture import capture_review
            return self.json(capture_review(data,db_path))
        if path=='/api/reviews' and method=='POST':
            review=decisions.invalidate_changed_conditions(decisions.validate_review(data))
            for key in ('analysis','outcome'): review[key]=None
            review['checkpoints']=[]
            return self.json(app.put('reviews',storage.new_id('review_'),review,0),201)
        if path.startswith('/api/reviews/'):
            segments=path.split('/'); id=segments[3]; review=app.get('reviews',id)
            if not review: return self.fail(404,'复盘不存在')
            sub=segments[4] if len(segments)>4 else ''
            if not sub and method=='GET': return self.json(review)
            if not sub and method=='PUT':
                updated=decisions.invalidate_changed_conditions(decisions.validate_review(dict(review,**data)),review)
                from .review_capture import refresh_capture_after_edit
                updated=refresh_capture_after_edit(review,updated,db_path)
                updated['analysis']=None # Editing the plan invalidates the prior current verdict; audit remains intact.
                updated['checkpoints']=review.get('checkpoints',[]); updated['outcome']=review.get('outcome')
                result=app.put('reviews',id,updated,data.get('expected_version',review['version']))
                app.event('plan_edit',id,{'before':review,'after':result})
                return self.json(result)
            if sub=='analyze' and method=='POST': return self.json(app.analyze_review(review,bool(data.get('use_quotes',False))))
            if sub=='history' and method=='GET': return self.json({'items':storage.events(entity_id=id,db_path=db_path),'revisions':storage.revisions('reviews',id,db_path)})
            if sub=='checkpoint' and method=='POST':
                expected_version=data.get('expected_version')
                if (not isinstance(expected_version,int) or isinstance(expected_version,bool)
                        or expected_version!=review['version']):
                    raise storage.ConflictError('计划已更新或核验缺少版本，请重新打开当前计划并重新确认条件；旧观察没有写入。')
                observations=data.get('observations',[])
                if not isinstance(observations,list): raise ValueError('观察记录格式错误')
                lookup={decisions.symbol(o.get('symbol')):o for o in observations}
                if not set(lookup).issubset({c['symbol'] for c in review.get('candidates',[])}): raise ValueError('观察中包含不在计划内的股票，请先修改计划并说明理由')
                for c in review.get('candidates',[]):
                    if c['symbol'] in lookup:
                        o=lookup[c['symbol']]
                        for key in ('entry_met','invalidation_met'):
                            if o.get(key) is not None and not isinstance(o.get(key),bool): raise ValueError('核验状态不正确')
                        for key in ('entry_met','invalidation_met','observation_time','observation_note'):
                            if key in o: c[key]=o[key]
                checkpoint={'at':storage.now(),'phase':data.get('phase','盘中'),'observations':observations,'new_information':str(data.get('new_information',''))}
                review.setdefault('checkpoints',[]).append(checkpoint)
                review['phase']='盘中'
                if 'mood' in data: review['mood']=data['mood']
                if 'day_pnl_pct' in data: review['day_pnl_pct']=data['day_pnl_pct']
                review['analysis']=None
                review=decisions.validate_review(review)
                saved=app.put('reviews',id,review,expected_version)
                app.event('checkpoint',id,checkpoint)
                return self.json(saved)
            if sub=='outcome' and method=='POST':
                if data.get('adherence') not in ('按计划','偏离计划','未交易'): raise ValueError('请选择执行情况')
                if data.get('realized_pnl') not in ('',None) and decisions.number(data['realized_pnl']) is None: raise ValueError('已实现净盈亏应为数字')
                actions=data.get('actions',[])
                if not isinstance(actions,list): raise ValueError('成交记录格式错误')
                for a in actions:
                    if a.get('action') not in ('买入','卖出','未成交','放弃','buy','sell'): raise ValueError('成交动作不正确')
                    for field in ('price','quantity','fees'):
                        if a.get(field) not in ('',None) and (decisions.number(a[field]) is None or float(a[field])<0): raise ValueError('成交数值不能为负或无效')
                outcome=dict(data,recorded_at=storage.now())
                outcome['realized_pnl']=decisions.number(data.get('realized_pnl'))
                app.event('outcome',id,{'before':review.get('outcome'),'after':outcome})
                review['outcome']=outcome
                return self.json(app.put('reviews',id,review,review['version']))
        if path=='/api/analytics': return self.json(decisions.analytics(app.records('reviews')))
        if path=='/api/research/studies' and method=='GET': return self.json({'items':app.records('studies')})
        if path=='/api/research/studies' and method=='POST' or path.startswith('/api/research/studies/') and method=='PUT':
            id=path.split('/')[4] if method=='PUT' else storage.new_id('study_')
            old=app.get('studies',id) or {}
            if method=='PUT' and not old: return self.fail(404,'研究不存在')
            study=dict(old,**data)
            if not str(study.get('title','')).strip(): raise ValueError('研究标题不能为空')
            if study.get('status','draft') not in ('draft','frozen','observing','archived'): raise ValueError('研究状态不正确')
            if old.get('status') in ('frozen','observing'):
                fields=('sector','window','hypothesis','benchmark','holding_days')
                if any(old.get(k)!=study.get(k) for k in fields):
                    study['previous_definition_id']=old.get('definition_id',old['id'])
                    study['definition_id']=storage.new_id('definition_')
                    study['status']='draft'
                    study['definition_change_note']='冻结定义发生修改，回到草稿并保留旧版本；旧观察不能冒充新定义的样本外验证。'
            # Validate supplied values while permitting incomplete drafts/observations.
            # These placeholders exist only in this separate validation input. The
            # saved study retains every null/blank; analyze_study excludes those rows.
            validation_input=dict(study)
            def missing(value): return value is None or isinstance(value,str) and not value.strip()
            if study.get('status','draft') in ('draft','archived'):
                for field in ('sector','window','hypothesis','benchmark'):
                    if missing(validation_input.get(field)): validation_input[field]='待填写'
                if missing(validation_input.get('holding_days')): validation_input['holding_days']=1
            observations=study.get('observations',[])
            if not isinstance(observations,list): raise ValueError('观测记录须为列表')
            validation_input['observations']=[]
            for observation in observations:
                if not isinstance(observation,dict): raise ValueError('观测记录须为对象')
                row=dict(observation)
                for field in ('period','notes'):
                    if row.get(field) is not None and not isinstance(row[field],str):
                        raise ValueError('观测窗口与备注须为文字')
                for field,placeholder in (('year',1900),('period','待填写'),('sector_return_pct',0),
                                          ('benchmark_return_pct',0),('cost_pct',0)):
                    if missing(row.get(field)): row[field]=placeholder
                if row.get('tradable') is None: row['tradable']=False
                validation_input['observations'].append(row)
            validated=research.validate_study(validation_input)
            if validated.get('errors'):
                raise ValueError('; '.join(x['message'] for x in validated['errors']))
            if study.get('status')=='frozen' and old.get('status')!='frozen':
                study['frozen_at']=storage.now(); study.setdefault('definition_id',storage.new_id('definition_'))
            result=app.put('studies',id,study,data.get('expected_version',old.get('version',0)))
            app.event('study_change',id,{'before':old,'after':result})
            return self.json(result)
        if path.startswith('/api/research/studies/'):
            segments=path.split('/'); study=app.get('studies',segments[4])
            if not study: return self.fail(404,'研究不存在')
            if path.endswith('/analyze') and method=='POST':
                summary=research.analyze_study(study)
                app.event('study_analysis',study['id'],{'input':study,'output':summary})
                return self.json(summary)
            if path.endswith('/history'): return self.json({'items':storage.revisions('studies',study['id'],db_path)})
            return self.json(study)
        if path=='/api/export' and method=='GET':
            kind=query.get('kind','reviews'); mapping={'reviews':'reviews','rules':'rules','research':'studies'}
            if kind not in mapping: raise ValueError('导出类型不正确')
            payload={'schema_version':1,'exported_at':storage.now(),'kind':kind,'items':app.records(mapping[kind])}
            return self.json(payload,filename='stockreview-'+kind+'.json')
        if path.startswith('/api/'): return self.fail(404,'接口不存在')
        if method!='GET': return self.fail(405,'不支持该操作')
        relative=path.lstrip('/') or 'index.html'
        target=(WEB_DIR/relative).resolve()
        if not target.is_relative_to(WEB_DIR.resolve()): return self.fail(403,'非法路径')
        if not target.is_file(): return self.fail(404,'页面不存在')
        mime={'.js':'application/javascript','.css':'text/css','.html':'text/html','.json':'application/json'}.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
        return self.send_bytes(target.read_bytes(),content_type=mime+('; charset=utf-8' if mime.startswith('text/') or mime=='application/javascript' else ''))

    def dispatch(self,method):
        try: self.route(method)
        except storage.ConflictError as exc: self.fail(409,'版本冲突',str(exc))
        except (ValueError,TypeError,KeyError,IndexError) as exc: self.fail(400,'请检查输入',str(exc))
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError): pass
        except Exception as exc:
            self.server.request_log.emit(traceback.format_exc(),error=True)
            self.fail(500,'操作未完成','本地服务发生错误。请查看控制台并重试；原始文章未被修改。')

    def do_GET(self): self.dispatch('GET')
    def do_POST(self): self.dispatch('POST')
    def do_PUT(self): self.dispatch('PUT')
    def do_OPTIONS(self): self.fail(405,'不接受跨站请求')


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address=False
    request_queue_size=64

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.request_log=AsyncServerLog()

    def handle_error(self,request,client_address):
        # socketserver's default implementation synchronously prints stderr,
        # including errors raised before Handler.dispatch can catch them.
        self.request_log.emit(traceback.format_exc(),error=True)

    def server_close(self):
        # TCPServer also calls this while __init__ is failing to bind, before
        # the log worker has been created.
        logger=getattr(self,'request_log',None)
        if logger is not None:logger.close()
        super().server_close()


def make_server(port=8775,db_path=None):
    server=LocalServer(('127.0.0.1',port),Handler)
    server.daemon_threads=True
    server.app=Application(db_path)
    server.app.request_log=server.request_log
    return server


def main():
    parser=argparse.ArgumentParser(description='StockReview local workbench')
    parser.add_argument('--port',type=int,default=8775)
    parser.add_argument('--import',dest='do_import',action='store_true')
    parser.add_argument('--open',action='store_true')
    args=parser.parse_args()
    server=make_server(args.port)
    if args.do_import: server.app.start_import()
    url=f'http://127.0.0.1:{server.server_port}'
    print('StockReview '+__version__+' — '+url,flush=True)
    print('Records are stored locally; authorized advisor requests send current input, selected market data and excerpts to OpenAI via local Codex. Ctrl+C stops the service.',flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__=='__main__': main()
