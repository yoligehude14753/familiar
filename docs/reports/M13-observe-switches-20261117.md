# M13 操作记录：daheng 打开 5 个只观察的开关（2026-11-17）

- 授权：用户 11-17 18:40 明确同意改 daheng 线上配置，范围仅限下面 5 个开关。
- 工具：`ops/hotcfg.sh`（`PAM_HA_TOKEN` 指向主工作区 `ops/secrets/ha.token` 以读到 `HA_SERVERS="daheng:daheng"`，只写 daheng）。
- 线上 Core：0.3.9.85（sha 8bf553f7）。没有重启，没有发版。
- 本文不含任何令牌。

## 1. 打开前基线

- 留底测试（daheng，负载 <15 时开跑，分支 `claude/gov-M13-observe-switches` @ 25bb66639）：
  `REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_runtime_netpolicy.py tests/test_task_gate.py tests/jobs_contract/test_jobs_j21_gate.py tests/jobs_contract/test_jobs_j12_reconcile.py tests/jobs_contract/test_jobs_j29_slots_and_option.py" bash ops/release/tools/remote_test.sh core`
  结果：`140 passed in 8.31s`，`REMOTE_TEST PASS 32s`。
- `ops/hotcfg.sh list`：daheng 已有覆盖的域是 `proactive`、`runs`（`runs.toml` 里有用户 11-12/13 加的 `background = 4`、`share_host = 3`，必须保留）；`runtime` 没有覆盖文件。`list` 列的是「已有覆盖文件的域」，不是「支持的域」；两个域是否支持以 `set` 预览通过校验为准（`policies/runtime.toml`、`runs.toml` 在包内都存在，预览均通过）。
- 打开前：`runs.status` 无 `jobs` 块；`/v1/health` `loop_lag_count=50`、`loop_lag_max_ms=9515`、`loop_stall_stacks=22`；在办 1、排队 6。

## 2. 开关与时间（北京时间，hotcfg 日志为 UTC）

| # | 域 / 键 / 值 | 生效时间 | 备份文件（daheng `~/.pam/design/.hotcfg-backup/`） |
|---|---|---|---|
| 1 | `runtime` / `netpolicy.shadow` / `true` | 18:54:16 | `runtime.20261117T105416-63521.absent` |
| 2 | `runs` / `jobs.observe` / `true` | 18:55:01 | `runs.20261117T105501-66982.toml` |
| 3 | `runs` / `jobs.reconcile` / `"report"` | 18:55:39 | `runs.20261117T105539-70236.toml` |
| 4 | `runs` / `jobs.gate_on_registry` / `true` | 18:56:06 | `runs.20261117T105606-72181.toml` |
| 5 | `runs` / `jobs.option.register` / `true` | 19:06:55 | `runs.20261117T110655-39600.toml` |

执行命令（先不带 `--apply` 预览，再带 `--apply`）：

```
ops/hotcfg.sh set runtime netpolicy.shadow true --apply
ops/hotcfg.sh set runs jobs.observe true --apply
ops/hotcfg.sh set runs jobs.reconcile report --apply
ops/hotcfg.sh set runs jobs.gate_on_registry true --apply
ops/hotcfg.sh set runs jobs.option.register true --apply
```

每次 `--apply` 输出「daheng：已生效」（回环 `/v1/health` 的 `design_overrides` 指纹与刚写的一致且 `applied`）。最终指纹：`runs.toml 2074a40f1198`、`runtime.toml 5da1edcdce65`，`proactive.toml` 未动。

## 3. 预览（改前 → 改后）

1. `netpolicy.shadow  false（包内默认） → true`：`runtime.toml` 从无到新增 `[netpolicy] shadow = true`。
2. `jobs.observe  false → true`：`runs.toml` 新增 `[jobs] observe = true`；`[runs] background = 4`、`share_host = 3` 值不变。
3. `jobs.reconcile  "off" → "report"`。
4. `jobs.gate_on_registry  false → true`。
5. `jobs.option.register  false → true`（`[jobs.option] register = true`）。

注意：hotcfg 第一次改 `runs.toml` 时会丢掉文件里手写的两条注释（用户 11-12 / 11-13 的原因说明），值没变；原文件在备份 `runs.20261117T105501-66982.toml` 里。

## 4. 是否热生效（不重启）

读 `runtime/flags.py:value`（`design.policy("runtime").get`，缓存 2 秒）和 `jobs/flags.py:flag`（注释「用到时现取，改文件下一次就生效」，`design.policy("runs").get`）：都是现读，**热生效**。实测：每次 `--apply` 后 5～10 秒内 `runtime.status.flags` 出现 `netpolicy.shadow: True`、`runs.status` 多出 `jobs` 块。因此**没有重启 Core**。

## 5. 各开关核对证据

读法：在 daheng 上用 `core/src/pam/cli_setup.py` 同一条本机回环「内部登录」（不是设备，不进 devices 表）只读调 `runs.status`、`runtime.status`；`kv` 用 `sqlite3 mode=ro` 只读。脚本见 `ops/` 外的临时文件，命令逻辑已写在本节。

