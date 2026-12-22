# nanoMuse 来源：ops 包

nanoMuse（GPL-3.0-or-later）commit `f86708a`。拷过来或改写的代码在 PUSE 文件里带 `出处：nanoMuse <原路径>` 注释；下表最后几行只借了做法或文档结构，没有拷代码。

| PUSE 文件 | nanoMuse 原文件 | 改了什么 |
|---|---|---|
| `ops/self_host.sh`（`lan_address`、`ask`、`ask_secret`） | `scripts/self-host.sh` | 问题换成 PUSE 的（配对码可留空 = 不接中继、局域网地址、端口、数据目录、claim）；不自己装，最后调 `core/scripts/install_core.sh --local-src`，sudo 口令和 claim 经 stdin 交给它 |
| `ops/backup_daily.py`（`capacity`） | `cloud/deploy/nanomuse-hk/backup_preflight.py` 的 `inspect_capacity` | 只留「按文件系统去重、每个要 2 × 大小 + 预留」这一段；打包、SQLite 快照、保留与 `--check` 是 PUSE 自己写的 |
| `ops/ci/check_lock_registry.sh` | `.github/workflows/ci.yml` 的「Lock files resolve against the public registry only」 | 从 workflow 内联步骤抽成脚本，`verify_build.sh` 也调；加了 `uv.lock` 只许 `https://pypi.org/simple` |
| `core/tests/conftest.py`（`_example_hosts_resolve_offline`） | `tests/conftest.py` | 原样思路：`*.example` / `example.com` 本地解析成固定地址 |
| `core/tests/conftest.py`（`_own_environment`、死代理、`live` 标记） | `tests/conftest.py` | 清的变量换成 PUSE 的（`PAM_*`、`DIARY_*`、`HA_SHARE_RELAY_URL`、`*_API_KEY` / `*_TOKEN` 等，留下测试自己用的 `PAM_TEST_*` 等）；`@pytest.mark.live` 的用例不清，`PAM_LIVE=1` 才跑 |
| `core/scripts/deploy_core.sh`（重启后等 health） | `scripts/self-host.sh` 的 health 轮询 | 只借做法：`sleep 3` 一次判定改成最多 30 × 2 s 轮询 `/v1/health` |
| `docs/troubleshooting.md` | `docs/troubleshooting.md` | 只借「现象加粗 → 原因 → 命令」的写法；内容全是 PUSE 的 |
| `docs/parity.md` | `docs/parity.md` | 只借图例和「取并集」的规则；表是对着 PUSE 三端代码重新核的 |
| `docs/design/account-data.md` | `docs/sync.md`（C12） | 只借「每样状态 × 每个事件」的表格形状；PUSE 没有登出和删号，事件换成被移除 / 换 Core / 重置 / 重装 |
