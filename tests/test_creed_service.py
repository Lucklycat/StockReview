"""Daily reading lists reuse dated evidence without changing ordinary reports."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError

from stockreview.server import make_server
from stockreview import storage


def output_for(context):
    texts=['先写清入场条件','保留不参与的选择','反弹时辨别修复质量','别把低吸改成追涨','比较同组价格位置',
           '区分计划与已成交','为退出写清失效条件','同时检查风险与机会','不把低价等同便宜','观察题材和个股联动',
           '盈利后仍检查持有逻辑','亏损后避免冲动加仓','预留承接观察时间','区分案例与收益验证','新信息出现再改计划']
    return {'title':'合成祖训','summary':'合成验收内容，不是交易建议。','precepts':[
        {'text':text,'priority':'today' if i<3 else 'standing','basis':'review' if i<3 else 'general',
         'reason':'合成原计划包含需要核验的条件','condition':'有相关计划时适用','exception':'新证据否定原条件时重新评估',
         'evidence_ids':['ev1'],'symbols':[]} for i,text in enumerate(texts)],'limitations':[]}


class CreedServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.server=make_server(0,Path(self.temp.name)/'test.db')
        self.app=self.server.app;self.received=[];self.market_calls=[]
        self.app.advisor.context_builder=lambda *a,**k:{'entities':[], 'unresolved':[], 'limitations':[],
            'evidence':[{'id':'ev1','article_id':'article-test','title':'合成历史','date':'2020-01-01',
                'source':'合成库','quote':'原计划变动需要检查相关条件，而不是凭情绪行动。','content_hash':'fixture','role':'support'}]}
        def market(symbols,as_of=None):
            self.market_calls.append(symbols)
            return {'as_of':as_of,'replay':True,'items':[],'missing':['合成行情缺口'],'limitations':[]}
        self.app.advisor.market_builder=market
        def model(context,**kwargs):
            self.received.append(copy.deepcopy(context));return output_for(context),{'engine':'codex','seconds':0}
        self.app.advisor.creed_runner=model
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.thread.join();self.server.server_close();self.temp.cleanup()
    def api(self,path,body=None):
        req=Request(self.base+path,data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type':'application/json','X-StockReview-Token':self.app.token})
        try:
            with urlopen(req,timeout=10) as r:return r.status,json.load(r)
        except HTTPError as exc:return exc.code,json.load(exc)
    def wait(self,identifier):
        for _ in range(100):
            _,job=self.api('/api/advisor/jobs/'+identifier)
            if job['status'] in ('completed','failed'):return job
            time.sleep(.02)
        self.fail('synthetic job did not finish')
    def test_reading_does_not_generate_and_consent_still_applies(self):
        _,state=self.api('/api/creed/latest')
        self.assertIsNone(state['report']);self.assertFalse(state['generated_today'])
        self.assertEqual(self.received,[])
        self.assertEqual(self.api('/api/advisor/jobs',{'mode':'creed'})[0],400)
    def test_latest_uses_save_order_when_two_reports_finish_in_one_second(self):
        self.app.put('advisor_reports','aaa-first',{'mode':'creed','as_of':'2020-01-01T08:00:00+08:00'})
        last=self.app.put('advisor_reports','zzz-second',{'mode':'creed','as_of':'2020-01-01T08:00:00+08:00'})
        with storage.connect(self.app.db_path) as db:
            db.execute("UPDATE records SET updated_at='2020-01-01T00:00:00+00:00' WHERE kind='advisor_reports'")
        _,latest=self.api('/api/creed/latest')
        self.assertEqual(latest['report']['id'],last['id']);self.assertEqual(self.received,[])
    def test_automatic_prior_review_selection_and_ordinary_history_separation(self):
        self.app.advisor.consent(True)
        self.app.put('reviews','old',{'date':'2026-11-27','journal_text':'较早复盘'})
        selected=self.app.put('reviews','latest',{'date':'2026-11-29','source_authored_date':'2026-11-28',
            'journal_text':'合成原计划\n盘中问题补充\n开盘后才知道的事实','assistant_review_note':'后写的结论'})
        self.app.put('reviews','future',{'date':'2026-12-01','journal_text':'未来原文不可选'})
        self.app.put('reviews','broken',{'date':'not-a-date','journal_text':'日期损坏不可选'})
        _,job=self.api('/api/advisor/jobs',{'mode':'creed','as_of':'2026-11-29T08:30:00+08:00'})
        done=self.wait(job['id']);self.assertEqual(done['status'],'completed',done)
        report=done['result'];self.assertEqual(len(report['precepts']),15)
        self.assertEqual(report['input_summary']['review_id'],selected['id'])
        self.assertEqual(report['input_summary']['review_selection'],'latest_available')
        sent=json.dumps(self.received[0],ensure_ascii=False)
        self.assertNotIn('开盘后才知道的事实',sent);self.assertNotIn('后写的结论',sent);self.assertNotIn('未来原文',sent)
        self.assertIn('sh000001',self.market_calls[0]);self.assertIn('sz399006',self.market_calls[0])
        _,latest=self.api('/api/creed/latest');self.assertEqual(latest['report']['id'],report['id'])
        self.assertFalse(latest['generated_today'])
        _,ordinary=self.api('/api/advisor/reports');self.assertEqual(ordinary['items'],[])
        self.assertEqual(self.app.get('reviews','latest'),selected)
    def test_pasted_text_is_used_without_replacing_it_with_saved_review(self):
        self.app.advisor.consent(True)
        self.app.put('reviews','old',{'date':'2020-01-01','journal_text':'旧复盘'})
        _,job=self.api('/api/advisor/jobs',{'mode':'creed','journal_text':'本次粘贴的合成原计划'})
        done=self.wait(job['id']);self.assertEqual(done['status'],'completed',done)
        self.assertEqual(self.received[0]['journal_text'],'本次粘贴的合成原计划')
        self.assertEqual(done['result']['input_summary']['review_selection'],'pasted')
        _,latest=self.api('/api/creed/latest');self.assertTrue(latest['generated_today'])
    def test_future_or_undated_selected_review_is_rejected_before_job(self):
        self.app.advisor.consent(True)
        for identifier,source_date in [('future','2026-11-30'),('invalid','unknown')]:
            self.app.put('reviews',identifier,{'date':source_date,'journal_text':'尚不能用于该时点的复盘'})
            status,response=self.api('/api/advisor/jobs',{'mode':'creed','review_id':identifier,'as_of':'2026-11-29T08:30:00+08:00'})
            self.assertEqual(status,400,response)
        self.assertEqual(self.received,[]);self.assertEqual(self.market_calls,[])
    def test_selected_review_edits_are_labeled_as_unverified_text(self):
        self.app.advisor.consent(True)
        self.app.put('reviews','original',{'date':'2020-01-01','journal_text':'原计划'})
        _,job=self.api('/api/advisor/jobs',{'mode':'creed','review_id':'original','journal_text':'改写后的计划'})
        done=self.wait(job['id']);self.assertEqual(done['status'],'completed',done)
        self.assertEqual(done['result']['input_summary']['review_selection'],'edited_selected')
        self.assertEqual(self.received[0]['journal_text'],'改写后的计划')
        self.assertTrue(any('修改稿写作时点未核验' in value for value in self.received[0]['context_limitations']))
    def test_missing_evidence_fails_before_market_and_model_and_keeps_old_list(self):
        self.app.advisor.consent(True)
        old=self.app.put('advisor_reports','previous',{'mode':'creed','as_of':'2020-01-01T08:00:00+08:00','precepts':[]})
        self.app.advisor.context_builder=lambda *a,**k:{'entities':[],'evidence':[],'limitations':[]}
        _,job=self.api('/api/advisor/jobs',{'mode':'creed'})
        done=self.wait(job['id']);self.assertEqual(done['status'],'failed')
        self.assertIn('没有编造祖训',done['error']);self.assertEqual(self.received,[]);self.assertEqual(self.market_calls,[])
        _,latest=self.api('/api/creed/latest');self.assertEqual(latest['report']['id'],old['id'])


if __name__=='__main__':unittest.main()
