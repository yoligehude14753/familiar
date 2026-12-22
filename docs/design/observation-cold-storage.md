# 观察正文冷热分离与观察热点索引（工单 F）

状态：实施中（分支 `codex/daily-dbcold`，基线 `2ff6aa75c`）。方案出处：「日常Core开发清单」→「SQLite、推送协议与热点查询」→「3. 慢查询、写锁、FTS 与保留」。
写锁分段计时、事件保留分批删除、FTS 维护契约由另一条线完成，不在本文。
产品负责人的决定覆盖方案里的「先双读、逐批复制、校验后切换」：**不迁移老观察，升级开库时一步清空，新结构从空开始**。

## 1. 表结构

| 表 | 归属 | 列 | 说明 |
|---|---|---|---|
| `observations`（热表） | U11 `ingest`，DDL 在 `store/db.py` SCHEMA | `id, source, kind, observed_at, entities, raw_ref, device_id, content_hash, created_at, ttl_until, summarized_at, event_class, event` | 没有 `text`。列表、计数、分组、游标扫描、TTL、按设备 / 按来源找行只读这张表。 |
| `observation_bodies`（冷表） | U11 `ingest`，DDL 在 `store/db.py` SCHEMA | `obs_id TEXT PRIMARY KEY, text TEXT NOT NULL` | 观察正文。与热表同在 `pam.db`：写入、删除、TTL 改出处说明都和热表在**同一个写事务**里改。 |

- `entities`（实体 JSON）和 `event`（端上归一过的消息元数据）留在热表：人物计数、图片引用、IM 巡视按它们扫描，体量有上限。
- 读正文的地方显式 `JOIN observation_bodies b ON b.obs_id = o.id`，只在取明细时 JOIN；没有视图、没有旧列回退。
- `store/tables.py` 登记 `observation_bodies`：属主 U11 `ingest`、数据类 `user`、`text_cols=("text",)`、`on_hit="hook"`、`on_device="hook"`，钩子同为 `pam.ingest:forget`（同一事务删热表行与冷表行）。`observations.text_cols` 改为 `("entities", "event")`。
- 观察没有全文索引，清空观察时没有要处理的 FTS。

## 2. 新索引（`store/db.py` SCHEMA 与 `work_graph.SCHEMA`）

| 查询 | 索引 |
|---|---|
| `proactive_triggers._observation_batch` 分组：`WHERE created_at>? GROUP BY source, kind`，聚合 `MAX(created_at)` 与新鲜度 | `ix_observations_created_cover(created_at, source, kind, observed_at)` 覆盖索引，取代原单列 `ix_observations_created` |
| 同上的分组明细：`source=? AND kind=? AND created_at>? AND created_at<=?` | `ix_observations_src_kind_created(source, kind, created_at)` |
| `_calendar_rows`：`kind_like(...) AND observed_at>? AND observed_at<=? ORDER BY observed_at` | `ix_observations_observed(observed_at, kind)` |
| `work_graph.snap` 活跃关系：`work_links WHERE ended_at IS NULL` | `ix_work_links_active(child_kind, child_id, parent_id, basis, main, created_at) WHERE ended_at IS NULL`；`work_nodes` 只投影要用的列 |
| `work_graph._said` 消息计数：`messages WHERE role='user' …` | 已有 `ix_messages_user_at` |

每条各有一个 `EXPLAIN QUERY PLAN` 用例（`tests/test_obs_cold.py`）。

## 3. 升级时一步清空（SCHEMA_VERSION 1 → 2）

全部在 `DB.__init__` 现有的 `user_version < SCHEMA_VERSION` 升级分支里完成，不另设标记、服务或启动阶段：

1. 照现有机制先留升级前整库副本 `backups/pre-upgrade-v1-<时间>.db`。
2. `DROP TABLE observations`（连同旧 `text` 列与旧索引），随后 `SCHEMA` 按新结构重建热表、建冷表和索引。
3. `_reset_observation_counts`：`ingest_sources.items_count=0`；`agent_ingest_files.observations=0`；`people_seen` 清空并删掉 `people_graph.obs_rowid` / `people_graph.msg_rowid` 两个游标（重建后 rowid 从头算，闲时重数）；`media_refs` 删 `owner='device'` 的行（后三张表由属主模块 ensure 建，没有就跳过）。
4. `user_version` 记成 2。
5. 第 2–4 步任一出错：用第 1 步的副本整库换回再抛错，库保持版本 1。
6. 成功后 `_drop_observation_raw` 删 `<数据目录>/raw/` 下除 `RAW_KEEP`（`chat.uploads`：聊天附件转写队列）以外的子目录——都是各数据源观察的原始文件（含设备录音 PCM，其 `media_refs` 设备行已在第 3 步删掉）。

第二次开库 `user_version=2`，不再进升级分支。

### 不动的东西

聊天、记忆（`obs:` 引用原样保留，读的地方都是取得到就用、取不到就跳过）、目标、卡片、设置、设备与登录、数据源开关与水位（端上不会把老历史再报一遍）、工作图。不走 forget 钩子。

### 回滚

回退到上一版 Core，并用 `backups/pre-upgrade-v1-<时间>.db` 换回 `pam.db`（`SchemaTooNew` 的提示文案已指向这份副本）。`raw/` 原始文件不在副本里，回滚后老观察的原件引用取不到。
