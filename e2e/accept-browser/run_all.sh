#!/usr/bin/env bash
# 浏览器验收（A1–A7 + N1/N2）在**本条合流线**上的一键复跑入口。
#
# 脚本本体在 ~/Documents/fg-verify/web-accept/（那是这套验收的单一来源，含 run_accept.py / a6 / a7 /
# n1_edition.py / n2_authz.py / seed.py / collect.py）；这里只固化「跑哪条线、产物放哪」这两件与仓库绑定的事，
# 免得每次手敲一长串环境变量。改了验收脚本不用动这个文件；换了 worktree 只改 ACCEPT_WT（本文件自动按仓库位置推）。
#
#   ./e2e/accept-browser/run_all.sh              # 全跑（构建在就复用；库从空跑起）
#   ./e2e/accept-browser/run_all.sh --build      # 强制重建 standard + enterprise 前端
#   ./e2e/accept-browser/run_all.sh --skip A7    # 跳过某阶段（A1A5 A6 A7 N1 N2）
#   ./e2e/accept-browser/run_all.sh --keep-data  # 跑完不清 /tmp/pam-accept-v31*
#
# 端口：18890 主核 / 18891 A6 / 18892 A7 / 18894 enterprise / 18895 管理面 / 18897 401 对照核。
# 收尾只关 --data-dir 指到 pam-accept-v31* 的进程；别人的核一律不动，端口被别人的进程占着直接报错退出。
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WT="$(cd "$HERE/../.." && pwd)"
HARNESS="${ACCEPT_HARNESS:-/Users/yoligehude/Documents/fg-verify/web-accept}"

[ -x "$HARNESS/run_all.sh" ] || {
  echo "找不到验收脚本：$HARNESS/run_all.sh" >&2
  echo "它是这套验收的单一来源；换了机器/目录用 ACCEPT_HARNESS=<目录> 指过去。" >&2
  exit 2
}

exec env ACCEPT_WT="$WT" "$HARNESS/run_all.sh" "$@"
