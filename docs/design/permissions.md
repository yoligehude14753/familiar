# 权限登记表

- 表在 `core/src/pam/data/permission_registry.toml`：每条 `[[permission]]` 说清一件事谁决定、记在哪、策略在哪、谁能改、谁能触发、用户在哪看。13 类权限各至少一条。
- 检查在 `core/tests/test_permission_registry.py`，只读源码和这张表，不起 Core、不调模型。
- **加一条登记**：新增工具、权限类 kv、策略节、改权限的 RPC，都要先在表里加一条（字段见表头注释），否则测试失败。`merge = false` 的必须写 `why`。
- **基线**在 `core/tests/data/permission_baseline.json`，记的是现状里还没收拢的旁路：出卡调用 11 处 + 直接写 approvals 表 3 处、裸 `user_driven(` 17 处、不查调用者身份的 RPC 7 个。只许减、不许加。
- **收紧基线**：删掉一处旁路的那个分支，同一个分支里把基线对应一行删掉；漏删测试会报「基线可以收紧」。多了一处也失败，不要往基线里加。
- 新增的出卡 / 裸 `user_driven` / 直写 approvals 表，一律走审批模块（`sentinel.gate`），不要新建出卡入口。
- `decide` 写 `模块:类.方法`（测试用 ast 找得到）、`client:<仓内路径>` 或 `system`；账本写 `table:` / `kv:` / `local:` / `memory:`。
