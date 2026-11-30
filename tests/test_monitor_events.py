"""Synthetic clocks/prices verify attention events; no network or buy signals."""
import unittest
from datetime import datetime, timedelta

from stockreview.monitor_events import EventDetector

NOW = datetime.fromisoformat("2026-11-30T10:00:00+08:00")
SYMBOL = "sz300539"


def quote(price=10, seconds=0, **changes):
    result = {"symbol": SYMBOL, "name": "任意标的", "price": price, "prev_close": 10,
              "open_price": 10, "status": "live", "error": None,
              "market_time": (NOW+timedelta(seconds=seconds)).isoformat(), "cached": False}
    result.update(changes)
    return result


class EventTests(unittest.TestCase):
    def setUp(self):
        self.detector = EventDetector()

    def update(self, price=10, seconds=0, **changes):
        return self.detector.update([quote(price, seconds, **changes)], NOW+timedelta(seconds=seconds))

    def kinds(self, events):
        return {e["kind"] for e in events}

    def test_rapid_rise_is_a_bounded_price_observation(self):
        self.assertEqual(self.update(), [])
        events = self.update(10.2, 3)
        event = next(e for e in events if e["kind"] == "rapid_rise")
        self.assertEqual(event["source"], "price_observation")
        self.assertEqual(event["observed_at"], "2026-11-30T10:00:03+08:00")
        self.assertEqual(event["metrics"]["move_pct"], 2)
        self.assertEqual(event["metrics"]["observation_seconds"], 3)
        self.assertIn("仅为价格观察", event["message"])
        self.assertEqual(set(event), {"id", "kind", "symbol", "name", "title", "message", "severity", "observed_at", "source", "metrics"})

    def test_fall_and_observed_high_pullback_are_not_sell_instructions(self):
        self.update(10, 0, high=200)
        self.assertEqual(self.update(9.9, 3, high=200), [])
        events = self.update(9.8, 6, high=200)
        self.assertIn("rapid_fall", self.kinds(events))
        pullback = next(e for e in events if e["kind"] == "pullback_from_high")
        self.assertEqual(pullback["metrics"]["reference_price"], 10)
        self.assertEqual(pullback["metrics"]["drawdown_pct"], 2)
        self.assertNotIn("卖", pullback["message"])

    def test_initial_distance_from_open_can_observe_either_direction(self):
        for price in (10.6, 9.4):
            with self.subTest(price=price):
                detector = EventDetector()
                events = detector.update([quote(price)], NOW)
                self.assertEqual(self.kinds(events), {"away_from_open"})
                self.assertAlmostEqual(abs(events[0]["metrics"]["move_pct"]), 6)
        self.assertEqual(self.update(11, open_price=None), [])

    def test_duplicate_and_reversed_supplier_times_cannot_create_events(self):
        self.update(10)
        self.assertEqual(self.detector.update([quote(12, 0)], NOW+timedelta(seconds=3)), [])
        self.assertEqual(self.detector.update([quote(12, -1)], NOW+timedelta(seconds=3)), [])
        self.assertEqual(self.update(10.1, 3), [])
        self.assertIn("rapid_rise", self.kinds(self.update(10.2, 6)))

    def test_newest_duplicate_in_batch_is_used_once(self):
        self.update(10)
        events = self.detector.update([quote(10.2, 6), quote(12, 3), quote(10.2, 6)], NOW+timedelta(seconds=6))
        self.assertEqual(self.kinds(events), {"rapid_rise"})
        self.assertEqual(events[0]["metrics"]["price"], 10.2)

    def test_invalid_or_not_fresh_quotes_cannot_signal(self):
        changes = [{"status": status} for status in ("stale", "closed", "manual", "unavailable", "error")]
        changes += [{"error": "failure"}, {"price": None}, {"price": True}, {"price": 0},
                    {"price": float("nan")}, {"price": float("inf")}, {"market_time": "bad"},
                    {"market_time": (NOW-timedelta(seconds=16)).isoformat()},
                    {"market_time": (NOW+timedelta(seconds=3)).isoformat()},
                    {"market_time": (NOW-timedelta(days=1)).isoformat()}, {"symbol": "sz300539&secret=x"}]
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(EventDetector().update([quote(**dict({"price": 12}, **change))], NOW), [])

    def test_freshness_boundary_and_cache_age_are_source_timestamp_based(self):
        for age in (15, -2):
            events = EventDetector().update([quote(12, -age, cached=True, cache_age_seconds=99)], NOW)
            self.assertEqual(self.kinds(events), {"away_from_open"})
        events = EventDetector().update([quote(12, -15.001)], NOW)
        self.assertEqual(events, [])

    def test_non_continuous_sessions_and_closing_auction_are_silent(self):
        for text in ("2026-11-30T09:25", "2026-11-30T11:30", "2026-11-30T12:15",
                     "2026-11-30T14:57", "2026-11-30T15:00", "2026-12-05T10:00"):
            with self.subTest(text=text):
                stamp = datetime.fromisoformat(text+":00+08:00")
                self.assertEqual(EventDetector().update([quote(12, market_time=stamp.isoformat())], stamp), [])

    def test_error_empty_batch_or_stream_gap_rebuilds_baseline(self):
        for interruption in ("error", "empty", "gap"):
            with self.subTest(interruption=interruption):
                self.detector = EventDetector(cooldown_seconds=0)
                self.update(10)
                if interruption == "error":
                    self.update(11, 3, status="unavailable")
                    resumed = 6
                elif interruption == "empty":
                    self.detector.update([], NOW+timedelta(seconds=3))
                    resumed = 6
                else:
                    resumed = 30
                self.assertEqual(self.update(12, resumed), [])
                self.assertIn("rapid_rise", self.kinds(self.update(12.3, resumed+3)))

    def test_one_symbol_failure_does_not_reset_another(self):
        other = "sh600666"
        self.detector.update([quote(10), quote(10, symbol=other)], NOW)
        events = self.detector.update([quote(12, 3, status="stale"), quote(10.2, 3, symbol=other)], NOW+timedelta(seconds=3))
        self.assertEqual({e["symbol"] for e in events}, {other})
        self.assertEqual(self.update(12, 6), [])

    def test_cooldown_requires_condition_to_reset_before_retrigger(self):
        self.detector = EventDetector(cooldown_seconds=10)
        self.update(10)
        self.assertIn("rapid_rise", self.kinds(self.update(10.2, 3)))
        self.update(10.1, 6)
        self.assertNotIn("rapid_rise", self.kinds(self.update(10.2, 9)))
        self.assertNotIn("rapid_rise", self.kinds(self.update(10.2, 15)))
        self.update(10.1, 18)
        self.assertIn("rapid_rise", self.kinds(self.update(10.2, 21)))

    def test_flat_price_does_not_ring_again_after_cooldown_expires(self):
        self.assertEqual(self.kinds(self.update(10.7)), {"away_from_open"})
        for seconds in range(3, 400, 3):
            self.assertEqual(self.update(10.7, seconds), [])

    def test_prev_close_crossing_uses_hysteresis_not_zero_line_jitter(self):
        self.detector = EventDetector(cooldown_seconds=0)
        self.update(9.96)
        for price, seconds in ((9.99, 3), (10.01, 6), (10.02, 9)):
            self.assertEqual(self.update(price, seconds), [])
        self.assertEqual(self.kinds(self.update(10.04, 12)), {"cross_above_prev_close"})
        for price, seconds in ((10.01, 15), (9.99, 18), (9.98, 21)):
            self.assertEqual(self.update(price, seconds), [])
        self.assertEqual(self.kinds(self.update(9.96, 24)), {"cross_below_prev_close"})

    def test_missing_or_corrected_prev_close_cannot_fabricate_crossing(self):
        self.update(9.96)
        self.assertEqual(self.update(10.04, 3, prev_close=None), [])
        self.assertEqual(self.update(10.04, 6, prev_close=9), [])

    def test_old_points_expire_and_new_session_resets_seen_times(self):
        self.detector = EventDetector(window_seconds=6, cooldown_seconds=0)
        self.update(10)
        self.update(10.1, 3)
        self.update(10.1, 6)
        self.assertNotIn("rapid_rise", self.kinds(self.update(10.2, 9)))
        self.detector.reset()
        self.assertEqual(self.kinds(self.update(12)), {"away_from_open"})
        tomorrow = NOW+timedelta(days=1)
        self.assertEqual(self.kinds(self.detector.update([quote(12, market_time=tomorrow.isoformat())], tomorrow)), {"away_from_open"})

    def test_parameters_and_clock_validate_without_network(self):
        for options in ({"cooldown_seconds": -1}, {"window_seconds": 0}, {"rapid_change_pct": True},
                        {"drawdown_pct": float("nan")}):
            with self.assertRaises(ValueError): EventDetector(**options)
        with self.assertRaises(ValueError): self.detector.update([], "bad")


if __name__ == "__main__":
    unittest.main()
