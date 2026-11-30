"""Cutoff isolation, based on public Tencent 2026-11-30 shapes and sample rows."""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from stockreview import market_context as context

SYMBOL = "sz301261"
NOW = datetime.fromisoformat("2026-11-30T15:50:00+08:00")


def fixture():
    # First two intraday observations/bars are captured real Tencent values;
    # later rows include intentional future sentinels to detect leakage.
    points = ["0930 77.69 757 5881133.00", "0931 79.60 3810 29768081.13",
              "0950 80.50 24465 194996706.48", "1107 83.93 72970 592718593.22",
              "1110 84.50 74347 604316871.05", "1130 84.80 79454 647335231.61",
              "1300 84.80 79454 647335231.61", "1500 82.10 116703 954281891.81",
              "1530 999999 120000 990000000.00"]
    bars = [["202611300930", "77.69", "77.69", "77.69", "77.69", "757.00", {}, "7.23"],
            ["202611300931", "77.69", "79.60", "79.66", "77.65", "3054.00", {}, "29.18"]]
    for point in points[2:]:
        fields = point.split()
        bars.append(["20261130"+fields[0], fields[1], fields[1], fields[1], fields[1], "1", {}, "0"])
    return {
        "minutes": {"code": 0, "data": {SYMBOL: {
            "data": [{"date": "20261130", "prec": "79.68", "data": points}],
            "qt": {SYMBOL: ["51", "恒工精密", "301261", "999999", "999999", "999999"]}}}},
        "m1": {"code": 0, "data": {SYMBOL: {"m1": bars}}},
        "daily": {"code": 0, "data": {SYMBOL: {"day": [
            ["2026-11-26", "79.30", "75.06", "80.00", "74.00", "77181"],
            ["2026-11-27", "75.00", "79.68", "80.00", "74.00", "98048"],
            ["2026-11-30", "77.69", "999999", "999999", "1", "999999"],
            ["2026-12-01", "999999", "999999", "999999", "999999", "999999"],
        ]}}},
    }


class MarketContextTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()

    def get_payload(self, symbol, kind, cutoff, now):
        return {"payload": copy.deepcopy(self.data[kind]), "fetched_at": NOW.isoformat(),
                "cached": False, "cache_age_seconds": 0, "error": None}

    def build(self, cutoff="2026-11-30T09:32:00+08:00", now=NOW):
        with patch.object(context, "_get_payload", side_effect=self.get_payload):
            return context.build_market_context([SYMBOL], as_of=cutoff, now=now)

    def test_future_quote_daily_bars_and_minutes_never_enter_early_context(self):
        result = self.build()
        item = result["items"][0]
        self.assertEqual(item["price"], 79.60)
        self.assertEqual(item["prev_close"], 79.68)
        self.assertEqual(item["open_price"], 77.69)
        self.assertEqual(item["high_so_far"], 79.66)
        self.assertEqual(item["low_so_far"], 77.65)
        self.assertEqual(item["extrema_basis"], "one_minute_ohlc")
        self.assertEqual(item["points_before_count"], 2)
        self.assertNotIn("999999", json.dumps(result))
        self.assertEqual([b["date"] for b in item["prior_daily_bars"]], ["2026-11-26", "2026-11-27"])
        self.assertTrue(all(p["time"] <= result["as_of"] for p in item["recent_points"]))
        self.assertEqual(item["status"], "historical")

    def test_actual_time_selects_a_distinct_price_without_end_of_day_range(self):
        early = self.build("2026-11-30T09:51:00+08:00")["items"][0]
        late = self.build("2026-11-30T11:11:00+08:00")["items"][0]
        self.assertEqual(early["price"], 80.50)
        self.assertEqual(late["price"], 84.50)
        self.assertLess(early["high_so_far"], late["high_so_far"])
        self.assertEqual(early["volume_so_far"], 24465)
        self.assertEqual(late["volume_so_far"], 74347)

    def test_0925_is_missing_auction_not_current_quote_or_0930_point(self):
        item = self.build("2026-11-30T09:25:00+08:00")["items"][0]
        self.assertIsNone(item["price"])
        self.assertIsNone(item["open_price"])
        self.assertEqual(item["status"], "unavailable")
        self.assertEqual(item["points_before_count"], 0)
        self.assertFalse(item["auction_available"])
        self.assertTrue(any("竞价" in message for message in item["missing"]))

    def test_0930_is_first_observed_point_without_claiming_fillability(self):
        for cutoff in ("09:30:00", "09:30:59"):
            item = self.build("2026-11-30T"+cutoff+"+08:00")["items"][0]
            self.assertIsNone(item["price"])
            self.assertIsNone(item["open_price"])
        item = self.build("2026-11-30T09:31:00+08:00")["items"][0]
        self.assertEqual(item["open_price"], 77.69)
        self.assertIn("不是竞价", item["open_basis"])
        self.assertIsNone(item["range_position"])
        self.assertFalse(item["auction_available"])

    def test_lunch_and_after_close_are_closed_not_stale_or_live(self):
        lunch = self.build("2026-11-30T12:15:00+08:00")["items"][0]
        self.assertEqual(lunch["status"], "closed")
        self.assertEqual(lunch["observed_at"], "2026-11-30T11:30:00+08:00")
        close = self.build("2026-11-30T15:40:00+08:00")["items"][0]
        self.assertEqual(close["status"], "closed")
        self.assertEqual(close["price"], 82.10)
        self.assertEqual(close["observed_at"], "2026-11-30T15:00:00+08:00")
        self.assertNotIn("999999", json.dumps(close))

    def test_live_freshness_and_stale_points_are_explicit(self):
        fresh_now = datetime.fromisoformat("2026-11-30T09:32:30+08:00")
        fresh = self.build(None, fresh_now)
        self.assertFalse(fresh["replay"])
        self.assertEqual(fresh["items"][0]["status"], "live")
        stale = self.build(None, datetime.fromisoformat("2026-11-30T10:10:00+08:00"))["items"][0]
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["observed_at"], "2026-11-30T09:50:00+08:00")

    def test_future_request_does_not_fetch_or_invent(self):
        with patch.object(context, "_get_payload") as fetch:
            result = context.build_market_context([SYMBOL], as_of="2026-12-01T10:00", now=NOW)
        fetch.assert_not_called()
        self.assertEqual(result["items"][0]["status"], "future")
        self.assertIsNone(result["items"][0]["price"])

    def test_missing_source_missing_prev_close_and_missing_open_are_not_filled(self):
        self.data["minutes"] = {"code": 0, "data": {}}
        item = self.build()["items"][0]
        self.assertEqual(item["status"], "unavailable")
        self.assertIsNone(item["price"])
        self.data = fixture()
        day = self.data["minutes"]["data"][SYMBOL]["data"][0]
        day["prec"] = None
        day["data"] = day["data"][1:]
        item = self.build()["items"][0]
        self.assertIsNone(item["open_price"])
        self.assertIsNone(item["prev_close"])
        self.assertIsNone(item["change_pct"])
        self.assertIsNone(item["from_open_pct"])

    def test_incomplete_or_mismatched_m1_has_honest_sample_extrema(self):
        self.data["m1"]["data"][SYMBOL]["m1"] = []
        item = self.build()["items"][0]
        self.assertEqual(item["extrema_basis"], "minute_sample_prices")
        self.assertEqual(item["high_so_far"], 79.60)
        self.assertTrue(any("尖峰" in message for message in item["limitations"]))
        self.data = fixture()
        self.data["m1"]["data"][SYMBOL]["m1"][1][2] = "79.50"
        self.assertEqual(self.build()["items"][0]["extrema_basis"], "minute_sample_prices")

    def test_recent_points_are_bounded_and_range_math_is_explicit(self):
        day = self.data["minutes"]["data"][SYMBOL]["data"][0]
        start = datetime.fromisoformat("2026-11-30T09:30:00+08:00")
        day["data"] = [f"{(start+timedelta(minutes=i)):%H%M} {100+i} {i+1} {(i+1)*10000}" for i in range(31)]
        day["data"].append("1001 120 32 320000")
        item = self.build("2026-11-30T10:02:00+08:00")["items"][0]
        self.assertEqual(len(item["recent_points"]), 20)
        self.assertEqual(item["points_before_count"], 32)
        self.assertAlmostEqual(item["range_position"], 2/3, places=6)
        self.assertAlmostEqual(item["drawdown_from_high_pct"], (130-120)/130*100, places=4)
        self.assertEqual(item["rebound_from_low_pct"], 20)

    def test_date_isolation_and_timezone_conversion(self):
        result = self.build("2026-11-30T01:32:00Z")
        self.assertEqual(result["as_of"], "2026-11-30T09:32:00+08:00")
        self.assertEqual(result["items"][0]["price"], 79.60)
        yesterday = self.build("2026-11-27T09:31:00+08:00")["items"][0]
        self.assertIsNone(yesterday["price"])
        self.assertEqual([b["date"] for b in yesterday["prior_daily_bars"]], ["2026-11-26"])

    def test_invalid_symbol_never_contacts_provider(self):
        with patch.object(context, "_get_payload") as fetch:
            result = context.build_market_context(["sh000001&token=private"], now=NOW)
        fetch.assert_not_called()
        self.assertEqual(result["items"][0]["status"], "unavailable")

    def test_same_minute_price_and_ohlc_are_excluded_even_at_second_59(self):
        for seconds in ("00", "59"):
            result = self.build("2026-11-30T09:31:"+seconds+"+08:00")
            item = result["items"][0]
            self.assertEqual(item["price"], 77.69)
            self.assertEqual(item["high_so_far"], 77.69)
            self.assertEqual(item["low_so_far"], 77.69)
            self.assertEqual(item["observed_at"], "2026-11-30T09:30:00+08:00")
            self.assertEqual(result["data_cutoff"], "2026-11-30T09:30:00+08:00")
            self.assertTrue(result["data_cutoff_inclusive"])
            self.assertIn("strict_previous_minute", result["boundary_policy"])
        self.assertEqual(self.build()["items"][0]["high_so_far"], 79.66)

    def test_one_failed_symbol_does_not_hide_other_symbol(self):
        def fetch(symbol, kind, cutoff, now):
            if symbol == "sz300539":
                raise TimeoutError("provider unavailable")
            return self.get_payload(symbol, kind, cutoff, now)
        with patch.object(context, "_get_payload", side_effect=fetch):
            result = context.build_market_context([SYMBOL, "sz300539"], as_of="2026-11-30T09:32", now=NOW)
        self.assertEqual(result["items"][0]["price"], 79.60)
        self.assertEqual(result["items"][1]["status"], "unavailable")
        self.assertTrue(result["items"][1]["source_errors"])

    def test_cache_keeps_date_fetch_time_and_marks_fallback(self):
        cutoff = datetime.fromisoformat("2026-11-30T09:31:00+08:00")
        with tempfile.TemporaryDirectory() as temporary, patch.object(context, "CACHE_DIR", Path(temporary)):
            with patch.object(context, "_download", return_value=self.data["minutes"]) as fetch:
                first = context._get_payload(SYMBOL, "minutes", cutoff, NOW)
                cached = context._get_payload(SYMBOL, "minutes", cutoff, NOW+timedelta(seconds=5))
                self.assertFalse(first["cached"])
                self.assertTrue(cached["cached"])
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(cached["fetched_at"], first["fetched_at"])
                self.assertEqual(cached["target_date"], "2026-11-30")
                self.assertTrue((Path(temporary)/"2026-11-30"/f"{SYMBOL}-minutes.json").is_file())
            with patch.object(context, "_download", side_effect=TimeoutError("down")):
                fallback = context._get_payload(SYMBOL, "minutes", cutoff, NOW+timedelta(seconds=30))
                self.assertTrue(fallback["cached"])
                self.assertTrue(fallback["error"])
                self.assertEqual(fallback["fetched_at"], first["fetched_at"])

    def test_rolling_endpoint_cannot_erase_saved_target_day(self):
        cutoff = datetime.fromisoformat("2026-11-30T09:32:00+08:00")
        with tempfile.TemporaryDirectory() as temporary, patch.object(context, "CACHE_DIR", Path(temporary)):
            with patch.object(context, "_download", return_value=self.data["minutes"]):
                first = context._get_payload(SYMBOL, "minutes", cutoff, NOW)
            later = copy.deepcopy(self.data["minutes"])
            later["data"][SYMBOL]["data"][0]["date"] = "20261208"
            with patch.object(context, "_download", return_value=later):
                retained = context._get_payload(SYMBOL, "minutes", cutoff, NOW+timedelta(days=8))
            self.assertTrue(retained["cached"])
            self.assertEqual(retained["payload"], first["payload"])
            self.assertEqual(retained["fetched_at"], first["fetched_at"])
            self.assertIn("目标日", retained["error"])
            persisted = json.loads((Path(temporary)/"2026-11-30"/f"{SYMBOL}-minutes.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["payload"], first["payload"])

    def test_partial_rolling_windows_do_not_replace_complete_saved_history(self):
        cutoff = datetime.fromisoformat("2026-11-30T09:32:00+08:00")
        for kind, field in (("m1", "m1"), ("daily", "day")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                with patch.object(context, "CACHE_DIR", Path(temporary)):
                    with patch.object(context, "_download", return_value=self.data[kind]):
                        first = context._get_payload(SYMBOL, kind, cutoff, NOW)
                    partial = copy.deepcopy(self.data[kind])
                    partial["data"][SYMBOL][field] = partial["data"][SYMBOL][field][1:]
                    with patch.object(context, "_download", return_value=partial):
                        retained = context._get_payload(SYMBOL, kind, cutoff, NOW+timedelta(days=1))
                    self.assertTrue(retained["cached"])
                    self.assertEqual(retained["payload"], first["payload"])
                    self.assertEqual(retained["fetched_at"], first["fetched_at"])
                    self.assertIn("覆盖缩水", retained["error"])


if __name__ == "__main__":
    unittest.main()
