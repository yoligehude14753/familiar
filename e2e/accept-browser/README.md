# 浏览器验收（A1–A7 + N1/N2）

一句话：`./e2e/accept-browser/run_all.sh` 从**空 data-dir** 起隔离环境（`:18890` + 各自独立 data-dir）跑完全部浏览器验收，
结论写进 `~/Documents/fg-verify/wave11/accept-prep/result.json`，跑完自己关进程、清 data-dir；脚本退出码就是验收结论。

- **脚本单一来源**：`~/Documents/fg-verify/web-accept/`
  （`run_accept.py` A1–A5、`a6_review.py`、`a7_fork_c4.py`、`n1_edition.py`、`n2_authz.py`、`seed.py`、`collect.py`）
- **本目录只固化与环境绑定的事**：worktree 路径（`ACCEPT_WT`）。换了 worktree 不改脚本，改这一个变量。
- **播种要能自证**：`seed.py` 用产品自己的 RPC 建数据（1 项目 / 3 成员 / 3 版迭代 / 1 次检视 / 1 条会话 / 1 交付物 / 1 访客链接），
  再用 `projects.page` ≥1、`iterations.list` ≥3、`reviews.get=done`、`sessions.read` 有正文、`shares.create` 有 tok、
  `/v1/shared/<tok>/` 有 members[]/deliverables[] 逐项核对；`run_accept.py` 的 `seed_preflight()` 在断言前再核一遍，
  不过就直接退出 2。**「页面起来了但库里没数据」不是产品结论**，这一层必须先挡住。
- **配置**：`[auth] auto_login=true`（401 对照核为 false）；`[modules]` 全开，清单实时读
  `core/src/pam/modules/REGISTRY.toml`，不在脚本里写死。
- **不要用 bundled chromium**：这台机器上打开组页面会 SIGSEGV，脚本统一 `channel="chrome"` + `--no-sandbox`。
- **不要用 `import pam` 的默认路径**：`core/.venv` 里装的是指向另一份 worktree 的 editable 包，
  脚本一律 `PYTHONPATH=<本 worktree>/core/src`（与门禁命令 `PYTHONPATH=src .venv/bin/python -m pytest` 同一口径）。
- **SW 一律屏蔽**：验收用 `service_workers="block"`，避免上一轮的 `sw.js` 缓存旧 bundle 造出「字段全空」的假红。
- 端口占用时脚本会明确报错退出，**不静默复用别人的核**；上一轮自己没关干净的核会按 `data-dir/core.json` 的 pid
  或进程命令行里的 `--data-dir pam-accept-v31*` 认领后收掉。
- **不要并行跑两轮**：端口与 data-dir 固定，同时跑会互相清库。
