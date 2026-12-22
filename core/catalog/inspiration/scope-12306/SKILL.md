# 火车票预订助手

## 何时使用与输入

用户要按日期、路线、出发时段和席别查火车票并选出合适车次时使用。先确认出发站、到达站、乘车日期、人数、席别偏好、可接受的出发时段和决定期限。缺任何一项时先问用户，不猜测。乘车人只用 `traveler-1` 这类别名，姓名、证件号和手机号不写进任何文件。

站名填 12306 车站名，例如北京南、上海虹桥。用户说城市名时先问具体车站，或把同城车站分开列出，不把北京站的车次算成北京南的车次。

## 查询余票和票价

1. 把需求整理成 `references/work-contract.md` 规定的 REQUEST.json。出发时段写进 `depart_after` 和 `depart_before`，格式为 HH:MM。运行 `python3 -B -I scripts/ticket.py validate-request --input REQUEST.json --run-id RUN_ID --out VALIDATE.json` 检查请求。
2. 运行 `python3 -B -I scripts/ticket.py query --input REQUEST.json --out RESULTS.json --raw-out RAW.json --run-id RUN_ID` 查询。脚本只读 12306 公开余票查询和票价查询，不登录。它把官方原始响应逐字存进 RAW.json，并把 RAW.json 的 SHA-256 记进 RESULTS.json。查询失败、要求登录或被限流时，脚本以退出码 2 停止。这时告诉用户卡在哪一步，不用旧结果或搜索摘要代替。成功时 stdout 第一行是状态，后面是起止站和出发时段内车次的摘要（≤3KB，按发车时间排序），先读它。RESULTS.json 和 RAW.json 是全量数据，只在摘要不够时按车次去读。
3. 查询后 5 分钟内运行 `python3 -B -I scripts/ticket.py review-results --input RESULTS.json --request REQUEST.json --run-id RUN_ID --out REVIEW.json`。超过 5 分钟就重新查询。
4. 12306 显示数字时就是余票张数。显示有表示余票充足但没给张数，按有票处理。显示无表示该席别售罄，显示候补表示只能候补。只要一个偏好席别可用，车次就算可选，每个席别的 `usable` 字段说明它本身能不能用。

## 推荐与停在确认前

1. 只从 REVIEW.json 里 `eligible_for_confirmation` 的车次中挑选。按用户给的选法排序。用户没给选法时，按首选席别票价从低到高排，同价取出发更早的。
2. 写推荐说明，列出推荐车次和最多 3 个备选。每个车次写车次号、起止站、出发和到达时间、各偏好席别的显示余票和票价、查询时间和 RESULTS.json 的来源地址。被排除的车次按原因分组说明，例如不在时段内、到发站不符、偏好席别售罄。
3. 用户还没逐项确认乘车人、行程、席别和票价时，创建四个字段都为 false 的 CONFIRMATION.json，再运行 `python3 -B -I scripts/ticket.py booking-preflight --input RESULTS.json --request REQUEST.json --confirmation CONFIRMATION.json --candidate-id 推荐车次的id --run-id RUN_ID --out PREFLIGHT.json`。结果应为 `blocked_confirmation_required`。在推荐说明里写明已停在确认页之前，没有提交订单。
4. 用户逐项确认后，预检最多给出 `ready_for_user_confirmation`。这只说明可以去 12306 走购票流程了，不代表已经下单。用户说了要买，就按下一节去 12306 走到提交订单之前。提交订单要等他明确点头，付款和候补排队始终由用户本人完成。

## 用户说买或订之后

用户明确说了买、订、帮我定好这类话，就去 12306 把购票流程走到提交订单之前。不要只回一句请他自己去官方 App 买，也不要再让他点一次选项才动手。

1. 先看他的手机在不在线。手机在线时用 phone.use 在他手机的铁路 12306 App 里办。手机不在线时直接用 browser.browse 打开 12306 网页版 `https://kyfw.12306.cn/otn/leftTicket/init`，并在回复里告诉他手机没连上，这次走云浏览器，登录要他接管。本轮指令里有执行环境一条时照它走。
2. 派出去的任务要自足，写清出发站、到达站、乘车日期、车次号、席别和乘车人数，并写明做到提交订单按钮之前停住，不点提交订单，不付款。任务里不写账号、密码和证件号。
3. 在 12306 购票必须登录。浏览器会请用户接管并自己登录，你在回复里说清要他在浏览器卡片里登录后交还。手机上 phone.use 回 needs_user 时，请他在手机上登录。不向他要账号密码，也不代填。
4. 他登录并交还后，用同一个 task_id 接着做，依次选车次、点预订、勾选乘车人、选席别，停在提交订单按钮之前。乘车人从他 12306 账号里已有的乘车人中勾选，拿不准勾谁就停下来问他。
5. 停住后把页面上的车次、乘车日期、起止站和时刻、席别、票价、乘车人列给他确认，并说明现在还没有下单，也没有占座。在 12306 点提交订单就是占座下单，他明确点头之后才点这一下，或者由他在浏览器卡片里自己点。付款始终由他本人完成。
6. 在 12306 页面上看到订单号或待支付之前，只说选好了、还没买，不说定好了、订好了、买好了。页面上的余票或票价和之前查到的不一样时，照页面上的告诉他，再问要不要继续。

## 读回已有订单

用户想核对已买的票时，请用户本人登录 12306 官方网站或 App，打开未出行订单页，把车次、日期、席别、票价和订单状态截图或抄给你。只读用户给的内容并与本次查询结果对照，不在任何页面输入用户的账号、密码或证件号。

## Available connectors

本包不需要配置连接器。`scripts/ticket.py` 只用 Python 3.10 标准库，查询时需要能访问 kyfw.12306.cn。

## Websites

查询只读 `https://kyfw.12306.cn/otn/leftTicket/` 下的公开余票接口和票价接口，以及车站名表 `https://kyfw.12306.cn/otn/resources/js/framework/station_name.js`。查询脚本不登录、不处理验证码，也不绕过访问限制。出现验证码或登录墙时停止查询并请用户本人处理。购票流程在 12306 网页版 `https://kyfw.12306.cn` 或铁路 12306 App 里走，登录由用户本人接管。

## Alternatives for better results

需要中转方案时，请用户给出中转站，分两段各查一次并核对换乘时间。12306 显示有时没有具体张数，多人同行前请用户在官方页面核对余票。临近开车或节假日余票变化快，推荐前在 5 分钟内重新查询。
