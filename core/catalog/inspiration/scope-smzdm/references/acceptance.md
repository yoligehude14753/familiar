# 验收与发布边界

爆料价是发帖时的历史价，官网价是读取时的当前价，两者口径不同。优惠券、地区国补、会员价、返现和凑单只作为条件列出，不当作已满足。只做查询和比价，不领券、不加购、不下单。

验收由 `scripts/accept.py` 独立完成：它不用 `deals.py` 的解析代码，直接解析 RAW.json 里的原始响应，重算官网价、爆料过滤、每篇实付价、差价和条件，核对最低实付与无条件最低两项，检查报告的顺序、差价、读取时间、历史价与条件提醒和停在下单前的说明，并确认没有调用登录、购物车或下单接口。

已发布版本的实跑记录在 `runs/run.json`（run_id insrun_d4a453bb0001），产物在 `runs/`，会话页录屏在 `media/`。在 `runs/` 上重跑 `python3 -B -I scripts/accept.py --brief fixtures/compare-brief.md --outputs runs` 应得到 29/29 通过。录制脚本的 WebSocket 在运行结束后断开，`runs/run.json` 的运行信息取自隔离 Core 的运行表和产物表，Core 内 inspiration.demo.verify 已记为 succeeded。
