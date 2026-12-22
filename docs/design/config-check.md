# 配置写错时把关（core/src/pam/conf/config_check.py）

写错一个键不该让 Core 起不来，也不该让调度空转、审批卡一出来就过期。范围和类别照功能盘点的配置面定稿（D33 附表 A）。

## 三类写错

| 类别 | 哪些 | 怎样 |
|---|---|---|
| 甲：不启动 | TOML 语法错 / 不是 UTF-8；`[agent] approval_timeout_s` 不是 0 或 60–3600；`[gateway] port`、`internet_port` 不在 1024–65535；`[[providers]]` 没写 `base_url` 或不是 http(s)；以及原来就拒绝启动的（`[desktop] runtime`、`[inspiration] source`、出口代理、搜索后端名、语言） | `pam` 命令打印一行「配置写错了：{文件或环境变量} [段] 键 = 原值，应为 …。改好后重新启动。」，退出码 78，不打 Python 栈 |
| 乙：用默认值跑 | 其余键类型不对（`64.9` 写给整数、字符串写给数）、越界（`tick_s = 0`、`max_results = 0`）、互相矛盾（总超时小于读超时、搜索后端超时不小于工具超时、工具超时不比命令超时大 10 秒）、时间表和时区写错、`[models.effort]` 不是 low / medium / high、`[[providers]] concurrency` 不是 1–64 的整数 | 这个键用默认值（矛盾时相关的几个都用默认），记一条警告 |
| 丙：不认识 | 不认识的段、键、`[modules]` 模块编号、`PAM__<段>__<键>` 名字 | 忽略，记一条警告 |

警告点名来源（`config.toml [段] 键` 或 `环境变量 PAM__…`）、原值和实际用了什么；启动日志每条一次，`/v1/health` 的 `config_warnings`（带登录令牌才给）和 `pam doctor` 列出全部。不发通知（运维的事）。

## 运行中读的

- `[free_compute]`、`[compute_share]` 每次用到时重读（`read_section`，按修改时间和大小缓存）。文件改坏了用上一次读成功的值并警告，不再静默当空（原来改坏一个字就等于把这几项全关了）。
- 参数文件里的值和界面同一套校验：`memory.toml review.schedule`、`goals.toml bookkeeping.schedule`、`ingest.toml summarize.schedule / ttl.schedule` 写错用默认时间表（原来在建作业时抛错，Core 起不来）；`approvals.toml timeout_s / payment_timeout_s` 不是正数用 600；`proactive.toml` 安静时段格式错或起止相同照旧按没有安静时段，但进警告；`ideas.toml expiry.min/max_ttl_hours` 写反、`tools.toml loop.repeat_warn / repeat_stop` 写反，两项都按默认；`vision.toml` 和 `[image_limits]` 的坏值丢掉用上一级并警告。
- `policies/runs.toml runs.background = 0` 当作后台总暂停，`background.blocked()` 和后台总览的 `blocked` 说清是这一项；手机三项（`phone.default_max / max / max_live`）至少 1。

## 三类用户

- 只有云端 key、用朋友算力的：一般不碰 `config.toml`，默认文件没有任何警告。
- 自己有服务器的：写错时 Core 照常跑、`pam doctor` 告诉他哪一行错了；只有会放宽安全或把数据放错地方的几项才拒绝启动，并且只说一行原因。

## 没做

`pam config show / check`、运行中每 30 秒比对「改过要重启」清单、开发者选项顶部的警告行、systemd 单元 `RestartPreventExitStatus=78`（动部署脚本，今晚连续发版中不改）。
