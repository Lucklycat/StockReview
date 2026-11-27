"""HTTP integration for missing study evidence and strict conditional flags."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from stockreview import decisions
from stockreview.server import make_server


def complete_study(**changes):
    result={"title":"事件研究","sector":"测试板块","window":"事件前五日至后五日",
            "hypothesis":"比较固定窗口净超额","benchmark":"同窗市场总收益","holding_days":10,
            "status":"draft","observations":[]}
    result.update(changes)
    return result


class IntegrationMarketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.server=make_server(0,Path(cls.temp.name)/"integration.db")
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.base=f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.temp.cleanup()

    def request(self,path,data,method="POST"):
        request=urllib.request.Request(self.base+path,data=json.dumps(data).encode(),method=method,
                    headers={"Content-Type":"application/json","X-StockReview-Token":self.server.app.token})
        try:
            with urllib.request.urlopen(request,timeout=10) as response:
                return response.status,json.load(response)
        except urllib.error.HTTPError as response:
            return response.code,json.load(response)

    def test_draft_with_missing_definition_and_observation_can_be_saved(self):
        observation={"year":2024,"period":"当年窗口","tradable":False,"sector_return_pct":None,
                     "benchmark_return_pct":None,"cost_pct":None,"notes":"停牌，没有可交易收益"}
        status,saved=self.request("/api/research/studies",{"title":"待补证据","status":"draft","observations":[observation]})
        self.assertEqual(status,200,saved)
        self.assertNotIn("holding_days",saved)
        self.assertEqual(saved["observations"][0],observation)
        status,analysis=self.request(f"/api/research/studies/{saved['id']}/analyze",{})
        self.assertEqual(status,200,analysis)
        self.assertEqual(analysis["count"],0)
        self.assertIsNone(analysis["mean_excess_pct"])

    def test_frozen_definition_requires_fields_but_observations_may_be_missing(self):
        status,error=self.request("/api/research/studies",complete_study(status="frozen",window=""))
        self.assertEqual(status,400,error)
        observation={"year":2023,"period":"当年窗口","tradable":None,"cost_pct":None}
        status,saved=self.request("/api/research/studies",complete_study(status="frozen",observations=[observation]))
        self.assertEqual(status,200,saved)
        self.assertEqual(saved["observations"],[observation])
        self.assertTrue(saved["frozen_at"])

    def test_invalid_present_values_rejected_even_in_draft(self):
        for field,value in (("cost_pct",-1),("sector_return_pct",-101),("tradable","true"),
                            ("year",2024.5),("period",{}),("notes",[])):
            with self.subTest(field=field,value=value):
                observation={"year":2024,"period":"当年窗口","tradable":True,
                             "sector_return_pct":4,"benchmark_return_pct":3,"cost_pct":0.2}
                observation[field]=value
                status,response=self.request("/api/research/studies",complete_study(observations=[observation]))
                self.assertEqual(status,400,response)
        for field,value in (("holding_days",-1),("sector",[]),("observations",{})):
            status,response=self.request("/api/research/studies",complete_study(**{field:value}))
            self.assertEqual(status,400,response)

    def test_material_change_of_frozen_definition_returns_incomplete_draft(self):
        status,saved=self.request("/api/research/studies",complete_study(status="frozen"))
        self.assertEqual(status,200,saved)
        status,changed=self.request(f"/api/research/studies/{saved['id']}",
                                    {"window":"","expected_version":saved["version"]},"PUT")
        self.assertEqual(status,200,changed)
        self.assertEqual(changed["status"],"draft")
        self.assertEqual(changed["window"],"")
        self.assertNotEqual(changed["definition_id"],saved["definition_id"])

    def test_condition_flags_reject_integers_that_compare_equal_to_bool(self):
        for flag in ("entry_met","invalidation_met"):
            for value in (0,1,0.0,1.0,"true",[]):
                review={"date":"2026-11-27","candidates":[{"symbol":"sh600000",flag:value}]}
                with self.subTest(flag=flag,value=value),self.assertRaises(ValueError):
                    decisions.validate_review(review)

    def test_old_invalid_flag_cannot_silently_pass_condition_check(self):
        review={"date":"2026-11-27","phase":"盘中","day_pnl_pct":0,"mood":"平稳","journal_text":"观察",
                "market":{"regime":"震荡"},"holdings":[],"candidates":[{"symbol":"sh600000","sector":"板块",
                "thesis":"逻辑","setup":"低吸","entry_trigger":"条件A","invalidation":"条件B","exit_plan":"条件C",
                "horizon":"两日","planned_weight_pct":10,"entry_met":True,"invalidation_met":1,
                "observation_time":"2026-11-27T10:00:00+08:00","observation_note":"旧格式记录"}]}
        profile={"max_positions":4,"max_exposure_pct":60,"max_daily_loss_pct":2}
        result=decisions.analyze(review,profile,[],now=datetime(2026,11,27,2,0,tzinfo=timezone.utc))
        self.assertEqual(result["assessments"][0]["status"],"insufficient")

    def confirmed_review(self):
        candidate={"symbol":"sh600000","name":"测试标的","sector":"银行","thesis":"原逻辑","setup":"低吸",
                   "entry_trigger":"回踩10元且承接确认","invalidation":"跌破9元","exit_plan":"按计划退出",
                   "horizon":"两日","planned_weight_pct":10,"entry_low":9,"entry_high":11,
                   "entry_met":True,"invalidation_met":False,"observation_time":"2026-11-30T10:00:00+08:00",
                   "observation_note":"10点确认旧条件"}
        status,saved=self.request("/api/reviews",{"date":"2026-11-30","phase":"盘中","day_pnl_pct":0,
                              "mood":"平稳","journal_text":"记录","market":{"regime":"震荡"},
                              "holdings":[],"candidates":[candidate]})
        self.assertEqual(status,201,saved)
        self.assertIsNone(saved["candidates"][0]["entry_met"])
        self.assertEqual(saved["candidates"][0]["observation_time"],"")
        status,confirmed=self.request(f"/api/reviews/{saved['id']}/checkpoint",{"expected_version":saved["version"],"observations":[candidate]})
        self.assertEqual(status,200,confirmed)
        self.assertIs(confirmed["candidates"][0]["entry_met"],True)
        return confirmed

    def test_changed_conditions_reset_old_confirmation_even_if_submitted_again(self):
        for field,value in (("entry_trigger","突破20元且放量确认"),("invalidation","跌破19元"),
                            ("entry_low",10),("entry_high",12),("symbol","sz000001")):
            with self.subTest(field=field):
                review=self.confirmed_review()
                candidate=dict(review["candidates"][0],**{field:value})
                status,saved=self.request(f"/api/reviews/{review['id']}",
                    {"candidates":[candidate],"expected_version":review["version"]},"PUT")
                self.assertEqual(status,200,saved)
                changed=saved["candidates"][0]
                self.assertIsNone(changed["entry_met"])
                self.assertIsNone(changed["invalidation_met"])
                self.assertEqual(changed["observation_time"],"")
                self.assertEqual(changed["observation_note"],"")
                profile={"max_positions":4,"max_exposure_pct":60,"max_daily_loss_pct":2}
                analysis=decisions.analyze(saved,profile,[],now=datetime(2026,11,30,2,5,tzinfo=timezone.utc))
                self.assertNotEqual(analysis["assessments"][0]["status"],"ready")
                if field=="entry_trigger":
                    # Replaying the same payload after the condition edit must
                    # not reintroduce its obsolete flags on a second PUT.
                    status,replayed=self.request(f"/api/reviews/{review['id']}",
                        {"candidates":[candidate],"expected_version":saved["version"]},"PUT")
                    self.assertEqual(status,200,replayed)
                    self.assertIsNone(replayed["candidates"][0]["entry_met"])
                    self.assertEqual(replayed["candidates"][0]["observation_time"],"")

    def test_unrelated_edit_preserves_confirmation_but_new_candidate_starts_unknown(self):
        review=self.confirmed_review()
        old=dict(review["candidates"][0],thesis="补充行业背景",planned_weight_pct=8)
        new=dict(old,symbol="920001",name="北交所候选")
        status,saved=self.request(f"/api/reviews/{review['id']}",
                    {"candidates":[old,new],"journal_text":"补充说明","expected_version":review["version"]},"PUT")
        self.assertEqual(status,200,saved)
        unchanged,added=saved["candidates"]
        self.assertIs(unchanged["entry_met"],True)
        self.assertIs(unchanged["invalidation_met"],False)
        self.assertEqual(unchanged["observation_time"],old["observation_time"])
        self.assertEqual(unchanged["observation_note"],old["observation_note"])
        self.assertEqual(added["symbol"],"bj920001")
        self.assertIsNone(added["entry_met"])
        self.assertIsNone(added["invalidation_met"])
        self.assertEqual(added["observation_time"],"")

    def test_regular_plan_update_cannot_refresh_observation_timestamp(self):
        review=self.confirmed_review()
        candidate=dict(review["candidates"][0],observation_time="2026-11-30T11:00:00+08:00")
        status,saved=self.request(f"/api/reviews/{review['id']}",
                    {"candidates":[candidate],"expected_version":review["version"]},"PUT")
        self.assertEqual(status,200,saved)
        self.assertEqual(saved["candidates"][0]["observation_time"],"2026-11-30T10:00:00+08:00")

    def test_beijing_92_codes_match_planning_normalization(self):
        from stockreview import planning
        for code in ("920001","920185","430047","830799","600000","000001"):
            self.assertEqual(decisions.symbol(code),planning._a_code(code))


if __name__=="__main__": unittest.main()
