#!/bin/bash
# 干什么：一条命令改服务器组各台 Core 的参数覆盖文件（后台功能总开关、客户端下发配置、各领域阈值），热生效、不发版（docs/design/hotcfg.md §3）。
#   set / unset / rollback 默认只预览（写到哪几台、改前改后的值），加 --apply 才写（同 scripts/release.sh）；写时每台先备份、记日志（谁、何时、改了什么），
#   写完在那台上走回环读 /v1/health 核对 Core 吃上了；支持 diff / rollback。逻辑在 ops/hotcfg.py。
# 怎么跑：ops/hotcfg.sh set goals history.pull false        先看预览，确认后 ops/hotcfg.sh set goals history.pull false --apply
#         ops/hotcfg.sh unset features feed --apply         ops/hotcfg.sh diff features      ops/hotcfg.sh rollback features --apply
#         ops/hotcfg.sh get client | list | log [条数]       --host 别名,… 只改这几台；--dry-run 是旧写法，等于不加 --apply
# 需要：组配置 ops/secrets/ha_group.env 的 HA_SERVERS（经 ops/ha_env.sh 读，不在这里写主机）；ssh 免密；Python 3.11+（没有就用 core 的 uv 环境）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$HERE/ha_env.sh"
export REPO HA_SERVERS PAM_REMOTE_HOME PAM_PORT
# ssh 非交互 shell / 绝对路径调 uv 时 PATH 不含 ~/.local/bin（uv 的默认安装位置），exec uv 会 127：脚本自己补，不靠使用者记得
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) PATH="$HOME/.local/bin:$PATH" ;; esac
export PATH
if python3 -c 'import sys, tomllib; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  exec python3 "$HERE/hotcfg.py" "$@"
fi
exec uv run --project "$REPO/core" python "$HERE/hotcfg.py" "$@"
