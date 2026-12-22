# Mika → PUSE：运行中心（并发与优先级，0.3.9.8）

来源：https://github.com/wangzan101/mika ，commit `c8178d218dd13bbaa1a2a78a8bcf43d14a901a20`（2026-11-11），Apache-2.0（本目录 `LICENSE`、`NOTICE`）。设计见 `docs/design/run-center.md`。

## 抄了什么

| PUSE | Mika 来源 | 方式 |
|---|---|---|
| `core/src/pam/model_gate.py` `RetryPolicy`、`transient`、`retry_after_s` | `core/…/agent/RetryPolicy.kt`、`HttpSupport.retryAfterMs` | 逐项翻译：maxRetries 3、base 1s、maxBackoff 8s、retryAfterCap 30s、taskWaitBudget 5min；`ceiling = min(max, base·2^n)`，等 `ceiling/2 + ceiling/2·jitter`；一时的 = 429 / 5xx / 网络错误；Retry-After 只认秒数 |
| `core/src/pam/rpc.py` `chat.stream` 忙时排队 | `app/…/task/FollowUpQueue.kt` `deferOrStart` | 同一对话在跑时来的话排在它后面、那一件结束就接着开，不回「忙」 |
| `core/src/pam/agent.py` 回合收尾取队 | `app/…/task/TaskRegistry.kt` `onEnded` | 同一对话按先后接着开 |

## 改了什么

- RetryPolicy：503 带 Retry-After 也照它等（推理服务重启时会给）；408 / 409 / 425 也算一时的（Core 原来就对它们重试）。
- 连续出错次数记在**模型后端**上，不是每次调用自己数：几路同时撞上同一个后端时一起拉长间隔，退避期间后台调用都在门口等。
- 模型调用重试次数和总等待预算在 Core 里不设上限（`policy()`），由各调用自己的超时（relay `total_timeout_s`、`RATE_LIMIT_WAIT_S`）管。

## 自己补的（Mika 没有）

Mika 单机连云端模型，模型侧只有 429 / Retry-After（`core/…/usage/ProviderAllowance.kt`、`agent/ModelRouter.kt`），没有「模型调用优先级」。PUSE 补了一层模型门（`model_gate.ModelGate`）：按后端记名额、四档排队、用户当面说话插队并撤掉还没吐字的最低档调用、被撤的重做。尽量少：没有令牌桶、没有按用量计费的配额，名额只来自来源配置和 `policies/runs.toml`。
