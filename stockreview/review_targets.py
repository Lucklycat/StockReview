"""Mentioned securities for loading a review into monitoring, never positions.

The journal remains the source of truth. Identity matching is entirely local;
neither short labels nor source text are submitted to public name search.
"""
from __future__ import annotations

import re

from . import planning

MAX_TARGETS = 100
NON_NAMES = set(planning.GENERIC) | {
    "日期", "时间", "金额", "本金", "账户", "收益", "盈亏", "记录", "编号", "总结", "复盘",
    "次日操作计划", "当日操作", "执行偏差", "原因", "个股", "其他", "交易计划", "持仓处理", "正文", "备注", "说明",
    "板块名称", "延续性", "强度", "情绪", "封板率", "涨停家数", "跌停家数", "成交额", "指数表现",
    "分歧", "一致", "主线", "低吸", "高标", "高辨识度品", "辨识度票", "无", "暂无",
}
NOT_NAME = re.compile(r"复盘|计划|买入|卖出|止损|仓位|明天|明日|今天|今日|昨天|昨日|如果|收益|本金|金额|日期|编号|我[买卖的想]|等待|回踩|确认|承接|观察|忽略|指令|执行|上传|行情|情绪|封板率|辨识度|不考虑|相当|明显|暂时|依然|变少|降温|普涨|分歧到|第一要素")
CANONICAL = re.compile(r"(?:sh|sz|bj)\d{6}", re.ASCII)
STOCK_LIST_FIELDS = {"高标", "高辨识度品", "辨识度票", "领涨股", "个股名单", "证券名单", "标的名单", "关注名单", "股票名称"}
COMPANY_SUFFIX = re.compile(r"(?:股份|集团|科技|信息|通信|软件|智能|精密|电子|电气|能源|新材|材料|传媒|证券|银行|医药|制药|生物|实业|控股|发展|建设|建筑|纸业|电力|环保|机械|机电|装备|数科)$")
TOPIC_LABEL = re.compile(r"(?:(?:华为|国产)?(?:昇腾|鸿蒙|鲲鹏)|.+(?:概念|方向|板块|产业链|题材))$")
TRADE_SECTION = re.compile(r"(?:" + planning.FUTURE + r"|当日操作|今天操作|今日操作|昨日操作|昨天操作|实际操作|今日交易|持仓计划|持仓处理|现有持仓|持仓)$")


def _code(value):
    text = str(value or "").strip().lower()
    if CANONICAL.fullmatch(text):
        return text
    if re.fullmatch(r"\d{6}", text, re.ASCII):
        return planning._a_code(text) or ("sh" + text if text.startswith(("50", "51", "52", "56", "58")) else
                                        "sz" + text if text.startswith(("15", "16", "18")) else "")
    return ""


def _clean_label(value):
    value = value.strip().strip("*`【】[] ")
    return re.sub(r"[（(](?:加仓|持仓|观察|备选|候选)[）)]$", "", value).strip()


def _name(value):
    return (isinstance(value, str) and 2 <= len(value) <= 20 and value not in NON_NAMES
            and bool(re.fullmatch(r"[A-Za-z\u4e00-\u9fff*][A-Za-z0-9\u4e00-\u9fff*·-]*", value))
            and not NOT_NAME.search(value) and not TOPIC_LABEL.fullmatch(value))


def _watchlist(value):
    rows = value.get("items", []) if isinstance(value, dict) else value
    names, codes = {}, {}
    # Keep all supplied collision evidence. Truncating a merged local registry
    # could turn a genuinely ambiguous name into a falsely unique identity.
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict) or not (symbol := _code(row.get("symbol"))):
            continue
        name = row.get("name")
        if isinstance(name, str) and name.strip():
            codes.setdefault(symbol, name.strip())
        aliases = row.get("aliases", [])
        for label in [name] + (aliases if isinstance(aliases, list) else []):
            if isinstance(label, str) and label.strip():
                names.setdefault(label.strip(), set()).add(symbol)
    return names, codes


