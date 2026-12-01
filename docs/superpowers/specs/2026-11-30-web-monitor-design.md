# 网页自动盯盘

在已有本地复盘工作台中，为关注股提供约每3秒一次的批量报价请求，重要变化在网页提示并可播放声音。用户已选择网页内提醒；2026-12-01 修订为切换工作区、标签或窗口继续，关闭、刷新或主动停止后结束，不创建桌面后台任务。后台可能被浏览器降频，返回可见状态时补刷；超过90秒仅标记延迟，不自动停止会话。观察中断后以当前快照重建基线，避免跨缺口推断价格事件。保留前夜复盘、历史依据与当前行情三者的区别。

## 方案选择

采用浏览器驱动的批量轮询与服务端事件去重，沿用本地Python服务和原生JS。桌面常驻提醒未选择。每次报价都调用模型会产生任务积压，因此只在启动和关键变化后请求模型；同一时刻最多一个自动分析，默认至少120秒间隔，期间合并事件。

## 行为

- 新增“自动盯盘”，从已关注的证券中选择，支持从已保存复盘载入持仓和候选；选择关联复盘、启停、提示音即可使用。可按代码添加关注，名称以行情服务核验为准。
- 每批最多20只，正常请求间隔3000毫秒，单批请求不重叠。独立报价缓存不超过2.5秒。供应商时间、接收时间、缓存与状态可见；请求频率不承诺供应商更新频率。
- 休市、行情失联、报价过期不会生成交易事件；失败逐步退避至60秒。恢复以新基线开始，避免把缺失期间的变化当作即时信号。
- 通用价格事件只表示需要复核，不是买卖指令：快速上冲/回落、明显离开盘价、冲高回撤、跨越昨收。阈值为软件观察参数，不是回测证明的交易规律。不自动声称发现高潮或后排。
- 事件按证券与类型冷却，同一分钟的重复报价不反复响铃。用户开始盯盘或点声音按钮时初始化音频；播放失败明确提示。
- 自动分析复用已授权Codex、原复盘、历史摘录及当时可信报价；由服务端加入行情快照，客户端不能伪造。显示生成所依据时间，报价更新不会悄悄改写旧建议。
- 新增卖出/持有提问与“考虑减仓/退出”判断；只有下跌或浮盈不自动推导卖出。原退出逻辑、修复/掉队和原计划失效要区分。
- 原始资料与业务数据仍只存在被忽略的data目录。选定上下文按既有授权发送；无自动交易。

## API与模块合同

`GET /api/monitor` 返回状态、配置、watchlist、quotes、events、advisor_job、latest_report。
`POST /api/monitor/start` 接收 `{symbols:[canonical],review_id?:str,auto_advice:bool}`，启动浏览器会话并保存配置。
`POST /api/monitor/tick` 接收 `{session_id:str}`，获取一批报价、计算事件、合并待分析事项并返回完整状态和 `new_event_ids`。
`POST /api/monitor/stop` 接收 `{session_id:str}`；仅停止相符会话。
`POST /api/monitor/watch` 接收 `{symbol:canonical}`，核验名称后加入本地关注列表。

事件结构 `{id,kind,symbol,name,title,message,severity,observed_at,source:'price_observation',metrics}`。
状态结构 `{session_id,running,status,config,watchlist,quotes,events,new_event_ids,advisor_job,latest_report,last_checked_at,next_poll_ms,warning,pending_reassessment}`。非实时、陈旧、缺失不得显示成连续实时监控。

`monitor_events.EventDetector.update(quotes,now)` 返回新事件；`reset()` 清除观察基线。它不访问模型、数据库或网络。
`MonitorService` 管报价、会话、模型冷却与持久事件；`web/monitor.js` 管页面、可见性、轮询和声音。模型请求的可信 `monitor_snapshot` 仅能由服务器内部参数注入。
