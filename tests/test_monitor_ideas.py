import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from stockreview import storage
from stockreview.monitor import MonitorService
from stockreview.server import make_server
from test_monitor import Advisor, Client, Clock


class MonitorIdeaTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.server=make_server(0,Path(self.temp.name)/'test.db')
        self.app=self.server.app;self.clock=Clock();self.client=Client(self.clock);self.advisor=Advisor()
        self.app.advisor=self.advisor
        self.monitor=MonitorService(self.app,client=self.client,clock=self.clock.now,monotonic=self.clock.mono)
        self.app.monitor=self.monitor

    def tearDown(self):
        self.server.server_close();self.temp.cleanup()

    def add(self,symbol='sh600000',logic='等待回踩确认',**overrides):
        data={'symbol':symbol,'logic':logic,'session_id':self.monitor.session_id,
              'expected_revision':self.monitor.config_revision}
        return self.monitor.upsert_idea(dict(data,**overrides))

    def start(self,symbols=None,auto=True,review_id=''):
        return self.monitor.start({'symbols':symbols or ['sh600000'],'auto_advice':auto,'review_id':review_id})['session_id']

    def test_inactive_idea_is_persisted_without_starting_or_creating_review(self):
        result=self.add('sh600000','  回踩原支撑后再观察  ',session_id=None)
        self.assertFalse(result['running']);self.assertIsNone(result['session_id'])
        self.assertEqual(result['config']['symbols'],['sh600000'])
        idea=result['config']['ideas'][0]
        self.assertEqual(idea['logic'],'回踩原支撑后再观察')
        self.assertEqual(idea['name'],'合成标的')
        self.assertEqual(idea['created_at'],idea['updated_at'])
        self.assertEqual(self.client.calls,[['sh600000']]);self.assertEqual(self.advisor.calls,[])
        self.assertEqual(self.app.records('reviews'),[])
        self.assertEqual(result['config_revision'],self.app.get('settings','monitor_config')['version'])
        self.assertEqual([r['symbol'] for r in result['watchlist']],['sh600000'])
        reloaded=MonitorService(self.app,client=self.client)
        self.assertEqual(reloaded.status()['config']['ideas'],[idea])
        self.assertEqual(reloaded.config_revision,result['config_revision'])
        self.assertFalse(reloaded.running)
        self.start(['sz000001'])
        self.assertEqual(self.monitor.config['ideas'],[idea])
        self.assertGreater(self.monitor.config_revision,result['config_revision'])

    def test_running_add_keeps_session_review_preferences_and_old_price_baseline(self):
        review=self.app.put('reviews','original',{'journal_text':'原复盘不改'})
        self.app.put('settings','watchlist',{'items':[{'symbol':'sh600000','name':'自定义名','sector':'保留'}]})
        sid=self.start(auto=False,review_id='original');self.monitor.tick(sid)
        before=self.monitor.status();last_auto=self.monitor.last_auto
        added=self.add('sz000001')
        self.assertEqual(added['session_id'],sid);self.assertTrue(added['running'])
        self.assertEqual(added['config']['review_id'],'original');self.assertFalse(added['config']['auto_advice'])
        self.assertEqual(added['quotes'],before['quotes']);self.assertEqual(added['events'],before['events'])
        self.assertEqual(self.monitor.last_auto,last_auto);self.assertEqual(self.app.get('reviews','original'),review)
        self.assertEqual(added['watchlist'][0]['sector'],'保留')
        self.clock.advance(3);self.client.price=10.3;result=self.monitor.tick(sid)
        rises=[event['symbol'] for event in result['events'] if event['kind']=='rapid_rise']
        self.assertEqual(rises,['sh600000'])
        self.assertEqual(self.client.calls[-1],['sh600000','sz000001'])
        self.assertEqual(self.advisor.calls,[])

    def test_same_stock_update_preserves_creation_and_does_not_duplicate(self):
        first=self.add();created=first['config']['ideas'][0]['created_at']
        self.clock.advance(3);second=self.add(logic='冲高后不追，等回踩')
        self.assertEqual(second['config']['symbols'],['sh600000'])
        self.assertEqual(len(second['config']['ideas']),1)
        idea=second['config']['ideas'][0]
        self.assertEqual(idea['created_at'],created);self.assertNotEqual(idea['updated_at'],created)
        self.assertEqual(idea['logic'],'冲高后不追，等回踩')
        self.assertEqual(len(second['watchlist']),1)
        self.assertEqual(second['config_revision'],first['config_revision']+1)

    def test_invalid_inputs_and_stale_revision_or_session_do_not_fetch_or_write(self):
        initial=self.monitor.status()
        for logic in (None,False,1,'','  ','字'*1001):
            with self.subTest(logic_type=type(logic).__name__),self.assertRaises(ValueError):self.add(logic=logic)
        with self.assertRaises(ValueError):self.add('bad')
        for revision in (None,False,-1,'0',1):
            with self.subTest(revision=revision),self.assertRaises(storage.ConflictError):self.add(expected_revision=revision)
        self.assertEqual(self.monitor.status()['config'],initial['config'])
        self.assertEqual(self.client.calls,[]);self.assertIsNone(self.app.get('settings','monitor_config'))
        sid=self.start();before=self.monitor.status()
        for session in (None,'wrong-session'):
            with self.subTest(session=session),self.assertRaises(storage.ConflictError):self.add(session_id=session)
        self.assertEqual(self.client.calls,[]);self.assertEqual(self.monitor.status()['config_revision'],before['config_revision'])
        self.monitor.stop(sid)
        with self.assertRaises(storage.ConflictError):self.add(session_id='wrong-session')

    def test_unverified_identity_does_not_persist_idea_or_watch(self):
        for values in ({'price':None},{'price':float('nan')},{'price':-1},{'price':True},
                       {'name':''},{'error':'unavailable'},{'symbol':'sz000001'}):
            with self.subTest(values=values):
                quote={'symbol':'sh600000','name':'名称','price':10}
                self.client.fetch_quotes=lambda symbols,quote=dict(quote,**values):{'quotes':[quote]}
                with self.assertRaises(ValueError):self.add()
                self.assertEqual(self.monitor.config['ideas'],[])
                self.assertEqual(self.app.get('settings','watchlist')['items'],[])
                self.assertEqual(self.monitor.config_revision,0)

    def test_twenty_stock_limit_allows_existing_logic_update_only(self):
        symbols=[f'sh{600000+i}' for i in range(20)];self.start(symbols,auto=False)
        before=self.monitor.config_revision
        with self.assertRaisesRegex(ValueError,'20'):self.add('sh601000')
        self.assertEqual(self.client.calls,[]);self.assertEqual(self.monitor.config_revision,before)
        result=self.add(symbols[0])
        self.assertEqual(result['config']['symbols'],symbols)
        self.assertEqual(len(result['config']['ideas']),1)

    def test_inactive_base_selection_replaces_unsaved_selection_without_erasing_ideas(self):
        self.add('sh600000','保存但本次取消')
        symbols=[f'sh{600000+i}' for i in range(20)]
        sid=self.start(symbols,auto=False);self.monitor.stop(sid)
        result=self.add('sz000001',base_symbols=['sh600001','sh600001'],session_id=None)
        self.assertFalse(result['running'])
        self.assertEqual(result['config']['symbols'],['sh600001','sz000001'])
        self.assertEqual([i['symbol'] for i in result['config']['ideas']],['sh600000','sz000001'])
        result=self.add('sz000002',base_symbols=[],session_id=None)
        self.assertEqual(result['config']['symbols'],['sz000002'])

    def test_base_selection_cannot_overflow_or_rewrite_a_running_session(self):
        for base in (None,'sh600000',['bad'],['sh600000']*21,
                     [f'sh{600001+i}' for i in range(20)]):
            with self.subTest(base=base),self.assertRaises(ValueError):self.add(base_symbols=base)
        self.assertEqual(self.client.calls,[]);self.assertEqual(self.monitor.config_revision,0)
        self.start(auto=False);revision=self.monitor.config_revision
        with self.assertRaises(ValueError):self.add('sz000001',base_symbols=[])
        self.assertEqual(self.monitor.config_revision,revision)
        self.assertEqual(self.monitor.config['symbols'],['sh600000']);self.assertEqual(self.client.calls,[])

    def test_stop_or_start_during_identity_lookup_rejects_without_idea_writes(self):
        for change in ('stop','restart'):
            with self.subTest(change=change):
                sid=self.start(auto=False);before=self.monitor.config_revision
                fetch=Client(self.clock).fetch_quotes
                def changed_fetch(symbols):
                    result=fetch(symbols)
                    if change=='stop':self.monitor.stop(sid)
                    else:self.start(['sz000001'],auto=False)
                    return result
                self.client.fetch_quotes=changed_fetch
                with self.assertRaises(storage.ConflictError):self.add('sh600001')
                self.assertEqual(self.monitor.config['ideas'],[])
                self.assertEqual(self.app.get('settings','watchlist')['items'],[])
                self.assertEqual(self.monitor.config_revision,before+(change=='restart'))

    def test_another_edit_during_identity_lookup_keeps_only_winning_edit(self):
        self.start(auto=False);fetch=self.client.fetch_quotes;changed=False
        def changed_fetch(symbols):
            nonlocal changed
            result=fetch(symbols)
            if not changed:
                changed=True;self.add('sz000001','另一个已保存的想法')
            return result
        self.client.fetch_quotes=changed_fetch
        with self.assertRaises(storage.ConflictError):self.add('sh600001')
        self.assertEqual([i['symbol'] for i in self.monitor.config['ideas']],['sz000001'])
        self.assertEqual([i['symbol'] for i in self.app.get('settings','watchlist')['items']],['sz000001'])

    def test_old_quote_batch_cannot_apply_after_idea_changes_configuration(self):
        sid=self.start(auto=False);self.monitor.tick(sid);old=copy.deepcopy(self.monitor.quotes)
        self.clock.advance(3);self.client.price=10.3;fetch=self.client.fetch_quotes;changed=False
        def changed_fetch(symbols):
            nonlocal changed
            result=fetch(symbols)
            if not changed:
                changed=True;self.add('sz000001')
            return result
        self.client.fetch_quotes=changed_fetch
        result=self.monitor.tick(sid)
        self.assertEqual(result['session_id'],sid);self.assertEqual(result['quotes'],old)
        self.assertEqual(result['new_event_ids'],[]);self.assertEqual(result['events'],[])
        self.assertTrue(result['pending_reassessment']);self.assertEqual(self.advisor.calls,[])
        self.client.fetch_quotes=fetch;self.monitor.tick(sid)
        self.assertEqual([q['symbol'] for q in self.monitor.quotes],['sh600000','sz000001'])

    def test_old_model_is_not_published_and_new_logic_waits_for_job_and_cooldown(self):
        sid=self.start();self.monitor.tick(sid);old_revision=self.monitor.config_revision
        result=self.add('sz000001','这是我尚未证实的买入假设')
        revision=result['config_revision']
        self.assertEqual(result['advisor_job']['config_revision'],old_revision)
        self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),1)
        self.advisor.complete('job1');self.assertIsNone(self.monitor.status()['latest_report'])
        for _ in range(39):self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)
        snapshot=self.advisor.calls[1][1]
        self.assertEqual(snapshot['config_revision'],revision)
        self.assertEqual(snapshot['ideas'][0]['logic'],'这是我尚未证实的买入假设')
        self.assertEqual(snapshot['selected_symbols'],['sh600000','sz000001'])
        self.advisor.complete('job2');report=self.monitor.status()['latest_report']
        self.assertEqual(report['monitor_config_revision'],revision)
        self.add('sz000001','更换为另一个需要验证的假设')
        self.assertIsNone(self.monitor.status()['latest_report'])

    def test_only_selected_and_current_day_ideas_are_sent(self):
        self.add('sh600000','今天仍要观察');self.add('sz000001','存档但这次没选')
        sid=self.start(['sh600000']);self.monitor.tick(sid)
        self.assertEqual([i['symbol'] for i in self.advisor.calls[0][1]['ideas']],['sh600000'])
        self.assertEqual(len(self.monitor.status()['config']['ideas']),2)
        self.advisor.complete('job1');self.clock.advance(24*60*60)
        self.monitor.tick(sid)
        self.assertEqual(self.advisor.calls[1][1]['ideas'],[])
        self.advisor.complete('job2')
        for _ in range(100):self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)

    def test_current_idea_periodic_reassessment_runs_at_five_minutes_not_each_quote(self):
        self.add();sid=self.start();self.monitor.tick(sid);self.advisor.complete('job1')
        for _ in range(99):self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),1)
        self.assertFalse(self.monitor.pending)
        self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)
        self.assertEqual(self.advisor.calls[1][1]['events'],[])
        self.assertEqual(len(self.advisor.calls[1][1]['ideas']),1)
        self.advisor.complete('job2');self.clock.time=self.clock.time.replace(hour=12)
        self.clock.tick+=300;self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)

    def test_remove_watch_removes_saved_idea_even_when_not_currently_selected(self):
        self.add();sid=self.start(['sz000001'],auto=False);self.monitor.stop(sid)
        before=self.monitor.config_revision;result=self.monitor.remove_watch('sh600000')
        self.assertEqual(result['config']['ideas'],[])
        self.assertEqual(result['config']['symbols'],['sz000001'])
        self.assertEqual(result['config_revision'],before+1)
        self.assertEqual(MonitorService(self.app).config['ideas'],[])

    def test_idea_http_endpoint_requires_token_and_current_configuration(self):
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{self.server.server_port}/api/monitor/ideas'
        data=json.dumps({'symbol':'sh600000','logic':'用户想法','session_id':None,'expected_revision':0}).encode()
        request=Request(url,data=data,headers={'Content-Type':'application/json'})
        try:
            with self.assertRaises(HTTPError) as denied:urlopen(request)
            self.assertEqual(denied.exception.code,403)
            denied.exception.close()
            request.add_header('X-StockReview-Token',self.app.token)
            with urlopen(request) as response:saved=json.load(response)
            self.assertEqual(saved['config']['ideas'][0]['logic'],'用户想法')
            self.assertFalse(saved['running'])
            with self.assertRaises(HTTPError) as stale:urlopen(request)
            self.assertEqual(stale.exception.code,409)
            stale.exception.close()
            self.assertEqual(len(self.client.calls),1)
        finally:
            self.server.shutdown();thread.join()


if __name__=='__main__':unittest.main()
