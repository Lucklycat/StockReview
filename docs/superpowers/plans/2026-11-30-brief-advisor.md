# Brief Advisor Implementation Plan

> **For agentic workers:** Use the assigned component boundaries below; subagent-driven implementation and root integration.

**Goal:** 简短历史建议、买入意图核对和无未来信息的指定时点重放。
**Architecture:** 本地行情与历史证据准备，已授权Codex生成结构化建议，异步API保存审计，轻量首页展示。
**Tech Stack:** Python 3.12 stdlib、SQLite、现有BeautifulSoup、原生JavaScript、已登录Codex CLI。
**Spec:** `docs/superpowers/specs/2026-11-30-brief-advisor-design.md`

## Constraints and review focus

不将早盘缺数据转换成允许买入；不将日内完整高低与后来结果泄漏进回放；不把用户期待的替代股票顺序当事实；不把模型失败伪装成成功；保留旧记录和未保存前端草稿。模型传输限用户授权范围。

## Tasks

1. Market agent: `market_context.py` + tests。实现`build_market_context(symbols,as_of=None,now=None)`；验证分钟截止、前日日线、竞价缺失、时效和错误。
2. Knowledge agent: `advisor_context.py` + tests。从正文/问题/已有标的解析证券并检索少量正反案例，保留哈希、日期和原句；修复嵌套次日计划提取，不混入已执行交易。公开代码无私人引文。
3. Root: `advisor.py`、`advisor_model.py`、结构化schema和server API。只读Codex、同源保护、持久任务/报告、引用校验、明确失败、跨时点输入隔离。以固定假模型验证契约，再以实际模型验证语义。
4. UI agent: `web/advisor.js`及现有页面挂接。新首页只需正文/问题，显示3—5条短判断，证据按需展开；旧功能不移除；任务状态、历史重放和模型授权可见。
5. Root: 全套回归、实际浏览器、用户原文与指定时点真实模型试跑；比较结果是否由可得事实支持、是否误把更强票当更佳买点。记录证据，修复实测缺陷，更新文档并同步代码至既有GitHub仓库，私人记录留本地。
