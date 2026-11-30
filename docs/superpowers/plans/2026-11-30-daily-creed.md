# Daily Creed Implementation Plan

**Goal:** 首页10—20条有出处的每日祖训，突出今日重点并支持盘前快速阅读。
**Architecture:** 复用建议服务和本地历史库，独立creed模型输出，保存日内版本，首页读取与手动更新。
**Tech Stack:** Python stdlib、SQLite、原生JS、本机Codex。
**Spec:** `docs/superpowers/specs/2026-11-30-daily-creed-design.md`。

- Knowledge agent: `advisor_context.py` / tests，新增最多24条跨主题证据的build_creed_context，日期/原文/哈希/反例边界不变。
- Model agent: `creed_model.py` / tests，10—20项schema、今日重点上限与每条引用核验；最小扩展advisor_model执行器以复用运行隔离。
- UI agent: `web/creed.js`、首页挂接及浏览器合成验收，顶部优先、短句、展开、原文、阅读进度、旧日期标记，不自动调用模型。
- Root: `advisor.py` / `server.py` / API测试，最近可用复盘与指数背景、独立模型路由、普通报告隔离；完整回归、真实模型及页面检查，更新文档并同步代码。

关注：不能把盘前无当日数据说成当前盘面；不能把阅读勾选当入场许可；不能对空白历史库编造出处；不同日期或不同报告的勾选不得串用。

## 完成验证

已完成服务、模型、证据召回与首页集成。187项后端测试通过；祖训8组、盯盘14组及原七页浏览器回归通过。独立浏览器对实际生成报告做只读验收：15条，桌面与窄屏无溢出，阅读与原文展开正常，没有写请求或页面错误。补充已确认代码和原文歧义的区分后再次实际生成，得到15条、5条今日重点；模型定向17项测试通过。实际生成的24段引文逐项通过日期、原句与内容哈希检查，输入和输出只留在忽略的本地数据目录。
