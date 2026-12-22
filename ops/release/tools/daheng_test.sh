#!/bin/bash
# 名称保留（外部引用太多不重命名）：实际主机由 PAM_BUILD_PROFILE 决定（默认 heyi，见 ops/release/tools/release_env.sh）。
# 干什么：在远端构建机（128 核）上跑当前 worktree 的 Core pytest / web 单测与构建，替代本机跑，日志拉回本机。底层是 remote_test.sh（同步 git 跟踪文件+未提交改动到远端 ~/pam-remote-test/<分支>，临时数据目录，不碰线上 pam-core）。
# 怎么跑：在 worktree 里  DT_PYTEST="tests/test_x.py tests/test_y.py" ~/Documents/pam-muse-ref/tools/daheng_test.sh core     # 定向
#         ~/Documents/pam-muse-ref/tools/daheng_test.sh core web     # Core 全量 + web 单测与构建；最后一行 REMOTE_TEST PASS|FAIL
# 需要：本机 ssh 免密到 PAM_BUILD_HOST（发版同一条路）；远端 ~/.local/bin/uv 与 node。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -uo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 主机默认只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap。
# 降级：单文件拷走时旁边没有 release_env.sh，退回迁移前的默认主机（legacy-default）。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then PAM_ENV_PROFILE_ONLY=1 source "$_release_env"; fi
export REMOTE_HOST="${REMOTE_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"   # 尾值 legacy-default
export REMOTE_SCOPE="${REMOTE_SCOPE:-all}"
export REMOTE_WORKERS="${REMOTE_WORKERS:-32}"
export PAM_SSH_OPTIONS="-o BatchMode=yes -o ConnectTimeout=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT"
export RSYNC_RSH="/usr/bin/ssh $PAM_SSH_OPTIONS"
ssh() { command /usr/bin/ssh $PAM_SSH_OPTIONS "$@"; }
export -f ssh
[[ -n "${DT_PYTEST:-}" ]] && export REMOTE_PYTEST_ARGS="$DT_PYTEST"
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/remote_test.sh" "${@:-core}"
