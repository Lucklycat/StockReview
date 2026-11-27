"""Descriptive study arithmetic for user-entered observations, never predictions."""
from __future__ import annotations

import math
import statistics
from datetime import date

STATUSES = {"draft", "frozen", "observing", "archived"}
MAX_OBSERVATIONS = 10000


def _numeric(value, minimum, maximum, label):
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError(f"{label}缺失，不能按 0 处理")
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label}须为数值") from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(f"{label}须在 {minimum} 至 {maximum} 之间")
    return number


def _integer(value, minimum, maximum, label):
    number = _numeric(value, minimum, maximum, label)
    if not number.is_integer():
        raise ValueError(f"{label}须为整数")
    return int(number)


def _definition_errors(study):
    errors = []
    for key, label in (("title", "研究标题"), ("sector", "板块或标的范围"), ("window", "事件窗口"),
                       ("hypothesis", "待验证假设"), ("benchmark", "比较基准")):
        if not isinstance(study.get(key), str) or not study[key].strip():
            errors.append({"field": key, "message": f"请填写{label}"})
        elif len(study[key]) > 5000:
            errors.append({"field": key, "message": f"{label}过长"})
    try:
        _integer(study.get("holding_days"), 1, 3650, "持有天数")
    except ValueError as exc:
        errors.append({"field": "holding_days", "message": str(exc)})
    if not isinstance(study.get("status", "draft"), str) or study.get("status", "draft") not in STATUSES:
        errors.append({"field": "status", "message": "研究状态无效"})
    return errors


def _analyze_row(row, index):
    result = {"index": index, "year": None, "period": "", "sector_return_pct": None,
              "benchmark_return_pct": None, "cost_pct": None, "tradable": None,
              "net_return_pct": None, "excess_pct": None, "included": False,
              "status": "incomplete", "errors": [], "warnings": []}
    if not isinstance(row, dict):
        result["errors"].append("观测记录须为对象")
        return result
    try:
        result["year"] = _integer(row.get("year"), 1900, date.today().year, "年份")
    except ValueError as exc:
        result["errors"].append(str(exc))
    result["period"] = str(row.get("period") or "").strip()[:500]
    if not result["period"]:
        result["errors"].append("观测窗口缺失，无法判断与其他记录是否重叠")
    for key, label, lower, upper in (("sector_return_pct", "板块收益率", -100, 10000),
                                     ("benchmark_return_pct", "基准收益率", -100, 10000),
                                     ("cost_pct", "总交易成本百分比", 0, 100)):
        try:
            result[key] = _numeric(row.get(key), lower, upper, label)
        except ValueError as exc:
            result["errors"].append(str(exc))
    tradable = row.get("tradable")
    if not isinstance(tradable, bool):
        result["errors"].append("须明确该年该窗口是否可交易，不能把缺失当作可交易")
    else:
        result["tradable"] = tradable
    returns = [result["sector_return_pct"], result["benchmark_return_pct"], result["cost_pct"]]
    if all(value is not None for value in returns):
        sector, benchmark, cost = returns
        result["net_return_pct"] = round(sector-cost, 6)
        result["excess_pct"] = round(sector-benchmark-cost, 6)
    if tradable is False:
        result["status"] = "untradable"
        result["warnings"].append("不可交易观测保留为反例，不纳入可实现收益汇总")
    elif not result["errors"]:
        result.update(included=True, status="included")
    return result


