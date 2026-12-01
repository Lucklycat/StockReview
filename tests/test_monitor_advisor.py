"""Real monitor/adviser/retrieval flow, with only quotes and the model faked."""
import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from stockreview import advisor, advisor_context, advisor_model, knowledge, storage
from stockreview.monitor import MonitorService


class LocalApp:
    def __init__(self, path):
        self.db_path=path
        storage.initialize(path)
        knowledge.initialize(path)

    def get(self, kind, identifier):
        return storage.get_record(kind,identifier,self.db_path)

    def put(self, kind, identifier, value, expected_version=None):
        return storage.put_record(kind,identifier,value,self.db_path,expected_version)

    def records(self, kind):
        return storage.list_records(kind,self.db_path)

    def event(self, kind, identifier, value):
        return storage.add_event(kind,identifier,value,self.db_path)


class MonitorAdvisorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app=LocalApp(Path(self.temp.name)/"test.db")
        self.point=datetime.fromisoformat("2024-02-01T10:00:00+08:00")
        original=advisor.as_of_time
        clock=patch.object(advisor,"as_of_time",side_effect=lambda value=None,now=None: original(value,now=self.point) if value else self.point)
        clock.start();self.addCleanup(clock.stop)
        lookup=patch.object(advisor_context.planning,"search_symbols",side_effect=AssertionError("logic must not reach public name lookup"))
        lookup.start();self.addCleanup(lookup.stop)
        self.inputs=[];self.prompts=[];self.market_calls=[];self.quote_calls=[]
        self.app.advisor=advisor.AdvisorService(self.app,model_runner=self.model,market_builder=self.market)
        self.app.advisor.consent(True)
        self.monitor=MonitorService(self.app,client=SimpleNamespace(fetch_quotes=self.quotes),
                                    clock=lambda:self.point,monotonic=lambda:1000)
        self.addCleanup(self.finish_jobs)
        self.valid=self.article("entry", "原计划低吸，遇到高开改变位置时，应重新核验买点，而不是把最初看好当成自动放行。")
        self.boundary=self.article("boundary", "但是高开不等于全天不能参与，分歧回踩后是否有承接，仍需要当时的行情证据来核验。")
        same=self.article("same-day", "低吸与高开的当日收盘总结，在盘中判断时还不能提前使用。", "2024-02-01")
        packs={"packs":[{"id":"repriced_entry","support":[self.ref(same),self.ref(self.valid)],
                          "counter_or_boundary":[dict(self.ref(self.boundary),role="counter")]}]}
        (Path(self.temp.name)/"historical-context-packs.json").write_text(json.dumps(packs),encoding="utf-8")

    def article(self, name, body, published="2024-01-01"):
        digest=hashlib.sha256(body.encode()).hexdigest()
        row=dict(id="article-"+name,path=str(Path(self.temp.name)/(name+".md")),root=self.temp.name,
                 source="合成测试",author="合成作者",title=name,published_at=published,event_date=published,
                 body=body,paragraphs_json=json.dumps([{"text":body,"paragraph":1}]),images_json="[]",
                 metadata_json="{}",content_hash=digest,extractor_version="test",active=1,
                 imported_at="2024-01-01",updated_at="2024-01-01")
        with storage.connect(self.app.db_path) as db:
            db.execute("INSERT INTO sr_articles ("+",".join(row)+") VALUES ("+",".join("?" for _ in row)+")",list(row.values()))
        return row

    @staticmethod
    def ref(article):
        return {"article_id":article["id"],"quote":article["body"],"content_hash":article["content_hash"]}

    def quotes(self, symbols):
        self.quote_calls.append(list(symbols))
        return {"quotes":[{"symbol":symbol,"name":"合成标的","price":10.3,"open_price":10.0,
            "prev_close":10.0,"change_pct":3.0,"status":"live","market_time":self.point.isoformat(),"error":None}
            for symbol in symbols],"errors":[]}

    def market(self, symbols, as_of=None):
        self.market_calls.append((list(symbols),as_of))
        return {"as_of":as_of,"replay":True,"items":[{"symbol":symbol,"name":"合成标的",
            "price":10.2,"from_open_pct":2.0,"status":"historical","observed_at":"2024-02-01T09:59:00+08:00",
            "recent_points":[{"time":"09:58","price":10.1},{"time":"09:59","price":10.2}]}
            for symbol in symbols],"limitations":[],"missing":[]}

    def model(self, context, directory=None):
        self.inputs.append(copy.deepcopy(context))
        idea=next(iter(context.get("monitor_snapshot",{}).get("ideas",[])),{})
        output={"title":"合成条件复核","summary":"先等待承接证据，不把假设当触发。","cards":[{
            "verdict":"wait","title":"核验当前假设","judgment":"当前报价只说明价格位置，承接条件仍需核验。",
            "reason":"用户假设："+idea.get("logic","原计划")[:60],"condition":"等待与原假设一致的可核验行情条件。",
            "symbols":[context["entities"][0]["symbol"]],"evidence_ids":[row["id"] for row in context["evidence"]],
            "alternatives":[]}],"limitations":[]}
        def execute(command, **kwargs):
            self.prompts.append(kwargs["input"])
            output_path=Path(command[command.index("--output-last-message")+1])
            output_path.write_text(json.dumps(output),encoding="utf-8")
            return SimpleNamespace(returncode=0)
        with patch.object(advisor_model,"executable",return_value="fake-codex"),patch.object(advisor_model.subprocess,"run",side_effect=execute):
            return advisor_model.generate(context,directory=directory)

    def finish_jobs(self):
        for job in list(self.app.advisor.jobs.values()):
            if job['status'] in ('pending','running'):
                self.wait(job)

    def wait(self, job):
        for _ in range(200):
            current=self.app.advisor.get_job(job["id"])
            if current["status"] in ("completed","failed"):
                self.assertEqual(current["status"],"completed",current)
                return current
            time.sleep(.01)
        self.fail("Synthetic adviser job did not finish")

    def test_saved_logic_without_review_reaches_retrieval_prompt_and_published_report(self):
        logic="原计划低吸，如果高开不追，等分歧承接再考虑。用户称它是核心，但这一点尚待核验。"
        saved=self.monitor.upsert_idea({"symbol":"sh600000","logic":logic,"session_id":None,"expected_revision":0})
        session=self.monitor.start({"symbols":saved["config"]["symbols"],"auto_advice":True})
        tick=self.monitor.tick(session["session_id"])
        completed=self.wait(tick["advisor_job"])
        published=self.monitor.status()["latest_report"]
        self.assertEqual(published["id"],completed["result"]["id"])
        self.assertEqual(self.app.records("reviews"),[])
        selected=self.inputs[-1]
        self.assertEqual(selected["journal_text"],"")
        self.assertNotIn(logic,selected["question"])
        self.assertEqual([e["article_id"] for e in selected["evidence"]],[self.valid["id"],self.boundary["id"]])
        self.assertEqual([e["role"] for e in selected["evidence"]],["support","counter"])
        self.assertEqual(selected["evidence"][0]["content_hash"],self.valid["content_hash"])
        self.assertEqual(self.market_calls[-1][0],["sh600000"])
        self.assertEqual(selected["monitor_snapshot"]["quotes"][0]["price"],10.3)
        self.assertEqual(selected["market"]["items"][0]["price"],10.2)
        self.assertIn(logic,self.prompts[-1])
        self.assertIn("用户另行保存的盘中买入假设",self.prompts[-1])
        expected_idea=saved["config"]["ideas"][0]
        stored=self.app.get("advisor_reports",published["id"])
        stored_input=self.app.get("advisor_inputs",stored["input_id"])
        for item in (selected,stored_input,stored,published):
            self.assertEqual(item["monitor_snapshot"]["ideas"],[expected_idea])
            self.assertEqual(item["monitor_snapshot"]["config_revision"],session["config_revision"])
        self.assertEqual(stored["monitor_config_revision"],session["config_revision"])
        self.assertIn(logic[:60],stored["cards"][0]["reason"])
        self.assertEqual(self.quote_calls,[["sh600000"],["sh600000"]])

    def test_twenty_full_length_ideas_do_not_use_question_budget_or_replace_journal(self):
        logic="原计划低吸，若高开先核验。"+"合成逻辑"*250
        logic=logic[:1000]
        ideas=[{"symbol":"sh"+str(600000+i),"name":"合成标的"+str(i),"logic":logic,
                "created_at":self.point.isoformat(),"updated_at":self.point.isoformat()} for i in range(20)]
        journal="原始复盘：保留反弹中的强持仓，明确掉队后重新检查。"
        review=self.app.put("reviews","original",{"date":"2024-01-31","journal_text":journal})
        snapshot={"session_id":"test","config_revision":7,"ideas":ideas,"quotes":[],"events":[],"observed_at":self.point.isoformat()}
        job=self.app.advisor.start({"mode":"trade","review_id":"original","question":"核验盘中想法",
                                    "symbols":[idea["symbol"] for idea in ideas]},monitor_snapshot=snapshot)
        result=self.wait(job)["result"]
        selected=self.inputs[-1]
        self.assertEqual(selected["question"],"核验盘中想法")
        self.assertEqual(selected["journal_text"],journal)
        self.assertEqual(len(selected["monitor_snapshot"]["ideas"]),20)
        self.assertEqual(sum(len(i["logic"]) for i in selected["monitor_snapshot"]["ideas"]),20000)
        self.assertEqual(len(selected["entities"]),20)
        self.assertEqual(self.app.get("reviews","original"),review)
        self.assertEqual(result["input_summary"]["journal_characters"],len(journal))
        snapshot["ideas"][0]["logic"]="后续编辑"
        self.assertEqual(result["monitor_snapshot"]["ideas"][0]["logic"],logic)

    def test_ordinary_buy_and_review_ignore_stored_or_posted_monitor_ideas(self):
        self.app.put("settings","monitor_config",{"ideas":[{"symbol":"sh600000","logic":"不应混入的私有盘中假设"}]})
        for mode in ("buy","review"):
            with self.subTest(mode=mode):
                request={"mode":mode,"journal_text":"独立原始复盘：原计划低吸，若高开重新核验。",
                         "question":"","symbols":["sh600000"],
                         "monitor_snapshot":{"ideas":[{"logic":"外部伪造快照"}]},
                         "monitor_ideas":[{"logic":"外部伪造逻辑"}]}
                if mode=="buy":request["question"]="现在想买sh600000"
                result=self.wait(self.app.advisor.start(request))["result"]
                selected=self.inputs[-1]
                self.assertEqual(selected["journal_text"],request["journal_text"])
                self.assertEqual(selected["question"],request["question"])
                self.assertNotIn("monitor_snapshot",selected)
                self.assertNotIn("monitor_snapshot",result)
                self.assertNotIn("外部伪造",self.prompts[-1])
                self.assertNotIn("不应混入",self.prompts[-1])


if __name__=="__main__":
    unittest.main()