1. `netpolicy.shadow`：`runtime.status.flags = {'netpolicy.shadow': True}`；`core.log` 里「判公网影子对照不一致」「影子对照」均 0 条（一致即无日志，属正常结果）。**任务书写的「`runtime.status` 里 netpolicy 计数」线上没有**：线上版本的 `runtime.status` 键是 `boot_id, events, flags, last_reconcile, nesting, observe, pools, records`，没有 `netpolicy.stats()`，所以计数在涨这一点现在查不到（见 §8 问题 1）。
2. `jobs.observe`：`runs.status` 键由 `[failed, gate, model, paused, runs]` 变为 `[failed, gate, jobs, model, paused, runs]`；18:55:10 `jobs.registry = {jobs: 6, by_state: {queued: 6}}`，`runs` 行 6 条、`gate.queued = 6`，数目一致；`last_sync.failed_sources = []`。
3. `jobs.reconcile = "report"`：开后 5 秒内 kv `jobs.reconcile.report` 出现一份报告（`why = "hourly"`，不是 `"boot"`，因为没重启）：`prev 3, resumed 0, requeued 1, failed 0, cancelled 0, ended 2, stale []`，三条 items（2 条 `ended`、1 条 `requeued`，原因均为「登记处已不再列出它」或空），五类计数齐全。首份 `why="boot"` 报告需要重启，本次不做，下次发版重启后自然产生。
4. `jobs.gate_on_registry`：kv `jobs.registry` 里 6 行全是 `via = gate`、`state = queued`、`kind = ingest_batch`，与 kv `task_gate.queue`（6 项）一致；`gate` 容量字段与打开前一致。约 19:03 排队清空后 kv `jobs` 0 行、`task_gate.queue` 空，是正常排空。
5. `jobs.option.register`：开关已生效（`runs.status.jobs.flags.option.register = true`）。登记表里 `option_completion:*` 要等有人发消息触发选项补充才会出现，本次没有发消息、也没有在线上造流量，**证据待自然流量**（19:07 时 0 条）。

## 6. 观察期（开关 4 之后，18:56:06 → 19:07，约 11 分钟）

线上没有 M07 的 `db_lock_wait_count` 字段；看 `/v1/health` 的 `loop_lag_*` 和 `core.log` 的「事件循环卡顿」：

| 时间 | loop_lag_count | loop_lag_max_ms | loop_stall_stacks |
|---|---|---|---|
| 打开前 18:53 | 50 | 9515 | 22 |
| 18:57 | 50 | 9515 | 22 |
| 18:58–19:01 | 53 | 9515 | 24 |
| 19:02–19:07 | 54 | 9515 | 25 |

- 11 分钟内 +4 次卡顿、最大值不变（9515 来自之前）；卡顿都在 300～660ms。该进程累计 50 次 / 约 5.4 小时，日志里夜间按小时统计每小时 300 多条「卡顿」，本次没有明显上升。
- 取了两个新卡顿的栈：一个在 `memory_portrait → forget.overlap`，一个在 `ingest/android → db.write`，都不经过 `jobs/`。
- 结论：未触发回滚条件，开关 4 保持打开。

## 7. 回滚命令

```
ops/hotcfg.sh unset runs jobs.option.register --apply     # 关开关 5
ops/hotcfg.sh unset runs jobs.gate_on_registry --apply    # 关开关 4（登记表等锁升高时先关这个）
ops/hotcfg.sh unset runs jobs.reconcile --apply           # 关开关 3
ops/hotcfg.sh unset runs jobs.observe --apply             # 关开关 2
ops/hotcfg.sh unset runtime netpolicy.shadow --apply      # 关开关 1
ops/hotcfg.sh rollback runs --apply                       # 只回到 runs 最近一次改动之前（即只关开关 5）
```

整体回到改前：依次 `unset` 上面五条；`runs.toml` 的 `background = 4`、`share_host = 3` 不受影响。`PAM_HA_TOKEN` 要指向主工作区 `ops/secrets/ha.token`。

## 8. 发现的问题

1. 任务书 §4 第 1 行说 `runtime.status` 里 `netpolicy` 的计数在涨，但线上版本（以及集成分支 `runtime/env.py:258` 的 `status`）只带 `observe.stats()`，`netpolicy.stats()` 没有接进任何接口。M29 要用新旧对照计数，需要先接一个读口（或照 M29 任务书「跨重启累计计数」一并做）。
2. `ops/hotcfg.sh` 在 worktree 里读不到 `ops/secrets/ha_group.env`（`HA_SERVERS` 为空，报「没有服务器」），要设 `PAM_HA_TOKEN` 指向主工作区的密钥文件；`--host` 写在 `set` 子命令后面会被当成位置参数吞掉（要放 `set` 之前或不用）。
3. `hotcfg` 第一次改 `runs.toml` 丢手写注释（见 §3）。
4. `remote_test.sh` 用同一分支名时 `flock` 与合并官互斥；本次用自己的分支 `claude/gov-M13-observe-switches` 跑，没有撞。
