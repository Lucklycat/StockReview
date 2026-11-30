"""Read-only Tencent quotes; failures never become invented or silently stale prices.

Only public exchange-prefixed codes leave this process. Tencent's public endpoints
have no availability guarantee. Daily prices are deliberately *unadjusted*.
"""
from __future__ import annotations

import copy
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    CHINA = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:  # Stock Windows Python may have no IANA tzdata.
    CHINA = timezone(timedelta(hours=8), "Asia/Shanghai")

SOURCE = "Tencent public quote"
HISTORY_SOURCE = "Tencent public daily kline"
SYMBOL = re.compile(r"^(?:sh|sz|bj)\d{6}$", re.ASCII)
QUOTE_ASSIGNMENT = re.compile(r'v_((?:sh|sz|bj)\d{6})="([^"\r\n]*)";?')
MAX_SYMBOLS = 100
MAX_BODY_BYTES = 2_000_000
STALE_SECONDS = 180


def normalize_symbol(value):
    if not isinstance(value, str) or not SYMBOL.fullmatch(value.strip().lower()):
        raise ValueError("代码须带交易所前缀和六位数字，例如 sh600000、sz000001、bj430047")
    return value.strip().lower()


def _number(value, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("缺少有效数值")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0) or (nonnegative and number < 0):
        raise ValueError("数值超出有效范围")
    return number


def _now():
    return datetime.now(CHINA)


def _iso(value):
    return value.astimezone(CHINA).isoformat(timespec="seconds")


def _unavailable(symbol, now, error, *, source=SOURCE):
    return {"symbol": symbol, "name": None, "price": None, "prev_close": None,
            "open_price": None, "high": None, "low": None,
            "change_pct": None, "volume": None, "amount": None,
            "market_time": None, "received_at": _iso(now), "source": source,
            "status": "unavailable", "error": error, "cached": False,
            "cache_age_seconds": 0, "volume_unit": "手（供应商原始单位）", "amount_unit": "CNY"}


def _freshness(market_time, now):
    """Conservative weekday schedule, with no claim to know exchange holidays."""
    now = now.astimezone(CHINA)
    market_time = market_time.astimezone(CHINA)
    age = (now - market_time).total_seconds()
    if age < -300:
        return "unavailable", "行情时间晚于本机时间，请核对本机时钟或数据源"
    minute = now.hour * 60 + now.minute
    continuous = now.weekday() < 5 and (570 <= minute < 690 or 780 <= minute < 900)
    if continuous:
        if age <= STALE_SECONDS and market_time.date() == now.date():
            return "live", None
        return "stale", "行情超过 3 分钟未更新，或处于交易所节假日/停牌期间；不可当作实时价"
    if now.weekday() < 5 and minute >= 900:
        expected = now.replace(hour=15, minute=0, second=0, microsecond=0)
    elif now.weekday() < 5 and 690 <= minute < 780:
        expected = now.replace(hour=11, minute=30, second=0, microsecond=0)
    else:
        expected = now.replace(hour=15, minute=0, second=0, microsecond=0)
        if now.weekday() < 5:
            expected -= timedelta(days=1)
        while expected.weekday() >= 5:
            expected -= timedelta(days=1)
    if market_time < expected - timedelta(seconds=STALE_SECONDS):
        return "stale", "行情早于最近预计交易时段；可能为停牌、节假日或数据延迟"
    return "closed", "当前非连续竞价时段，展示带时间戳的最近报价；未接入交易所节假日日历"


def parse_quote(symbol, fields, now=None):
    """Parse one real Tencent ~-separated payload; exposed for fixture tests."""
    now = now or _now()
    result = _unavailable(symbol, now, "行情格式不完整")
    try:
        if len(fields) < 38 or fields[2] != symbol[2:] or not fields[1].strip():
            raise ValueError("行情代码、名称或字段不完整")
        market_time = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=CHINA)
        price = _number(fields[3], positive=True)
        previous = _number(fields[4], positive=True)
        volume = _number(fields[6], nonnegative=True)
        # Field 35 has precise CNY turnover; field 37 is rounded ten-thousand CNY.
        trade = fields[35].split("/")
        try:
            amount = _number(trade[2], nonnegative=True)
        except (IndexError, ValueError, TypeError):
            amount = _number(fields[37], nonnegative=True) * 10_000
        status, warning = _freshness(market_time, now)
        if status == "unavailable":
            raise ValueError(warning)
        result.update(name=fields[1].strip(), price=price, prev_close=previous,
                      change_pct=round((price / previous - 1) * 100, 4), volume=volume,
                      amount=amount, market_time=_iso(market_time), status=status,
                      error=None, warning=warning, age_seconds=max(0, int((now-market_time).total_seconds())))
        # Optional daily snapshot fields must never invalidate the core quote.
        optional = {}
        for key, index in (("open_price", 5), ("high", 33), ("low", 34)):
            try:
                optional[key] = _number(fields[index], positive=True)
            except (IndexError, ValueError, TypeError, OverflowError):
                optional[key] = None
        high, low = optional["high"], optional["low"]
        if high is not None and low is not None and high < low:
            high = low = None
        if high is not None and high < price:
            high = None
        if low is not None and low > price:
            low = None
        opening = optional["open_price"]
        if opening is not None and ((high is not None and opening > high)
                                    or (low is not None and opening < low)):
            opening = None
        result.update(open_price=opening, high=high, low=low)
    except (ValueError, TypeError, OverflowError) as exc:
        result["error"] = str(exc)
    return result


