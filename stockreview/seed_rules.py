"""Curated, explicitly unvalidated scaffolding linked to verifiable corpus text.

These cards describe review questions, not buy/sell signals. A text quotation is
evidence that an author wrote something, not evidence of a profitable strategy.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import storage
from .config import DATA_DIR

FRAMEWORK_VERSION = "2026.11.27.1"
COMMON_LIMITS = "候选经验，未验证统计优势；原文观点、自述盈亏和相关性均不等于因果或未来收益保证。具体价位、比例、月份、行情阈值不得直接外推。"

# Generic retrieval hints are distributable. Personal source dates, titles and
# verbatim quotations live only in the ignored local data directory.
FALLBACK_HINTS = {
    "follow_plan": ["计划", "卖"], "prior_plan": ["明天", "卖"],
    "missed_plan": ["计划", "回撤"], "prior_reduce": ["如果", "仓位"],
    "sell_detail": ["卖", "策略"], "sticky": ["跌破", "走"],
    "rush": ["着急", "买"], "force_entry": ["上车", "买"],
    "abandon": ["放弃", "买"], "change_plan": ["计划", "追"],
    "gap_limit": ["高开", "如果"], "hot_gap": ["高开", "接盘"],
    "supermarket": ["持仓", "风险"], "spread_fomo": ["分仓", "踏空"],
    "mode_swing": ["模式", "短线"], "break_rule": ["跌破", "走人"],
    "close_app": ["等待", "决策"], "repriced": ["抢", "高开"],
    "changed_failed": ["打板", "失败"], "first_divergence": ["第一次", "分歧"],
    "regime_change": ["变化", "市场"], "liquidity": ["跌停", "流动性"],
    "volume_failure": ["量", "回落"], "calendar": ["交易日", "假期"],
    "month_loss": ["月底", "错误"], "revenge": ["回本", "亏损"],
    "subjective": ["主观", "操作"], "horizon": ["基本面", "长期"],
    "cannot_answer": ["不知道", "卖"], "short_long": ["长线", "短线"],
    "iterate": ["实践", "总结"], "outcome_bias": ["赚钱", "亏钱"],
}


def _load_reference_specs(db_path=None):
    directory = Path(db_path).resolve().parent if db_path else Path(DATA_DIR)
    path = directory / "seed-evidence-locators.json"
    if not path.exists():
        return {}, False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        specs = value["references"]
        if not isinstance(specs, dict):
            raise ValueError("references 必须是对象")
        for spec in specs.values():
            if not isinstance(spec, dict) or not isinstance(spec.get("quote"), str) or not spec["quote"]:
                raise ValueError("每个定位规格必须包含非空 quote")
        return specs, True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Never silently replace existing precise evidence with generic hints
        # when a private locator file is corrupt or unreadable.
        raise ValueError("本地经验定位文件无法读取；保留现有证据，请检查 data/seed-evidence-locators.json") from exc


def _card(key, title, level, theme, description, conditions, invalidations, actions,
          support, counter, keywords, regimes=(), setups=()):
    return {"id": "seed-" + key, "title": title, "level": level, "theme": theme,
            "status": "candidate", "description": description, "conditions": conditions,
            "invalidations": invalidations, "actions": actions, "limitations": COMMON_LIMITS,
            "evidence": [], "review_note": "尚待结合自身交割记录、反例和当前市场条件人工复核。",
            "pattern_key": key, "keywords": keywords, "regimes": list(regimes), "setups": list(setups),
            "seed_managed": True, "framework_version": FRAMEWORK_VERSION,
            "evidence_status": "awaiting_import", "evidence_refs": {"support": support, "counter": counter},
            "evidence_role_note": "support 为支持该审查思路的原文；counter 为失败、局限或竞争解释的案例，均非收益验证。",
            "conflict_policy": "保留作者与适用条件；冲突不按名气投票，不自动改成一条确定结论。"}


def templates():
    """Six principles and ten scenario cards; all are candidates."""
    return [
        _card("plan_integrity", "先写计划，变更时留下新信息", "道", "计划与执行",
              "把原始计划、盘中观察与计划修改分别记录，才能判断改变是否有依据。",
              ["已有可追溯的原始计划", "存在盘中改变的冲动或新增信息"],
              ["市场前提已经改变时，原计划也需要重新审核"],
              ["记录原计划、改变触发点和新增证据", "分别评价计划合理性与执行一致性"],
              ["prior_plan", "follow_plan"], ["missed_plan", "change_plan"], ["计划", "预案", "执行", "改计划"]),
        _card("process_outcome", "过程质量与单笔盈亏分开评价", "道", "复盘与验证",
              "卖飞不自动等于卖错，盈利也不自动证明决策正确；保留结果但不让结果替代事前条件。",
              ["能够恢复当时可得的信息", "计划、执行和结果分别有记录"],
              ["无法恢复事前条件时，只能保留待核实结论"],
              ["分别填写按计划与否、结果、可能反例", "复盘正常样本与未交易样本，避免只看大赚大亏"],
              ["follow_plan"], ["outcome_bias"], ["卖飞", "盈利", "亏损", "按计划", "收益"]),
        _card("emotion_boundary", "情绪可以记录，不能替代开仓条件", "道", "情绪与冲动",
              "踏空、急于回本或看别人上涨，是需要复核的状态信号，不是买入理由。",
              ["自述踏空、着急、疲惫或回本冲动", "实际买入理由弱于原先条件"],
              ["心情平稳也不意味着候选交易合格"],
              ["回到候选交易的条件清单", "条件不能说清时先观察，并记录恢复审核所需信息"],
              ["abandon", "close_app"], ["rush", "force_entry"], ["踏空", "着急", "追高", "回本", "冲动"]),
        _card("conditional_knowledge", "经验必须带适用环境和失效边界", "道", "市场与周期",
              "同名题材、相似K线或相同日历位置不够；检查流动性、情绪阶段、催化与制度。",
              ["准备从历史案例迁移一个判断", "已描述当前环境"],
              ["交易制度、资金结构、题材阶段或催化计价发生实质变化"],
              ["列出相似点、不同点与反例", "保留不适用结论，不强行匹配历史"],
              ["regime_change", "first_divergence"], ["calendar"], ["环境", "周期", "相似", "制度", "历史"]),
        _card("horizon_identity", "持有期限与交易逻辑保持一致", "道", "期限与模式一致",
              "长期叙事不能自动为短线失效背书；不同期限需要不同证据与退出条件。",
              ["计划中已声明交易期限", "持有理由或策略正在改变"],
              ["把短线被套临时改称长期持有且没有新的验证"],
              ["记录所采用的期限和相应失效条件", "变更策略单独留痕"],
              ["short_long", "horizon"], ["mode_swing", "cannot_answer"], ["长线", "短线", "模式", "持有", "基本面"]),
        _card("evidence_humility", "承认未知，用新增证据修订经验", "道", "复盘与验证",
              "作者坦承不知道的环节与失败案例同样有价值；候选经验需要持续检验而非权威背书。",
              ["证据不完整或不同作者结论冲突"],
              ["只有自述收益、少量极端案例或事后解释"],
              ["标记证据强弱与待核实项", "规则保留版本与修改理由"],
              ["iterate", "cannot_answer"], ["outcome_bias", "changed_failed"], ["验证", "反例", "证据", "总结", "冲突"]),
        _card("repriced_entry", "利好被竞价抢跑：原买点是否仍存在", "法", "预期与催化",
              "看好方向与买点成立是两件事；信息扩散和高开可能改变原计划的成本与空间。",
              ["存在明确催化或周末发酵", "盘前价格相对原计划出现明显变化"],
              ["原先依赖低位或恐慌筹码的前提消失"],
              ["重新检查买点、失效位置与风险预算", "原买点失效则等待新条件，不机械追入"],
              ["repriced", "gap_limit"], ["changed_failed", "change_plan"], ["高开", "竞价", "抢跑", "发酵", "低吸"], setups=["利好高开", "低吸"]),
        _card("emotional_entry", "错过后临时开仓：是否在缓解踏空感", "术", "情绪与冲动",
              "审查临时新增交易是否有独立逻辑与触发条件，而非因为其他股票正在涨。",
              ["候选不在原计划", "同时出现着急、踏空或抢着上车的表述"],
              ["新增信息充分且新计划条件明确时，不能仅因临时出现就判错"],
              ["写出新增信息与可观察触发条件", "缺少依据时保留观察而不标记符合开仓条件"],
              ["abandon"], ["rush", "force_entry"], ["踏空", "着急", "上车", "冲动", "临时"]),
        _card("exit_plan", "看好叙事与退出信号冲突", "术", "退出与失效",
              "把主观看好与原计划失效拆开，不用找机会、再等等替代可核查的退出安排。",
              ["已有持仓", "止损、逻辑失效或退出条件接近触发"],
              ["事后上涨不能自动推翻当时执行合理的退出"],
              ["写明观察时点、触发条件和动作", "条件是否触发由记录或数据确认，不从文章自动臆测"],
              ["sell_detail", "follow_plan"], ["sticky", "subjective"], ["卖出", "退出", "不及预期", "破位", "粘票", "卖飞"]),
        _card("regime_mismatch", "第一次分歧与连续退潮分别处理", "法", "市场与周期",
              "冰点并非固定的买入信号；反弹假设要结合此前赚钱效应、退潮程度和流动性。",
              ["计划参与反包、抄底或分歧修复"],
              ["连续退潮、龙头普遍放量或流动性受损等情形改变原假设"],
              ["写明属于首次分歧还是连续退潮及证据", "找不同环境下的失败案例对照"],
              ["first_divergence", "regime_change"], ["month_loss"], ["冰点", "退潮", "分歧", "反包", "抄底"], regimes=["分歧", "退潮", "修复"]),
        _card("liquidity", "反弹判断需要市场承接证据", "法", "市场与周期",
              "把指数反弹、跌停扩散和量能分开检查；历史绝对数量只保留为当时观察。",
              ["拟根据反弹预期参与市场", "有当时量能、市场宽度与承接记录"],
              ["只有指数上涨而其他必要确认缺失", "使用历史阈值却未校准股票数量与制度变化"],
              ["记录观察指标、时间和来源", "确认不足时输出等待，不能把缺数据解释为看空"],
              ["volume_failure"], ["liquidity"], ["量能", "流动性", "缩量", "跌停", "反弹"], regimes=["修复", "震荡"]),
        _card("seasonality", "季节与事件窗口先作为研究假设", "法", "季节与事件窗口",
              "月底、节假日、年报等说法来自特定制度与样本，必须与题材、资金和事件区分。",
              ["根据月份、周几或节假日提出交易倾向"],
              ["缺少跨年样本、基准、成本或样本外观察", "期间发行、披露或交易制度改变"],
              ["冻结假设与观察窗口后再记录结果", "未验证前仅用于研究提醒，不输出季节胜率或开仓信号"],
              ["regime_change"], ["calendar", "month_loss"], ["月份", "月底", "月头", "季节", "节前", "年报"]),
        _card("plan_change", "盘中变更：新事实还是新的叙事", "术", "计划与执行",
              "允许有证据地改变计划，但保留改变前后的输入；修改不是自动违规，坚持也不是自动正确。",
              ["执行与原计划不同", "用户记录了盘中新信息"],
              ["仅因上涨、亏损或他人观点而替换原标准"],
              ["保存变更时间、证据与新失效条件", "交易后分别回顾变更质量与执行"],
              ["repriced"], ["change_plan", "missed_plan"], ["改计划", "新信息", "盘中", "预案", "执行"]),
        _card("catalyst_vs_confirmation", "题材理由不能替代个股确认", "法", "题材与个股地位",
              "板块逻辑、个股地位、价格位置与实际触发条件分别审核，不因故事成立就默认买点成立。",
              ["候选有题材或催化理由", "尚需核查个股位置与触发条件"],
              ["价格已透支原先空间", "逻辑关联不足或失效条件无法表述"],
              ["分开记录板块判断和个股入场判断", "标明等待哪些个股证据"],
              ["gap_limit", "hot_gap"], ["force_entry", "subjective"], ["题材", "板块", "催化", "辨识度", "跟风", "买点"]),
        _card("concentration", "多开几笔之前先核查总风险与动机", "术", "仓位与风险边界",
              "不把持仓多直接判为错误，也不把分散当成缓解踏空的万能办法；核查用户预算与共同风险。",
              ["新增多笔候选或多个同题材持仓", "用户已经给出自己的风险边界"],
              ["总风险、资金安排或用户边界未知时，不能判定可开仓"],
              ["汇总现有与拟新增敞口", "明确每笔理由及相同题材的集中风险"],
              ["supermarket"], ["spread_fomo"], ["仓位", "开超市", "雨露均沾", "分仓", "集中"]),
        _card("repeated_error", "反复发誓之后，增加可检查的防错步骤", "术", "复盘与验证",
              "重复教训不能仅靠加强语气；把触发场景接到盘前或下单前的一项检查。",
              ["同类行为在多次复盘中出现"],
              ["没有分母、计划和结果记录时，不能断言发生率改善"],
              ["只选择一项可观测检查并记录是否执行", "周期复核执行和反例，而非只统计盈亏"],
              ["close_app", "sell_detail"], ["month_loss", "revenge"], ["重复", "教训", "没忍住", "回本", "检查"]),
    ]


def initialize(db_path=None):
    created = 0
    for rule in templates():
        if storage.get_record("rules", rule["id"], db_path=db_path) is None:
            storage.put_record("rules", rule["id"], rule, db_path=db_path)
            created += 1
    return {"created": created, "total_seed_templates": len(templates()), "status": "candidate"}


def _resolve_reference(key, role, db, specs):
    spec = specs.get(key)
    clauses, params = ["active=1"], []
    date_clause_index = date_param_index = None
    if spec:
        for field in ("author", "source"):
            if spec.get(field):
                clauses.append(field + "=?")
                params.append(spec[field])
        if spec.get("date"):
            date_clause_index, date_param_index = len(clauses), len(params)
            clauses.append("published_at=?")
            params.append(spec["date"])
        terms = [spec["quote"]]
    else:
        terms = FALLBACK_HINTS.get(key, [])
    if not terms:
        return None
    for term in terms:
        clauses.append("body LIKE ? ESCAPE '\\'")
        params.append("%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    rows = db.execute("SELECT * FROM sr_articles WHERE " + " AND ".join(clauses) +
                      " ORDER BY published_at DESC,path LIMIT 100", params).fetchall()
    if not rows and date_clause_index is not None:
        # Prefer the indexed publication date, with filename fallback for older
        # exports whose source date and embedded publication date differ.
        clauses[date_clause_index] = "path LIKE ?"
        params[date_param_index] = f"%{spec['date']}%"
        rows = db.execute("SELECT * FROM sr_articles WHERE " + " AND ".join(clauses) +
                          " ORDER BY published_at DESC,path LIMIT 100", params).fetchall()
    for row in rows:
        for paragraph in json.loads(row["paragraphs_json"]):
            if all(term in paragraph["text"] for term in terms) and (spec or len(paragraph["text"]) >= 20):
                evidence = {"article_id": row["id"], "article_title": row["title"],
                        "quote": spec["quote"] if spec else paragraph["text"],
                        "context": paragraph["text"], "role": role if spec else "context", "locator": paragraph["locator"],
                        "source_line": paragraph.get("source_line"), "source": row["source"],
                        "author": row["author"], "date": row["published_at"], "path": row["path"],
                        "content_hash": row["content_hash"], "reference_key": key,
                        "verification": "exact_text_match_only" if spec else "generic_keyword_candidate",
                        "outcome_verified": False}
                if not spec:
                    evidence.update({"suggested_role": role, "matching_terms": terms,
                                     "note": "仅为通用词共同出现的上下文候选，尚未人工判断是否支持或反驳经验"})
                return evidence
    return None


def refresh_evidence(db_path=None):
    """Attach only exact, located quotations without overwriting user-edited cards."""
    refreshed, protected = 0, 0
    specs, has_private_file = _load_reference_specs(db_path)
    resolved = {}
    with storage.connect(db_path) as db:
        for template in templates():
            current = storage.get_record("rules", template["id"], db_path=db_path)
            if not current:
                continue
            # A UI edit changes review_note, editable fields or version. Never
            # overwrite it, even if a later import adds more evidence.
            own_version = current.get("seed_evidence_version", 1)
            immutable_fields = ("title", "level", "theme", "description", "conditions", "invalidations", "actions", "limitations", "review_note")
            if (current.get("status") != "candidate" or not current.get("seed_managed")
                    or current.get("version", 1) != own_version
                    or any(current.get(field) != template.get(field) for field in immutable_fields)):
                protected += 1
                continue
            if not has_private_file and any(e.get("verification") == "exact_text_match_only" for e in current.get("evidence", [])):
                # Moving a database without its locator file must not destroy
                # existing, located evidence; users can restore the private file.
                protected += 1
                continue
            evidence, missing = [], []
            for role, keys in template["evidence_refs"].items():
                for key in keys:
                    cache_key = (key, role)
                    if cache_key not in resolved:
                        resolved[cache_key] = _resolve_reference(key, role, db, specs)
                    match = resolved[cache_key]
                    if match:
                        evidence.append(match)
                    else:
                        spec = specs.get(key, {})
                        missing.append({"key": key, "role": role, "expected_date": spec.get("date"),
                                        "quote_fragment": spec.get("quote", ""), "matching_terms": FALLBACK_HINTS.get(key, []),
                                        "status": "not_found_in_imported_corpus"})
            exact = [e for e in evidence if e["verification"] == "exact_text_match_only"]
            evidence_status = ("located" if evidence and not missing and len(exact) == len(evidence) else
                               "partial" if exact else "context_candidates" if evidence else "awaiting_import")
            if current.get("evidence") == evidence and current.get("unresolved_evidence", []) == missing and current.get("evidence_status") == evidence_status:
                continue
            updated = dict(current, evidence=evidence, unresolved_evidence=missing, evidence_status=evidence_status,
                           seed_evidence_version=current.get("version", 1) + 1)
            storage.put_record("rules", template["id"], updated, db_path=db_path, expected_version=current.get("version"))
            refreshed += 1
    return {"refreshed": refreshed, "protected_user_rules": protected}
