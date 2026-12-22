# 工作与运行数据契约 v2

`scripts/quotes.py` 产出本契约的文件。`scripts/rental.py` 与原 HelloRentCar MCP 封套契约保持不变，见 `source-and-run-contract.md`。

## 请求 REQUEST.json

`schema_version: 1`，`place` 取车地点名，`zuche_city_id` 神州城市编号，`latitude`、`longitude` 取车地点坐标，`pickup_time`、`return_time` 北京时间 `YYYY-MM-DD HH:MM`，`body_types` 车身类型（如三厢、SUV），`min_seats` 最少座位数（默认 5），`automatic_only`（默认 true），`max_distance_km` 门店最远公里数（默认 5），`max_stores` 最多比较几家门店（默认 5）。租期天数按小时数除以 24 向上取整。

## 报价 QUOTES.json

`zuche` 记神州选车接口地址、读取时间、响应哈希、价格口径和门店列表。每家门店含编号、名称、地址、距离文字、`distance_m`（接口的 deptDistanceDouble，单位米）、营业时间和车型。每个车型含编号、名称、描述（排量、挡位、车身、座位）、`daily_price`（接口 dailyPrice，日均价）、是否可订和是否自助取还。`zuche_rules` 记神州官网脚本里的必缴费用和其他费用原文。`ehi_rules` 记一嗨帮助中心的车辆押金、违章押金、延时还车和车损自付原文，并写明一嗨报价未取到。`raw` 指向 RAW.json 及其 SHA-256，`request_sha256` 绑定请求文件原始字节。

## 比价 COMPARISON.json

`candidates` 是通过筛选的车型，含门店、距离、营业时间、车型、描述、日均价、`rent_total`（日均价乘以租期天数）和是否自助，按日均价、距离、车型名排序。`cheapest` 是第一项，`cheapest_per_store` 是每家门店最便宜的一款，按距离排序。`excluded` 逐条写被排除的门店或车型及原因：超出距离或门店数、不可订或无价、不是自动挡、座位不够、车身类型不符。`not_included` 与 `other_possible_fees` 引用神州费用原文，`ehi_reference` 引用一嗨规则。租金合计不是订单总价。
