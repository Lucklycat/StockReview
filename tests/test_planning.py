import unittest
from unittest.mock import patch

from stockreview import planning


# Real Tencent smartbox responses observed 2026-11-27, UTF-8, HTTP 200.
SMARTBOX = r'v_hint="sz~000001~\u5e73\u5b89\u94f6\u884c~payh~GP-A^sz~001359~\u5e73\u5b89\u7535\u5de5~padg~GP-A^sz~180201~\u5e73\u5b89\u5e7f\u5dde\u5e7f\u6cb3REIT~pagzghreit~FJ^hk~01833~\u5e73\u5b89\u597d\u533b\u751f~pahys~GP"'


class PlanTests(unittest.TestCase):
    def test_only_future_section_becomes_candidates(self):
        text="今天操作：\n平安银行：今天卖出。\n明日计划：\n华胜天成：等待分歧，确认后再考虑。\n持仓处理：\n贵州茅台：明天卖出。"
        result=planning.extract_plan(text)
        self.assertEqual([c["name"] for c in result["candidates"]],["华胜天成"])
        self.assertTrue(any("今天卖出" in line for line in result["observations"]))
        self.assertTrue(any("明天卖出" in line for line in result["observations"]))
        self.assertEqual(result["mode"],"文本整理")

    def test_unknown_fields_remain_unknown_and_source_offsets_match(self):
        text="我的复盘\n明天计划：\n1、未知股份：分歧看看，不急。"
        candidate=planning.extract_plan(text)["candidates"][0]
        self.assertEqual(candidate["symbol"],"")
        for key in ("entry_trigger","invalidation","exit_plan","sector","setup"):
            self.assertEqual(candidate[key],"")
        for key in ("entry_met","invalidation_met","planned_weight_pct"):
            self.assertIsNone(candidate[key])
        self.assertEqual(candidate["plan_text"],"分歧看看，不急。")
        span=candidate["source_span"]
        self.assertEqual(text[span["start"]:span["end"]],candidate["source_quote"])

    def test_inline_numbered_nested_heading_and_semicolons(self):
        text="## 明日计划\n新开：平安银行（sz000001）：等确认；2、浦发银行(600000)：等回踩\n后续计划：贵州茅台：观察承接"
        candidates=planning.extract_plan(text)["candidates"]
        self.assertEqual([c["symbol"] for c in candidates],["sz000001","sh600000",""])
        self.assertEqual([c["name"] for c in candidates],["平安银行","浦发银行","贵州茅台"])
        inline=planning.extract_plan("明日计划：新开：平安银行：等回踩")
        self.assertEqual(inline["candidates"][0]["name"],"平安银行")

    def test_watchlist_matching_is_local_and_does_not_change_flags(self):
        with patch.object(planning,"_lookup",side_effect=AssertionError("must stay local")):
            result=planning.extract_plan("新开仓：\n平安银行，等待回踩后确认",[{"symbol":"sz000001","name":"平安银行"}])
        self.assertEqual(result["candidates"][0]["symbol"],"sz000001")
        self.assertIsNone(result["candidates"][0]["entry_met"])

    def test_past_actions_and_sell_plans_not_new_entries(self):
        result=planning.extract_plan("新开仓：\n平安银行：今天买入了，已经成交。\n浦发银行：明天卖出。\n贵州茅台：明天等企稳。")
        self.assertEqual([c["name"] for c in result["candidates"]],["贵州茅台"])
        past=planning.extract_plan("今天操作：平安银行：买入。\n昨天卖出600000，赚了3%。")
        self.assertEqual(past["candidates"],[])

    def test_dates_and_numbers_in_sentences_not_stock_codes(self):
        text="明日计划：\n202611：月度总结\n日期202611：本周观察\n平安银行：计划编号123456，日期202611，等待回踩。\n600000：等条件"
        result=planning.extract_plan(text)
        self.assertEqual(len(result["candidates"]),2)
        self.assertEqual(result["candidates"][0]["symbol"],"")
        self.assertEqual(result["candidates"][1]["symbol"],"sh600000")

    def test_explicit_fields_only_and_percent_not_inferred(self):
        text="新开：平安银行：板块：银行，入场条件：回踩不破，失效条件：跌破支撑；退出计划：按原计划卖出；计划仓位：5%"
        candidate=planning.extract_plan(text)["candidates"][0]
        self.assertEqual(candidate["sector"],"银行")
        self.assertEqual(candidate["entry_trigger"],"回踩不破")
        self.assertEqual(candidate["invalidation"],"跌破支撑")
        self.assertEqual(candidate["exit_plan"],"按原计划卖出")
        self.assertEqual(candidate["planned_weight_pct"],5)
        self.assertIsNone(candidate["entry_met"])

    def test_duplicate_plans_and_ambiguous_watchlist_need_confirmation(self):
        result=planning.extract_plan("新开：平安银行：低吸；平安银行：也可观察",[
            {"symbol":"sz000001","name":"平安银行"},{"symbol":"sh600000","name":"平安银行"}])
        self.assertEqual(len(result["candidates"]),1)
        self.assertEqual(result["candidates"][0]["symbol"],"")
        self.assertTrue(any("多段" in warning for warning in result["warnings"]))

    def test_empty_and_unstructured_text(self):
        self.assertEqual(planning.extract_plan("")["candidates"],[])
        result=planning.extract_plan("今日大盘上涨，我想继续观察。")
        self.assertEqual(result["candidates"],[])
        self.assertEqual(result["observations"],["今日大盘上涨，我想继续观察。"])
        with self.assertRaises(ValueError):
            planning.extract_plan({"text":"wrong type"})

    def test_nested_next_day_grouped_labels_keep_exact_multiline_source(self):
        text = """当日操作
- 原计划：
  - 昨日股份：等待反弹。
- 实际操作（标的、买入或卖出）：
  - 昨日股份：已经买入。
- 执行回看（执行偏差）：
  - 新开，铺得太快。
次日操作计划
- 准备怎么做：
  - 等待市场分歧。
- 交易：
  - 持仓：
    - 持有股份：如果转弱，卖出。
  - 新开：
    - 算力：等待板块确认。
      - 测试甲、测试乙：
        - 等待回踩；如果直接高开，原计划不再适用。
      - 测试丙：
        - 等待主动走强。
    - 鸿蒙：观察强度。
      - 测试丁，等待承接确认。
盘中问题补充
测试戊：已经追高。
"""
        result = planning.extract_plan(text, [{"name":"测试丁","symbol":"sz000001"}])
        self.assertEqual([x["name"] for x in result["candidates"]], ["测试甲","测试乙","测试丙","测试丁"])
        for item in result["candidates"]:
            span = item["source_span"]
            self.assertEqual(text[span["start"]:span["end"]], item["source_quote"])
            self.assertTrue(item["needs_confirmation"])
        self.assertIn("如果直接高开", result["candidates"][0]["plan_text"])
        self.assertEqual(result["candidates"][0]["source_quote"], result["candidates"][1]["source_quote"])
        self.assertEqual(result["candidates"][0]["symbol"], "")

    def test_indented_past_actions_under_future_header_stay_observations(self):
        text = "次日计划：\n- 实际操作（已成交）：\n  - 测试甲：今天买入。\n- 新开：\n  - 测试乙：\n    - 今天买入了，已经成交。\n  - 测试丙：\n    - 明天等确认；没有确认就不买。"
        result = planning.extract_plan(text)
        self.assertEqual([x["name"] for x in result["candidates"]], ["测试丙"])
        self.assertIn("没有确认就不买", result["candidates"][0]["plan_text"])