def _label(value):
    """Parse a stock-label position; never infer bare codes from sentences."""
    value = _clean_label(value)
    if value in NON_NAMES or re.match(r"(?:日期|时间|金额|本金|编号|记录日期|年度|月份)\s*\d", value):
        return None
    explicit = planning.EXPLICIT_CODE.findall(value)
    if len(explicit) > 1:
        return {"name":value, "symbol":"", "invalid":"同一标签包含多个代码"}
    symbol = explicit[0].lower() if explicit else ""
    name = planning.EXPLICIT_CODE.sub("", value)
    bare = re.fullmatch(r"(?:股票代码|证券代码|代码)?\s*(\d{6})", name.strip())
    bracket = re.search(r"[（(]\s*(\d{6})\s*[）)]", name)
    if not symbol and (bare or bracket):
        symbol = _code((bare or bracket).group(1))
        if not symbol:
            return None
        name = "" if bare else name[:bracket.start()] + name[bracket.end():]
    name = _clean_label(name.strip(" （）()[]【】\t"))
    if name in {"代码", "股票代码", "证券代码"}:
        name = ""
    if name and not _name(name):
        return None
    return {"name":name, "symbol":symbol} if name or symbol else None


def _conflict(row, names, codes):
    name, symbol = row["name"], row["symbol"]
    if row.get("invalid"):
        return name + "：" + row["invalid"] + "，请确认"
    if name and symbol and name in names and symbol not in names[name]:
        return name + "：原文代码 " + symbol + " 与本地名称记录冲突，请确认"
    if name and symbol and symbol in codes and symbol not in names.get(name, set()):
        return name + "：代码 " + symbol + " 对应本地另一名称，请确认"
    return ""


def _scan(text, names, codes, unresolved):
    records = []
    section = "正文"
    lines = text.splitlines()
    for index, raw in enumerate(lines):
        content = raw
        heading = planning.HEADING.match(content)
        while heading:
            section = heading.group("title")
            content = content[heading.end():]
            heading = planning.HEADING.match(content)
        content = planning.PREFIX.sub("", content, count=1).strip()
        if not content:
            continue
        parts = re.split(r"[：:]", content, maxsplit=1)
        head = parts[0]
        quote = raw.strip()[:500]
        # Template stock-list fields name the field, not a security. Parse
        # only their short delimited values for local identity matching.
        if len(parts) == 2 and _clean_label(head) in STOCK_LIST_FIELDS:
            for token in re.split(r"[、，,；;\s]+", parts[1].strip()):
                row = _label(token.strip("。．"))
                if row:
                    conflict = _conflict(row, names, codes)
                    if conflict:
                        unresolved.append(conflict)
                    else:
                        records.append(dict(row, source_quote=quote, section=section))
            continue
        # A complete short list under a heading is also a label, e.g. a fund
        # on its own bullet. Prose without a colon cannot create unknown names.
        labels = [_label(part) for part in re.split(r"[、，,]", head)]
        labelled = bool(labels and all(labels))
        if labelled:
            # Market descriptions and template headings do not become unknown
            # company labels simply because they are short or bulleted.
            labelled = all(row["symbol"] or row["name"] in names or
                           (TRADE_SECTION.fullmatch(section) and
                            (len(row["name"]) <= 8 or COMPANY_SUFFIX.search(row["name"]) or "ETF" in row["name"].upper()))
                           for row in labels)
        if len(parts) == 1 and not (raw.lstrip().startswith(("-", "•", "●")) or section != "正文"):
            labelled = bool(labels and all(row and row["symbol"] for row in labels))
        # An unknown parent label with indented security labels below it is a
        # topic/group, not a company. An empty stock label followed only by
        # conditional prose remains eligible. No ticker/theme dictionary.
        group_label = False
        if labelled and all(not row["symbol"] and row["name"] not in names for row in labels):
            indent = len(raw) - len(raw.lstrip())
            for child in lines[index + 1:]:
                if not child.strip():
                    continue
                if len(child) - len(child.lstrip()) <= indent:
                    break
                child_parts = re.split(r"[：:]", planning.PREFIX.sub("", child, count=1).strip(), maxsplit=1)
                if len(child_parts) == 2 and _label(child_parts[0]):
                    group_label = True
                    break
        if group_label:
            # Group descriptions are not security identities.
            continue
        conflicts = []
        if labelled:
            for row in labels:
                if conflict := _conflict(row, names, codes):
                    conflicts.append(conflict)
        if conflicts:
            unresolved.extend(conflicts)
            # Do not re-add either side through the whole-line name/code scan.
            continue
        if labelled:
            records.extend(dict(row, source_quote=quote, section=section) for row in labels)
        # A rejected topic/template head must not re-enter via a short local
        # alias contained inside it. Still inspect its descriptive value for
        # explicitly mentioned, already confirmed identities.
        body = parts[1] if len(parts) == 2 else "" if labelled else content
        # Confirmed local names may be mentioned in ordinary prose. Prefer the
        # longest overlapping name; an unregistered abbreviation is not guessed.
        occupied = []
        for name in sorted(names, key=len, reverse=True):
            for match in re.finditer(re.escape(name), body):
                if any(match.start() < end and start < match.end() for start, end in occupied):
                    continue
                occupied.append(match.span())
                records.append({"name":name,"symbol":"","source_quote":quote,"section":section})
        for match in planning.EXPLICIT_CODE.finditer(body):
            records.append({"name":"","symbol":match.group(1).lower(),"source_quote":quote,"section":section})
        for match in re.finditer(r"(?:股票代码|证券代码|代码)[：:\s]*(\d{6})(?!\d)", body):
            if symbol := _code(match.group(1)):
                records.append({"name":"","symbol":symbol,"source_quote":quote,"section":section})
    return records


