# 简短复盘建议与买入前核对

设计方向：粘贴复盘，得到3—5条有历史依据的简短判断；遗漏的问题也要主动提示。输入想买的票和时间，判断须随当时价格位置、原计划、持仓及同组候选变化，而非按股票名预设结论。经用户明确授权后，本机Codex可将本次复盘、相关行情与少量历史摘录发给现有OpenAI服务。不得发送整个资料库。

## 选择与范围

沿用本地Python/SQLite和现有资料库。采用“可信数据准备 + Codex语义判断 + 引用与时间校验”，而非继续堆字段必填门槛或把股票名称写成买卖规则。网页默认只显示简短建议，原文证据、行情和限制按需展开；既有计划/核验/统计功能保留。

## 行为

- 新首页含“复盘建议”“买入前问一下”，支持载入已有复盘、自由文本、可选回看时间与候选比较。无需填满风险表才能获得定性反馈；未知仓位不能凭空给具体买入比例。
- 模型通过已登录本机Codex只读、无工具、临时执行，输出固定JSON；异步任务给出阶段、错误与重试，不能将本地规则降级输出冒充模型判断。
- 每条建议含判断、简短理由、适用/改变判断的条件、历史证据ID。给出“暂不追、先观察、条件合适可考虑、持有逻辑仍在”等方向，不保证盈利，不提供自动下单。
- 历史案例既含支持也含反例，来源日期不晚于判断日；回放时排除后来新增的人工结论与当日收盘后复盘。保存完整输入摘要、行情截止点、引用和输出供复查。
- 腾讯当前报价/日线进入建议，新增分钟轨迹；回放只使用指定时点及之前数据。09:30第一条记录不冒充09:25竞价；早盘不使用收盘高低、量额、当日完整日线或后来涨幅。
- 区分市场/股票相对表现、用户主观辨识度与可验证指标。比较同行时列证据与缺口；不得预设用户提出的替代标的必优于原标的。更强不等于此刻买点更好。
- 验收覆盖前夜复盘、低开后观察、拉升后买入和同组候选比较。实际成交时间/涨幅为用户近似自述，与供应商数据分别标识；私人案例只保存于被忽略的数据目录。另检验09:25无分钟证据和09:30第一点，不能自动放行开盘买入。

## API合同

- GET `/api/advisor/status` => `{engine,available,consent,detail}`
- POST `/api/advisor/consent` `{enabled:bool}` => consent状态
- POST `/api/advisor/jobs` `{mode:'review'|'buy',review_id?:str,journal_text?:str,question?:str,as_of?:ISO,symbols?:[str],comparison_symbols?:[str]}` => `{id,status,stage}`
- GET `/api/advisor/jobs/:id` => `{id,status:'pending'|'running'|'completed'|'failed',stage,error?,result?}`
- GET `/api/advisor/reports` => `{items:[report摘要]}`; GET `/api/advisor/reports/:id` => report
- Report `{id,mode,title,summary,as_of,created_at,engine,cards:[{verdict:'avoid'|'wait'|'consider'|'hold'|'review',title,judgment,reason,condition,evidence_ids:[str],symbols:[str],alternatives:[{symbol,name,assessment,reason}]}],evidence:[{id,article_id,title,date,source,quote,content_hash,role}],market:{as_of,replay,items,missing,limitations},limitations:[str],input_summary}`。前端对字段均须容错。

## 边界

保留所有私人数据于被忽略的data目录；公开代码只包含通用提示和规则。模型仅接收精选上下文，不获得终端或文件工具。行情/模型失败需明确错误。不会后台盯盘或发桌面通知；本次实现的是用户点击时的及时建议。
