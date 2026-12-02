import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from stockreview import advisor_context, review_capture, review_targets, storage


class ReviewTargetTests(unittest.TestCase):
    def setUp(self):
        self.watchlist=[{"name":"合成精密","symbol":"sz000001","aliases":["合成"]},
                        {"name":"模拟股份","symbol":"sh600000"}]
        search=patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("review identities must remain local"))
        self.search=search.start();self.addCleanup(search.stop)
        self.addCleanup(self.search.assert_not_called)

    def extract(self, text, **kwargs):
        return review_targets.extract_review_targets(text,self.watchlist,**kwargs)

    def test_nested_markdown_repeated_roles_are_only_mentions(self):
        text="""当日操作
- 原计划：
  - 合成精密：等回踩。
- 实际操作（标的、买入或卖出）：
  - 合成精密：今天卖出一半。
次日操作计划
- 准备怎么做：
  - 等待分歧。
- 交易：
  - **持仓**：
    - 合成精密：如果转弱考虑退出。
  - 新开：
    - 算力：观察板块。
      - 合成精密、模拟股份：
        - 确认后才考虑加仓，计划仓位：5%。
    - 半导体ETF
"""
        with patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("local only")):
            result=self.extract(text)
        self.assertEqual([item["symbol"] for item in result["items"]],["sz000001","sh600000"])
        self.assertTrue(all(item["role"]=="mentioned" for item in result["items"]))
        self.assertTrue(all(item["source_quote"] in text for item in result["items"]))
        self.assertTrue(any("ETF" in value for value in result["unresolved"]))
        self.assertEqual(result["status"],"partial")
        for item in result["items"]:
            self.assertFalse(set(item) & {"weight_pct","planned_weight_pct","entry_met","invalidation_met","entry_trigger"})

    def test_fast_mode_never_looks_up_unknown_names_and_alias_is_local(self):
        with patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("no lookup")):
            result=self.extract("持仓：合成：仍需观察。\n新开：未知股份：确认后才考虑。")
        self.assertEqual([(i["symbol"],i["name"]) for i in result["items"]],[("sz000001","合成精密")])
        self.assertTrue(any("未知股份" in value for value in result["unresolved"]))

    def test_conflicting_name_and_code_cannot_reappear_through_name_scan(self):
        for text in ("新开：合成精密（sh600000）：等待确认。",
                     "持仓\n- 测式股份（sh600000）：观察。",
                     "新开：合成精密（sz000009）：计划未确认。"):
            with self.subTest(text=text),patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("conflict is not a fuzzy lookup")):
                result=self.extract(text,resolve_names=True)
            self.assertEqual(result["items"],[])
            self.assertTrue(result["unresolved"])
            self.assertEqual(result["status"],"unresolved")

    def test_explicit_codes_and_funds_do_not_turn_dates_or_amounts_into_symbols(self):
        text="日期：20261202\n金额：600000\n本金：100000\n明日计划\n- 202612：月度总结\n- 模拟股份(600000)：等确认\n- 510300：等回踩\n备注：显式代码 sz000003；交易金额300001元，编号600001。"
        result=self.extract(text)
        self.assertEqual({item["symbol"] for item in result["items"]},{"sh600000","sh510300","sz000003"})
        self.assertEqual(result["status"],"complete")
        self.assertEqual(next(i for i in result["items"] if i["symbol"]=="sh510300")["name"],"sh510300")

    def test_exact_local_names_only_and_identity_cannot_override_explicit_code(self):
        self.watchlist.append({"name":"测试新股份","symbol":"sz000004"})
        text="新开\n- 测试新股份：包含私人仓位和原计划，只允许本地匹配。\n- 测式新股份：另一个错字标签。"
        result=self.extract(text,resolve_names=True)
        self.assertEqual([(i["symbol"],i["name"]) for i in result["items"]],[("sz000004","测试新股份")])
        self.assertTrue(any("测式新股份" in value for value in result["unresolved"]))
        conflict=self.extract("新开：测试新股份(sz000005)：等待。",resolve_names=True)
        self.assertEqual(conflict["items"],[])
        self.assertTrue(any("冲突" in value for value in conflict["unresolved"]))

    def test_generic_etf_and_ambiguous_names_are_not_guessed(self):
        watchlist=self.watchlist+[{"name":"同名股份","symbol":"sz000006"},{"name":"同名股份","symbol":"sz000007"}]
        with patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("ambiguous names stay local")):
            result=review_targets.extract_review_targets("持仓\n- 同名股份：观察。\n新开\n- 半导体ETF",watchlist,True)
        self.assertEqual(result["items"],[])
        self.assertEqual(len(result["unresolved"]),2)
        self.assertEqual(self.extract("新开：未知股份：观察。",resolve_names=True)["items"],[])

    def test_unregistered_names_remain_unresolved_and_local_matches_have_no_lookup_cap(self):
        names=["测试"+str(i)+"股份" for i in range(10)]
        text="新开\n"+"\n".join("- "+name+"：等待条件。" for name in names)
        result=self.extract(text,resolve_names=True)
        self.assertEqual(result["items"],[])
        self.assertEqual(len(result["unresolved"]),10)
        self.assertEqual(result["status"],"unresolved")
        self.assertTrue(all("本地尚无" in message for message in result["unresolved"]))
        self.watchlist += [{"name":name,"symbol":f"sz{100001+index:06d}"} for index,name in enumerate(names)]
        result=self.extract(text,resolve_names=True)
        self.assertEqual(len(result["items"]),10)
        self.assertEqual(result["status"],"complete")

    def test_both_resolution_flag_values_never_call_public_search(self):
        text="新开：未知股份：私人判断。\n- 合成精密：观察。\n- 半导体ETF"
        results=[self.extract(text,resolve_names=flag) for flag in (False,True)]
        self.search.assert_not_called()
        self.assertEqual(results[0],results[1])
        self.assertEqual([item["symbol"] for item in results[0]["items"]],["sz000001"])
        self.assertEqual(len(results[0]["unresolved"]),2)

    def test_merged_registry_keeps_name_collision_beyond_old_thousand_row_boundary(self):
        rows=[{"name":"同名股份","symbol":"sz000001"}]
        rows += [{"name":"其他"+str(index)+"股份","symbol":f"sz{100000+index:06d}"} for index in range(1000)]
        rows.append({"name":"同名股份","symbol":"sz000002"})
        result=review_targets.extract_review_targets("新开：同名股份：等待。",rows,True)
        self.assertEqual(result["items"],[])
        self.assertTrue(any("多个代码" in message for message in result["unresolved"]))

    def test_explicit_unknown_code_never_claims_unverified_name(self):
        result=self.extract("新开：未知股份(sz000009)：观察。")
        self.assertEqual(result["items"][0]["symbol"],"sz000009")
        self.assertEqual(result["items"][0]["name"],"sz000009")
        self.assertIn("user_explicit_code",result["items"][0]["source"])
        self.assertEqual(result["status"],"partial")

    def test_empty_unstructured_and_invalid_inputs_do_not_create_targets(self):
        for text in ("","今日市场普涨，准备等待合适条件。","日期：20261202\n金额：600000"):
            result=self.extract(text)
            self.assertEqual(result,{"items":[],"unresolved":[],"status":"empty"})
        for text in (None,{},"x"*150001):
            with self.assertRaises(ValueError):self.extract(text)

    def test_topic_parent_is_ignored_but_company_label_matches_local_identity(self):
        text="新开\n- 合成技术方向：观察分支。\n  - 测试新股份：\n    - 等待回踩后再判断。\n  - 测试简称：等待。"
        self.watchlist.append({"name":"测试新股份","symbol":"sz000008"})
        result=self.extract(text,resolve_names=True)
        self.assertEqual([i["symbol"] for i in result["items"]],["sz000008"])
        self.assertFalse(any("技术方向" in message for message in result["unresolved"]))

    def test_context_uses_monitor_targets_only_as_mentioned_identity(self):
        review={"monitor_targets":[{"symbol":"sz000009","name":"已确认股份","role":"holding","weight_pct":80,"source":"local_confirmed_identity"}]}
        with tempfile.TemporaryDirectory() as temp,patch.object(advisor_context.planning,"search_symbols",side_effect=AssertionError("identity supplied")):
            context=advisor_context.build_advisor_context("次日计划\n新开：已确认股份：等确认。",review=review,db_path=Path(temp)/"absent.db")
        self.assertEqual([(i["symbol"],i["role"]) for i in context["entities"]],[("sz000009","mentioned")])
        self.assertNotIn("weight_pct",context["entities"][0])
        self.assertIn("monitor_targets",context["entities"][0]["source"])

    def test_context_empty_verified_list_does_not_reparse_conflicting_journal_codes(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(advisor_context.planning,"search_symbols",side_effect=AssertionError("no implicit query")):
            context=advisor_context.build_advisor_context("新开：错误名称（sz000009）：等待。",review={"monitor_targets":[]},db_path=Path(temp)/"absent.db")
        self.assertEqual(context["entities"],[])

    def test_capture_and_enrichment_use_real_extractor_without_inventing_positions(self):
        text="当日操作\n- 合成精密：卖出了一部分。\n次日操作计划\n- 持仓：\n  - 合成精密：观察。\n- 新开：\n  - 合成技术方向：\n    - 测试新股份：确认后考虑。\n    - 测试简称：等待。\n  - 半导体ETF"
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"capture.db"
            storage.initialize(path)
            storage.put_record("settings","watchlist",{"items":self.watchlist},path)
            with patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("save must be local")):
                saved=review_capture.capture_review({"journal_text":text},path)["review"]
            self.assertEqual(saved["journal_text"],text)
            self.assertEqual([row["symbol"] for row in saved["monitor_targets"]],["sz000001"])
            self.assertEqual(saved["monitor_extraction"]["status"],"partial")
            storage.put_record("settings","watchlist",{"items":self.watchlist+[{"name":"测试新股份","symbol":"sz000008"}]},path)
            enriched=review_capture.enrich_capture(saved,path)
            self.assertEqual([row["symbol"] for row in enriched["monitor_targets"]],["sz000001","sz000008"])
            self.assertEqual(enriched["monitor_extraction"]["status"],"partial")
            self.assertEqual(enriched["journal_text"],text)
            self.assertEqual(enriched["holdings"],[])
            self.assertEqual(enriched["candidates"],[])
            self.assertEqual(storage.get_record("reviews",saved["id"],path),enriched)
            self.search.assert_not_called()

    def test_flat_market_template_prose_is_excluded_and_company_labels_are_retained(self):
        # Exported Markdown can flatten every bullet to the same indentation.
        text="""大盘分析
- 情绪转冷
- 行情明显降温
- 封板比例下降
当日热门板块
- 板块名称：合成题材
- 高标：早期科技、样例电子、早期传媒
- 高辨识度品：样例信息、样例软件
- 延续性：暂不考虑
当日操作
- 旧简称：卖出了一部分。
- 合瑞达：原本等回落。
- 错字精密：今天买入了。
次日操作计划
- 交易：
- 持仓：
- 样例信息：按原条件观察。
- 样例科技：观察。
- 新开：
- 国产昇腾：整理相关公司。
- 短名：
- 样例通信
- 等待回踩并核验条件。
- 样例智能：
- 样例集团：明确条件后考虑。
"""
        expected={"样例信息","样例科技","样例通信","样例智能","样例集团","合瑞达"}
        self.watchlist += [{"name":name,"symbol":f"sz{100001+index:06d}"} for index,name in enumerate(sorted(expected))]
        result=self.extract(text,resolve_names=True)
        self.assertTrue(expected.issubset({item["name"] for item in result["items"]}))
        noise={"情绪转冷","行情明显降温","封板比例下降","板块名称","高标","高辨识度品","延续性","国产昇腾","短名"}
        self.assertFalse(any(word in item["name"] for item in result["items"] for word in noise))
        self.assertTrue(any("短名" in message for message in result["unresolved"]))

    def test_stock_list_field_values_are_parsed_without_querying_the_field(self):
        text="当日热门板块\n- 高标：样例科技、样例信息\n- 高辨识度品：样例软件，样例电子\n- 辨识度票：合成精密、无\n- 板块名称：合成题材\n- 延续性：短线尚未确认"
        result=self.extract(text,resolve_names=True)
        self.assertEqual([message.split('：')[0] for message in result["unresolved"]],["样例科技","样例信息","样例软件","样例电子"])
        self.assertEqual([item["symbol"] for item in result["items"]],["sz000001"])
        self.assertFalse(any(any(field in message for field in ("高标：","高辨识度品：","板块名称：","延续性：")) for message in result["unresolved"]))
        with patch.object(review_targets.planning,"search_symbols",side_effect=AssertionError("conflicting list values are not queried")):
            conflict=self.extract("当日热门板块\n- 高标：合成精密(sh600000)",resolve_names=True)
        self.assertEqual(conflict["items"],[])
        self.assertTrue(any("冲突" in message for message in conflict["unresolved"]))


if __name__=="__main__":
    unittest.main()
