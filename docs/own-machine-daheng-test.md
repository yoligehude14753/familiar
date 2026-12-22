# 用 daheng 验收「自己的机器装 Core」

本文只列检查项。还没在 daheng 上执行任何命令；装不装、什么时候装由用户决定。

## 默认值已经避开现有部署

`install_core.sh` 默认用 `~/.pam-own`、`~/pam-own`、端口 18820、单元 `pam-core-own.service`，节点名用 `own-<hostname>`；`--data-dir ~/.pam` 和 `--node-id heyi/daheng/mac-local/local` 会直接报错退出。所以在 daheng 上用默认参数装，不会碰 deploy_core.sh 装的 `pam-core.service` / `~/.pam` / 18810。

daheng 的 hostname 是 `heyi`，默认节点名会是 `own-heyi`；想要别的名字就传 `--node-id`。

## 模型

安装时会先跑 `--detect`，把第一个在跑、有模型的引擎写成 provider（`deploy_config <node> --engine-url … --engine-model …`；引擎里的模型名和角色模型名不同时写 `upstream` 映射）。daheng 上探测到的是 GPU0 的 Strata（`127.0.0.1:18099`），直接复用，不起新模型、不碰 GPU1。没有在跑的引擎时新装写 `providers = []`，留给用户在 App 里配。

## 验收前只读检查

```bash
bash install_core.sh --detect
systemctl --user status pam-core.service pam-core-own.service --no-pager
ss -ltn | grep -E ':(18810|18820|18099)\b'
ls -la ~/.pam ~/.pam-own ~/.pam-own/secrets
loginctl show-user "$USER" -p Linger
```

## 装完后的验收点

- `curl -fsS http://127.0.0.1:18820/v1/health` 返回 ok，`core_id` 是节点名
- `ss -ltn` 中 18820 只监听 `127.0.0.1`
- `~/.pam-own/secrets/relay.token` 存在，权限 0600
- `journalctl --user -u pam-core-own.service -n 50` 里有「中继已连上」
- App 用配对码连上后能正常对话

## 2026-11-06 实测结果（分支 claude/own-machine-core 早期版本，隔离参数，fake relay）

当时脚本默认还是 `~/.pam` / 18810，所以手动传了隔离参数；现在这些是默认值。

真 relay 的 `/register` 当时还没上线（`POST /register` 返回 404），中继这一段用 `core/scripts/fake_relay_register.py`（在 daheng 上 127.0.0.1:18899）代替。代码是从本机 rsync 过去的分支代码（`~/pam-own`），没有走 git clone / install-token。

```bash
PAM_HOME=~/.pam-own PAM_REPO_DIR=~/pam-own PAM_PORT=18820 PAM_UNIT=pam-core-own.service \
PAM_RELAY_URL=http://127.0.0.1:18899 PAM_SKIP_BROWSER=1 bash scripts/install_core.sh --join J-test1234
```

| 检查项 | 结果 |
|---|---|
| `pam-core-own.service` | active running |
| `/v1/health`（18820） | `ok: true, auto_login: true`，名册里有 `http://127.0.0.1:18899/h/<host_id>` |
| 监听 | 18820 只在 127.0.0.1 |
| config.toml | providers 只有 `local-qwen` → 18099；`hosts=["127.0.0.1"]`、`port=18820`、`relay_url`、`relay_token_file`、`auto_login=true` 都已写入 |
| 中继注册 | fake relay 收到 `register host_id=ctcgm7xw2xmkqm7a`，token 写入 `~/.pam-own/secrets/relay.token`，权限 0600 |
| `pam host-id` | 输出和注册时的 host_id 一致 |
| 中继长连接 | Core 日志打出 `中继已连上 ws://127.0.0.1:18899/host/<host_id>`，fake relay 持续收到 ping |
| 现有部署 | `pam-core.service` 仍为 disabled，文件没动；`~/.pam` 没动；`pam-ha-tunnel.service` 照常运行 |
| GPU | GPU0 32088 MiB（Strata）、GPU1 4701 MiB，装之前和装之后一样 |
| Linger | yes |

没有覆盖到的部分：git clone + install-token（token 是占位）、真 relay 注册、App 经中继握手对话、云电脑依赖（加了 `PAM_SKIP_BROWSER=1`）、默认参数（会和现有 `pam-core.service` 撞名）。

验收后已执行 `systemctl --user stop/disable pam-core-own.service` 并停掉 fake relay；`~/pam-own`、`~/.pam-own`、`~/.config/systemd/user/pam-core-own.service` 都留着，以后可以复查或删除。

另外，daheng 的 hostname 是 `heyi`（journal 里显示的也是 `heyi`），但 IP 是 192.168.199.118，有两张 5090D，确实是 daheng。

## 2026-11-06 第二轮（--detect、探测写 providers、--secrets-stdin）

- daheng `--detect`：Strata 18099 running（qwen3.8-flash-next-gyro-gyro-s），停着的 ollama 容器 `paper-ollama-18300` 带 `docker start` 命令；2× RTX 5090 D、Ubuntu 22.04.5、128 核、1133 GB、802 GB 空闲。
- daheng `--dry-run --local-src ~/pam-own`：11 步全部「完成」，providers 写 strata 18099，节点 `own-heyi`，单元 `pam-core-own.service`。没有真装（第一轮装的 `pam-core-own.service` 仍是 disabled）。
- 本机全流程（claim 分支 + 本分支合并副本，fake relay，假 vLLM 在 8000 报 `my-local-7b`）：探测到 vllm → provider `local-vllm` + `upstream`，Core 选路实际发 `my-local-7b`；`--secrets-stdin` 传 claim，`owner status` 显示 claim 有效；ps 采样和输出、数据目录里都没有明文 claim；重跑跳过 init / 注册，providers 不重复。
