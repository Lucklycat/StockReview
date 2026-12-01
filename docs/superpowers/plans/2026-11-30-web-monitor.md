# Web Monitor Implementation Plan

**Goal:** 网页每3秒尝试获取关注股报价，关键变化提示与发声，按前夜计划和历史经验复核买入、卖出与持有。
**Architecture:** 浏览器驱动批量报价；本地事件去重与模型任务合并；复用既有证据和时点报告。
**Tech Stack:** Python stdlib / SQLite / 原生JS / 本机Codex。
**Spec:** `docs/superpowers/specs/2026-11-30-web-monitor-design.md`。

## 实施与验证

- [x] `stockreview/monitor_events.py`、`tests/test_monitor_events.py`：实现可注入时钟的纯事件检测；验证重复时间戳、过期、恢复、价格波动、冷却、休市、错误数据不触发。
- [x] `stockreview/monitor.py`、`server.py`、`tests/test_monitor.py`：批量报价缓存2.5秒、单会话、失败退避、初始模型建议、事件合并及120秒冷却；验证CSRF、停止、旧会话、无授权、模型失败、报价不再新鲜。
- [x] `advisor.py`、`advisor_model.py`、相应测试：新增trade意图和reduce输出，内部可信实时快照；回放不能混入当前报价，缺数据不生成立即执行意见。
- [x] `web/monitor.js`、`app.js`、`index.html`、`styles.css`、`advisor.js`：可选股/关联复盘/启停/声音；2026-12-01 修订：跨工作区与隐藏页面继续轮询，可见时补刷，全局显示状态与停止入口；关闭、刷新或手动停止才结束；状态与旧结论时点可辨；无重复请求与自动模型洪泛。
- [x] 真实服务只读报价核验，独立数据库/合成交易时钟的浏览器测试验证轮询、事件、音频、失败和停止；当前已休市，不将休市报价伪称3秒实时性能验证。
- [x] 完整回归、文档、私人数据排除。
- 提交同步在交付时核验本地与远端HEAD一致；私人记录不进入提交。

## 审查重点

不能把15秒缓存伪装成3秒行情；不能将分钟轨迹冒充逐笔；不能把模型输出时间当行情时间；不能把快速上涨自动转换成卖出；不能用单票或自选组涨幅声称全市场高潮或题材地位。
