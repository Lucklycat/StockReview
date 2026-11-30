"""Pure price observations for a visible monitoring session.

Thresholds are attention parameters, not predictions or trading instructions.
The caller supplies a complete selected-symbol batch and the receipt clock.
No network, database, model, sector classification or company preference lives here.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import math
from uuid import uuid4

from .market import CHINA, normalize_symbol


def _number(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _time(value):
    if isinstance(value, str) and len(value) >= 16:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("时间须为日期和具体时刻")
    return value.replace(tzinfo=CHINA) if value.tzinfo is None else value.astimezone(CHINA)


def _iso(value):
    return value.isoformat(timespec="seconds")


def continuous_session(stamp):
    """Regular continuous auction only; holidays additionally need fresh live data.

    SSE/SZSE 2026 rules: 14:57–15:00 is closing auction, including ETFs.
    """
    minute = stamp.hour * 60 + stamp.minute
    return stamp.weekday() < 5 and (570 <= minute < 690 or 780 <= minute < 897)


class EventDetector:
    def __init__(self, *, cooldown_seconds=180, window_seconds=180,
                 rapid_change_pct=2, open_distance_pct=6, drawdown_pct=2,
                 crossing_hysteresis_pct=0.3, max_quote_age_seconds=15,
                 max_future_seconds=2, gap_seconds=15):
        options = locals().copy()
        options.pop("self")
        for key, value in options.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(key + "须为有限数字")
            if value < 0 or (key not in {"cooldown_seconds", "max_future_seconds"} and value == 0):
                raise ValueError(key + "超出范围")
            setattr(self, key, float(value))
        self.reset()

    def reset(self):
        self._date = None
        self._states = {}
        self._last_seen = {}
        self._last_emitted = {}

    def _valid(self, quote, now):
        if not isinstance(quote, dict):
            return None
        try:
            symbol = normalize_symbol(quote.get("symbol"))
            stamp = _time(quote.get("market_time"))
        except (TypeError, ValueError, OverflowError):
            return None
        price = _number(quote.get("price"))
        age = (now-stamp).total_seconds()
        if (quote.get("status") != "live" or quote.get("error") or price is None
                or stamp.date() != now.date() or not continuous_session(stamp)
                or age > self.max_quote_age_seconds or age < -self.max_future_seconds):
            return None
        return symbol, stamp, price

    def _emit(self, events, state, quote, now, stamp, kind, signature, title, message, metrics,
              *, suppress=False):
        prior = state["conditions"].get(kind)
        state["conditions"][kind] = signature
        if not signature or signature == prior or suppress:
            return
        key = (quote["symbol"], kind)
        last = self._last_emitted.get(key)
        if last is not None and (now-last).total_seconds() < self.cooldown_seconds:
            return
        self._last_emitted[key] = now
        events.append({"id": "price_event_"+uuid4().hex, "kind": kind,
                       "symbol": quote["symbol"], "name": str(quote.get("name") or quote["symbol"])[:100],
                       "title": title, "message": message+"；仅为价格观察，需结合原计划复核。",
                       "severity": "warning", "observed_at": _iso(stamp),
                       "source": "price_observation", "metrics": metrics})

    def update(self, quotes, now):
        now = _time(now)
        if self._date != now.date():
            self.reset()
            self._date = now.date()
        if not continuous_session(now):
            self._states.clear()
            return []
        if not isinstance(quotes, (list, tuple)):
            self._states.clear()
            return []
        # Missing symbols and invalid rows break continuity for those symbols.
        # Within one batch prefer the newest valid observation, never an older
        # duplicate appearing later in the payload.
        valid = {}
        for quote in quotes:
            parsed = self._valid(quote, now)
            if parsed:
                symbol, stamp, price = parsed
                if symbol not in valid or stamp > valid[symbol][1]:
                    valid[symbol] = (dict(quote, symbol=symbol), stamp, price)
        for symbol in self._states.keys()-valid.keys():
            del self._states[symbol]
        events = []
        for symbol, (quote, stamp, price) in valid.items():
            previous_stamp = self._last_seen.get(symbol)
            if previous_stamp is not None and stamp <= previous_stamp:
                continue
            state = self._states.get(symbol)
            recovered = previous_stamp is not None
            if state is not None and (stamp-state["stamp"]).total_seconds() > self.gap_seconds:
                state = None
            fresh_baseline = state is None
            if state is None:
                state = {"stamp": stamp, "points": deque(), "high": price, "high_at": stamp,
                         "conditions": {}, "zone": None, "prev_close": None}
                self._states[symbol] = state
            self._last_seen[symbol] = stamp
            state["stamp"] = stamp
            if price > state["high"]:
                state["high"], state["high_at"] = price, stamp
            points = state["points"]
            points.append((stamp, price))
            while points and (stamp-points[0][0]).total_seconds() > self.window_seconds:
                points.popleft()
            previous, opening = _number(quote.get("prev_close")), _number(quote.get("open_price"))
            common = {"price": price, "prev_close": previous, "open_price": opening,
                      "quote_age_seconds": round((now-stamp).total_seconds(), 3),
                      "session_high": state["high"], "session_high_at": _iso(state["high_at"])}

            # Window return uses the oldest retained real observation. It does
            # not invent a point at exactly now-window_seconds.
            reference_at, reference_price = points[0]
            elapsed = (stamp-reference_at).total_seconds()
            move = (price/reference_price-1)*100
            metrics = dict(common, reference_price=reference_price, reference_at=_iso(reference_at),
                           move_pct=round(move, 6), observation_seconds=elapsed,
                           window_seconds=self.window_seconds, threshold_pct=self.rapid_change_pct)
            for kind, active, title in (
                    ("rapid_rise", elapsed > 0 and move >= self.rapid_change_pct-1e-9, "短时快速上冲"),
                    ("rapid_fall", elapsed > 0 and move <= -self.rapid_change_pct+1e-9, "短时快速回落")):
                self._emit(events, state, quote, now, stamp, kind, active, title,
                           f"最近{elapsed:g}秒由{reference_price:g}变为{price:g}（{move:+.2f}%）", metrics)

            open_move = (price/opening-1)*100 if opening else None
            open_direction = ("above" if open_move > 0 else "below") if (
                open_move is not None and abs(open_move) >= self.open_distance_pct-1e-9) else None
            self._emit(events, state, quote, now, stamp, "away_from_open", open_direction,
                       "明显离开当日开盘价", f"当前{price:g}相对开盘{opening:g}变动{open_move:+.2f}%" if opening else "开盘价缺失",
                       dict(common, reference_price=opening, move_pct=round(open_move, 6) if open_move is not None else None,
                            threshold_pct=self.open_distance_pct, direction=open_direction),
                       suppress=fresh_baseline and recovered)

            decline = (state["high"]-price)/state["high"]*100
            self._emit(events, state, quote, now, stamp, "pullback_from_high",
                       decline >= self.drawdown_pct-1e-9, "从本次观察高点回落",
                       f"由本次连续观察高点{state['high']:g}回到{price:g}，回落{decline:.2f}%",
                       dict(common, reference_price=state["high"], reference_at=_iso(state["high_at"]),
                            drawdown_pct=round(decline, 6), threshold_pct=self.drawdown_pct))

            # The last confirmed side persists inside the ±hysteresis band.
            # Starting in or reaching the band alone is not a crossing event.
            relative = (price/previous-1)*100 if previous else None
            zone = (1 if relative >= self.crossing_hysteresis_pct-1e-9 else
                    -1 if relative <= -self.crossing_hysteresis_pct+1e-9 else None) if relative is not None else None
            old_zone = state["zone"] if previous == state["prev_close"] else None
            state["prev_close"] = previous
            if zone is not None:
                state["zone"] = zone
            elif previous is None or old_zone is None:
                state["zone"] = None
            for kind, direction, title in (("cross_above_prev_close", 1, "上穿昨收观察区间"),
                                           ("cross_below_prev_close", -1, "下穿昨收观察区间")):
                crossed = old_zone is not None and zone == direction and old_zone == -direction
                # Crossings are discrete edges; cooldown still applies even if
                # the price traverses the entire band repeatedly.
                state["conditions"][kind] = False
                self._emit(events, state, quote, now, stamp, kind, crossed, title,
                           f"当前{price:g}，相对昨收{relative:+.2f}%，已跨过±{self.crossing_hysteresis_pct:g}%观察区间" if previous else "昨收缺失",
                           dict(common, reference_price=previous, move_pct=round(relative, 6) if relative is not None else None,
                                hysteresis_pct=self.crossing_hysteresis_pct, previous_side=old_zone, current_side=zone))
        return events
