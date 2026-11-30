"""Fixtures captured from Tencent's public endpoints, 2026-11-27 18:46 +08.

Live probe: qt.gtimg.cn/q=sz000001 -> HTTP 200, charset GBK;
web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000001,day,,,5,
-> HTTP 200, UTF-8, code=0, data.sh000001.day (six columns).
The quote fixture is the complete response; day fixture keeps the five real bars.
Tests never require a network connection or imply these are current prices.
"""
import copy
import json
import unittest
import urllib.error
from datetime import datetime, timedelta
from unittest.mock import patch

from stockreview import market

REAL_QUOTE = 'v_sz000001="51~平安银行~000001~12.23~12.45~12.45~2122408~1073931~1048476~12.23~1446~12.22~877~12.21~507~12.20~2485~12.19~1512~12.24~1451~12.25~5328~12.26~2522~12.27~1249~12.28~859~~20261127161500~-0.22~-1.77~12.47~12.13~12.23/2122408/2605535117~2122408~260554~1.09~5.46~~12.47~12.13~2.73~2373.32~2373.34~0.50~13.70~11.21~1.12~-4582~12.28~4.54~5.57~~~0.06~260553.5117~71.5455~585~   A~GP-A~13.23~0.08~4.98~7.81~0.73~12.51~9.74~1.33~5.07~7.84~19405684991~19405918198~-25.13~19.89~19405684991~~~10.17~-0.08~~CNY~0~~12.15~4762~";\n'
REAL_BARS = [
    ["2026-11-23", "3503.520", "3538.950", "3544.600", "3476.650", "512192714.000"],
    ["2026-11-24", "3567.840", "3548.370", "3585.220", "3539.010", "493526296.000"],
    ["2026-11-25", "3522.590", "3476.470", "3526.340", "3468.650", "472561427.000"],
    ["2026-11-26", "3490.140", "3476.880", "3497.810", "3455.040", "454062959.000"],
    ["2026-11-27", "3482.380", "3606.490", "3610.720", "3467.410", "634626966.000"],
]


