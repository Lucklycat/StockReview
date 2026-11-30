import copy
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError

from stockreview import advisor,advisor_model,storage
from stockreview.server import make_server


def result_for(context,verdict='wait'):
    return {'title':'测试建议','summary':'先等待原计划的买点','cards':[{
        'verdict':verdict,'title':'测试标的','judgment':'先等条件，不因上涨就追入',
        'reason':'原计划是低吸，当时位置已发生变化','condition':'出现可核验承接后再比较',
        'symbols':['sh600000'],'evidence_ids':['ev1'],'alternatives':[]}],
        'limitations':['合成测试，不是真实投资建议']}


def test_context(*args,**kwargs):
    return {'entities':[{'symbol':'sh600000','name':'合成标的','sector':'测试','role':'target'}],
            'evidence':[{'id':'ev1','article_id':'a1','title':'合成旧例','date':'2020-01-01',
                         'quote':'计划变更应重新判断','content_hash':'test','role':'context'}],
            'unresolved':[],'limitations':[]}


def test_market(symbols,as_of=None,now=None):
    return {'as_of':as_of,'replay':True,'items':[{'symbol':s,'name':'合成标的','price':10,'status':'historical'} for s in symbols],
            'missing':[],'limitations':[]}


class AdvisorValidationTests(unittest.TestCase):
    def test_unknown_evidence_and_unverified_alternative_rejected(self):
        context=test_context(); result=result_for(context)
        advisor_model.validate_output(result,context)
        result['cards'][0]['evidence_ids']=['invented']
        with self.assertRaises(ValueError): advisor_model.validate_output(result,context)
        result=result_for(context); result['cards'][0]['alternatives']=[{'symbol':'sz000001','name':'未确认','reason':'猜测','assessment':'可买'}]
        with self.assertRaises(ValueError): advisor_model.validate_output(result,context)

    def test_early_or_missing_data_does_not_grant_buying_permission(self):
        context=test_context(); context['market']=test_market(['sh600000'],'2026-11-30T09:25:00+08:00')
        output=advisor.apply_data_guards(result_for(context,'consider'),context)
        self.assertEqual(output['cards'][0]['verdict'],'wait')
        context['market']['as_of']='2026-11-30T11:10:00+08:00';context['market']['items'][0]['price']=None
        self.assertEqual(advisor.apply_data_guards(result_for(context,'consider'),context)['cards'][0]['verdict'],'wait')
        context['market']['items'][0].update(price=10,status='historical')
        self.assertEqual(advisor.apply_data_guards(result_for(context,'consider'),context)['cards'][0]['verdict'],'consider')

    def test_market_only_card_does_not_need_an_unrelated_history_citation(self):
        context=test_context();result=result_for(context)
        factual=copy.deepcopy(result['cards'][0]);factual['evidence_ids']=[]
        factual['reason']='本次观察价较开盘高8%，当前追入距离已经较远'
        result['cards'].append(factual)
        advisor_model.validate_output(result,context)
        result['cards'][0]['evidence_ids']=[]
        with self.assertRaises(ValueError): advisor_model.validate_output(result,context)

    def test_future_time_and_bad_inputs_rejected(self):
        now=datetime(2026,11,30,10,0,tzinfo=timezone(timedelta(hours=8)))
        with self.assertRaises(ValueError): advisor.as_of_time('2026-11-30T11:00',now=now)
        for data in ({'mode':'buy'}, {'mode':'review','journal_text':'test','symbols':['oops']}, {'mode':'review','journal_text':'x'*30001}):
            with self.assertRaises(ValueError): advisor.normalize_request(data)

    def test_unavailable_alternative_and_closed_session_cannot_bypass_guard(self):
        context=test_context();context['market']=test_market(['sh600000'],'2026-11-30T16:00:00+08:00')
        context['market']['items'][0]['status']='closed'
        output=result_for(context,'consider');output['summary']='现在立即买入'
        output['cards'][0]['alternatives']=[{'symbol':'sh600000','name':'测试','assessment':'立即买入','reason':'买点合适'}]
        guarded=advisor.apply_data_guards(output,context)
        self.assertEqual(guarded['cards'][0]['verdict'],'wait')
        self.assertNotEqual(guarded['summary'],output['summary'])
        self.assertEqual(guarded['cards'][0]['alternatives'][0]['assessment'],'仅列为观察对象，等待有效交易时点的行情')
        self.assertEqual(output['cards'][0]['verdict'],'consider')

    def test_model_market_window_is_bounded_without_changing_local_evidence(self):
        bars=[{'date':'2026-01-01','close':n+1} for n in range(120)]
        market={'items':[{'prior_daily_bars':bars,'recent_points':list(range(20))}]}
        compact=advisor.model_market_snapshot(market)
        self.assertEqual(len(compact['items'][0]['prior_daily_bars']),20)
        self.assertEqual(compact['items'][0]['prior_daily_sma']['5'],118)
        self.assertEqual(len(compact['items'][0]['recent_points']),8)
        self.assertEqual(len(market['items'][0]['prior_daily_bars']),120)

    def test_monitor_requires_its_own_fresh_quote_despite_available_minute_data(self):
        context=test_context();context['market']=test_market(['sh600000'],'2026-11-30T11:10:00+08:00')
        context['monitor_snapshot']={'observed_at':'2026-11-30T11:10:00+08:00','quotes':[]}
        for verdict in ('consider','reduce'):
            self.assertEqual(advisor.apply_data_guards(result_for(context,verdict),context)['cards'][0]['verdict'],'wait')
        context['monitor_snapshot']['quotes']=[{'symbol':'sh600000','status':'live','price':10,'market_time':'2026-11-30T11:09:57+08:00'}]
        self.assertEqual(advisor.apply_data_guards(result_for(context,'consider'),context)['cards'][0]['verdict'],'consider')
        context['monitor_snapshot']['quotes'][0]['market_time']='2026-11-30T11:09:00+08:00'
        self.assertEqual(advisor.apply_data_guards(result_for(context,'consider'),context)['cards'][0]['verdict'],'wait')

    def test_later_observation_section_excluded_from_prior_evening(self):
        text='昨晚计划\n盘中问题补充\n今天竞价信息'
        point=datetime(2026,11,29,21,0,tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(advisor.clean_source_text(text,{'source_authored_date':'2026-11-29'},point),'昨晚计划')


class AdvisorHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Path(self.temp.name)/'test.db'
        self.server=make_server(0,self.db);self.app=self.server.app
        self.app.advisor.context_builder=test_context;self.app.advisor.market_builder=test_market
        self.received=[]
        def model(context,**kwargs): self.received.append(copy.deepcopy(context)); return result_for(context),{'engine':'codex','seconds':0}
        self.app.advisor.model_runner=model
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.thread.join();self.server.server_close();self.temp.cleanup()
    def request(self,path,data=None,token=True):
        headers={'Content-Type':'application/json','Origin':self.base}
        if token: headers['X-StockReview-Token']=self.app.token
        request=Request(self.base+path,data=None if data is None else json.dumps(data).encode(),headers=headers)
        try:
            with urlopen(request,timeout=10) as r: return r.status,json.load(r)
        except HTTPError as e: return e.code,json.load(e)
    def wait(self,job):
        for _ in range(100):
            _,current=self.request('/api/advisor/jobs/'+job['id'])
            if current['status'] in ('completed','failed'): return current
            time.sleep(.02)
        self.fail('Synthetic job did not finish')

    def test_consent_csrf_async_report_and_no_future_helper_notes(self):
        payload={'mode':'review','journal_text':'用户自己的复盘'}
        self.assertEqual(self.request('/api/advisor/jobs',payload)[0],400)
        self.assertEqual(self.request('/api/advisor/consent',{'enabled':True},token=False)[0],403)
        self.assertEqual(self.request('/api/advisor/consent',{'enabled':True})[0],200)
        review=self.app.put('reviews','review-test',{'date':'2026-11-30','journal_text':'昨晚计划',
           'assistant_review_note':'隐藏的后来结论','market':{'notes':'收盘才知道的信息'},
           'analysis':{'summary':'后来判断'},'outcome':{'realized_pnl':1000},
           'holdings':[{'symbol':'sh600000','name':'测试','weight_pct':10}],
           'candidates':[{'symbol':'sh600000','name':'测试','observation_time':'2026-11-30T15:00','entry_met':True}]})
        code,job=self.request('/api/advisor/jobs',{'mode':'buy','review_id':review['id'],'question':'现在想买测试','as_of':'2026-11-30T11:10'})
        self.assertEqual(code,202); finished=self.wait(job)
        self.assertEqual(finished['status'],'completed',finished)
        received=json.dumps(self.received[0],ensure_ascii=False)
        self.assertNotIn('隐藏的后来结论',received);self.assertNotIn('收盘才知道的信息',received);self.assertNotIn('realized_pnl',received)
        self.assertFalse(self.received[0]['portfolio']['time_verified'])
        _,reports=self.request('/api/advisor/reports');self.assertEqual(len(reports['items']),1)
        _,stored=self.request('/api/advisor/reports/'+finished['result']['id'])
        self.assertEqual(stored['cards'][0]['evidence_ids'],['ev1'])
        self.assertTrue(self.app.get('advisor_inputs',job['id']))
        self.assertEqual(self.app.get('reviews',review['id']),review)

    def test_model_failure_is_explicit_no_fake_advice(self):
        self.app.advisor.consent(True)
        def fail(*args,**kwargs): raise RuntimeError('模型连接失败')
        self.app.advisor.model_runner=fail
        _,job=self.request('/api/advisor/jobs',{'mode':'review','journal_text':'测试复盘'})
        finished=self.wait(job)
        self.assertEqual(finished['status'],'failed');self.assertIn('模型连接失败',finished['error'])
        self.assertNotIn('result',finished);self.assertEqual(self.app.records('advisor_reports'),[])

    def test_current_request_keeps_click_time_without_replay_label(self):
        self.app.advisor.consent(True)
        _,job=self.request('/api/advisor/jobs',{'mode':'buy','question':'现在想买合成标的'})
        finished=self.wait(job)
        self.assertEqual(finished['status'],'completed',finished)
        self.assertFalse(finished['result']['market']['replay'])
        self.assertEqual(finished['result']['market']['as_of'],finished['result']['as_of'])
        self.assertEqual(finished['result']['market']['items'][0]['status'],'live')

    def test_trade_mode_and_internal_monitor_snapshot_are_separate_from_http_input(self):
        self.app.advisor.consent(True)
        payload={'mode':'trade','question':'检查持仓卖出计划','monitor_snapshot':{'quotes':[{'price':999999}]}}
        _,job=self.request('/api/advisor/jobs',payload)
        self.assertEqual(self.wait(job)['status'],'completed')
        self.assertNotIn('monitor_snapshot',self.received[-1])
        snapshot={'observed_at':datetime.now(advisor.CN).isoformat(),'quotes':[{'symbol':'sh600000','price':10}],
                  'events':[],'session_id':'synthetic'}
        job=self.app.advisor.start({'mode':'trade','question':'检查卖出条件'},monitor_snapshot=snapshot)
        self.assertEqual(self.wait(job)['status'],'completed')
        self.assertEqual(self.received[-1]['monitor_snapshot']['quotes'][0]['price'],10)
        with self.assertRaises(ValueError):
            self.app.advisor.start({'mode':'trade','question':'test','as_of':'2026-11-30T10:00'},monitor_snapshot=snapshot)

    def test_monitor_internal_symbol_budget_covers_twenty_selected_targets(self):
        self.app.advisor.consent(True)
        symbols=['sh'+str(600000+n) for n in range(20)]
        snapshot={'quotes':[],'events':[],'session_id':'synthetic'}
        job=self.app.advisor.start({'mode':'trade','question':'检查关注组','symbols':symbols},monitor_snapshot=snapshot)
        self.assertEqual(self.wait(job)['status'],'completed')
        self.assertEqual({e['symbol'] for e in self.received[-1]['entities']},set(symbols))

    def test_restart_marks_old_jobs_failed_instead_of_perpetual_loading(self):
        self.app.put('advisor_jobs','job-old',{'status':'running','stage':'模型处理中'})
        service=advisor.AdvisorService(self.app,model_runner=self.app.advisor.model_runner)
        self.assertEqual(service.get_job('job-old')['status'],'failed')


if __name__=='__main__': unittest.main()
