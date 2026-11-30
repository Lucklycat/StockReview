"""Time-bounded Tencent market facts for current checks and intraday replay.

No recommendation/scoring model lives here. Embedded current ``qt`` prices and
the target day's daily OHLC are deliberately never used as replay evidence.
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import os
import threading
import urllib.parse
import urllib.request
from datetime import datetime, time as clock_time, timedelta
from pathlib import Path

from .config import DATA_DIR
from .market import CHINA, normalize_symbol

SOURCE = "Tencent public intraday / daily history"
CACHE_DIR = DATA_DIR / "market-context-cache"
MAX_SYMBOLS = 20
MAX_BODY = 4_000_000
MAX_LAG_SECONDS = 180
BOUNDARY_POLICY = ("strict_previous_minute：已经按as_of排除同分钟样本及OHLC；"
                   "data_cutoff是可包含的最后一分钟戳（inclusive），不是新的排他边界，不得再次减一分钟。"
                   "当时最新价和观察时间以每项price、observed_at为准；recent_points用于解释此前路径。")
_cache_lock = threading.Lock()


def _iso(value):
    return value.astimezone(CHINA).isoformat(timespec="seconds")


def _datetime(value, label):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str) and len(value.strip()) >= 16:
        try:
            result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{label}须含有效日期和时间") from exc
    else:
        raise ValueError(f"{label}须含有效日期和时间")
    return (result.replace(tzinfo=CHINA) if result.tzinfo is None else result.astimezone(CHINA))


def _numeric(value, positive=False):
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError("缺少数值")
    result = float(value)
    if not math.isfinite(result) or result < 0 or (positive and result <= 0):
        raise ValueError("无效数值")
    return result


def _percent(value, reference):
    return round((value/reference-1)*100, 4) if value is not None and reference else None


def _url(symbol, kind):
    if kind == "minutes":
        return "https://web.ifzq.gtimg.cn/appstock/app/day/query?" + urllib.parse.urlencode({"code": symbol})
    if kind == "m1":
        return "https://ifzq.gtimg.cn/appstock/app/kline/mkline?" + urllib.parse.urlencode({"param": f"{symbol},m1,,320"})
    if kind == "daily":
        return "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?" + urllib.parse.urlencode({"param": f"{symbol},day,,,120,"})
    raise ValueError("未知行情类型")


def _download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "StockReview/0.1 (time-bounded research)"})
    with urllib.request.urlopen(request, timeout=7) as response:
        if response.status != 200:
            raise ValueError("行情服务响应异常")
        body = response.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ValueError("行情响应过大")
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        raise ValueError("行情服务未返回有效数据")
    return payload


def _target_coverage(payload, symbol, kind, cutoff):
    stock = _stock({"payload": payload}, symbol)
    if kind == "minutes":
        # Cache coverage concerns the full saved day, independently of the
        # requested replay time. Returned facts are still filtered by as_of.
        points, _ = _minute_points(stock, cutoff.replace(hour=15, minute=1, second=0, microsecond=0))
        return {point["time"] for point in points}
    if kind == "m1":
        result = set()
        for row in stock.get("m1", []) if isinstance(stock.get("m1"), list) else []:
            try:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                stamp = datetime.strptime(row[0], "%Y%m%d%H%M").replace(tzinfo=CHINA)
                if stamp.date() == cutoff.date() and _session_point(stamp):
                    opening, close, high, low = [_numeric(v, positive=True) for v in row[1:5]]
                    if high >= max(opening, close, low) and low <= min(opening, close, high):
                        result.add(_iso(stamp))
            except (ValueError, TypeError, OverflowError):
                continue
        return result
    return {bar["date"] for bar in _prior_bars(stock, cutoff)}


def _get_payload(symbol, kind, cutoff, now):
    """Date-keyed raw cache; expired data on failure stays explicitly marked."""
    path = CACHE_DIR / cutoff.date().isoformat() / f"{symbol}-{kind}.json"
    entry = None
    try:
        with _cache_lock:
            entry = json.loads(path.read_text(encoding="utf-8"))
        if entry.get("symbol") != symbol or entry.get("kind") != kind or entry.get("target_date") != cutoff.date().isoformat():
            entry = None
    except (OSError, ValueError, TypeError, AttributeError):
        entry = None
    age = None
    if entry:
        try:
            age = (now-_datetime(entry["fetched_at"], "缓存时间")).total_seconds()
            ttl = 300 if kind == "daily" else 20
            if 0 <= age < ttl:
                return dict(entry, cached=True, cache_age_seconds=round(age, 2), error=None)
        except (ValueError, TypeError, KeyError):
            entry = None
    try:
        payload = _download(_url(symbol, kind))
        # Public windows shrink an older day's coverage before removing it
        # completely. Keep the complete saved snapshot rather than overwrite
        # its morning bars or older daily history with a surviving suffix.
        if (entry and age is not None and age >= 0
                and _target_coverage(entry.get("payload"), symbol, kind, cutoff)
                    - _target_coverage(payload, symbol, kind, cutoff)):
            return dict(entry, cached=True, cache_age_seconds=round(age, 2) if age is not None else None,
                        error=f"{kind} 当前公开窗口对目标日/历史区间的覆盖缩水，沿用覆盖更完整的已保存数据")
        result = {"symbol": symbol, "kind": kind, "target_date": cutoff.date().isoformat(),
                  "fetched_at": _iso(now), "url": _url(symbol, kind), "payload": payload,
                  "cached": False, "cache_age_seconds": 0, "error": None}
        try:
            with _cache_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                temporary.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                temporary.replace(path)
        except OSError:
            result["cache_warning"] = "本次行情可用，但本地缓存未能写入"
        return result
    except (OSError, ValueError, TypeError, UnicodeError):
        error = f"{kind} 数据暂不可取得"
        if entry and age is not None and age >= 0:
            return dict(entry, cached=True, cache_age_seconds=round(age, 2), error=error)
        return {"payload": {}, "fetched_at": None, "cached": False, "error": error,
                "cache_age_seconds": None}


def _stock(bundle, symbol):
    payload = bundle.get("payload", {})
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    stock = data.get(symbol, {}) if isinstance(data, dict) else {}
    return stock if isinstance(stock, dict) else {}


def _session_point(stamp):
    minute = stamp.hour * 60 + stamp.minute
    return 570 <= minute <= 690 or 780 <= minute <= 900


def _session(cutoff):
    minute = cutoff.hour * 60 + cutoff.minute
    if cutoff.weekday() >= 5:
        return "closed", None
    if minute < 570:
        return "closed", None
    if minute >= 900:
        return "closed", cutoff.replace(hour=15, minute=0, second=0, microsecond=0)
    if 690 <= minute < 780:
        return "closed", cutoff.replace(hour=11, minute=30, second=0, microsecond=0)
    return "open", cutoff.replace(second=0, microsecond=0)


def _prior_bars(stock, cutoff):
    parsed = {}
    for row in stock.get("day", []) if isinstance(stock.get("day"), list) else []:
        try:
            if not isinstance(row, list) or len(row) < 6:
                continue
            day = datetime.strptime(row[0], "%Y-%m-%d").date()
            if day >= cutoff.date():
                continue
            opening, close, high, low = [_numeric(v, positive=True) for v in row[1:5]]
            if high < max(opening, close, low) or low > min(opening, close, high):
                continue
            parsed[day.isoformat()] = {"date": day.isoformat(), "open": opening, "close": close,
                                      "high": high, "low": low, "volume": _numeric(row[5])}
        except (ValueError, TypeError, OverflowError):
            continue
    return [parsed[day] for day in sorted(parsed)][-120:]


def _minute_points(stock, cutoff):
    days = stock.get("data", [])
    if isinstance(days, dict):
        days = [days]
    if not isinstance(days, list):
        return [], None
    target = cutoff.strftime("%Y%m%d")
    day = next((row for row in days if isinstance(row, dict) and row.get("date") == target), None)
    if day is None:
        return [], None
    previous = None
    try:
        previous = _numeric(day.get("prec"), positive=True)
    except (ValueError, TypeError, OverflowError):
        pass
    parsed = {}
    for row in day.get("data", []) if isinstance(day.get("data"), list) else []:
        try:
            if not isinstance(row, str):
                continue
            fields = row.split()
            if len(fields) < 4 or len(fields[0]) != 4:
                continue
            stamp = datetime.strptime(target+fields[0], "%Y%m%d%H%M").replace(tzinfo=CHINA)
            # Reject future and non-regular-session points before reading values.
            if stamp >= cutoff.replace(second=0, microsecond=0) or not _session_point(stamp):
                continue
            parsed[stamp] = {"time": _iso(stamp), "observed_at": _iso(stamp),
                             "price": _numeric(fields[1], positive=True),
                             "volume": _numeric(fields[2]), "amount": _numeric(fields[3])}
        except (ValueError, TypeError, OverflowError):
            continue
    points = []
    for stamp in sorted(parsed):
        point = parsed[stamp]
        if points and (point["volume"] < points[-1]["volume"] or point["amount"] < points[-1]["amount"]):
            continue
        point["change_pct"] = _percent(point["price"], previous)
        points.append(point)
    return points, previous


def _extrema(points, stock, cutoff):
    high = max(point["price"] for point in points)
    low = min(point["price"] for point in points)
    by_time = {point["time"]: point for point in points}
    bars = []
    for row in stock.get("m1", []) if isinstance(stock.get("m1"), list) else []:
        try:
            if not isinstance(row, list) or len(row) < 6:
                continue
            stamp = datetime.strptime(row[0], "%Y%m%d%H%M").replace(tzinfo=CHINA)
            if (stamp.date() != cutoff.date() or stamp >= cutoff.replace(second=0, microsecond=0)
                    or not _session_point(stamp)):
                continue
            opening, close, top, bottom = [_numeric(v, positive=True) for v in row[1:5]]
            if top < max(opening, close, bottom) or bottom > min(opening, close, top):
                continue
            point = by_time.get(_iso(stamp))
            if point and abs(close-point["price"]) > 0.011:
                return high, low, "minute_sample_prices"
            bars.append((stamp, top, bottom))
        except (ValueError, TypeError, OverflowError):
            continue
    # Only call this an OHLC-derived running range when every retained sample
    # has a matching minute bar, starting with the 09:30 observation.
    bar_times = {_iso(row[0]) for row in bars}
    first = datetime.fromisoformat(points[0]["time"])
    if bars and first.time() == clock_time(9, 30) and set(by_time).issubset(bar_times):
        return max(high, max(row[1] for row in bars)), min(low, min(row[2] for row in bars)), "one_minute_ohlc"
    return high, low, "minute_sample_prices"


def _empty(symbol, status="unavailable"):
    return {"symbol": symbol, "name": None, "status": status, "observed_at": None,
            "prev_close": None, "price": None, "change_pct": None, "open_price": None,
            "open_change_pct": None, "high_so_far": None, "low_so_far": None,
            "from_open_pct": None, "rebound_from_low_pct": None, "drawdown_from_high_pct": None,
            "range_position": None, "volume_so_far": None, "amount_so_far": None,
            "points_before_count": 0, "prior_daily_bars": [], "recent_points": [],
            "missing": [], "limitations": [], "fetched_at": None, "cached": False,
            "volume_unit": "手（供应商原始单位）", "amount_unit": "CNY",
            "daily_adjustment": "none", "auction_available": False}


def _build_item(symbol, bundles, cutoff, now, replay):
    item = _empty(symbol)
    session, freshness_reference = _session(cutoff)
    item["market_session"] = session
    minutes, m1, daily = [bundles[k] for k in ("minutes", "m1", "daily")]
    source_stock = _stock(minutes, symbol)
    # Name only. Current qt price/open/high/low are never used for this context.
    quote = source_stock.get("qt", {}).get(symbol, []) if isinstance(source_stock.get("qt"), dict) else []
    if isinstance(quote, list) and len(quote) > 1:
        item["name"] = str(quote[1]).strip()
    item["fetched_at"] = minutes.get("fetched_at")
    item["cached"] = bool(minutes.get("cached"))
    item["cache_age_seconds"] = minutes.get("cache_age_seconds")
    item["source_errors"] = [b["error"] for b in bundles.values() if b.get("error")]
    item["source_fetches"] = {kind: {key: bundle.get(key) for key in
                                    ("fetched_at", "cached", "cache_age_seconds", "error")}
                             for kind, bundle in bundles.items()}
    item["prior_daily_bars"] = _prior_bars(_stock(daily, symbol), cutoff)
    if not item["prior_daily_bars"]:
        item["missing"].append("未取得目标日期之前的有效日线")
    points, previous = _minute_points(source_stock, cutoff)
    item["prev_close"] = previous
    if not previous:
        item["missing"].append("未取得该日期明确标注的昨收，涨跌幅保持未知")
    if not points:
        item["missing"].append("截止时点没有可用分时点；不能从当前报价或全天高低价补写")
        if cutoff.time() < clock_time(9, 31):
            item["missing"].append("本接口未提供09:30之前的竞价记录，不能确认竞价触发或可成交")
        return item
    last = points[-1]
    stamp = datetime.fromisoformat(last["time"])
    stale = freshness_reference is not None and (freshness_reference-stamp).total_seconds() > MAX_LAG_SECONDS
    status = "stale" if stale else "closed" if session == "closed" else "historical" if replay else "live"
    first = points[0]
    opening = first["price"] if datetime.fromisoformat(first["time"]).time() == clock_time(9, 30) else None
    high, low, basis = _extrema(points, _stock(m1, symbol), cutoff)
    item.update(status=status, observed_at=last["time"], price=last["price"],
                change_pct=_percent(last["price"], previous), open_price=opening,
                open_change_pct=_percent(opening, previous), high_so_far=high, low_so_far=low,
                from_open_pct=_percent(last["price"], opening), rebound_from_low_pct=_percent(last["price"], low),
                drawdown_from_high_pct=round((high-last["price"])/high*100, 4),
                range_position=round(max(0, min(1, (last["price"]-low)/(high-low))), 6) if high > low else None,
                volume_so_far=last["volume"], amount_so_far=last["amount"], points_before_count=len(points),
                recent_points=points[-20:], extrema_basis=basis,
                age_seconds=max(0, int((cutoff-stamp).total_seconds())),
                freshness_reference=_iso(freshness_reference) if freshness_reference else None,
                open_basis="09:30首个可得分时点（不是竞价过程记录）" if opening else None)
    if not opening:
        item["missing"].append("缺少09:30首点，开盘价及相对开盘涨幅保持未知")
    if stale:
        item["missing"].append("最后可得点早于截止时点对应交易时段超过3分钟，不能当作该时点实时状态")
    if basis == "minute_sample_prices":
        item["limitations"].append("高低范围来自截止前分钟采样价格，可能遗漏分钟内尖峰；未使用全天高低价补足")
    if high == low:
        item["limitations"].append("已观测价格区间为零，区间位置无定义；价格不变不证明可以买到")
    if item["source_errors"]:
        item["limitations"].append("部分数据源请求失败；缓存来源、观察时间与缺失项已保留")
    return item


def build_market_context(symbols, as_of=None, now=None):
    """Return strictly cutoff-bounded facts; unknown fields stay null.

    Explicit as_of means replay. drawdown_from_high_pct is a nonnegative decline
    magnitude, and range_position is null for a flat observed range. Minute
    timestamps must be strictly earlier than the minute containing as_of:
    seconds/completion are unknown, so the as_of minute itself is excluded.
    """
    now = _datetime(now, "当前时间") if now is not None else datetime.now(CHINA)
    cutoff = _datetime(as_of, "截止时间") if as_of is not None else now
    replay = as_of is not None
    if isinstance(symbols, str):
        symbols = symbols.split(",") if symbols else []
    if not isinstance(symbols, (list, tuple)) or len(symbols) > MAX_SYMBOLS:
        raise ValueError(f"symbols须为列表，每次最多{MAX_SYMBOLS}个代码")
    ordered, invalid = [], {}
    for value in symbols:
        try:
            symbol = normalize_symbol(value)
        except ValueError as exc:
            symbol = str(value)[:64]
            invalid[symbol] = str(exc)
        if symbol not in ordered:
            ordered.append(symbol)
    permitted_minute = cutoff.replace(second=0, microsecond=0)-timedelta(minutes=1)
    result = {"as_of": _iso(cutoff), "replay": replay, "data_cutoff": _iso(permitted_minute),
              "data_cutoff_inclusive": True,
              "boundary_policy": BOUNDARY_POLICY,
              "source": SOURCE, "items": [], "missing": [], "limitations": [
                  "仅提供同一截止时点的事实，不生成自动辨识度评分或买入优先级。",
                  "分钟点不是逐笔成交，也不是用户实际成交价；09:30首点不等于竞价过程证据。",
                  "供应商只给分钟时间戳，没有已完成标记：严格排除截止时间所在分钟；09:30时不能使用09:30点，09:31起才可使用。",
                  "当日回放只保留截止前分钟数据；历史日线只保留目标日期之前的数据，且不复权。",
                  "成交量和金额为截至分钟点的累计值；回撤百分比表示从已观测高点下降的正数幅度。",
                  "仅按常规工作日和交易时段判断休市，未接入交易所节假日日历。",
                  "公开五日分时和一分钟K线的历史覆盖有限；返回数据不证明下单可以成交。",
              ]}
    if cutoff > now:
        result["missing"].append("截止时间在未来，未请求行情，也未生成未来状态")
        result["items"] = [_empty(symbol, "future") for symbol in ordered]
        return result
    bundles = {symbol: {} for symbol in ordered if symbol not in invalid}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        tasks = {executor.submit(_get_payload, symbol, kind, cutoff, now): (symbol, kind)
                 for symbol in bundles for kind in ("minutes", "m1", "daily")}
        for future in concurrent.futures.as_completed(tasks):
            symbol, kind = tasks[future]
            try:
                bundles[symbol][kind] = future.result()
            except (OSError, ValueError, TypeError):
                bundles[symbol][kind] = {"payload": {}, "error": f"{kind} 数据暂不可取得"}
    for symbol in ordered:
        if symbol in invalid:
            item = _empty(symbol)
            item["missing"].append(invalid[symbol])
        else:
            item = _build_item(symbol, bundles[symbol], cutoff, now, replay)
        result["items"].append(item)
        result["missing"].extend(f"{symbol}：{message}" for message in item["missing"])
    return result
