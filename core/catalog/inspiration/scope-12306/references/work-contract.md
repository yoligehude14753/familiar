# 工作与运行数据契约 v2

`scripts/ticket.py query` 只读 12306 公开余票接口和票价接口，产出本契约的 RESULTS.json，并把官方原始响应逐字存进 RAW.json。其余三个子命令离线检查这些文件，不访问网络。

## 请求

请求对象包含 `schema_version: 1`、`passengers`、`travel_date`、`origin`、`destination`、`seat_preferences` 与 `deadline`，可选 `depart_after` 和 `depart_before`（HH:MM，北京时间，含两端）。乘车人只用本次运行的本地别名，例如 `traveler-1`，不得放姓名、证件号、电话或账号。日期为 `YYYY-MM-DD`。站名填写 12306 车站名，查询时按车站名表精确匹配，本包不推断同城车站。席别偏好为明确数组，顺序即优先级，各项互为备选。`deadline` 使用带时区 ISO 时间。

## 查询结果

结果对象含 `request_sha256`（请求文件原始字节的 SHA-256）、`queried_at`、直接来源、`trains`，以及可选的 `raw: {file, sha256}`，指向逐字保存的官方响应。每个候选含 `id`（车次、出发站码、到达站码和日期拼成）、`train_no`、`origin`、`destination`、`travel_date`、带时区的 `departure_at` 与 `arrival_at`、`queried_at`、`seats`、`availability` 及与顶层一致的 `source`。availability 仅接受 `available`、`waitlist`、`sold_out`、`unknown`。

每个席别含 `type`、`remaining`、`shown` 和 `fare`。`shown` 是 12306 页面显示的原文：数字时 `remaining` 为该数字，无时为 0，有时为 null。有表示余票充足但未给张数，检查器把它当作可用，不当作未知。候补和其他文字时 `remaining` 为 null，按张数未知处理。票价只在出发时段内且可预订的车次上查询，金额为非负十进制字符串，币种 CNY。

`source` 记录 HTTPS 直接来源、实际 `observed_at`、核对标记及许可状态。公开查询的许可写 `public-approved`，reference 说明是免登录只读查询。只有 `permission` 为 `private-authorized` 或 `public-approved` 且 `verified` 为 true 的记录才可标为可核结果。

## 审核

审核结果中每个偏好席别带 `usable`。偏好席别互为备选，任一席别票价、币种和余票都满足时车次可选。全部偏好席别都不满足时，车次带上各席别的原因并被排除。出发时间不在请求时段内的车次带 `outside_time_window`。

## 预订准备与结果

确认文件独立于查询结果，只能含 `passenger_reviewed`、`itinerary_reviewed`、`seat_and_fare_reviewed`、`user_confirmed` 四个布尔字段，且不能包含乘车人身份。预检 CLI 另收 `--candidate-id`，复核完整查询证据后最多输出 `ready_for_user_confirmation`，不向网站提交、不声称已锁座，也不产生订单号。仅官方系统实际返回的订单号和待支付状态能构成待支付预订证据，本包不读取也不生成它们。

在线查询结果视为过期的默认窗口为 5 分钟，可由调用者显式设置 1 至 60 分钟。报告包含输入 SHA-256、检查器版本与哈希、run_id、命令模板、产物、验证范围、`familiar_verified: false` 和 `recording: null`，不写入本机绝对路径或乘车人身份。
