# 验收与发布边界

租金合计只作日均价乘以租期天数，不含基础服务费、车辆整备费等神州必缴费用和押金。只做公开查询和比价，不登录、不选承租人、不提交订单、不付款。

验收由 scripts/accept.py 独立完成：它不用 quotes.py 的解析代码，直接解析 raw.json 里的神州选车响应，重新筛选和排序候选车型，核对租金合计、最便宜项和每家门店最便宜项，检查报告的首推、逐店列表、时间、费用说明和停在下单前的说明，确认没有调用登录、下单或支付接口，并核对神州与一嗨费用规则是否逐字引自公开页面。

已发布版本的实跑记录在 runs/run.json（run_id insrun_e83173b4146e），产物在 runs/，会话页录屏在 media/。在 runs/ 上重跑 python3 -B -I scripts/accept.py --brief fixtures/trip-brief.md --outputs runs 应得到 29/29 通过。