def _download(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "StockReview/0.1 (local personal research)",
                                                 "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError(f"行情服务 HTTP {response.status}")
        data = response.read(MAX_BODY_BYTES + 1)
        if len(data) > MAX_BODY_BYTES:
            raise ValueError("行情响应过大，已拒绝解析")
        return data


def _network_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"行情服务 HTTP {exc.code}，可稍后重试或手工填写"
    if isinstance(exc, (TimeoutError, urllib.error.URLError, OSError)):
        return "行情服务连接失败或超时，可稍后重试或手工填写"
    return "行情服务响应格式异常，可稍后重试或手工填写"


class TencentClient:
    def __init__(self, *, timeout=8, quote_ttl=15, history_ttl=300, min_interval=2,
                 downloader=None, clock=None, monotonic=None):
        self.timeout = timeout
        self.quote_ttl = quote_ttl
        self.history_ttl = history_ttl
        self.min_interval = min_interval
        self.downloader = downloader or _download
        self.clock = clock or _now
        self.monotonic = monotonic or time.monotonic
        self._quotes = {}
        self._history = {}
        self._last_request = {"quote": float("-inf"), "history": float("-inf")}
        self._lock = threading.Lock()

    def _cached_quote(self, entry, now, tick):
        stored, quote = entry
        result = copy.deepcopy(quote)
        result.update(cached=True, cache_age_seconds=round(max(0, tick-stored), 2))
        if result["market_time"] and result["price"] is not None:
            stamp = datetime.fromisoformat(result["market_time"])
            status, warning = _freshness(stamp, now)
            if status == "unavailable":
                result = _unavailable(result["symbol"], now, warning)
            else:
                result.update(status=status, warning=warning, age_seconds=max(0, int((now-stamp).total_seconds())))
        return result

    def fetch_quotes(self, symbols):
        if isinstance(symbols, str):
            symbols = symbols.split(",") if symbols else []
        if not isinstance(symbols, (list, tuple)):
            return {"quotes": [], "errors": ["symbols 须为代码列表或逗号分隔字符串"], "status": "unavailable"}
        if len(symbols) > MAX_SYMBOLS:
            return {"quotes": [], "errors": [f"每次最多查询 {MAX_SYMBOLS} 个代码"], "status": "unavailable"}
        with self._lock:
            now, tick = self.clock(), self.monotonic()
            order, found, missing = [], {}, []
            for raw in symbols:
                try:
                    symbol = normalize_symbol(raw)
                except ValueError as exc:
                    symbol = str(raw)[:64]
                    if symbol not in found:
                        order.append(symbol)
                        found[symbol] = _unavailable(symbol, now, str(exc))
                    continue
                if symbol in order:
                    continue
                order.append(symbol)
                entry = self._quotes.get(symbol)
                if entry and tick-entry[0] < self.quote_ttl:
                    found[symbol] = self._cached_quote(entry, now, tick)
                else:
                    missing.append(symbol)
            if missing:
                elapsed = tick - self._last_request["quote"]
                if elapsed < self.min_interval:
                    for symbol in missing:
                        found[symbol] = _unavailable(symbol, now, "请求过于频繁，请稍后重试")
                        found[symbol]["retry_after_seconds"] = round(self.min_interval-elapsed, 2)
                else:
                    self._last_request["quote"] = tick
                    try:
                        raw = self.downloader("https://qt.gtimg.cn/q=" + ",".join(missing), self.timeout)
                        payload = raw.decode("gbk", errors="strict")
                        now, tick = self.clock(), self.monotonic()
                        records = {match.group(1): match.group(2).split("~")
                                   for match in QUOTE_ASSIGNMENT.finditer(payload)}
                        for symbol in missing:
                            quote = (parse_quote(symbol, records[symbol], now) if symbol in records
                                     else _unavailable(symbol, now, "数据源未返回该代码，可能不受支持或已退市"))
                            found[symbol] = quote
                            self._quotes[symbol] = (tick, copy.deepcopy(quote))
                    except (ValueError, TypeError, UnicodeError, urllib.error.URLError, OSError) as exc:
                        for symbol in missing:
                            quote = _unavailable(symbol, now, _network_error(exc))
                            found[symbol] = quote
                            self._quotes[symbol] = (tick, copy.deepcopy(quote))
            quotes = [found[symbol] for symbol in order]
            errors = [{"symbol": q["symbol"], "error": q["error"]} for q in quotes if q["error"]]
            available = sum(q["price"] is not None for q in quotes)
            return {"quotes": quotes, "errors": errors,
                    "status": "ok" if not errors else ("partial" if available else "unavailable")}

    def fetch_history(self, symbol, limit=120):
        now = self.clock()
        base = {"symbol": str(symbol)[:64], "bars": [], "source": HISTORY_SOURCE,
                "status": "unavailable", "error": None, "adjustment": "none",
                "adjustment_label": "不复权；跨除权除息日不可直接当作总收益",
                "volume_unit": "手（供应商原始单位）", "received_at": _iso(now),
                "cached": False, "cache_age_seconds": 0}
        try:
            symbol = normalize_symbol(symbol)
            if isinstance(limit, bool) or str(limit).strip() != str(int(limit)) or not 1 <= int(limit) <= 1000:
                raise ValueError("日线条数须为 1 至 1000 的整数")
            limit = int(limit)
            base["symbol"] = symbol
        except (ValueError, TypeError, OverflowError) as exc:
            base["error"] = str(exc)
            return base
        with self._lock:
            tick = self.monotonic()
            key = (symbol, limit)
            entry = self._history.get(key)
            entry_ttl = (15 if entry and entry[1]["status"] == "unavailable" else self.history_ttl)
            if entry and tick-entry[0] < entry_ttl:
                result = copy.deepcopy(entry[1])
                result.update(cached=True, cache_age_seconds=round(max(0, tick-entry[0]), 2))
                return result
            elapsed = tick-self._last_request["history"]
            if elapsed < self.min_interval:
                base["error"] = "请求过于频繁，请稍后重试"
                base["retry_after_seconds"] = round(self.min_interval-elapsed, 2)
                return base
            self._last_request["history"] = tick
            try:
                # Empty final parameter requests unadjusted day bars; never fall back to qfqday.
                url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?" + urllib.parse.urlencode(
                    {"param": f"{symbol},day,,,{limit},"})
                payload = json.loads(self.downloader(url, self.timeout).decode("utf-8"))
                now = self.clock()
                base["received_at"] = _iso(now)
                if not isinstance(payload, dict) or payload.get("code") != 0:
                    raise ValueError("日线服务返回错误")
                rows = payload.get("data", {}).get(symbol, {}).get("day")
                if not isinstance(rows, list) or not rows:
                    raise ValueError("日线服务没有返回不复权数据")
                bars, errors, seen = [], [], set()
                for row in rows:
                    try:
                        if not isinstance(row, list) or len(row) < 6:
                            raise ValueError("日线字段不足")
                        day = datetime.strptime(row[0], "%Y-%m-%d").date()
                        if day > now.date() or day.isoformat() in seen:
                            raise ValueError("日线日期重复或晚于当前日期")
                        opening, closing, high, low = [_number(v, positive=True) for v in row[1:5]]
                        volume = _number(row[5], nonnegative=True)
                        if high < max(opening, closing, low) or low > min(opening, closing, high):
                            raise ValueError("日线高低价不一致")
                        bars.append({"date": day.isoformat(), "open": opening, "close": closing,
                                     "high": high, "low": low, "volume": volume})
                        seen.add(day.isoformat())
                    except (ValueError, TypeError, OverflowError):
                        errors.append("有日线字段异常，已剔除；不可据此假设连续交易日完整")
                bars.sort(key=lambda bar: bar["date"])
                if not bars:
                    raise ValueError("没有可用的日线数据")
                base.update(bars=bars[-limit:], status="partial" if errors else "historical",
                            error="；".join(sorted(set(errors))) if errors else None,
                            last_market_date=bars[-1]["date"],
                            warning="历史日线不是实时行情；当日条目在收盘前可能尚未完成，不保证日期连续或数据完整")
            except (ValueError, TypeError, AttributeError, UnicodeError, urllib.error.URLError, OSError) as exc:
                base["error"] = _network_error(exc)
            self._history[key] = (tick, copy.deepcopy(base))
            return base


