import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from stockreview import review_capture,storage
from stockreview.server import make_server
from test_advisor import result_for,test_context,test_market


class ReviewCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Path(self.temp.name)/'capture.db'
        self.server=make_server(0,self.db);self.app=self.server.app
        self.now=datetime(2026,12,2,9,30,tzinfo=timezone(timedelta(hours=8)))
        self.calls=[]

    def tearDown(self):
        self.server.server_close();self.temp.cleanup()

    def resolver(self,text,watchlist,resolve_names=False):
        self.calls.append((text,copy.deepcopy(watchlist),resolve_names))
        return {'items':[{'symbol':'sh600000','name':'合成证券','source':'local_watchlist','role':'mentioned'}],
                'unresolved':['待确认简称'],'status':'partial' if resolve_names else 'pending'}

    def capture(self,text='原文第一行\n今天操作与明日计划需分开',**data):
        return review_capture.capture_review(dict(journal_text=text,**data),self.db,now=self.now,extractor=self.resolver)

    def test_capture_is_local_and_keeps_original_without_inventing_positions(self):
        watch=self.app.get('settings','watchlist')
        saved=self.capture(' \r\n原文第一行\r今天操作与明日计划需分开\r\n ',as_of='2026-12-01T22:00+08:00')
        review=saved['review'];self.assertFalse(saved['reused'])
        self.assertEqual(review['journal_text'],'原文第一行\n今天操作与明日计划需分开')
        self.assertEqual(review['date'],'2026-12-01');self.assertEqual(review['capture']['date_source'],'as_of')
        self.assertNotIn('source_authored_date',review)
        self.assertEqual(review['holdings'],[]);self.assertEqual(review['candidates'],[])
        self.assertIsNone(review['analysis']);self.assertIsNone(review['outcome']);self.assertEqual(review['checkpoints'],[])
        self.assertEqual(review['monitor_targets'][0]['symbol'],'sh600000')
        self.assertEqual(review['monitor_extraction']['status'],'partial')
        self.assertEqual(review['monitor_extraction']['method'],'local_identity_match')
        self.assertEqual([call[2] for call in self.calls],[False])
        self.assertEqual(self.app.get('settings','watchlist'),watch)
        self.assertEqual(self.app.records('advisor_jobs'),[]);self.assertFalse(self.app.monitor.running)

    def test_repeated_normalized_text_and_date_are_idempotent(self):
        first=self.capture('  原文\r\n第二行  ')
        second=self.capture('原文\n第二行')
        self.assertTrue(second['reused']);self.assertEqual(second['review'],first['review'])
        self.assertEqual(len(self.calls),1);self.assertEqual(len(self.app.records('reviews')),1)
        self.assertEqual(len(storage.revisions('reviews',first['review']['id'],self.db)),1)
        other_day=self.capture('原文\n第二行',as_of='2026-12-01T22:00+08:00')
        self.assertNotEqual(other_day['review']['id'],first['review']['id'])

    def test_selected_unchanged_review_reuses_but_edited_text_forks(self):
        original=self.app.put('reviews','manual',{'date':'2026-11-30','journal_text':'手工原文',
            'holdings':[{'symbol':'sh600000','name':'手工持仓','weight_pct':10}],
            'candidates':[{'symbol':'sz000001','name':'手工候选','entry_met':True}]})
        unchanged=self.capture(' 手工原文 ',review_id='manual')
        self.assertTrue(unchanged['reused']);self.assertEqual(unchanged['review'],original);self.assertEqual(self.calls,[])
        fork=self.capture('编辑后的新正文',review_id='manual')['review']
        self.assertNotEqual(fork['id'],'manual');self.assertEqual(fork['capture']['parent_review_id'],'manual')
        self.assertEqual(fork['holdings'],[]);self.assertEqual(fork['candidates'],[])
        self.assertEqual(self.app.get('reviews','manual'),original)

    def test_manually_changed_capture_is_not_wrongly_reused_by_its_old_hash(self):
        first=self.capture('原始正文')['review']
        edited=self.app.put('reviews',first['id'],dict(first,journal_text='手工修改后的正文'),first['version'])
        next_copy=self.capture('原始正文')
        self.assertFalse(next_copy['reused']);self.assertNotEqual(next_copy['review']['id'],first['id'])
        self.assertEqual(self.app.get('reviews',first['id']),edited)
        self.assertEqual(self.capture('原始正文')['review'],next_copy['review'])

    def test_concurrent_retries_create_one_record(self):
        barrier=threading.Barrier(4)
        def save(_):
            barrier.wait()
            return self.capture('同一请求的并发重试')
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(save,range(4)))
        self.assertEqual(len({item['review']['id'] for item in results}),1)
        self.assertEqual(sum(not item['reused'] for item in results),1)
        self.assertEqual(len(self.app.records('reviews')),1)

    def test_dates_use_china_and_record_their_basis(self):
        local=self.capture('没有明确原文日期')['review']
        self.assertEqual(local['date'],'2026-12-02');self.assertEqual(local['capture']['date_source'],'submitted')
        explicit=self.capture('跨时区的时点',as_of='2026-12-01T17:00:00Z')['review']
        self.assertEqual(explicit['date'],'2026-12-02');self.assertEqual(explicit['capture']['date_source'],'as_of')
        for value in ('bad','2026-12-03T10:00+08:00',False):
            with self.subTest(value=value),self.assertRaises(ValueError):self.capture(as_of=value)
        for value in ('',None,'字'*30001):
            with self.subTest(length=len(value or '')),self.assertRaises(ValueError):self.capture(value)

    def test_local_extraction_failure_still_preserves_text(self):
        def fail(*args,**kwargs):raise RuntimeError('本地提取失败')
        review=review_capture.capture_review({'journal_text':'原文必须保存'},self.db,now=self.now,extractor=fail)['review']
        self.assertEqual(review['journal_text'],'原文必须保存');self.assertEqual(review['monitor_targets'],[])
        self.assertEqual(review['monitor_extraction']['status'],'error')
        self.assertEqual(self.app.get('reviews',review['id']),review)

    def test_real_local_parser_and_context_keep_mentions_separate_from_positions(self):
        from stockreview.advisor_context import build_advisor_context
        self.app.put('settings','watchlist',{'items':[{'symbol':'sh600000','name':'示例科技'}]})
        with patch('stockreview.planning.search_symbols',side_effect=AssertionError('No public lookup during capture')):
            review=review_capture.capture_review({'journal_text':'今天操作\n示例科技：已经卖出。\n明日计划\n示例科技：仅观察。'},
                self.db,now=self.now)['review']
            context=build_advisor_context(review['journal_text'],review=review,db_path=self.db,as_of=self.now.isoformat())
        self.assertEqual([row['symbol'] for row in review['monitor_targets']],['sh600000'])
        self.assertEqual(review['holdings'],[]);self.assertEqual(review['candidates'],[])
        self.assertEqual([(row['symbol'],row['role']) for row in context['entities']],[('sh600000','mentioned')])

    def test_capture_and_enrichment_use_confirmed_local_sources_without_external_lookup(self):
        self.app.put('settings','watchlist',{'items':[{'symbol':'sh600001','name':'河川科技'}]})
        self.app.put('reviews','manual-identities',{
            'holdings':[{'symbol':'sh600002','name':'山岳股份'}],
            'candidates':[{'symbol':'sh600003','name':'蓝海精密'}],
            'monitor_targets':[{'symbol':'sh600004','name':'星河软件','source':'local_confirmed_identity:原文提及'},
                               {'symbol':'sh600006','name':'猜测科技','source':'model_inferred'}]})
        self.app.put('advisor_inputs','confirmed-input',{'entities':[
            {'symbol':'sh600005','name':'云山电子','source':'public_symbol_search:仅短名称精确唯一匹配'},
            {'symbol':'sh600007','name':'未核实科技','source':'user_explicit_code'}]})
        self.app.put('advisor_reports','model-only',{'cards':[{'symbol':'sh600008','name':'模型推荐科技'}]})
        text='明日计划\n'+'\n'.join(name+'：观察。' for name in ('河川科技','山岳股份','蓝海精密','星河软件','云山电子','猜测科技','未核实科技','模型推荐科技'))
        with patch('stockreview.planning.search_symbols',side_effect=AssertionError('No public name lookup')) as search:
            review=review_capture.capture_review({'journal_text':text},self.db,now=self.now)['review']
            enriched=review_capture.enrich_capture(review,self.db)
        self.assertEqual(search.call_count,0)
        expected={f'sh{600000+i}' for i in range(1,6)}
        self.assertEqual({row['symbol'] for row in review['monitor_targets']},expected)
        self.assertEqual({row['symbol'] for row in enriched['monitor_targets']},expected)
        self.assertEqual(enriched['monitor_extraction']['status'],'partial')
        self.assertTrue(enriched['monitor_extraction']['unresolved'])
        self.assertEqual(enriched['monitor_extraction']['method'],'local_identity_match')
        self.assertNotIn('pending',enriched['monitor_extraction']['status'])

    def test_conflicting_local_names_stay_unresolved_across_identity_sources(self):
        self.app.put('settings','watchlist',{'items':[{'symbol':'sh600001','name':'同名科技'}]})
        self.app.put('reviews','other-identity',{'holdings':[{'symbol':'sz000001','name':'同名科技'}]})
        with patch('stockreview.planning.search_symbols',side_effect=AssertionError('No public name lookup')):
            review=review_capture.capture_review({'journal_text':'明日计划\n同名科技：观察。'},self.db,now=self.now)['review']
            enriched=review_capture.enrich_capture(review,self.db)
        self.assertEqual(review['monitor_targets'],[]);self.assertEqual(enriched['monitor_targets'],[])
        self.assertEqual(enriched['monitor_extraction']['status'],'partial')
        self.assertTrue(any('多个代码' in message for message in enriched['monitor_extraction']['unresolved']))

    def test_enrichment_is_local_even_when_extractor_accepts_remote_switch(self):
        review=self.capture()['review'];self.calls=[]
        result=review_capture.enrich_capture(review,self.db,extractor=self.resolver)
        self.assertEqual([call[2] for call in self.calls],[False])
        self.assertEqual(result['monitor_extraction']['status'],'partial')

    def test_background_resolution_preserves_manual_fields_and_updates_only_matching_version(self):
        review=self.capture()['review']
        review=self.app.put('reviews',review['id'],dict(review,holdings=[{'symbol':'sz000001','name':'手填持仓','weight_pct':10}],
            candidates=[{'symbol':'sz000002','name':'手填候选','entry_met':None}]),review['version'])
        result=review_capture.enrich_capture(review,self.db,extractor=self.resolver)
        self.assertFalse(self.calls[-1][2]);self.assertEqual(result['version'],review['version']+1)
        self.assertEqual(result['holdings'],review['holdings']);self.assertEqual(result['candidates'],review['candidates'])
        self.assertEqual(result['journal_text'],review['journal_text']);self.assertEqual(result['capture'],review['capture'])

    def test_new_edit_during_background_resolution_is_not_overwritten(self):
        review=self.capture()['review'];edited=[]
        def while_editing(text,watchlist,resolve_names=False):
            edited.append(self.app.put('reviews',review['id'],dict(review,journal_text='用户随后改过的原文',
                holdings=[{'symbol':'sz000001','name':'新持仓'}]),review['version']))
            return self.resolver(text,watchlist,resolve_names)
        snapshot=review_capture.enrich_capture(review,self.db,extractor=while_editing)
        self.assertEqual(self.app.get('reviews',review['id']),edited[0])
        self.assertEqual(snapshot['journal_text'],review['journal_text'])
        self.assertEqual(snapshot['monitor_targets'][0]['symbol'],'sh600000')

    def test_changed_original_hash_prevents_background_parse_and_write(self):
        review=self.capture()['review']
        review=self.app.put('reviews',review['id'],dict(review,journal_text='另一次手工修改'),review['version'])
        calls=len(self.calls);result=review_capture.enrich_capture(review,self.db,extractor=self.resolver)
        self.assertEqual(result,review);self.assertEqual(len(self.calls),calls)
        self.assertEqual(self.app.get('reviews',review['id']),review)

    def test_capture_put_replaces_old_targets_locally_and_old_worker_cannot_overwrite(self):
        review=self.capture('旧原文')['review']
        holdings=[{'symbol':'sh600002','name':'用户持仓','weight_pct':10}]
        candidates=[{'symbol':'sh600003','name':'用户候选','entry_met':None,'invalidation_met':None,
                     'observation_time':'','observation_note':''}]
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{self.server.server_port}/api/reviews/{review["id"]}'
        data={'journal_text':'更新后的原文','date':'2026-12-01','holdings':holdings,'candidates':candidates,
              'expected_version':review['version']}
        request=Request(url,method='PUT',data=json.dumps(data).encode(),
            headers={'Content-Type':'application/json','X-StockReview-Token':self.app.token})
        new_targets=[{'symbol':'sz000001','name':'新正文证券','source':'local_watchlist','role':'mentioned'}]
        try:
            with patch('stockreview.review_capture._extract',return_value=(new_targets,{'status':'complete','unresolved':[],'count':1})) as extract:
                with urlopen(request) as response:saved=json.load(response)
            self.assertIs(extract.call_args.args[2],False)
            self.assertEqual(saved['monitor_targets'],new_targets)
            self.assertEqual(saved['holdings'],holdings);self.assertEqual(saved['candidates'],candidates)
            self.assertEqual(saved['capture']['source'],review['capture']['source'])
            self.assertEqual(saved['capture']['captured_at'],review['capture']['captured_at'])
            self.assertEqual(saved['capture']['hash'],review_capture.content_hash(data['journal_text'],data['date']))
            self.assertIn('edited_at',saved['capture'])
            review_capture.enrich_capture(review,self.db,extractor=self.resolver)
            self.assertEqual(self.app.get('reviews',review['id']),saved)
            repeat=self.capture(data['journal_text'],as_of='2026-12-01T22:00+08:00')
            self.assertTrue(repeat['reused']);self.assertEqual(repeat['review']['id'],review['id'])
            enriched=review_capture.enrich_capture(saved,self.db,extractor=self.resolver)
            self.assertEqual(enriched['version'],saved['version']+1)
            self.assertEqual(enriched['holdings'],holdings);self.assertEqual(enriched['candidates'],candidates)
        finally:self.server.shutdown();thread.join()

    def test_capture_edit_failure_clears_targets_and_date_only_edit_refreshes(self):
        review=self.capture()['review']
        def fail(*args,**kwargs):raise RuntimeError('本地新正文无法解析')
        updated=dict(review,journal_text='另一个正文',holdings=[{'symbol':'sh600002'}])
        result=review_capture.refresh_capture_after_edit(review,updated,self.db,extractor=fail)
        self.assertEqual(result['monitor_targets'],[]);self.assertEqual(result['monitor_extraction']['status'],'error')
        self.assertEqual(result['holdings'],updated['holdings']);self.assertEqual(result['journal_text'],'另一个正文')
        self.assertEqual(result['capture']['hash'],review_capture.content_hash(result['journal_text'],result['date']))
        calls=len(self.calls)
        date_only=review_capture.refresh_capture_after_edit(review,dict(review,date='2026-12-01'),self.db,extractor=self.resolver)
        self.assertEqual(len(self.calls),calls+1);self.assertFalse(self.calls[-1][2])
        self.assertNotEqual(date_only['capture']['hash'],review['capture']['hash'])
        unrelated=review_capture.refresh_capture_after_edit(review,dict(review,mood='平稳'),self.db,extractor=fail)
        self.assertEqual(unrelated['capture'],review['capture']);self.assertEqual(unrelated['monitor_targets'],review['monitor_targets'])

    def test_http_capture_requires_token_and_does_not_launch_advice(self):
        thread=threading.Thread(target=self.server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{self.server.server_port}/api/reviews/capture'
        request=Request(url,data=json.dumps({'journal_text':'HTTP合成复盘'}).encode(),headers={'Content-Type':'application/json'})
        try:
            with self.assertRaises(HTTPError) as denied:urlopen(request)
            self.assertEqual(denied.exception.code,403);denied.exception.close()
            request.add_header('X-StockReview-Token',self.app.token)
            with patch('stockreview.review_capture._extract',return_value=([],{'status':'pending','unresolved':[],'count':0})):
                with urlopen(request) as response:result=json.load(response)
                with urlopen(request) as response:retry=json.load(response)
            self.assertTrue(retry['reused']);self.assertEqual(result['review']['id'],retry['review']['id'])
            self.assertEqual(self.app.records('advisor_jobs'),[]);self.assertFalse(self.app.monitor.running)
        finally:self.server.shutdown();thread.join()

    def test_advisor_links_capture_and_uses_resolved_identities_without_holdings_inference(self):
        review=self.capture()['review'];received=[];build_reviews=[]
        self.app.advisor.consent(True)
        def context(*args,**kwargs):
            build_reviews.append(copy.deepcopy(kwargs['review']))
            return test_context()
        def model(context,**kwargs):
            received.append(copy.deepcopy(context));return result_for(context),{'seconds':0}
        self.app.advisor.context_builder=context;self.app.advisor.market_builder=test_market;self.app.advisor.model_runner=model
        with patch('stockreview.review_capture._extract',return_value=(review['monitor_targets'],{'status':'complete','unresolved':[],'count':1})):
            job=self.app.advisor.start({'mode':'review','review_id':review['id'],'journal_text':review['journal_text']})
            finished=self.wait(job)
        self.assertEqual(finished['status'],'completed',finished)
        self.assertEqual(build_reviews[0]['monitor_targets'][0]['symbol'],'sh600000')
        self.assertEqual(build_reviews[0]['holdings'],[]);self.assertEqual(build_reviews[0]['candidates'],[])
        self.assertEqual(received[0]['source_review']['review_id'],review['id'])
        self.assertEqual(finished['result']['request']['review_id'],review['id'])
        self.assertEqual(self.app.get('reviews',review['id'])['monitor_extraction']['status'],'complete')
        self.assertEqual(len(self.app.records('reviews')),1)

    def test_background_parse_failure_does_not_lose_text_or_block_model(self):
        review=self.capture()['review'];self.app.advisor.consent(True)
        self.app.advisor.context_builder=test_context;self.app.advisor.market_builder=test_market
        received=[]
        def model(context,**kwargs):
            received.append(copy.deepcopy(context));return result_for(context),{'seconds':0}
        self.app.advisor.model_runner=model
        with patch('stockreview.review_capture._extract',side_effect=RuntimeError('本地身份匹配失败')):
            job=self.app.advisor.start({'mode':'review','review_id':review['id'],'journal_text':review['journal_text']})
            finished=self.wait(job)
        self.assertEqual(finished['status'],'completed',finished)
        saved=self.app.get('reviews',review['id'])
        self.assertEqual(saved['journal_text'],review['journal_text']);self.assertEqual(saved['monitor_extraction']['status'],'error')
        self.assertIn('待确认简称',received[0]['unresolved'])
        self.assertTrue(any('证券身份补全未完成' in item for item in received[0]['context_limitations']))

    def test_plain_advisor_request_does_not_implicitly_create_review(self):
        self.app.advisor.consent(True);self.app.advisor.context_builder=test_context;self.app.advisor.market_builder=test_market
        self.app.advisor.model_runner=lambda context,**kwargs:(result_for(context),{'seconds':0})
        job=self.app.advisor.start({'mode':'review','journal_text':'单独模型接口仍不自动保存复盘'})
        self.assertEqual(self.wait(job)['status'],'completed');self.assertEqual(self.app.records('reviews'),[])

    def wait(self,job):
        for _ in range(200):
            current=self.app.advisor.get_job(job['id'])
            if current['status'] in ('completed','failed'):return current
            time.sleep(.01)
        self.fail('Synthetic advisor job did not finish')


if __name__=='__main__':unittest.main()
