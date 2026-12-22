# 租车比价助手

## 何时使用与输入

用户要按取还地点、取还时间和车型要求比较租车报价时使用。不用于网约车、出租房或买车。先确认城市、取车地点（地名和经纬度）、取车和还车的完整日期时间、车身类型、最少座位数、是否只要自动挡、门店最远多远。缺任何一项时先问用户，不猜测用户位置。

本包能拿到的公开报价只有神州租车：它的移动站选车接口不登录就返回附近门店和各车型日均价。一嗨、携程的选车报价要登录才显示，本包不读取。一嗨帮助中心公开写明的押金、延时还车和车损自付规则会一并读取，作为费用规则参考。比价说明里要写清这些范围。

## 读取报价和费用规则

1. 按 `references/work-contract.md` 写 REQUEST.json。取还时间用北京时间 `YYYY-MM-DD HH:MM`。神州城市编号北京为 1，其他城市先问用户或在神州移动站选城市后确认。
2. 运行 `python3 -B -I scripts/quotes.py fetch --request REQUEST.json --out QUOTES.json --raw-out RAW.json --run-id RUN_ID`。脚本只读神州移动站的公开选车接口、神州官网公开的费用说明，以及一嗨帮助中心的其它费用和基本保障服务两页，不登录。原始响应逐字存进 RAW.json，大文件只存哈希和摘录。网络断开或页面改版时脚本以退出码 2 停止，告诉用户卡在哪一步，不用旧结果代替。

## 比价和说明

1. 运行 `python3 -B -I scripts/quotes.py compare --quotes QUOTES.json --request REQUEST.json --out COMPARISON.json --run-id RUN_ID`。脚本只保留距离以内最近的几家门店，按自动挡、座位数和车身类型筛车，算出租金合计（日均价乘以租期天数），按日均价从低到高排，同价取更近的门店。
2. 写比价说明。先写取还地点、时间、租期天数和查询时间。再写最便宜的一款，以及每家门店最便宜的一款：门店、距离、营业时间、车型、日均价、租金合计。然后列出被排除的车型数量和原因。
3. 写明租金合计不含基础服务费、车辆整备费等神州必缴费用，也不含押金和可能的上门、异地、加油、超时费用，引用神州费用说明原文。再列出一嗨公开的押金、延时还车和车损自付规则供参考，写明一嗨报价要登录才能看到，本次没有取到。
4. 只做查询和比价，不选承租人，不提交订单，不付款。说明结尾写明已停在下单之前，下单由用户本人在租车公司 App 或网站完成。

## Available connectors

本包不需要配置连接器。`scripts/quotes.py` 只用 Python 3.10 标准库，读取时需要能访问 m.zuche.com、www.zuche.com、cars.zuchecdn.com 和 www.1hai.cn。`scripts/rental.py` 保留给用户自己授权提供的 HelloRentCar MCP 响应做离线核对。

## Websites

读取 `https://m.zuche.com/api/gw.do?uri=/resource/carrctapi/order/chooseCar/v3` 的公开选车结果、`https://www.zuche.com/` 页面脚本里的租车费用说明，以及 `https://www.1hai.cn/Help/HelpContent` 的其它费用和基本保障服务。费用明细接口和一嗨、携程选车页要登录，本包不读取，也不绕过验证码或安全检查。

## Alternatives for better results

想看完整订单价时，请用户本人登录神州租车，选到这款车和门店后把确认页显示的各项费用告诉你，再与本次日均价对照。想比一嗨或携程时，请用户本人登录后把选车页的报价告诉你，再和神州并列，并写明各家的数据来源。