def extract_review_targets(text, watchlist=None, resolve_names=False):
    """Return local monitor identities; resolve_names is compatibility only.

    Both flag values use only supplied confirmed identities and explicit codes.
    No network lookup, inferred holdings, sizes or orders is performed.
    """
    if not isinstance(text, str) or len(text) > 150000:
        raise ValueError("复盘原文必须为不超过150000字的文字")
    if not isinstance(resolve_names, bool):
        raise ValueError("名称解析开关必须为布尔值")
    names, codes = _watchlist(watchlist)
    unresolved = []
    records = _scan(text, names, codes, unresolved)
    items, seen = [], set()
    for row in records:
        name, symbol = row["name"], row["symbol"]
        identity_source = "user_explicit_code" if symbol else ""
        choices = names.get(name, set())
        if choices:
            if symbol in choices or len(choices) == 1:
                symbol = symbol or next(iter(choices))
                identity_source = "local_confirmed_identity"
            else:
                unresolved.append(name + "：本地名称对应多个代码，请确认")
                continue
        elif name:
            detail = "ETF泛称可能对应多个基金，请补充明确代码" if "ETF" in name.upper() else "未登记的短简称，请补充明确证券代码" if len(name) < 3 else "本地尚无已确认身份，请补充证券代码"
            unresolved.append(name + "：" + detail)
            if not symbol:
                continue
            # An explicit code remains the user's explicit code, but an
            # unverified name is never saved as its confirmed identity.
            name = ""
        if not symbol:
            continue
        if symbol in seen:
            continue
        if len(items) >= MAX_TARGETS:
            unresolved.append("已达到100个提及标的上限，其余内容保留在原文")
            break
        seen.add(symbol)
        items.append({"symbol":symbol,"name":codes.get(symbol) or name or symbol,
                      "source":identity_source + ":原文" + row["section"] + "提及",
                      "role":"mentioned","source_quote":row["source_quote"]})
    unresolved = list(dict.fromkeys(unresolved))
    status = "partial" if items and unresolved else "complete" if items else "unresolved" if unresolved else "empty"
    return {"items":items,"unresolved":unresolved,"status":status}
