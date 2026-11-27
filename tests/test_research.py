import unittest

from stockreview.research import analyze_study, validate_study


def study(rows=None, **overrides):
    data = {"title": "春季板块观察", "sector": "自定义板块", "window": "每年春节前 5 个交易日至节后第 5 日",
            "hypothesis": "验证同期是否存在超额收益", "benchmark": "沪深300同窗口总收益", "holding_days": 10,
            "status": "draft", "observations": rows or []}
    data.update(overrides)
    return data


def row(year=2024, sector=8, benchmark=3, cost=0.3, tradable=True, period="固定事件窗口"):
    return {"year": year, "period": period, "sector_return_pct": sector,
            "benchmark_return_pct": benchmark, "cost_pct": cost, "tradable": tradable}


class ResearchTests(unittest.TestCase):
    def test_cost_and_benchmark_are_both_subtracted(self):
        data = analyze_study(study([row(2023), row(2024, -4, -1, 0.2)]))
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["positive_excess"], 1)
        self.assertEqual(data["rows"][0]["net_return_pct"], 7.7)
        self.assertEqual(data["rows"][0]["excess_pct"], 4.7)
        self.assertEqual(data["mean_excess_pct"], 0.75)
        self.assertEqual(data["median_excess_pct"], 0.75)
        self.assertTrue(data["sample_insufficient"])
        self.assertFalse(data["predictive_edge_established"])

    def test_same_year_not_independent_or_overweighted(self):
        data = analyze_study(study([row(2023, 20, 0, 0, period="A"),
                                    row(2023, 0, 0, 0, period="B"), row(2024, -10, 0, 0)]))
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["independent_years"], 2)
        self.assertEqual(data["mean_excess_pct"], 0)
        self.assertEqual(data["year_results"][0]["observations"], 2)
        self.assertTrue(any("重叠" in text for text in data["limitations"]))

    def test_duplicate_window_counted_once(self):
        data = analyze_study(study([row(), row()]))
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["rows"][1]["status"], "duplicate")

    def test_missing_values_are_never_filled_with_zero_or_true(self):
        for key in ("sector_return_pct", "benchmark_return_pct", "cost_pct", "tradable", "year", "period"):
            sample = row()
            del sample[key]
            data = analyze_study(study([sample]))
            self.assertEqual(data["count"], 0, key)
            self.assertIsNone(data["mean_excess_pct"], key)
            self.assertTrue(data["errors"], key)
        zero_cost = analyze_study(study([row(cost=0)]))
        self.assertEqual(zero_cost["count"], 1)

    def test_untradable_year_is_retained_but_excluded(self):
        data = analyze_study(study([row(tradable=False), row(2023, -5)]))
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["untradable_count"], 1)
        self.assertEqual(data["rows"][0]["excess_pct"], 4.7)
        self.assertFalse(data["rows"][0]["included"])
        self.assertEqual(data["positive_excess"], 0)

    def test_invalid_types_and_nonfinite_out_of_range_values(self):
        for key, value in (("sector_return_pct", -101), ("benchmark_return_pct", float("nan")),
                           ("cost_pct", -1), ("cost_pct", float("inf")), ("cost_pct", True),
                           ("year", 2024.5), ("year", 3000), ("tradable", "true")):
            sample = row()
            sample[key] = value
            result = validate_study(study([sample]))
            self.assertFalse(result["valid"], (key, value))
        self.assertFalse(validate_study(study(status=[]))["valid"])

    def test_empty_definition_preserves_missing_and_no_probabilities(self):
        data = analyze_study({})
        self.assertFalse(data["definition_ready"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["independent_years"], 0)
        self.assertIsNone(data["mean_excess_pct"])
        self.assertIsNone(data["median_excess_pct"])
        self.assertNotIn("win_rate", data)
        self.assertNotIn("probability", data)
        self.assertTrue(any("失败年份" in text for text in data["limitations"]))
        self.assertTrue(any("先固定" in text for text in data["limitations"]))

    def test_many_years_still_not_predictive_evidence(self):
        data = analyze_study(study([row(year) for year in range(2010, 2025)]))
        self.assertEqual(data["independent_years"], 15)
        self.assertEqual(data["status"], "descriptive_only")
        self.assertFalse(data["predictive_edge_established"])
        self.assertTrue(any("样本外" in text for text in data["limitations"]))

    def test_nonobject_and_invalid_observation_list_do_not_crash(self):
        self.assertEqual(analyze_study(None)["status"], "incomplete")
        self.assertTrue(analyze_study(study(observations={"oops": "wrong"}))["errors"])
        self.assertTrue(analyze_study(study([None]))["errors"])


if __name__ == "__main__":
    unittest.main()
