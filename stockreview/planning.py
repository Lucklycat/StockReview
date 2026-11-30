"""Deterministic, local plan drafts plus a separate public symbol-name lookup.

extract_plan never uses a network or a language model. It preserves source text;
no extracted condition is treated as confirmed. search_symbols accepts only a
short name/code query, never an entire journal, and evaluates no JavaScript.
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

FUTURE = r"(?:次日|明日|明天)(?:操作)?计划|后续计划|新开仓|新开|(?:次日|明日|明天)预案"
PAST = r"当日操作|今天操作|今日操作|昨日操作|昨天操作|实际操作|执行回看|盘中问题补充|大盘分析|当日热门板块|今日交易|今日复盘|今日总结|持仓计划|持仓处理|现有持仓|持仓|市场观察|市场复盘|风险提示|总结|复盘"
HEADING = re.compile(r"^\s*(?:#{1,6}\s*)?(?:[-•●]\s*)?(?:[一二三四五六七八九十\d]+[、.）)]\s*)?(?:\*\*)?[【\[]?(?P<title>" + FUTURE + "|" + PAST + r")[】\]]?(?:\*\*)?\s*(?:[（(][^）)\r\n]*[）)]\s*)?(?:[：:]\s*|$)")
PREFIX = re.compile(r"^\s*(?:[-•●]\s*|\d+[、.）)]\s*|[一二三四五六七八九十]+[、）)]\s*)?")
EXPLICIT_CODE = re.compile(r"(?<![a-zA-Z0-9])((?:sh|sz|bj)\d{6})(?!\d)", re.I | re.ASCII)
STOCK_NAME = re.compile(r"^[A-Za-z\u4e00-\u9fff*][A-Za-z0-9\u4e00-\u9fff*·\- ]{1,19}$")
GENERIC = {"市场", "大盘", "指数", "上证指数", "创业板指数", "板块", "风险", "注意", "逻辑", "买入逻辑",
           "入场条件", "买入条件", "触发条件", "失效条件", "取消条件", "止损条件", "退出计划", "退出条件",
           "卖出条件", "交易方式", "持有周期", "仓位", "计划仓位", "观察", "明日观察", "明日计划", "新开", "新开仓",
           "原计划", "实际操作", "执行回看", "交易", "准备怎么做", "算力", "国产算力", "芯片", "半导体",
           "机器人", "鸿蒙", "银行", "消费", "人工智能", "新能源", "医药", "持仓"}
FIELD_LABELS = {
    "板块": "sector", "买入逻辑": "thesis", "逻辑": "thesis", "交易方式": "setup",
    "入场条件": "entry_trigger", "买入条件": "entry_trigger", "触发条件": "entry_trigger",
    "失效条件": "invalidation", "取消条件": "invalidation", "止损条件": "invalidation",
    "退出计划": "exit_plan", "退出条件": "exit_plan", "卖出条件": "exit_plan",
    "持有周期": "horizon", "计划仓位": "planned_weight_pct", "仓位": "planned_weight_pct",
}
LABEL = re.compile(r"(?:^|[，,；;\s])(" + "|".join(sorted(FIELD_LABELS, key=len, reverse=True)) + r")[：:]\s*")
SOURCE = "Tencent public smartbox"


def _a_code(code):
    if not re.fullmatch(r"\d{6}", code, re.ASCII):
        return ""
    if code.startswith(("600", "601", "603", "605", "688", "689")):
        return "sh" + code
    if code.startswith(("000", "001", "002", "003", "300", "301")):
        return "sz" + code
    if code.startswith(("4", "8", "92")):
        return "bj" + code
    return ""


def _watchlist(watchlist):
    if isinstance(watchlist, dict):
        watchlist = watchlist.get("items", [])
    if not isinstance(watchlist, (list, tuple)):
        return {}, {}
    names, codes = {}, {}
    for item in watchlist:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        symbol = str(item.get("symbol") or "").strip().lower()
        symbol = symbol if re.fullmatch(r"(?:sh|sz|bj)\d{6}", symbol, re.ASCII) else _a_code(symbol)
        if not symbol:
            continue
        if isinstance(name, str) and name.strip():
            names.setdefault(name.strip(), set()).add(symbol)
            codes[symbol] = name.strip()
    return names, codes


def _identity(head, names, codes):
    head = head.strip()
    if head.startswith("**") and head.endswith("**"):
        head = head[2:-2].strip()
    if head in GENERIC:
        return None
    if re.match(r"(?:日期|时间|编号|记录日期|年度|月份)\s*\d", head):
        return None
    explicit = EXPLICIT_CODE.findall(head)
    if len(explicit) > 1:
        return None
    symbol = explicit[0].lower() if explicit else ""
    name = EXPLICIT_CODE.sub("", head)
    # A bare six-digit identifier is accepted only in a stock-label position,
    # not from a sentence, date or price. Common A-share code ranges add a check.
    bare = re.fullmatch(r"(?:股票代码|证券代码|代码)?\s*(\d{6})", name.strip())
    bracket = re.search(r"[（(]\s*(\d{6})\s*[）)]", name)
    if not symbol and (bare or bracket):
        code = (bare or bracket).group(1)
        symbol = _a_code(code)
        if not symbol:
            return None
        name = "" if bare else name[:bracket.start()] + name[bracket.end():]
    name = name.strip(" （）()[]【】\t")
    if name.startswith(("代码", "股票代码", "证券代码")):
        name = ""
    if name and (name in GENERIC or not STOCK_NAME.fullmatch(name)):
        return None
    if not name and not symbol:
        return None
    if not symbol and name in names and len(names[name]) == 1:
        symbol = next(iter(names[name]))
    if not name and symbol in codes:
        name = codes[symbol]
    return name, symbol


def _candidate(name, symbol, body, source_quote, start, end):
    result = {"name": name, "symbol": symbol, "sector": "", "thesis": "", "setup": "",
              "entry_trigger": "", "invalidation": "", "exit_plan": "", "horizon": "",
              "planned_weight_pct": None, "entry_met": None, "invalidation_met": None,
              "observation_time": "", "observation_note": "", "plan_text": body,
              "source_quote": source_quote, "source_span": {"start": start, "end": end},
              "needs_confirmation": True}
    matches = list(LABEL.finditer(body))
    for index, match in enumerate(matches):
        value = body[match.end():matches[index+1].start() if index+1 < len(matches) else len(body)].strip(" ，,；;。")
        field = FIELD_LABELS[match.group(1)]
        if field == "planned_weight_pct":
            percent = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[%％]", value)
            if percent and 0 < float(percent.group(1)) <= 100:
                result[field] = float(percent.group(1))
        elif value:
            result[field] = value
    return result


def _identities(head, names, codes):
    """A grouped label is a draft for each name, never an inferred code."""
    labels = re.split(r"[、，,]", head)
    items = [_identity(label, names, codes) for label in labels]
    return items if items and all(items) else []


def _logical_lines(text, names, codes):
    """Join an empty stock label to its indented body without rewriting text."""
    lines = list(re.finditer(r"[^\r\n]+", text))
    index = 0
    while index < len(lines):
        line = lines[index]
        start, end = line.span()
        raw = line.group()
        label = PREFIX.sub("", raw, count=1)
        parts = re.split(r"[：:]", label, maxsplit=1)
        if (not HEADING.match(raw) and len(parts) == 2 and not parts[1].strip()
                and _identities(parts[0], names, codes)):
            indent = len(raw) - len(raw.lstrip())
            following = index + 1
            while following < len(lines):
                next_raw = lines[following].group()
                if not next_raw.strip():
                    following += 1
                    continue
                next_indent = len(next_raw) - len(next_raw.lstrip())
                if next_indent <= indent or HEADING.match(next_raw):
                    break
                end = lines[following].end()
                following += 1
            if following > index + 1:
                index = following - 1
        yield start, end, text[start:end]
        index += 1


def extract_plan(text, watchlist=None):
    """Extract only explicitly marked future/new-entry sections as review drafts.

    source_span uses Python character offsets, with an exclusive end. Unknown
    codes and structured fields remain empty; plan_text keeps the original plan.
    """
    if not isinstance(text, str):
        raise ValueError("复盘文本须为文字")
    if len(text) > 150000:
        raise ValueError("单次文本最多 150000 字")
    names, codes = _watchlist(watchlist)
    candidates, observations, warnings = [], [], []
    active = False
    saw_future = False
    identities = set()
    for line_start, line_end, line_text in _logical_lines(text, names, codes):
        if not line_text.strip():
            continue
        heading = HEADING.match(line_text)
        if heading:
            active = re.fullmatch(FUTURE, heading.group("title")) is not None
            saw_future = saw_future or active
            line_start += heading.end()
            if not active:
                observations.append(line_text.strip())
                continue
        if not active:
            observations.append(text[line_start:line_end].strip())
            continue
        # Also allow "明日计划：新开：股票名：..." on one line.
        nested = HEADING.match(text[line_start:line_end])
        while nested:
            if re.fullmatch(FUTURE, nested.group("title")) is None:
                observations.append(text[line_start:line_end].strip())
                active = False
                break
            line_start += nested.end()
            nested = HEADING.match(text[line_start:line_end])
        if not active:
            continue
        # A semicolon starts a new draft only before another stock-label colon;
        # it does not break an ordinary conditional clause or explicit field.
        content = text[line_start:line_end]
        boundaries = [0]
        for divider in re.finditer(r"[；;]", content):
            following = content[divider.end():].lstrip()
            following = PREFIX.sub("", following, count=1)
            next_parts = re.split(r"[：:]", following, maxsplit=1)
            if (len(next_parts) == 2 and _identities(next_parts[0], names, codes)
                    and next_parts[0] not in FIELD_LABELS):
                boundaries.append(divider.end())
        boundaries.append(len(content) + 1)
        for left, right in zip(boundaries, boundaries[1:]):
            start, end = line_start + left, min(line_start + right - 1, line_end)
            segment = text[start:end]
            prefix = PREFIX.match(segment)
            start += prefix.end()
            while end > start and text[end-1].isspace():
                end -= 1
            segment = text[start:end]
            if not segment.strip():
                continue
            parts = re.split(r"[：:]", segment, maxsplit=1)
            found, body = [], ""
            if len(parts) == 2:
                found = _identities(parts[0], names, codes)
                body = parts[1].strip()
            else:
                # Without a colon, only a unique, known watchlist name at the
                # start can identify the stock. No arbitrary name guessing.
                for known in sorted(names, key=len, reverse=True):
                    if segment.startswith(known) and len(names[known]) == 1:
                        rest = segment[len(known):]
                        if rest and rest[0] in " ，,：:（(":
                            found = [(known, next(iter(names[known])))]
                            body = rest.strip(" ，,：:")
                            break
            past = bool(re.search(r"(?:今天|今日|昨天|昨日).{0,12}(?:买入|卖出|清仓|加仓|减仓|操作)", body))
            future_in_body = bool(re.search(r"次日|明日|明天|后续|新开|计划(?:买入|开仓)", body))
            selling = bool(re.match(r"(?:(?:明日|明天|后续|计划|准备)\s*)?(?:逢高|择机)?(?:卖出|清仓|减仓|卖掉|止盈)", body))
            if not found or not body or (past and not future_in_body) or selling:
                observations.append(segment)
                continue
            for name, symbol in found:
                key = symbol or name
                if key in identities:
                    observations.append(segment)
                    warnings.append(f"{name or symbol} 存在多段计划，已保留首条，其余原句留在观察记录，请人工合并。")
                    continue
                identities.add(key)
                candidates.append(_candidate(name, symbol, body, segment, start, end))
                if not symbol:
                    warnings.append(f"“{name}”尚未确定股票代码，请用名称查询或手工补充后再保存。")
                if len(found) > 1:
                    warnings.append("同一原句列出多个名称，已分别保留原句；共享条件需逐只确认，未推断个股优先顺序。")
                if len(candidates) >= 50:
                    break
            if len(candidates) >= 50:
                warnings.append("已达到 50 个草稿上限，请分段整理剩余文本。")
                break
        if len(candidates) >= 50:
            break
    if not text.strip():
        warnings.append("没有可整理的复盘文本。")
    elif not saw_future:
        warnings.append("未找到明确的明日计划/新开仓段落，历史操作仅保留为观察，不自动生成新开候选。")
    elif not candidates:
        warnings.append("找到未来计划段落，但未识别到明确的“股票名或代码：计划原句”，请手工补充或调整格式。")
    warnings.append("仅按文本标签和格式确定性整理，未验证观点、行情或股票身份；所有草稿须由你确认，未填写的条件保持未知。")
    return {"candidates": candidates, "observations": [s for s in observations if s],
            "warnings": list(dict.fromkeys(warnings)), "mode": "文本整理"}


def _parse_smartbox(raw):
    match = re.fullmatch(r'\s*v_hint\s*=\s*("(?:[^"\\]|\\.)*")\s*;?\s*', raw)
    if not match:
        raise ValueError("股票搜索响应格式异常")
    decoded = json.loads(match.group(1))
    results, seen = [], set()
    for record in decoded.split("^"):
        fields = record.split("~")
        if len(fields) < 5 or fields[4] != "GP-A" or fields[0] not in ("sh", "sz", "bj"):
            continue
        symbol = fields[0] + fields[1]
        if not re.fullmatch(r"(?:sh|sz|bj)\d{6}", symbol, re.ASCII) or not fields[2].strip() or symbol in seen:
            continue
        seen.add(symbol)
        results.append({"symbol": symbol, "name": fields[2].strip(), "type": "A股", "source": SOURCE})
    return results[:20]


def _lookup(query):
    url = "https://smartbox.gtimg.cn/s3/?" + urllib.parse.urlencode({"v": "2", "q": query, "t": "all"})
    request = urllib.request.Request(url, headers={"User-Agent": "StockReview/0.1"})
    with urllib.request.urlopen(request, timeout=5) as response:
        if response.status != 200:
            raise ValueError("股票搜索服务不可用")
        raw = response.read(100001)
        if len(raw) > 100000:
            raise ValueError("股票搜索响应过大")
        return _parse_smartbox(raw.decode("utf-8"))


_search_cache = {}
_search_lock = threading.Lock()
_last_lookup = float("-inf")


def search_symbols(query):
    """Search a short public name/code only; errors return an explicit empty list."""
    global _last_lookup
    result = {"items": [], "error": None, "source": SOURCE, "cached": False}
    if not isinstance(query, str):
        result["error"] = "请只输入股票名称或代码"
        return result
    query = query.strip()
    if not query:
        return result
    if (len(query) > 20 or not re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff*· .()（）-]+", query)
            or re.search(r"复盘|计划|买入|卖出|止损|仓位|明天|明日|今天|今日|昨天|昨日|如果|我[买卖的想]|收益|本金", query)):
        result["error"] = "搜索只接受股票名称或代码，请勿提交复盘、交易计划或私人信息"
        return result
    with _search_lock:
        tick = time.monotonic()
        entry = _search_cache.get(query)
        if entry and tick-entry[0] < (5 if entry[1]["error"] else 300):
            cached = copy.deepcopy(entry[1])
            cached["cached"] = True
            return cached
        if tick-_last_lookup < 0.4:
            result["error"] = "搜索过于频繁，请稍后重试"
            return result
        _last_lookup = tick
        try:
            result["items"] = _lookup(query)
        except (urllib.error.URLError, OSError, ValueError, UnicodeError, TypeError):
            result["error"] = "股票名称查询暂不可用，请稍后重试或手工填写代码"
        result["received_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if len(_search_cache) >= 128:
            _search_cache.pop(next(iter(_search_cache)))
        _search_cache[query] = (tick, copy.deepcopy(result))
        return result
