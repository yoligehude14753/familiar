#!/usr/bin/env bash
# 干什么：把临时 Core 重置成空库，再跑一遍网页首次打开计时（web_timing.mjs），每个场景一条命令。
# 怎么跑：run_web.sh <输出根目录> <场景> [web_timing 的其它参数…]
#   场景：A-lan（已有服务器、局域网免登录）  A-pub（已有服务器、公网入口要已登录设备确认）  B-nomodel（服务器上没有可用模型）
#   每个场景跑两遍：一遍计时（不截中间屏），一遍 --shots 留图。
# 环境变量：FR_HOST 测试机；FR_NAME_A/FR_PORT_A、FR_NAME_B/FR_PORT_B 两个临时 Core 的名字和端口（多人同时量时各用各的）。
# 需要：测试机上按 core_tmp.sh 准备好的 $FR_ROOT；本机到测试机的 ssh 隧道把 FR_PORT_A/B 及各自 +1 转到 127.0.0.1 同端口。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${1:?输出根目录}; SC=${2:?场景}; shift 2
HOST=${FR_HOST:-ai@192.168.199.118}; PA=${FR_PORT_A:-18561}; PB=${FR_PORT_B:-18563}; NA=${FR_NAME_A:-a}; NB=${FR_NAME_B:-b}
remote() { ssh -o ControlPath=none "$HOST" "cd \${FR_ROOT:-\$HOME/pam-first-run} && bash repo/e2e/first_run/core_tmp.sh $*"; }
one() { # one <子目录> <参数…>
  local dir=$1; shift
  case $SC in
    A-lan) remote up "$NA" "$PA" model >/dev/null; node "$HERE/web_timing.mjs" "http://127.0.0.1:$PA" "$OUT/$dir" "$@" ;;
    A-pub) remote up "$NA" "$PA" model >/dev/null; node "$HERE/web_timing.mjs" "http://127.0.0.1:$((PA + 1))" "$OUT/$dir" --approve="http://127.0.0.1:$PA" "$@" ;;
    B-nomodel) remote up "$NB" "$PB" nomodel >/dev/null; node "$HERE/web_timing.mjs" "http://127.0.0.1:$PB" "$OUT/$dir" "$@" ;;
    *) echo "场景：A-lan | A-pub | B-nomodel"; exit 2 ;;
  esac
}
one "web-$SC" --label="网页·${SC}" "$@" || true
one "web-$SC-shots" --label="网页·${SC}（留图）" --shots "$@" >/dev/null || true
echo "图与录屏：$OUT/web-$SC-shots/  计时：$OUT/web-$SC/timeline.md"