class SymbolSearchTests(unittest.TestCase):
    def setUp(self):
        planning._search_cache.clear()
        planning._last_lookup=float("-inf")

    def test_real_fixture_unicode_names_and_a_share_filter(self):
        items=planning._parse_smartbox(SMARTBOX)
        self.assertEqual([item["symbol"] for item in items],["sz000001","sz001359"])
        self.assertEqual(items[0]["name"],"平安银行")
        self.assertEqual(planning._parse_smartbox('v_hint="sh~000001~上证指数~szzs~ZS"'),[])

    def test_response_is_data_not_executable_javascript(self):
        with self.assertRaises(ValueError):
            planning._parse_smartbox('v_hint=""; alert("bad")')
        self.assertEqual(planning._parse_smartbox('v_hint="bj~920001~测试股份~cs~GP-A^us~BABA~foo~x~GP-A"')[0]["symbol"],"bj920001")

    def test_private_text_and_invalid_query_never_leave_process(self):
        with patch.object(planning,"_lookup") as lookup:
            for query in ("明天计划买入平安银行","平安银行：我的交易计划", "\n我的复盘\n", "a"*21, None):
                result=planning.search_symbols(query)
                self.assertEqual(result["items"],[])
                self.assertTrue(result["error"])
            self.assertEqual(planning.search_symbols("")["items"],[])
            lookup.assert_not_called()

    def test_failure_empty_and_cached_metadata(self):
        with patch.object(planning,"_lookup",side_effect=TimeoutError("down")) as lookup:
            result=planning.search_symbols("平安银行")
            self.assertEqual(result["items"],[])
            self.assertTrue(result["error"])
            self.assertTrue(planning.search_symbols("平安银行")["cached"])
            self.assertEqual(lookup.call_count,1)

    def test_successful_cached_lookup_returns_copy(self):
        with patch.object(planning,"_lookup",return_value=planning._parse_smartbox(SMARTBOX)) as lookup:
            first=planning.search_symbols("平安")
            first["items"][0]["name"]="changed"
            second=planning.search_symbols("平安")
            self.assertTrue(second["cached"])
            self.assertEqual(second["items"][0]["name"],"平安银行")
            self.assertEqual(lookup.call_count,1)


if __name__=="__main__": unittest.main()
