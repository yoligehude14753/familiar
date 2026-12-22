# 库存借样参谋

只读核对用户授权的库存与订单占用快照，按用途、时间和保留量计算保守可借数量，给出每个借样申请的判断及可回查的订单依据。不执行 SQL 写入、不借出、不锁库存、不改订单。

## 核对快照与借样条件

读取 references/work-contract.json 了解输入结构。每个快照文件对应一个库存池，库存、占用订单和已借出记录来自同一快照，带有数据来源、带时区的 snapshot_at、`stock_basis` 为 gross_before_reservations 以及 `reservations_complete` 为 true。库存量是扣占用前的毛量，包含已借出但仍属该池的单元，若已是净可用量不得重复扣除。SKU、仓库和单位必须精确匹配，不能换算单位或混单位合计。借样申请放在 `requests` 数组里，每条带 request_id、数量、用途、借出及归还时间，规则写明保留量、最大借样量、最长借期、允许用途和快照有效期。

## 只读计算可借量

用户给了多个快照文件时一次全部传入，运行 `python3 -I skills/inspiration_scene_video_sales_inventory/scripts/check_inventory.py --input 快照A.json --input 快照B.json --as-of 带时区的核对时间 --output work/借样-时间戳/result.json`。核对时间按用户给的时间，未给时用当前带时区时间。脚本按整个借样区间 `[start, return_by)` 扣除所有重叠的有效订单及借样占用，再扣保护库存，这是保守的区间总和，不是并发峰值。取消和已履约的占用不计，结束时刻等于借出时刻的占用不算重叠。零散订单每条需唯一 reservation_id 和可回查 order_ref，导出里出现重复 reservation_id 时整份快照判为 blocked，不静默去重。快照过期时其中的申请一律判为 needs_review，不能判可借。单位或仓库对不上的申请判为 rejected。脚本输出的数字和判断就是结论，不要自己改数、合并或重算。

## 交付判断与依据

用 artifact.create 交付两个产物，并把工具返回的 embed_token 原样写进回复。第一个是 kind=json、标题含「借样判断结果」的结构化结果，内容就是脚本输出的 result.json 原文，保留 snapshots 和 requests 的全部字段，每条 request 含 request_id、decision、can_borrow、available、blockers 和 reservation_evidence。读取 result.json 时用能拿到完整文件的方式，不要截断。

第二个是 kind=markdown、标题含「借样判断报告」的报告。开头写明这是只读核对、不占用库存不改订单，以及核对时间和计算公式（毛库存 on_hand 减保护量 protected 减借期内重叠的有效占用，取消 cancelled 和已履约不计，半开区间边界不重叠）。然后逐个快照说明状态，过期快照写出快照时间、快照年龄和过期警示，被阻塞的快照写出原因及涉及的 reservation_id。再逐个申请各写一行，同一行写出 request_id、判断、可用量和占用订单号，不可借时逐项解释原因（用途不允许、超过最大借样量、借期超长、可用量不足、单位不匹配不换算、快照过期待复核、快照重复占用被拒绝）。只有 conditionally_eligible 的申请才可以写成条件符合，并注明仍需业务负责人按实时状态确认，其他申请不得写成可借。

## Available connectors

当前没有已验证的库存业务连接器。只接收用户授权的库存和订单导出文件，使用本地脚本读取，不连接 WMS 或 ERP，不做任何写入。

## Alternatives for better results

提供最新完整导出和明确的借样政策可减少误判。需要按时间释放的更精确结果时提供完整事件台账并另行核对峰值算法，当前保守扣减可能低估可借量。
