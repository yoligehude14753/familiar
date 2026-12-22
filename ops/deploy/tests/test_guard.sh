#!/usr/bin/env bash
# 守卫判撞函数自测（纯 bash）：不联网、不 ssh、不写任何文件。
# 覆盖架构评审要求的五类用例：等值 / 前缀 / 大小写 / 空值 / @；另加 heyi 现状（必须放行）与撞正式实例（必须拒）。
# 用法：bash ops/deploy/tests/test_guard.sh       退出码 0 = 全过，1 = 有失败
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY_ROOT="$(cd "$HERE/.." && pwd)"
# shellcheck source=../lib/common.sh
. "$DEPLOY_ROOT/lib/common.sh"   # 只取函数定义；DEPLOY_SSH_OPTS 只是赋值，不会连远端

PASS=0
FAIL=0
pass() { PASS=$((PASS + 1)); printf 'ok   %s\n' "$1"; }
flop() { FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$1"; }

is_true() { # is_true 说明 命令... → 命令必须返回 0
  local name="$1"
  shift
  if "$@"; then pass "$name"; else flop "${name}（应判撞/命中，实际判为安全）"; fi
}
is_false() { # is_false 说明 命令... → 命令必须返回非 0
  local name="$1"
  shift
  if "$@"; then flop "${name}（应判安全，实际判为撞）"; else pass "$name"; fi
}
reject() { # reject 说明 SERVICE PAM_HOME PORT REPO_PATH LIVE_SERVICE LIVE_PORT LIVE_PAM_HOME LIVE_REPO_PATH
  local name="$1" out rc
  shift
  out="$( ( guard_test_only "$@" ) 2>&1 )"
  rc=$?
  if [ "$rc" -eq 0 ]; then
    flop "${name}（守卫放行）"
  else
    pass "$name → $(printf '%s' "$out" | head -1)"
  fi
}
accept() { # accept 说明 ...（必须放行）
  local name="$1" out rc
  shift
  out="$( ( guard_test_only "$@" ) 2>&1 )"
  rc=$?
  if [ "$rc" -eq 0 ]; then
    pass "$name"
  else
    flop "${name}（守卫拒绝：$(printf '%s' "$out" | head -1)）"
  fi
}

# heyi 现状（2026-12-14）：测试 18820 / ~/.pam-test2 / ~/work/familiar-test；正式 18810 / ~/.pam-heyi / ~/work/familiar
T_SVC=pam-core-test.service
T_HOME=/home/ai/.pam-test2
T_PORT=18820
T_REPO=/home/ai/work/familiar-test
L_SVC=pam-core@prod.service
L_PORT=18810
L_HOME=/home/ai/.pam-heyi
L_REPO=/home/ai/work/familiar

echo "== 1 等值"
is_true "path_overlap：同一数据目录" path_overlap "$L_HOME" "$L_HOME"
is_true "path_overlap：只差末尾斜杠算同一路径" path_overlap "$L_HOME/" "$L_HOME"
is_true "port_collide：18810 vs 18810" port_collide 18810 18810
is_true "port_collide：018810 vs 18810（前导零按数值比）" port_collide 018810 18810
is_true "service_collide：同一单元名" service_collide "$L_SVC" "$L_SVC"
is_false "port_collide：18820 vs 18810 不撞" port_collide 18820 18810

echo "== 2 前缀（互为前缀也算撞）"
is_true "path_overlap：测试目录嵌在正式目录下" path_overlap /home/ai/work/familiar/core-test "$L_REPO"
is_true "path_overlap：反向（正式目录嵌在测试目录下）" path_overlap "$L_REPO" /home/ai/work/familiar/core-test
is_true "path_overlap：测试目录把正式目录整个包住" path_overlap /home/ai/work "$L_REPO"
is_false "path_overlap：兄弟目录 familiar / familiar-test 不算撞（末尾补 / 的意义）" path_overlap "$T_REPO" "$L_REPO"
is_true "path_under：测试源码落在测试 core/src 下" path_under "$T_REPO/core/src/pam/__init__.py" "$T_REPO/core/src"
is_false "path_under：正式源码不在测试 core/src 下" path_under "$L_REPO/core/src/pam/__init__.py" "$T_REPO/core/src"

echo "== 3 大小写（路径小写化后再比）"
is_true "path_overlap：大小写变体算撞" path_overlap /HOME/AI/.PAM-HEYI "$L_HOME"
is_true "service_collide：单元名大小写变体算撞" service_collide PAM-CORE@PROD.SERVICE "$L_SVC"
is_false "path_overlap：兄弟目录的大小写变体仍不撞" path_overlap /home/ai/work/FAMILIAR-TEST "$L_REPO"

echo "== 4 空值（缺锚点 = 没守，一律 fail-closed）"
is_true "path_overlap：空串算撞" path_overlap "" "$L_HOME"
is_true "port_collide：空串算撞" port_collide "" 18810
is_true "service_collide：空串算撞" service_collide "" "$L_SVC"
is_false "path_under：空串不算落在" path_under "" "$T_REPO/core/src"
reject "guard：LIVE_PORT 为空 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "" "$L_HOME" "$L_REPO"
reject "guard：LIVE_REPO_PATH 为空 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" ""
reject "guard：LIVE_PAM_HOME 为空 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "" "$L_REPO"
reject "guard：LIVE_SERVICE 为空 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：REPO_PATH 为空 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：PAM_HOME 为空 → 拒" "$T_SVC" "" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"

echo "== 5 @（systemd 模板实例分隔符）"
reject "guard：SERVICE 含 @（pam-core@test.service）→ 拒" pam-core@test.service "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：SERVICE 直接是正式模板实例 → 拒" "$L_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：SERVICE 不以 -test.service 结尾 → 拒" pam-core.service "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：SERVICE 带非法字符 → 拒" 'pam core-test.service' "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"

echo "== 6 heyi 现状与撞正式实例"
accept "guard：heyi 现状放行（18820 / .pam-test2 / familiar-test 对 18810 / .pam-heyi / familiar）" \
  "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：PORT 撞正式 18810 → 拒" "$T_SVC" "$T_HOME" 18810 "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：PAM_HOME 撞正式 → 拒" "$T_SVC" "$L_HOME" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：PAM_HOME 是正式目录子目录 → 拒" "$T_SVC" "$L_HOME/runs/1" "$T_PORT" "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：REPO_PATH 就是正式代码目录 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$L_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：REPO_PATH 嵌在正式代码目录下 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$L_REPO/core-test" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：SERVICE 撞正式单元名 → 拒" "$T_SVC" "$T_HOME" "$T_PORT" "$T_REPO" "$T_SVC" "$L_PORT" "$L_HOME" "$L_REPO"
reject "guard：PORT 非整数 → 拒" "$T_SVC" "$T_HOME" 18a20 "$T_REPO" "$L_SVC" "$L_PORT" "$L_HOME" "$L_REPO"

echo
printf '== 结果：通过 %d / 失败 %d\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
