import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from stockreview.server import make_server


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.server=make_server(0,Path(cls.temp.name)/'api.db')
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base=f'http://127.0.0.1:{cls.server.server_port}'
        cls.token=cls.server.app.token
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.thread.join();cls.server.server_close();cls.temp.cleanup()
    def request(self,path,method='GET',body=None,token=True,extra_headers=None):
        headers={'Content-Type':'application/json'}
        if token: headers['X-StockReview-Token']=self.token
        headers.update(extra_headers or {})
        req=Request(self.base+path,data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,method=method,headers=headers)
        try:
            with urlopen(req,timeout=10) as res:return res.status,json.loads(res.read()),dict(res.headers)
        except HTTPError as exc:return exc.code,json.loads(exc.read()),dict(exc.headers)
    def test_bootstrap_and_executable_js_mime(self):
        code,b,_=self.request('/api/bootstrap')
        self.assertEqual(code,200);self.assertEqual(b['token'],self.token)
        with urlopen(self.base+'/app.js') as response:
            self.assertIn('javascript',response.headers['Content-Type'])
            self.assertIn('nosniff',response.headers['X-Content-Type-Options'])
    def test_csrf_and_host_boundary(self):
        code,_,_=self.request('/api/reviews','POST',{},token=False)
        self.assertEqual(code,403)
        code,_,_=self.request('/api/reviews','POST',{},extra_headers={'Origin':'https://evil.example'})
        self.assertEqual(code,403)
        code,_,_=self.request('/api/bootstrap',extra_headers={'Host':'evil.example'})
        self.assertEqual(code,403)
    def test_full_review_audit_and_version_conflict(self):
        payload={'date':'2026-11-30','phase':'盘前','original_plan':'测试时记录，不是真实交易计划','journal_text':'计划低吸，等待确认','market':{'regime':'震荡'},'holdings':[],
                 'candidates':[{'symbol':'600000','name':'测试标的','sector':'测试','thesis':'测试假设','setup':'低吸','entry_trigger':'A','invalidation':'B','exit_plan':'C','horizon':'1天','planned_weight_pct':10}]}
        code,review,_=self.request('/api/reviews','POST',payload);self.assertEqual(code,201)
        rid=review['id'];self.assertEqual(review['candidates'][0]['symbol'],'sh600000')
        code,analysis,_=self.request('/api/reviews/'+rid+'/analyze','POST',{'use_quotes':False});self.assertEqual(code,200)
        self.assertEqual(analysis['assessments'][0]['status'],'insufficient')
        code,_,_=self.request('/api/reviews/'+rid,'PUT',dict(payload,expected_version=1));self.assertEqual(code,409)
        code,current,_=self.request('/api/reviews/'+rid)
        code,checkpoint,_=self.request('/api/reviews/'+rid+'/checkpoint','POST',{'expected_version':current['version'],'observations':[{'symbol':'600000','entry_met':False,'invalidation_met':False,'observation_time':'2026-11-30T09:26','observation_note':'测试记录'}],'new_information':'测试竞价条件'});self.assertEqual(code,200)
        self.assertIsNone(checkpoint['analysis'])
        self.assertEqual(checkpoint['original_plan'],payload['original_plan'])
        code,outcome,_=self.request('/api/reviews/'+rid+'/outcome','POST',{'adherence':'未交易','realized_pnl':None,'actions':[],'notes':'测试条件未触发'});self.assertEqual(code,200)
        code,history,_=self.request('/api/reviews/'+rid+'/history');self.assertEqual(code,200)
        self.assertTrue(any(e['kind']=='analysis' for e in history['items']))
        self.assertTrue(any(e['kind']=='checkpoint' for e in history['items']))
        self.assertTrue(any(e['kind']=='outcome' for e in history['items']))
    def test_rule_history_export_and_optimistic_lock(self):
        code,rule,_=self.request('/api/rules','POST',{'title':'单元测试规则','level':'法','theme':'测试','status':'candidate','conditions':[],'actions':[],'invalidations':[],'evidence':[]});self.assertEqual(code,200)
        path='/api/rules/'+rule['id']
        code,saved,_=self.request(path,'PUT',{'status':'paused','expected_version':rule['version'],'review_note':'测试留档'});self.assertEqual(code,200)
        code,h,_=self.request(path+'/history');self.assertEqual(len(h['items']),2)
        code,e,headers=self.request('/api/export?kind=rules');self.assertEqual(code,200)
        self.assertIn('attachment',headers.get('Content-Disposition',''))
        self.assertIn(rule['id'],[r['id'] for r in e['items']])
    def test_checkpoint_strict_bool(self):
        _,r,_=self.request('/api/reviews','POST',{'date':'2026-11-30','candidates':[{'symbol':'sh600000'}]})
        code,_,_=self.request('/api/reviews/'+r['id']+'/checkpoint','POST',{'expected_version':r['version'],'observations':[{'symbol':'sh600000','invalidation_met':1}]})
        self.assertEqual(code,400)

    def test_stale_or_unversioned_checkpoint_never_updates_plan_or_audit(self):
        _,old,_=self.request('/api/reviews','POST',{'date':'2026-11-30','candidates':[
            {'symbol':'sh600000','entry_trigger':'旧条件A','invalidation':'旧失效B'}]})
        path='/api/reviews/'+old['id']
        code,current,_=self.request(path,'PUT',{'expected_version':old['version'],'candidates':[
            {'symbol':'sh600000','entry_trigger':'新条件C','invalidation':'新失效D'}]})
        self.assertEqual(code,200)
        _,before,_=self.request(path+'/history')
        observation={'symbol':'sh600000','entry_met':True,'invalidation_met':False,
                     'observation_time':'2026-11-30T10:00','observation_note':'这是对旧条件A的核验'}
        for version in (old['version'],None,True):
            with self.subTest(version=version):
                body={'observations':[observation]}
                if version is not None: body['expected_version']=version
                code,_,_=self.request(path+'/checkpoint','POST',body)
                self.assertEqual(code,409)
        _,unchanged,_=self.request(path)
        _,after,_=self.request(path+'/history')
        self.assertEqual(unchanged,current)
        self.assertEqual(after,before)
        self.assertIsNone(unchanged['candidates'][0]['entry_met'])
        self.assertEqual(unchanged['checkpoints'],[])
        # A freshly loaded version may be explicitly confirmed once; replaying
        # that same version is rejected without appending another checkpoint.
        observation['observation_note']='重新检查新条件C'
        body={'expected_version':current['version'],'observations':[observation]}
        code,saved,_=self.request(path+'/checkpoint','POST',body)
        self.assertEqual(code,200)
        self.assertEqual(len(saved['checkpoints']),1)
        _,accepted_history,_=self.request(path+'/history')
        code,_,_=self.request(path+'/checkpoint','POST',body)
        self.assertEqual(code,409)
        _,replayed_history,_=self.request(path+'/history')
        self.assertEqual(replayed_history,accepted_history)


if __name__=='__main__':unittest.main()
