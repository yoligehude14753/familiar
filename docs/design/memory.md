# memory：记住用户的长期上下文（短当前契约）

> 当前契约（精简）。完整历史背景、逐条规则编号与参数表已归档到 [archive/memory-legacy.md](archive/memory-legacy.md)；现行架构见 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)，决策与边界见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md)。

## 现行约定

- **四层各归其位**：`memory_claims` 存结论，`memory_items` 存来源观察，`MEMORY.md` / `USER.md` 是用户可编辑的长期记忆文件，`memory_fts` 是可重建索引。**保留 `MEMORY.md` / `USER.md` 用户可编辑（Q6）**；是否改成只读投影仍为 `PENDING SIGN-OFF`，不得当成已改。
- **条目写入统一漏斗**：聊天 `memory.note` 与整理管线共用 `core/src/pam/mem/memory_source.py` 的字段规范化 / provenance 判定（`about`、`topic`、状态迁移），不另写一套隐私或优先级规则。
- **单一检索投影**：`memory_fts` 同时保存 trigram 与规范化 bigram 列，覆盖 claims / items / 文件分块与 topic；`Memory.search` 不再对 `memory_items` 或旧 claims 做全表 `LIKE` 扫描（`core/src/pam/mem/memory.py:rebuild_index`、`core/src/pam/mem/memory.py:search`）。
- **唯一隐私与遗忘边界**：所有模型输入面统一经 `core/src/pam/mem/privacy_scope.py:PrivacyScope`（`load()` fail-closed）；跨会话 `comm` 转发也在输入边界清洗。整主题遗忘走 `core/src/pam/mem/forget.py:Forget` 与 `core/src/pam/mem/forget_run.py`；`ForgetReport.error` 直接否决 `verified_clean`，验证覆盖全部注册表面（含 `agent_sessions.db` 与迁移快照）。
- **异步索引**：`Memory.flush()` 写日记后走 `await reindex_batch()`，不再同步执行整表重建。
- **数值与参数**：默认值在 `core/src/pam/prompts/policies/memory.toml`；`pam design where memory.*` 查生效来源，`~/.pam/design/policies/memory.toml` 可按覆盖目录只写要改的键。参数的旧版逐项说明见 [archive/memory-legacy.md](archive/memory-legacy.md)。

## 关键代码入口

- `core/src/pam/mem/memory.py` — `Memory.note` / `search` / `flush` / `rebuild_index` / `reindex_batch`
- `core/src/pam/mem/memory_source.py` — claim 规范化、状态迁移、来源与撤回
- `core/src/pam/mem/memory_files.py` — `MEMORY.md` / `USER.md` 快照、行编辑与用户纠正
- `core/src/pam/mem/privacy_scope.py` — 唯一输入隐私边界
- `core/src/pam/mem/forget.py` / `forget_run.py` — 遗忘计划、执行、补偿与核验
- `core/src/pam/tools/memory/__init__.py` / `core/src/pam/prompts/policies/memory.toml` — 工具与参数

## 待签字的边界

- 记忆文件只读投影提案、`forget_block` 是否阻断后续 `comm_deliveries.text`、`agent_sessions.db` 外置范围与回滚保留窗口：见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) 的 `PENDING SIGN-OFF` 清单。未签字前按当前可编辑、当前边界运行。
