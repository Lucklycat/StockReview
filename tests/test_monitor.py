import copy
from datetime import datetime,timedelta
from pathlib import Path
import tempfile
import threading
import unittest
import json
from urllib.request import Request,urlopen
from urllib.error import HTTPError

from stockreview.server import make_server
from stockreview.monitor import MonitorService


class Clock:
    def __init__(self):self.time=datetime.fromisoformat('2026-11-30T10:00:00+08:00');self.tick=1000
    def now(self):return self.time
    def mono(self):return self.tick
    def advance(self,seconds):self.tick+=seconds;self.time+=timedelta(seconds=seconds)


class Client:
    def __init__(self,clock):self.clock=clock;self.calls=[];self.closed=False;self.bad=False;self.price=10
    def fetch_quotes(self,symbols):
        self.calls.append(list(symbols))
        if self.bad:return {'quotes':[],'errors':['test failure']}
        return {'quotes':[{'symbol':s,'name':'合成标的','price':self.price,'prev_close':10,'open_price':10,
            'change_pct':(self.price/10-1)*100,'market_time':self.clock.now().isoformat(),
            'status':'closed' if self.closed else 'live','error':None} for s in symbols],'errors':[]}


class Advisor:
    def __init__(self):self.calls=[];self.jobs={};self.consent=True
    def status(self):return {'consent':self.consent}
    def start(self,request,monitor_snapshot=None):
        self.calls.append((copy.deepcopy(request),copy.deepcopy(monitor_snapshot)))
        job={'id':'job'+str(len(self.calls)),'status':'running','stage':'test'}
        self.jobs[job['id']]=job;return copy.deepcopy(job)
    def get_job(self,identifier):return copy.deepcopy(self.jobs[identifier])
    def complete(self,identifier):self.jobs[identifier].update(status='completed',result={'id':'report-'+identifier,'cards':[]})


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.server=make_server(0,Path(self.temp.name)/'test.db')
        self.app=self.server.app;self.clock=Clock();self.client=Client(self.clock);self.advisor=Advisor()
        self.app.advisor=self.advisor
        self.monitor=MonitorService(self.app,client=self.client,clock=self.clock.now,monotonic=self.clock.mono)
        self.app.monitor=self.monitor
    def tearDown(self):self.server.server_close();self.temp.cleanup()
    def start(self,**values):return self.monitor.start(dict(symbols=['sh600000'],auto_advice=True,**values))['session_id']
    def test_start_is_explicit_batch_is_selected_and_initial_analysis_once(self):
        self.assertEqual(self.client.calls,[]);self.assertFalse(self.monitor.status()['running'])
        sid=self.monitor.start({'symbols':['sh600000','sz000001'],'auto_advice':True})['session_id']
        self.assertEqual(self.client.calls,[])
        first=self.monitor.tick(sid)
        self.assertEqual(self.client.calls,[['sh600000','sz000001']])
        self.assertEqual(len(self.advisor.calls),1)
        self.assertEqual(self.advisor.calls[0][0]['mode'],'trade')
        self.assertEqual(len(self.advisor.calls[0][1]['quotes']),2)
        self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),1)
        self.assertEqual(first['next_poll_ms'],3000)
    def test_closed_failed_stale_and_closing_auction_do_not_call_model(self):
        sid=self.start();self.client.closed=True
        result=self.monitor.tick(sid)
        self.assertEqual(result['status'],'closed');self.assertEqual(result['next_poll_ms'],60000)
        self.assertEqual(self.advisor.calls,[])
        self.client.closed=False;self.client.bad=True
        self.assertEqual(self.monitor.tick(sid)['next_poll_ms'],6000)
        self.client.bad=False;self.clock.time=self.clock.time.replace(hour=14,minute=58)
        result=self.monitor.tick(sid)
        self.assertEqual(result['status'],'closed');self.assertEqual(self.advisor.calls,[])
        q={'symbol':'sh600000','status':'live','price':10,'market_time':self.clock.time.replace(hour=10).isoformat()}
        checked=self.monitor._checked_quotes([q],self.clock.time.replace(hour=10,second=20))
        self.assertEqual(checked[0]['status'],'stale')
    def test_events_coalesce_while_model_runs_and_cooldown_persists(self):
        sid=self.start();self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.3
        changed=self.monitor.tick(sid)
        self.assertTrue(changed['new_event_ids']);self.assertTrue(changed['pending_reassessment'])
        self.assertEqual(len(self.advisor.calls),1)
        self.advisor.complete('job1');self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),1)
        # Keep quote observations continuous while the model cooldown passes.
        for _ in range(38):self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)
        self.assertTrue(self.advisor.calls[1][1]['events'])
        self.monitor.stop(sid)
        sid=self.start();self.monitor.tick(sid)
        self.assertEqual(len(self.advisor.calls),2)
    def test_stop_and_old_session_do_not_fetch_or_deliver_late_results(self):
        sid=self.start();self.monitor.tick(sid);self.monitor.stop(sid)
        before=len(self.client.calls);self.assertFalse(self.monitor.tick(sid)['running'])
        self.assertEqual(len(self.client.calls),before)
        new=self.monitor.start({'symbols':['sz000001'],'auto_advice':True})['session_id']
        with self.assertRaises(ValueError):self.monitor.stop(sid)
        with self.assertRaises(ValueError):self.monitor.tick(sid)
        self.advisor.complete('job1');self.monitor.tick(new)
        self.assertIsNone(self.monitor.status()['latest_report'])
    def test_second_page_start_owns_new_session_even_with_same_selection(self):
        old=self.start();new=self.start()
        self.assertNotEqual(old,new)
        with self.assertRaises(ValueError):self.monitor.stop(old)
        self.monitor.tick_lock.acquire()
        try:
            with self.assertRaises(ValueError):self.monitor.tick(old)
        finally:self.monitor.tick_lock.release()
        self.assertTrue(self.monitor.status()['running'])
    def test_without_model_consent_quotes_and_events_still_work(self):
        self.advisor.consent=False;sid=self.start();self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.3;state=self.monitor.tick(sid)
        self.assertTrue(state['new_event_ids']);self.assertEqual(self.advisor.calls,[])
        self.assertIn('尚未授权',state['warning'])
    def test_failure_recovery_preserves_event_cooldown_and_discards_old_pending_events(self):
        sid=self.start();self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.7
        self.assertTrue(self.monitor.tick(sid)['new_event_ids'])
        self.client.bad=True;self.clock.advance(3);self.monitor.tick(sid)
        self.assertEqual(self.monitor.pending_events,[])
        self.client.bad=False;self.clock.advance(6)
        self.assertEqual(self.monitor.tick(sid)['new_event_ids'],[])
    def test_initial_closed_or_failed_batch_still_gets_baseline_analysis_on_recovery(self):
        sid=self.start();self.client.closed=True;self.monitor.tick(sid)
        self.assertEqual(self.advisor.calls,[])
        self.client.closed=False;self.clock.advance(3)
        result=self.monitor.tick(sid)
        self.assertEqual(result['new_event_ids'],[]);self.assertEqual(len(self.advisor.calls),1)
        self.assertEqual(self.advisor.calls[0][1]['events'],[])
    def test_partial_provider_error_keeps_valid_quote_and_names_failed_symbol(self):
        sid=self.start();result=self.client.fetch_quotes(['sh600000'])
        result['quotes'].append({'symbol':'sz000001','status':'unavailable','price':None,'error':'missing'})
        result['errors']=[{'symbol':'sz000001','error':'missing'}]
        self.client.fetch_quotes=lambda symbols:result
        state=self.monitor.tick(sid)
        self.assertEqual(state['status'],'running');self.assertIn('sz000001',state['warning'])
        self.assertEqual(len(self.advisor.calls),1)
    def test_request_overlap_is_coalesced_and_delayed_page_keeps_session(self):
        sid=self.start();self.monitor.tick_lock.acquire()
        try:self.assertIn('上一批',self.monitor.tick(sid)['warning'])
        finally:self.monitor.tick_lock.release()
        self.assertEqual(self.client.calls,[])
        self.clock.advance(91);result=self.monitor.status()
        self.assertTrue(result['running']);self.assertEqual(result['session_id'],sid)
        self.assertEqual(result['status'],'waiting_for_page');self.assertTrue(result['polling_delayed'])
        self.assertTrue(result['pending_reassessment']);self.assertEqual(self.monitor.state,'running')
        self.assertEqual(self.client.calls,[]);self.assertEqual(self.advisor.calls,[])
    def test_delayed_status_rechecks_quote_without_mutating_fetch_facts_or_fetching(self):
        sid=self.start();self.monitor.tick(sid)
        original=copy.deepcopy(self.monitor.quotes)
        self.clock.advance(91);result=self.monitor.status()
        self.assertTrue(result['running']);self.assertTrue(result['polling_delayed'])
        self.assertEqual(result['quotes'][0]['status'],'stale')
        self.assertEqual(result['warning'],'网页刷新已延迟，等待页面恢复；最后报价需核对时间')
        self.assertEqual(self.monitor.quotes,original)
        self.assertEqual(len(self.client.calls),1);self.assertEqual(len(self.advisor.calls),1)
        self.clock.time=self.clock.time.replace(hour=12)
        self.assertEqual(self.monitor.status()['quotes'][0]['status'],'closed')
        self.assertEqual(self.monitor.quotes,original)
        self.assertEqual(len(self.client.calls),1);self.assertEqual(len(self.advisor.calls),1)
    def test_delayed_page_returns_on_same_session_without_gap_events_or_stale_model_evidence(self):
        sid=self.start();self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.7
        self.assertTrue(self.monitor.tick(sid)['new_event_ids'])
        self.assertTrue(self.monitor.pending_events)
        self.advisor.complete('job1');self.clock.advance(121)
        self.assertEqual(self.monitor.status()['status'],'waiting_for_page')
        self.assertEqual(len(self.advisor.calls),1)
        self.client.price=11.5;result=self.monitor.tick(sid)
        self.assertTrue(result['running']);self.assertEqual(result['session_id'],sid)
        self.assertFalse(result['polling_delayed']);self.assertEqual(result['status'],'running')
        self.assertEqual(result['quotes'][0]['status'],'live');self.assertEqual(result['new_event_ids'],[])
        self.assertEqual(len(self.advisor.calls),2)
        self.assertEqual(self.advisor.calls[1][1]['events'],[])
        self.assertEqual(self.advisor.calls[1][1]['quotes'][0]['price'],11.5)
        # Re-entering the open-distance condition within 180 seconds stays quiet.
        self.clock.advance(3);self.client.price=10.5;self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.7;result=self.monitor.tick(sid)
        fresh=[event for event in result['events'] if event['id'] in result['new_event_ids']]
        self.assertFalse(any(event['kind']=='away_from_open' for event in fresh))
        self.monitor.stop(sid);before=len(self.client.calls);models=len(self.advisor.calls)
        self.clock.advance(91);result=self.monitor.tick(sid)
        self.assertFalse(result['running']);self.assertEqual(result['status'],'stopped')
        self.assertFalse(result['polling_delayed'])
        self.assertEqual(len(self.client.calls),before);self.assertEqual(len(self.advisor.calls),models)
    def test_slow_fetch_discards_pre_gap_events_before_reassessment(self):
        sid=self.start();self.monitor.tick(sid)
        self.clock.advance(3);self.client.price=10.7;self.monitor.tick(sid)
        self.assertTrue(self.monitor.pending_events)
        self.advisor.complete('job1');self.clock.advance(3)
        fetch=self.client.fetch_quotes
        def delayed_fetch(symbols):
            self.clock.advance(121);self.client.price=11.5
            return fetch(symbols)
        self.client.fetch_quotes=delayed_fetch
        result=self.monitor.tick(sid)
        self.assertTrue(result['running']);self.assertEqual(result['new_event_ids'],[])
        self.assertEqual(len(self.advisor.calls),2)
        self.assertEqual(self.advisor.calls[1][1]['events'],[])
        self.assertEqual(self.advisor.calls[1][1]['quotes'][0]['price'],11.5)
    def test_watch_add_validates_identity_and_preserves_existing_metadata(self):
        self.app.put('settings','watchlist',{'items':[{'symbol':'sh600000','name':'原名称','sector':'原板块'}]})
        self.assertEqual(self.monitor.add_watch('sh600000')['item']['sector'],'原板块')
        self.assertEqual(self.client.calls,[])
        self.assertEqual(len(self.monitor.add_watch('sz000001')['items']),2)
        with self.assertRaises(ValueError):self.monitor.add_watch('bad')
    def test_remove_watch_persists_without_touching_review_or_other_symbols(self):
        rows=[{'symbol':'sh600000','name':'待移除'},{'symbol':'sz000001','name':'保留','sector':'原板块'}]
        self.app.put('settings','watchlist',{'items':rows,'note':'保留设置'})
        original=self.app.put('reviews','original',{'holdings':[rows[0]],'candidates':[rows[1]],'journal_text':'原复盘不可修改'})
        sid=self.monitor.start({'symbols':['sh600000','sz000001'],'review_id':'original','auto_advice':True})['session_id']
        self.monitor.tick(sid);self.monitor.stop(sid)
        calls=len(self.client.calls)
        result=self.monitor.remove_watch('sh600000')
        self.assertEqual(result['watchlist'],[rows[1]])
        self.assertEqual(result['config']['symbols'],['sz000001'])
        self.assertEqual([q['symbol'] for q in result['quotes']],['sz000001'])
        self.assertEqual(self.app.get('settings','watchlist')['note'],'保留设置')
        self.assertEqual(self.app.get('reviews','original'),original)
        self.assertEqual(len(self.client.calls),calls)
        self.advisor.complete('job1');self.assertIsNone(self.monitor.status()['latest_report'])
        reloaded=MonitorService(self.app,client=self.client)
        self.assertEqual(reloaded.status()['config']['symbols'],['sz000001'])
        stored=self.app.get('settings','watchlist')
        self.monitor.remove_watch('sh600000')
        self.assertEqual(self.app.get('settings','watchlist'),stored)
        result=self.monitor.remove_watch('sz000001')
        self.assertEqual(result['watchlist'],[]);self.assertEqual(result['config']['symbols'],[])
        self.monitor.add_watch('sh600000')
        self.assertEqual(len(self.monitor.status()['watchlist']),1)
    def test_remove_running_or_invalid_symbol_cannot_modify_watchlist(self):
        self.monitor.add_watch('sh600000')
        sid=self.start();before=self.app.get('settings','watchlist')
        with self.assertRaisesRegex(ValueError,'先停止'):self.monitor.remove_watch('sh600000')
        self.assertEqual(self.app.get('settings','watchlist'),before)
        self.assertEqual(self.monitor.config['symbols'],['sh600000'])
        self.monitor.stop(sid)
        with self.assertRaises(ValueError):self.monitor.remove_watch('bad')
        self.assertEqual(self.app.get('settings','watchlist'),before)
    def test_http_mutations_require_existing_local_token(self):
        self.monitor.add_watch('sh600000')
        prior_watch=self.app.get('settings','watchlist')
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        base=f'http://127.0.0.1:{self.server.server_port}'
        try:
            self.assertFalse(json.load(urlopen(base+'/api/monitor'))['running'])
            request=Request(base+'/api/monitor/start',data=b'{"symbols":["sh600000"],"auto_advice":false}',headers={'Content-Type':'application/json'})
            with self.assertRaises(HTTPError) as failure:urlopen(request)
            self.assertEqual(failure.exception.code,403)
            request.add_header('X-StockReview-Token',self.app.token)
            self.assertTrue(json.load(urlopen(request))['running'])
            stale=Request(base+'/api/monitor/tick',data=b'{"session_id":"old-page"}',
                headers={'Content-Type':'application/json','X-StockReview-Token':self.app.token})
            with self.assertRaises(HTTPError) as conflict:urlopen(stale)
            self.assertEqual(conflict.exception.code,409)
            remove=Request(base+'/api/monitor/watch/remove',data=b'{"symbol":"sh600000"}',headers={'Content-Type':'application/json'})
            with self.assertRaises(HTTPError) as forbidden:urlopen(remove)
            self.assertEqual(forbidden.exception.code,403)
            remove.add_header('X-StockReview-Token',self.app.token)
            with self.assertRaises(HTTPError) as running:urlopen(remove)
            self.assertEqual(running.exception.code,409)
            self.monitor.stop(self.monitor.session_id)
            self.assertEqual(json.load(urlopen(remove))['config']['symbols'],[])
            outdated=Request(base+'/api/watchlist',method='PUT',
                data=json.dumps({'items':prior_watch['items'],'expected_version':prior_watch['version']}).encode(),
                headers={'Content-Type':'application/json','X-StockReview-Token':self.app.token})
            with self.assertRaises(HTTPError) as old_settings:urlopen(outdated)
            self.assertEqual(old_settings.exception.code,409)
            self.assertEqual(self.app.get('settings','watchlist')['items'],[])
            legacy=Request(base+'/api/watchlist',method='PUT',data=json.dumps({'items':prior_watch['items']}).encode(),
                headers={'Content-Type':'application/json','X-StockReview-Token':self.app.token})
            with self.assertRaises(HTTPError) as old_client:urlopen(legacy)
            self.assertEqual(old_client.exception.code,409)
            self.assertEqual(self.app.get('settings','watchlist')['items'],[])
        finally:self.server.shutdown();thread.join()


if __name__=='__main__':unittest.main()
