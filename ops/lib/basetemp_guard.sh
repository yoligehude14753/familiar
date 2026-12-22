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
