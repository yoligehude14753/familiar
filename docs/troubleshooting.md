# 排障

每条：**现象**，原因，怎么查或怎么修。先跑 `cd core && uv run pam dev doctor`：它打印数据目录、每个 provider 的地址和 token 文件在不在（不打印值）、`/models` 是否通，再按模型分工各调一次模型。下面多数问题在那里先露出来。

服务器上的 Core 日志在 `<PAM_HOME>/logs/core.log`（user journal 可能不落盘）。自有机器装的 Core 默认 `PAM_HOME=~/.pam-own`、单元 `pam-core-own.service`；平台服务器是 `~/.pam`、`pam-core.service`。

## 连接

**手机或另一台电脑打不开 `http://<服务器 IP>:<端口>`。** Core 只监听 `--host` 给的地址，默认只有 127.0.0.1；`0.0.0.0` 和 `::` 会被拒（`gateway.py` 的 `check_host`）。平台服务器在组配置写 `HA_EXTRA_HOSTS_<node>=<局域网 IP>` 后重新部署；自有机器重跑安装命令加 `--extra-host <局域网 IP>`（可重复）。再查两台是不是同一个网段、服务器防火墙有没有放行端口（`sudo ufw allow 18820/tcp` 之类）。`ss -ltnp | grep 1882` 看实际监听了哪些地址。

**局域网里打开要登录，没有自动进去。** 这是正常的：新设备不管从局域网、tailnet、公网还是中继来，都要口令、加入链接或在已登录的设备上点确认。只有在 Core 那台机器本机上、或这台 Core 还没有任何设备也没设口令时，才免口令进（`[auth] auto_login`，默认 true）。

**所有连接同时断开、端上显示「重新连接」，几十秒后恢复。** 多半是 Core 重启了（部署、`systemctl --user restart`）：关停期间 aiohttp 丢掉所有入站字节，心跳收不到 pong，每条 WS 都以 1006 断开、不发 close 帧。`/v1/health` 的 `epoch` 存在库里，重启不变，不能用来判断重启；看 `grep "pam serve：" <PAM_HOME>/logs/core.log` 的启动行时间。排查过程与其他候选见 [ws-1006-investigation.md](ws-1006-investigation.md)。

**同一台设备的几个标签页一起断开，别的设备没事。** 客户端网络事件（Wi-Fi 换了地址，旧连接半开），心跳 20 + 10 s 后集中关掉。不是服务端问题。

**公网入口打得开，聊天发出去没回音，过一会儿又好了。** 中继长连接比隧道容易断（平均几分钟一次，每次 30 s 内自动重连）。`grep "中继断开" <PAM_HOME>/logs/core.log` 看断开原因：`dead_timeout`（25 s 没回音）、`peer_closed`、`error`。`/v1/health` 的 `loop_lag_count` 在涨说明是 Core 自己卡住，不是网络。

**中继地址回 503 `host_offline`。** 这台 Core 没连着中继：Core 停了、`relay_url` / `relay_token_file` 没配，或者装的时候用了 `--no-relay`（不接中继，只能局域网直连；要接中继就去掉它、带新的配对码重跑安装命令）。

**公网请求一律 403 `lan_only`。** 联网方式切成了「只局域网」（kv `network.mode = lan`）。在局域网里打开设备页的「联网方式」切回「局域网 + 公网」。

**设备页显示「这台设备已从 Familiar 移除」。** 另一台设备在设备页把它移除了，login / refresh 回 403 `device_removed`，端上不再自动重登。点「重新连接」（`rejoin: true`）。