def analyze_study(study):
    """Return descriptive, equally weighted year means from complete tradable rows.

    Percentages are percentage points: excess = sector - benchmark - cost.
    Multiple observations in one calendar year remain one year, not independent
    trials. Missing costs/tradability/windows are never assumed to be zero/true.
    """
    if not isinstance(study, dict):
        study = {}
    definition_errors = _definition_errors(study)
    raw = study.get("observations", [])
    if not isinstance(raw, list):
        definition_errors.append({"field": "observations", "message": "观测记录须为列表"})
        raw = []
    if len(raw) > MAX_OBSERVATIONS:
        definition_errors.append({"field": "observations", "message": f"最多支持 {MAX_OBSERVATIONS} 条观测"})
        raw = []
    rows = [_analyze_row(row, index) for index, row in enumerate(raw)]
    seen = set()
    for row in rows:
        key = (row["year"], row["period"])
        if row["included"] and key in seen:
            row.update(included=False, status="duplicate")
            row["warnings"].append("同一年同一窗口重复，保留记录但不重复计入")
        elif row["included"]:
            seen.add(key)
    included = [row for row in rows if row["included"]]
    grouped = {}
    for row in included:
        grouped.setdefault(row["year"], []).append(row["excess_pct"])
    year_results = [{"year": year, "observations": len(values),
                     "mean_excess_pct": round(statistics.mean(values), 6)}
                    for year, values in sorted(grouped.items())]
    yearly = [row["mean_excess_pct"] for row in year_results]
    limitations = [
        "这是对手工观测的描述性核算，不是预测概率，不构成已验证的规律或投资建议。",
        "请先固定事件定义、标的范围、入场与退出时点、持有窗口、基准、复权口径和成本，再收集各年样本；事后改窗口会产生选择偏差。",
        "请完整记录失败年份、无行情和不可交易年份（停牌、涨跌停无法成交等），不要只收集成功案例。",
        "同年多次观测按年度聚合后等权汇总；同年及跨年重叠窗口、相同主题和行情环境仍可能相关，年份数不等于已证明独立的样本数。",
        "超额收益 = 板块收益率 − 同窗口基准收益率 − 总交易成本（百分点）；未模拟逐笔成交、滑点、复利或资金占用。成本须由你明确填写，0 也须显式填写。",
        "不同年度均值仅供比较，不可当作一个可直接交易的组合收益；不复权行情跨除权除息日需另行核对。",
    ]
    if len(yearly) < 5:
        limitations.append(f"目前仅 {len(yearly)} 个可用年份，样本不足。5 年只是界面提醒阈值，达到后仍不能认定有统计显著性或预测优势。")
    else:
        limitations.append(f"目前有 {len(yearly)} 个可用年份；尚未做样本独立性、统计功效、多重比较或样本外检验，不能据此认定样本充分。")
    if definition_errors:
        limitations.append("研究定义尚未完整固定，当前算术结果只能作为草稿。")
    if any(len(values) > 1 for values in grouped.values()):
        limitations.append("存在同年多个窗口，已避免把它们计作多个独立年份；请人工检查窗口重叠。")
    errors = list(definition_errors)
    for row in rows:
        errors.extend({"field": f"observations[{row['index']}]", "message": message} for message in row["errors"])
    return {
        "count": len(included), "total_observations": len(rows), "independent_years": len(yearly),
        "independent_years_note": "按不同日历年计数，尚未验证统计独立性",
        "positive_excess": sum(row["excess_pct"] > 0 for row in included),
        "positive_years": sum(value > 0 for value in yearly),
        "mean_excess_pct": round(statistics.mean(yearly), 6) if yearly else None,
        "median_excess_pct": round(statistics.median(yearly), 6) if yearly else None,
        "aggregation": "同年观测先取均值，再对年度均值等权汇总",
        "sample_insufficient": len(yearly) < 5, "predictive_edge_established": False,
        "status": "incomplete" if errors else ("insufficient" if len(yearly) < 5 else "descriptive_only"),
        "definition_ready": not definition_errors, "errors": errors,
        "rows": rows, "observations": rows, "year_results": year_results,
        "excluded_count": len(rows)-len(included),
        "untradable_count": sum(row["tradable"] is False for row in rows), "limitations": limitations,
    }


def validate_study(study):
    """Structural/field validation for callers; drafts may persist its errors."""
    analysis = analyze_study(study)
    return {"valid": not analysis["errors"], "errors": analysis["errors"],
            "warnings": analysis["limitations"]}
