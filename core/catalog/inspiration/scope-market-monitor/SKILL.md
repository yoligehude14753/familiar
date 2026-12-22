# 行情盯盘助手

按用户给定的 A 股标的和提醒规则，从免费免 key 的公开行情接口取一次实时快照，判断新鲜度和阈值，把命中的提醒直接发在当前 Familiar 对话里，并留下送达记录。不交易、不下单、不向对话以外的地方发送。用户只给一句话时，先问清标的代码、阈值和单位、监控时段、可接受的行情延迟和冷却时间。

## 取行情并写明来源与延迟

技能装在工作区 `skills/scope_market_monitor/`。先用 pam.exec 建工作目录 `market-run`，再运行 `python3 -I skills/scope_market_monitor/scripts/fetch_quotes.py --symbols <逗号分隔代码> --out market-run/quotes.json`。默认先取新浪财经 `hq.sinajs.cn`，失败再取东方财富 `push2.eastmoney.com`，两者都是免费公开接口，不需要账号或 key。每行记录来源 `source`、交易所行情时点 `as_of` 和本机取数时间 `observed_at`。新浪行情时点精确到秒，交易时段一般每几秒刷新。东方财富的 `as_of` 是服务器更新时间。两者都不是交易所授权的逐笔行情，只适合个人提醒。取数失败时原样报告错误，不用旧文件或记忆里的价格代替。

## 按规则判断新鲜度和阈值

用取数完成时的 `observed_at` 作为 `--as-of`，运行 `python3 -I skills/scope_market_monitor/scripts/evaluate.py --quotes market-run/quotes.json --rule <规则文件> --as-of <observed_at> --mode live --out market-run/eval`。规则文件可以是一条规则或 `{"rules": [...]}`，时段可写成带时区的当日时刻如 `09:30:00+08:00`。涨跌幅字段 `change_pct` 和 `abs_change_pct` 用小数，成交额 `amount` 单位是元。行情时点比取数时间早超过 `max_age_seconds` 时记为 `stale_quote`，不出提醒，午间休市和收盘后常见这种情况，要向用户说明是旧数据。同一标的同一规则在冷却时间内只提醒一次。冷却状态在输出 `state` 里，只有下次运行用 `--state` 传回上次的 receipt 才跨运行生效，没传时不要说下次不会重复。

## 在对话里送达并留记录

运行 `python3 -I skills/scope_market_monitor/scripts/record_delivery.py --receipt market-run/eval/receipt.json --quotes market-run/quotes.json --session-message-out market-run/delivery.json`。把输出里每条 `text` 原样逐行写进本轮回复，这条对话消息就是提醒的送达。用 pam.artifact_publish 登记 `market-run/delivery.json`（标题「行情提醒送达记录」）。回复里再列出每个标的每条规则的判断结果、实际值、行情时点和来源，没命中的也写明原因。没有命中时如实说没有提醒，不编造。灵感库示例的验收由运行方用包内 `scripts/accept.py` 独立执行，不要自己运行或评价它。

## Available connectors

只用 pam.exec 访问上述两个公开行情接口和 pam.artifact_publish 登记记录。不需要也不保存任何行情账号、令牌或推送目标。持续盯盘需要用户另设定时任务按同一流程重复运行，单次运行不等于持续监控。

## Alternatives for better results

给出准确的交易所前缀代码（如 sh600519、sz300750）、阈值单位、交易时段和延迟上限。需要逐笔、授权分发或港美股行情时，改用有授权的付费数据源。要发到手机或其他渠道时，先单独连接并授权该渠道，再按回执确认送达。