**本机开了 Clash 之类的代理后，`*.sslip.io` 入口连不上。** fake-IP 模式把域名解析到 198.18.x 假地址，TUN 模式还会掐断直连该 IP 的 TLS。Android、Mac 原生自己解析 sslip 并绕开 TUN；Mac 壳内页面走系统 DNS，会换下一个入口。见 [network-policy.md §7](network-policy.md#7-环境限制部署时要知道不在代码里绕)。

## 模型

**设置 › 模型「测试」或聊天回复报错。** 错误按类型给说明（`core/src/pam/model/model_errors.py`），原始错误在「详情」里：

| 类型 | 意思 | 怎么办 |
|---|---|---|
| `connect` | 连不上服务商 | 查 API 地址；服务器在国内、服务商在海外时要配出口代理 `[llm] egress_proxy` |
| `proxy` | 出口代理没连上 | 服务器上 `systemctl --user status familiar-egress`（`egress_tunnel.sh` 装的） |
| `auth` | key 不对或失效 | 重新填 key |
| `quota` | 额度用完 | 充值或换 key |
| `region` / `forbidden` | 服务商限制地区或 key 没权限 | 国内服务器经出口代理；或换 key |
| `rate` | 限流 | 等一会儿 |
| `model` / `bad_request` | 模型名或 API 地址不对 | 对照服务商文档改 |
| `timeout` / `network` / `upstream` | 服务商慢、中途断、或那边出错 | 稍后再试 |
| `config` | 模型还没配 | 设置 › 模型 |

**浏览器任务结束，摘要写「是模型服务没有成功，不是云电脑坏了」。** 同上，是模型调用失败（reason=`model_unavailable`），云电脑本身没问题，按上表的类型处理。

## 云电脑

**浏览器卡片写「云电脑没能启动」，建议里说「要管这台服务器的人来修」。** 运行 Core 的那台 Linux 服务器缺云电脑的组件（卡片上的原因会写缺哪个，如「缺少 websockify」；Core 日志里有一行「云电脑没能启动：…」）。在那台服务器上跑 `cd <代码目录>/core && sudo env "PATH=$PATH" bash scripts/install_browser_linux.sh`，它会装 Xvfb、x11vnc、websockify 和 Chromium；装到哪一步看 `<data-dir>/browser-install.status`（`done` 就好，`failed:没有 sudo 权限` 要有 sudo 的人来跑）。装好后再让 Familiar 打开一次网页，还不行就重启 Core。只读网页文字的任务不需要云电脑。

**建议里说「服务器磁盘快满了」。** 清出空间后再让 Familiar 打开一次。

## 自有机器安装（`core/scripts/install_core.sh`）

**安装中途失败，重跑会不会从头来？** 不会。已完成的步骤记在 `<PAM_HOME>/install.state`，重跑同一条命令从失败那步接着做；`--fresh` 才重新下载代码、装依赖（不删数据和中继令牌）。装完成功后这个文件会删掉。

**「中继注册失败（配对码过期或已用？）」** 配对码一次性、有时效。在 App 里重新生成一条安装命令再跑。不想接中继：用 `--no-relay`（不要 `--join`），只在局域网直连。

**「内存不足 1024 MB」/「磁盘不足 5120 MB」/「安装依赖失败，请检查磁盘空间」。** 预检门槛：内存 ≥ 1 GB、数据目录所在卷剩余 ≥ 5 GB（口径是 `df -P` 的 Available，已扣掉 root 保留块；量的是 `--data-dir` 那个卷，不是 `/`）。5 GB 是给自带 venv（约 1–2 GB）、Playwright 的 Chromium（约 190 MB）、安装包和数据目录增长留的余量，不是实测数。磁盘确实紧的机器可以 `PAM_INSTALL_MIN_FREE_MB=<MB>` 显式改门槛（`0` = 不挡），或者清出空间后重跑。`--dry-run` 不受这个门槛限制：它不写任何东西，空间不够时只打一条警告，照样把六步走完。

**「60s 内 Core 没起来」。** 看提示里那条日志命令：systemd 下 `journalctl --user -u pam-core-own.service -n 50`，`--no-systemd` 时 `tail -50 <PAM_HOME>/logs/serve.out`。常见原因是端口被占（换 `--port`）或 `--extra-host` 给的地址不是本机网卡上的地址（`ip addr` 核对）。

**退出 SSH 登录后 Core 就停了。** 没开 linger。`sudo loginctl enable-linger $USER`（安装脚本会试，没权限时只警告）。

**不想记那么多参数。** `bash self_host.sh` 不提问：端口、局域网地址、数据目录、镜像都自动判断（`--join <配对码>` 接中继、`--local-only` 只听本机），最后调同一个安装脚本；`--dry-run` 只打印要做什么。更省事的是 Mac App › 装到自己的机器，只填 SSH 主机和登录方式。

## 备份（`backup_daily.py`）

**入口监控报「备份」类告警。** 监控按 `MONITOR_BACKUP_HOSTS` ssh 到服务器跑 `backup_daily.py --check`，下面任一条都会报：最新一份超过 `BACKUP_MAX_H`（默认 48 小时）、没有任何备份、数据目录（`PAM_HOME`）所在分区剩余低于 `DISK_MIN_MB`（默认 2048 MB）。在服务器上 `python3 ~/.local/share/familiar/backup_daily.py --check` 看 `problems`；`systemctl --user list-timers familiar-backup.timer` 看定时器在不在、上次什么时候跑；`journalctl --user -u familiar-backup -n 50` 看上次输出。

**备份脚本拒绝运行：「空间不够」。** 跑之前按「数据目录和备份目录所在的分区各要 2 × 要打包的大小 + `BACKUP_RESERVE_MB`（默认 2048 MB）」检查，不够就不写（不会写一半把盘占满）。清掉旧备份（`KEEP_DAYS` 调小）或把 `BACKUP_DIR` 换到大一点的分区。

**拒绝运行：「备份目录在数据目录里面」或「没有 config.toml」。** `BACKUP_DIR` 不能放在 `PAM_HOME` 下面（会把备份打进备份）；`PAM_HOME` 指错了目录时没有 `config.toml`，脚本不备份。

**从备份恢复。** 停 Core → 把 `pam-<主机>-<UTC 时间>.tar.gz` 解到一个空目录（里面的 `*.db` 是做过 `quick_check` 的快照，`backup.json` 记了来源目录和时间）→ 把旧 `PAM_HOME` 挪开、整个换成这个目录 → 启动 Core。日志、缓存、浏览器 profile 不在备份里，Core 会重建。不要把旧目录的 `-wal` / `-shm` 拷进来和快照混用。

## 开发与测试

**Core 测试在本机全过、CI 上失败，或反过来。** `core/tests/conftest.py` 每条用例前清掉代理变量、`PAM_*` / `DIARY_*` 和 `*_API_KEY` / `*_TOKEN` 之类的环境变量，再把 HTTP(S)_PROXY 指向一个不通的端口，让偷偷联网的用例直接失败；`*.example` 域名本地解析成固定地址。真要联网的用例标 `@pytest.mark.live`，`PAM_LIVE=1 uv run pytest -m live` 才跑。

**CI 在 `npm ci` / `uv sync` 之前就失败：「锁文件里有公共源以外的地址」。** `ci/check_lock_registry.sh` 要求 `package-lock.json` 的 `resolved` 都是 `registry.npmjs.org`、`uv.lock` 的源都是 `https://pypi.org/simple`。本机配了镜像源时重新生成锁文件会把镜像地址写进去：`npm install --registry=https://registry.npmjs.org/`、`UV_INDEX_URL=https://pypi.org/simple uv lock`。服务器部署用镜像不受影响（`PAM_UV_INDEX` 只在部署时生效，不改锁文件）。
