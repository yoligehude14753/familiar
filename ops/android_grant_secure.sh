#!/usr/bin/env bash
# 用途：给手机上的 Familiar 授予 WRITE_SECURE_SETTINGS（只做一次；覆盖安装、OTA 后仍在，卸载才没）。之后 Familiar 自己打开它的无障碍服务，
#       被强行停止 / 一键清理吊销后启动时自己补回（android/.../accessibility/A11yGrant.kt），不用再去系统设置点开关，也不受「受限制的设置」限制。
# 用法：ops/android_grant_secure.sh [serial]；不给 serial 用 adb 默认设备。cn（dev.yoli.pam）与 global（dev.yoli.pam.global）装了哪个授哪个。
# 前提：手机开了 USB 调试并连着这台电脑；小米 / 红米 / HyperOS 还要开开发者选项里的「USB 调试（安全设置）」（要登录小米账号、多数机型要插 SIM），
#       否则 pm grant 报 SecurityException（GRANT_RUNTIME_PERMISSIONS）或不报错但没生效，脚本按 dumpsys 结果判断。
# 只授这一项权限，不改无障碍设置本身：无障碍由 Familiar 下次打开时自己开。
set -euo pipefail
ADB="${ADB:-${HOME}/Library/Android/sdk/platform-tools/adb}"
command -v "${ADB}" >/dev/null 2>&1 || ADB=adb
serial=(); [[ $# -ge 1 ]] && serial=(-s "$1")
perm=android.permission.WRITE_SECURE_SETTINGS
done_any=0 fail=0
for pkg in dev.yoli.pam dev.yoli.pam.global; do
  "${ADB}" ${serial[@]+"${serial[@]}"} shell pm path "${pkg}" 2>/dev/null | grep -q '^package:' || continue
  done_any=1
  out="$("${ADB}" ${serial[@]+"${serial[@]}"} shell pm grant "${pkg}" "${perm}" 2>&1 || true)"
  if "${ADB}" ${serial[@]+"${serial[@]}"} shell dumpsys package "${pkg}" 2>/dev/null | grep -q "${perm}: granted=true"; then
    echo "${pkg}: 已授予 ${perm}；打开一次 Familiar 即自动开启无障碍"
  else
    fail=1
    echo "${pkg}: 授予失败。${out:+系统返回：$(head -1 <<<"${out}")}" >&2
    echo "  小米 / HyperOS：开发者选项里打开「USB 调试（安全设置）」后重插 USB 再试" >&2
  fi
done
[[ ${done_any} -eq 1 ]] || { echo "手机上没装 Familiar（dev.yoli.pam / dev.yoli.pam.global）" >&2; exit 1; }
exit ${fail}
