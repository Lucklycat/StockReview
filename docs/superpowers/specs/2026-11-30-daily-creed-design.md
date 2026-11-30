# 首页每日祖训

在复盘建议首页醒目位置展示10—20条（默认15条）简短经验清单，供盘前快速阅读。优先突出3—5条与当前可得行情或复盘有关的重点，其余为常驻提醒；当前依据不足时不硬凑今日判断。

## 使用与范围

打开页面先显示已保存清单，不自动调用模型。用户点“更新今日祖训”后，使用当前输入或关联复盘；没有指定时选择判断日之前最近的可用原复盘。显示原复盘日期及行情截止，过日、旧回放和当日行情缺失均明确标记。用户已有Codex授权继续适用，仅发送所选材料。

清单置于首页正文输入框之前。默认显示今日重点并可展开全部；支持“今天读过了”勾选，只表示阅读进度，不替代交易条件确认。进度按报告编号保存在浏览器，更新后重新阅读。

每条包括一句短话、今日相关原因/长期用途、适用条件、反例或例外、原文引用。将经验作为条件性提醒，不能包装成永远正确或已验证收益规律；不为了凑数拆成重复禁令。不自动把小票/低价/低涨幅等同后排。

通过新增creed模式复用异步模型任务，独立结构化输出，不增加普通买卖建议的篇幅。为其读取更多经过日期、原句和哈希核验的历史证据（最多24条），包含正反材料。加入主要指数的公开价格背景，仍不声称拥有全市场情绪与题材排名。

## 合同

POST `/api/advisor/jobs` 支持 `{mode:'creed',journal_text?,review_id?,as_of?}`。无原文时可使用最近可用复盘或关注列表；没有可靠历史证据时明确失败，不生成伪祖训。

GET `/api/creed/latest` 返回 `{report:report|null,today:'YYYY-MM-DD',generated_today:bool}`。普通 `/api/advisor/reports` 不混入creed报告，避免旧建议渲染结构不匹配。

报告新增 `precepts:[{text,priority:'today'|'standing',basis:'market'|'review'|'general',reason,condition,exception,evidence_ids:[id],symbols:[canonical]}]`，10—20项；今日重点最多5项。每项都必须引用本次已核验的历史证据，不能引用不存在的股票或原文。含普通报告的as_of/evidence/market/input_summary等审计字段。

`build_creed_context(text,question='',review=None,as_of=None,db_path=None)` 返回与advisor_context相同结构，证据最多24条。
`creed_model.generate(context,directory=None,timeout=240)` 返回 `(output,metadata)`；独立schema、提示、校验，复用已登录Codex执行器。

## 验证

核对数量、重复、引用与时点；旧清单过期提示；读取不自动生成；任务重试与失败；勾选进度隔离；桌面和移动阅读；真实原复盘+实际模型生成一次，人工检查是否短、相关、有例外。私人例子与输出仍仅保存在忽略的data目录。