class Clock:
    def __init__(self, stamp="2026-11-27T18:46:52+08:00"):
        self.now = datetime.fromisoformat(stamp)
        self.tick = 1000.0

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.tick += seconds


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.calls = []
        self.response = REAL_QUOTE.encode("gbk")
        self.failure = None
        self.client = market.TencentClient(downloader=self.download,
                                          clock=lambda: self.clock.now,
                                          monotonic=lambda: self.clock.tick)

    def download(self, url, timeout):
        self.calls.append((url, timeout))
        if self.failure:
            raise self.failure
        return self.response

    def use_history(self, rows=None, key="day"):
        self.response = json.dumps({"code": 0, "data": {"sh000001": {
            key: copy.deepcopy(REAL_BARS if rows is None else rows)}}}).encode()

    def test_real_gbk_fixture_correct_prices_units_and_closed_time(self):
        data = self.client.fetch_quotes(["SZ000001"])
        quote = data["quotes"][0]
        self.assertEqual(data["status"], "ok")
        self.assertEqual(quote["name"], "平安银行")
        self.assertEqual(quote["price"], 12.23)
        self.assertEqual(quote["prev_close"], 12.45)
        self.assertEqual(quote["open_price"], 12.45)
        self.assertEqual(quote["high"], 12.47)
        self.assertEqual(quote["low"], 12.13)
        self.assertAlmostEqual(quote["change_pct"], -1.7671, places=4)
        self.assertEqual(quote["amount"], 2605535117)
        self.assertEqual(quote["volume"], 2122408)
        self.assertEqual(quote["status"], "closed")
        self.assertEqual(quote["market_time"], "2026-11-27T16:15:00+08:00")
        self.assertFalse(quote["cached"])

    def test_partial_missing_and_invalid_symbols_never_sent(self):
        data = self.client.fetch_quotes(["sz000001", "sh600000", "sz000001", "sh000001&token=secret"])
        self.assertEqual(data["status"], "partial")
        self.assertEqual(len(data["quotes"]), 3)
        self.assertEqual(len(data["errors"]), 2)
        self.assertNotIn("token", self.calls[0][0])
        self.assertIsNone(data["quotes"][1]["price"])

    def test_http_failure_erases_expired_price(self):
        self.client.fetch_quotes(["sz000001"])
        self.clock.advance(16)
        self.failure = urllib.error.HTTPError("https://qt.gtimg.cn/", 503, "down", {}, None)
        quote = self.client.fetch_quotes(["sz000001"])["quotes"][0]
        self.assertEqual(quote["status"], "unavailable")
        self.assertIsNone(quote["price"])
        self.assertIsNone(quote["market_time"])
        self.assertIn("503", quote["error"])

    def test_timeout_is_explicitly_unavailable(self):
        self.failure = TimeoutError("timeout")
        result = self.client.fetch_quotes(["sz000001"])
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["quotes"][0]["price"])

    def test_cache_preserves_receipt_and_cannot_be_mutated_by_caller(self):
        first = self.client.fetch_quotes(["sz000001"])["quotes"][0]
        receipt = first["received_at"]
        first["price"] = 999
        self.clock.advance(1)
        cached = self.client.fetch_quotes(["sz000001"])["quotes"][0]
        self.assertEqual(cached["price"], 12.23)
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["cache_age_seconds"], 1)
        self.assertEqual(cached["received_at"], receipt)
        self.assertEqual(len(self.calls), 1)

    def test_rate_limit_and_bounded_query(self):
        self.client.fetch_quotes(["sz000001"])
        limited = self.client.fetch_quotes(["sh000001"])
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(limited["quotes"][0]["price"])
        self.assertGreater(limited["quotes"][0]["retry_after_seconds"], 0)
        self.assertEqual(self.client.fetch_quotes(["sz000001"] * 101)["status"], "unavailable")

    def test_live_stale_weekend_and_future_timestamps(self):
        fields = REAL_QUOTE.split('"')[1].split("~")
        fields[30] = "20261127100000"
        live = market.parse_quote("sz000001", fields, datetime.fromisoformat("2026-11-27T10:00:30+08:00"))
        self.assertEqual(live["status"], "live")
        stale = market.parse_quote("sz000001", fields, datetime.fromisoformat("2026-11-27T10:10:00+08:00"))
        self.assertEqual(stale["status"], "stale")
        future = market.parse_quote("sz000001", fields, datetime.fromisoformat("2026-11-27T09:30:00+08:00"))
        self.assertIsNone(future["price"])
        fields[30] = "20261127161500"
        weekend = market.parse_quote("sz000001", fields, datetime.fromisoformat("2026-11-28T10:00:00+08:00"))
        self.assertEqual(weekend["status"], "closed")
        monday = market.parse_quote("sz000001", fields, datetime.fromisoformat("2026-11-30T10:00:00+08:00"))
        self.assertEqual(monday["status"], "stale")

    def test_cached_quote_freshness_recomputed(self):
        self.clock = Clock("2026-11-27T10:02:59+08:00")
        self.response = REAL_QUOTE.replace("20261127161500", "20261127100000").encode("gbk")
        self.assertEqual(self.client.fetch_quotes(["sz000001"])["quotes"][0]["status"], "live")
        self.clock.advance(2)
        self.assertEqual(self.client.fetch_quotes(["sz000001"])["quotes"][0]["status"], "stale")
        self.assertEqual(len(self.calls), 1)

    def test_zero_nan_short_and_code_mismatch_are_unavailable(self):
        original = REAL_QUOTE.split('"')[1].split("~")
        for index, value in ((3, "0"), (3, "NaN"), (4, "0"), (2, "999999"), (30, "")):
            fields = original.copy()
            fields[index] = value
            self.assertIsNone(market.parse_quote("sz000001", fields, self.clock.now)["price"])
        self.assertIsNone(market.parse_quote("sz000001", ["51"], self.clock.now)["price"])

    def test_optional_open_high_low_fail_independently_of_valid_core_price(self):
        original = REAL_QUOTE.split('"')[1].split("~")
        for index, value, key in ((5, "", "open_price"), (5, "NaN", "open_price"),
                                  (5, "0", "open_price"), (5, "99", "open_price"),
                                  (33, "bad", "high"), (33, "12.20", "high"),
                                  (34, "Inf", "low"), (34, "12.30", "low")):
            with self.subTest(index=index, value=value):
                fields = original.copy(); fields[index] = value
                quote = market.parse_quote("sz000001", fields, self.clock.now)
                self.assertEqual(quote["price"], 12.23)
                self.assertEqual(quote["status"], "closed")
                self.assertIsNone(quote["error"])
                self.assertIsNone(quote[key])
        fields = original.copy()
        for index in (5, 33, 34): fields[index] = ""
        quote = market.parse_quote("sz000001", fields, self.clock.now)
        self.assertEqual(quote["price"], 12.23)
        self.assertTrue(all(quote[key] is None for key in ("open_price", "high", "low")))

    def test_optional_inverted_daily_range_is_not_reported(self):
        fields = REAL_QUOTE.split('"')[1].split("~")
        fields[33], fields[34] = "10", "20"
        quote = market.parse_quote("sz000001", fields, self.clock.now)
        self.assertEqual(quote["price"], 12.23)
        self.assertIsNone(quote["high"])
        self.assertIsNone(quote["low"])

    def test_real_history_fixture_prices_unadjusted_and_limit(self):
        self.use_history()
        data = self.client.fetch_history("sh000001", 3)
        self.assertEqual(data["status"], "historical")
        self.assertEqual(data["adjustment"], "none")
        self.assertEqual(len(data["bars"]), 3)
        self.assertEqual(data["bars"][-1], {"date": "2026-11-27", "open": 3482.38,
                         "close": 3606.49, "high": 3610.72, "low": 3467.41, "volume": 634626966})
        self.assertNotIn("qfq", self.calls[0][0])
        self.clock.advance(2)
        cached = self.client.fetch_history("sh000001", 3)
        self.assertTrue(cached["cached"])
        self.assertEqual(len(self.calls), 1)

    def test_adjusted_only_history_is_not_mislabeled(self):
        self.use_history(key="qfqday")
        data = self.client.fetch_history("sh000001")
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["bars"], [])

    def test_history_skips_bad_rows_and_reports_partial(self):
        self.use_history(REAL_BARS + [["2026-11-27", "1", "2", "3", "1", "1"],
                                     ["2026-11-20", "10", "12", "11", "9", "100"]])
        data = self.client.fetch_history("sh000001")
        self.assertEqual(data["status"], "partial")
        self.assertEqual(len(data["bars"]), 5)
        self.assertTrue(data["error"])

    def test_history_validation_does_not_contact_network(self):
        for limit in (0, 1001, True, "1.2", None):
            self.assertEqual(self.client.fetch_history("sh000001", limit)["status"], "unavailable")
        self.assertEqual(self.client.fetch_history("https://evil.invalid/")["status"], "unavailable")
        self.assertFalse(self.calls)

    def test_manual_snapshot_is_explicit_and_validated(self):
        with patch.object(market, "_now", return_value=self.clock.now):
            quote = market.manual_quote({"symbol": "sz000001", "price": 12.23,
                                        "market_time": "2026-11-27T15:00", "note": "人工观察"})
            self.assertEqual(quote["status"], "manual")
            self.assertEqual(quote["market_time"], "2026-11-27T15:00:00+08:00")
            self.assertIsNone(quote["change_pct"])
            for patch_data in ({"price": -1}, {"price": True}, {"market_time": "2026-11-28T10:00"},
                               {"market_time": "2026-11-27"}):
                data = {"symbol": "sz000001", "price": 12, "market_time": "2026-11-27T15:00"}
                data.update(patch_data)
                with self.assertRaises(ValueError):
                    market.manual_quote(data)


if __name__ == "__main__":
    unittest.main()