def manual_quote(payload):
    """Validate a manually entered snapshot; caller owns persistence/audit."""
    if not isinstance(payload, dict):
        raise ValueError("手工行情须为对象")
    symbol = normalize_symbol(payload.get("symbol"))
    price = _number(payload.get("price"), positive=True)
    previous = payload.get("prev_close")
    previous = None if previous in (None, "") else _number(previous, positive=True)
    try:
        raw_time = str(payload.get("market_time", ""))
        if len(raw_time) < 16:
            raise ValueError("缺少报价具体时刻")
        stamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("请填写手工报价实际观察时间") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=CHINA)
    now = _now()
    if stamp > now + timedelta(minutes=5):
        raise ValueError("手工行情观察时间不能晚于当前时间")
    result = _unavailable(symbol, now, None, source="manual")
    result.update(name=str(payload.get("name") or "").strip()[:100], price=price, prev_close=previous,
                  change_pct=round((price/previous-1)*100, 4) if previous else None,
                  market_time=_iso(stamp), status="manual", note=str(payload.get("note") or "")[:2000],
                  warning="手工录入快照，未经行情源核验，不代表实时价格")
    return result


_client = TencentClient()


def fetch_quotes(symbols):
    return _client.fetch_quotes(symbols)


def fetch_history(symbol, limit=120):
    return _client.fetch_history(symbol, limit)
