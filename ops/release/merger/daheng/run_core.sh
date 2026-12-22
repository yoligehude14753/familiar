#!/bin/bash
# daheng 上 ~/pam-merge0393/run_core.sh <标签>：在 ~/pam-merge0393/repo 跑 Core 全量 pytest，结果写 logs/core-<标签>.log，通过写 PASSED-core
set -uo pipefail
R=~/pam-merge0393/repo; L=~/pam-merge0393/logs; mkdir -p $L
exec 9>~/pam-merge0393/core.lock; flock -n 9 || { echo "core 已有一次在跑"; exit 3; }
TAG=$1; LOG=$L/core-$TAG.log
# pytest 的 basetemp 固定在 /tmp/pt-<校验和>，跑完（成败/中断）由 trap 清；不指定的话每次全量在 /tmp/pytest-of-ai 留 15–17 GB（11-20 daheng 磁盘盘点）
# >>> basetemp-guard（规范副本：ops/lib/basetemp_guard.sh；remote_test.sh 和 release/merger/daheng/run_core.sh 里各内联一份，core/tests/test_ops_scripts.py 校验三份逐字相同）
# 测试用的 pytest --basetemp 跑完必须删掉，否则每跑一次全量在 daheng 的 /tmp 留 15–17 GB（11-20 盘点：每天净增约 95 GB）。
# PAMT_TMP 只给单测改 /tmp 的位置，线上不设。
# 用法：先 `trap 'pamt_finish "$BT" "${PT_RC:-}"' EXIT; trap 'PT_RC=intr; exit 143' HUP INT TERM`，pytest 跑完把它的退出码放进 PT_RC。
# 只删自己这次指定的路径，且必须在白名单前缀之下：/tmp/pamt-* /tmp/pt-* ~/pam-remote-test/<本次>/build/bt；成功或被中断立刻删，失败留现场（全机只留最近 1 份，其余带标记的同类目录删掉）。
pamt_safe() {
  case "$1" in *..*|*[[:space:]]*|"") return 1 ;; esac
  case "$1" in "${PAMT_TMP:-/tmp}"/pamt-?*|"${PAMT_TMP:-/tmp}"/pt-?*|"$HOME"/pam-remote-test/?*/build/bt|"$HOME"/pam-remote-test/?*/build/bt/?*) return 0 ;; esac
  return 1
}
pamt_finish() {
  local bt="$1" rc="${2:-}" d
  pamt_safe "$bt" || { echo "basetemp 不在白名单前缀下，不清理：$bt" >&2; return 0; }
  [ -d "$bt" ] || return 0
  case "$rc" in
    0|intr) rm -rf -- "$bt" ;;
    *) touch "$bt/.pam-keep-fail"
       for d in "${PAMT_TMP:-/tmp}"/pamt-* "${PAMT_TMP:-/tmp}"/pt-*; do [ "$d" != "$bt" ] && [ -f "$d/.pam-keep-fail" ] && pamt_safe "$d" && rm -rf -- "$d"; done ;;
  esac
  return 0
}
# <<< basetemp-guard
BT="/tmp/pt-$(printf %s "$TAG-$(git -C $R rev-parse HEAD)" | cksum | cut -d' ' -f1)"; PT_RC=""
trap 'pamt_finish "$BT" "${PT_RC:-}"' EXIT; trap 'PT_RC=intr; exit 143' HUP INT TERM
export UV_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ UV_LINK_MODE=copy CUDA_VISIBLE_DEVICES="" PAM_TEST_LAT_SCALE=${PAM_TEST_LAT_SCALE:-3}
export PATH="$R/core/.venv/bin:$HOME/.local/bin:$HOME/pam-android-build/tools/node/bin:/usr/bin:/usr/local/bin:/bin"
cd $R/core
{ echo "# $(date '+%F %T') HEAD=$(git -C $R rev-parse HEAD) python=$(command -v python)"
  if [ ! -x .venv/bin/pytest ]; then
    seed=$(ls -td ~/pam-remote-test/*/core/.venv | head -1); rm -rf .venv; cp -a "$seed" .venv; echo "# venv 拷自 $seed"
    me=$(cd .venv && pwd); for f in .venv/bin/*; do [ -f "$f" ] && [ ! -L "$f" ] && head -c2 "$f" | grep -q '#!' && sed -i "1s|^#!.*/core/\.venv/bin/python|#!$me/bin/python|" "$f"; done
  fi
  timeout 600 uv sync --quiet --frozen 2>&1 || { echo "UV_SYNC_FAIL"; exit 1; }
  export PATH="$R/core/.venv/bin:$PATH"
  echo "# python=$(command -v python) $(python -V)"
  nice -n 10 python -m pytest -q -rA -p no:cacheprovider --basetemp="$BT" -n ${WORKERS:-32} --dist loadfile ${EXTRA:-}
  rc=$?; PT_RC=$rc; echo "# pytest rc=$rc $(date '+%F %T')"
  [ $rc = 0 ] && git -C $R rev-parse HEAD > ~/pam-merge0393/PASSED-core
  exit $rc
} > $LOG 2>&1
