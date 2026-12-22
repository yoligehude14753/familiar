#!/usr/bin/env bash
# 用途：验证 renew-core 的「单调升级 + 路径自愈」，以及 install_core.py 认改名前的旧包写出的 plist。
#       1) 记的 build 和本包不同且在服务 → 停掉、等端口放开、用新代码起一次；已是这一版、没装、没在服务、开发包都不动；停不掉报 failed。
#       2) 在跑的核 build 更高（两个 .app 共用 label / ~/.pam-solo）→ older，0 次 kill，绝不杀更高版本，也不改写 plist。
#       3) launchd plist 还指着上一个 .app 的 run-core → 先让 install_core.py 原子重写 plist（bootout/bootstrap 一次），
#          服务根本没登记、plist 又指着死路径（App 拖进废纸篓再重装）→ 同样让 installer 重写并重新登记（修 D8）；
#          路径还活着但服务没登记 → 照旧 absent，不抢别人的服务，
#          二次调用直接 current、不再重写；旧包写的 PAMManagedBy / 路径要认得出来，别人的服务（节点不同）要拒绝。
# 用法：bash macos/scripts/test_core_renew.sh     （通过退出 0，失败退出 1）
# 依赖：bash、python3（写/读假 plist、跑 install_core.py）、plutil（mac 自带）。launchctl、curl、python3 都是 PATH 里的桩；
#       假 HOME 由 PAM_USER_HOME 指定 —— 不碰真的 launchd、不碰 ~/Library/LaunchAgents、不碰 ~/.pam-solo，不起任何 Core。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d /tmp/pam-core-renew-XXXXXX)"
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

REAL_PY="$(command -v python3)"
REAL_PLUTIL=/usr/bin/plutil
[[ -x "$REAL_PLUTIL" ]] || REAL_PLUTIL="$(command -v plutil)"

CORE="$T/Familiar.app/Contents/Resources/Core"   # 这一版（新包）
OLD="$T/Retired.app/Contents/Resources/Core"     # 上一个包（改名前的旧包，只要路径像就行）
DATA="$T/data"; HOME_DIR="$T/home"; BIN="$T/bin"
PLIST="$HOME_DIR/Library/LaunchAgents/uk.yoliyoli.pam-solo.plist"
mkdir -p "$CORE" "$OLD" "$DATA" "$BIN" "$HOME_DIR/Library/LaunchAgents"
# install_core.py 写 plist 用的是 resolve() 后的物理路径（macOS 上 /tmp → /private/tmp），断言也按物理路径比
CORE_REAL="$(cd "$CORE" && pwd -P)"; OLD_REAL="$(cd "$OLD" && pwd -P)"
cp "$ROOT/macos/scripts/renew_core.sh" "$CORE/renew-core"
cp "$ROOT/macos/scripts/install_core.py" "$CORE/install_core.py"
# 假 run-core：--prepare 什么都不做；serve 时把本包 build 记进数据目录（真 run-core.sh 的行为，run_core.sh:91）
cat > "$CORE/run-core" <<EOF
#!/bin/bash
[[ "\${1:-}" != --prepare ]] || exit 0
cp "$CORE/build" "$DATA/core-build" 2>/dev/null || true
EOF
# launchctl 桩：loaded 在 = 服务已登记；kill 后旧 Core 还要答 LINGER 次健康检查才退；
# kickstart / bootstrap 起新的（先写 core-build 再服务）；bootout 停掉（端口放开）
cat > "$BIN/launchctl" <<EOF
#!/bin/bash
echo "\$*" >> "$T/launchctl.log"
case "\$1" in
  print) [[ -f "$T/loaded" ]] ;;
  kill) [[ -f "$T/stubborn" ]] || echo "\${LINGER:-0}" > "$T/stopping" ;;
  kickstart) [[ -f "$T/up" ]] || { cp "$CORE/build" "$DATA/core-build"; touch "$T/up"; } ;;
  bootout) rm -f "$T/up" ;;
  bootstrap) [[ -f "$T/stubborn" ]] || { cp "$CORE/build" "$DATA/core-build"; touch "$T/up"; } ;;
esac
EOF
# curl 桩：只回健康检查；up 在 = 在服务
cat > "$BIN/curl" <<EOF
#!/bin/bash
echo "\$*" >> "$T/curl.log"
if [[ -f "$T/stopping" ]]; then
  n=\$(cat "$T/stopping")
  if (( n <= 0 )); then
    rm -f "$T/stopping" "$T/up"
    [[ ! -f "$T/respawn" ]] || cp "$CORE/build" "$DATA/core-build"
  else echo \$((n - 1)) > "$T/stopping"; fi
fi
[[ -f "$T/up" ]]
EOF
# python3 桩：记下 install_core.py 被调了几次，再交给真的 python3
cat > "$BIN/python3" <<EOF
#!/bin/bash
echo "\$*" >> "$T/py.log"
exec "$REAL_PY" "\$@"
EOF
chmod +x "$BIN"/* "$CORE/renew-core" "$CORE/run-core"

reset() {
  rm -f "$T"/{loaded,up,stopping,stubborn,respawn,launchctl.log,curl.log,py.log} \
        "$CORE/build" "$DATA/core-build" "$DATA/pam-core.log" "$PLIST"
  rm -f "$CORE/install-core"
}
run() {
  PATH="$BIN:$PATH" PAM_HOME="$DATA" PAM_USER_HOME="$HOME_DIR" PAM_PORT=18999 PAM_RENEW_WAIT_S="${WAIT:-2}" \
    PAM_LAUNCHCTL="$BIN/launchctl" PAM_PLUTIL="$REAL_PLUTIL" bash "$CORE/renew-core"
}
calls() { cat "$T/launchctl.log" 2>/dev/null | grep -c "^$1" || true; }
heals() { grep -c "install_core.py" "$T/py.log" 2>/dev/null || true; }

# 写一份 launchd plist（同 install_core.py 渲染的形状；旧包那份只差 PAMManagedBy 和 run-core 路径）
write_plist() {  # <run-core 路径> [PAMManagedBy] [PAM_NODE_ID] [PAM_HOME]
  "$REAL_PY" -I - "$PLIST" "${1:-$CORE_REAL/run-core}" "${2:-familiar-desktop}" "${3:-mac-solo}" "${4:-$DATA}" <<'PY'
import plistlib, sys
target, run_core, managed, node, home = sys.argv[1:6]
plist = {
    "Label": "uk.yoliyoli.pam-solo", "PAMManagedBy": managed,
    "ProgramArguments": ["/bin/bash", run_core],
    "WorkingDirectory": run_core.rsplit("/", 1)[0],
    "EnvironmentVariables": {"PAM_HOME": home, "PAM_NODE_ID": node, "PAM_LOCALE": "zh",
                             "PAM_STANDALONE": "1", "PAM_PORT": "18999", "PAM_CORE_LABEL": "uk.yoliyoli.pam-solo"},
    "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Standard", "ExitTimeOut": 20,
    "StandardOutPath": home + "/pam-core.log", "StandardErrorPath": home + "/pam-core.log",
}
with open(target, "wb") as f:
    f.write(plistlib.dumps(plist, sort_keys=False))
PY
}
plist_run_core() {
  [[ -f "$PLIST" ]] || return 0
  "$REAL_PY" -I -c 'import plistlib,sys; print(plistlib.load(open(sys.argv[1],"rb"))["ProgramArguments"][1])' "$PLIST"
}

# 1. 更新后：旧代码的 Core 在服务 → 停掉（SIGTERM）、等它退、用新代码起一次；第二次看就是 current，不再停
reset; touch "$T/loaded" "$T/up"; echo 454600 > "$CORE/build"; echo 454500 > "$DATA/core-build"
[[ "$(LINGER=2 run)" == updated ]] || fail "stale serving core should be renewed"
grep -q "^kill SIGTERM gui/$(id -u)/uk.yoliyoli.pam-solo$" "$T/launchctl.log" || fail "should stop it via launchd with SIGTERM: $(cat "$T/launchctl.log")"
[[ "$(calls kickstart)" == 1 && "$(cat "$DATA/core-build")" == 454600 ]] || fail "should start once on the new code"
(( $(grep -c 18999/v1/health "$T/curl.log") >= 4 )) || fail "should wait until the old core lets go of the port"
grep -q "build 454500 的旧代码（这一版 454600）" "$DATA/pam-core.log" || fail "the reason should go into the core log"
[[ "$(run)" == current && "$(calls kill)" == 1 ]] || fail "after renewing: leave it alone"
echo "ok 1 更新后旧代码的 Core：停掉、等端口、用新代码起一次"

# 2. 更新前那版没记过 build（老版本起的）也算旧代码
reset; touch "$T/loaded" "$T/up"; echo 454600 > "$CORE/build"
[[ "$(run)" == updated && "$(calls kill)" == 1 ]] || fail "a core started by a Familiar that did not record its build is stale"
echo "ok 2 没记过 build 的也换"

# 3. launchd 在等端口时已经自己起了新的：不算停不掉，kickstart 对在跑的服务不起第二个
reset; touch "$T/loaded" "$T/up" "$T/respawn"; echo 454600 > "$CORE/build"; echo 454500 > "$DATA/core-build"
[[ "$(run)" == updated ]] || fail "launchd respawning on its own is fine"
echo "ok 3 launchd 先起了新的也算换好"

# 4. 不该动的：已是这一版 / 没装本机核 / 没在服务（launchd 再起就是新代码）/ 开发包没有 build 号
reset; touch "$T/loaded" "$T/up"; echo 454600 > "$CORE/build"; echo 454600 > "$DATA/core-build"
[[ "$(run)" == current ]] || fail "current build: leave it"
reset; touch "$T/up"; echo 454600 > "$CORE/build"; echo 454500 > "$DATA/core-build"
[[ "$(run)" == absent ]] || fail "no launchd service: nothing to renew"
reset; touch "$T/loaded"; echo 454600 > "$CORE/build"; echo 454500 > "$DATA/core-build"
[[ "$(run)" == down ]] || fail "not serving: launchd starts it on the new code"
reset; touch "$T/loaded" "$T/up"; echo 454500 > "$DATA/core-build"
[[ "$(run)" == dev ]] || fail "no build number: never stale"
# build 号带前导 0 也只是个数字（别让 (( )) 当八进制算，那会把 "08" 直接算崩）
reset; touch "$T/loaded" "$T/up"; printf '0454600\n' > "$CORE/build"; echo 454600 > "$DATA/core-build"
[[ "$(run)" == current ]] || fail "a build number with a leading zero is still just a number"
[[ "$(calls kill)" == 0 && "$(calls kickstart)" == 0 ]] || fail "none of these may stop or start the core"
echo "ok 4 已是这一版、没装、没在服务、开发包：都不动"

# 5. 停不掉（一直在答、记的还是旧的）：报 failed，不 kickstart，下次回前台再来
reset; touch "$T/loaded" "$T/up" "$T/stubborn"; echo 454600 > "$CORE/build"; echo 454500 > "$DATA/core-build"
if out="$(WAIT=1 run)"; then fail "should exit non-zero"; fi
[[ "$out" == failed && "$(calls kickstart)" == 0 ]] || fail "a core that will not stop is reported, not doubled: $out"
echo "ok 5 停不掉：报 failed"

# 6. 双包共存：在跑的核是本包（或更高版本）→ older，0 次 kill、0 次 kickstart、0 次重写 plist
#    （2026-12-08 18:52–18:59 的 8 次重启就是旧包在这里把新核杀了）
reset; touch "$T/loaded" "$T/up"; echo 489649 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$CORE_REAL/run-core"
[[ "$(run)" == older ]] || fail "an older bundle must report older"
[[ "$(calls kill)" == 0 && "$(calls kickstart)" == 0 && "$(calls bootout)" == 0 ]] || fail "an older bundle must not touch the running core"
[[ "$(cat "$DATA/core-build")" == 491642 ]] || fail "the newer build must stay recorded"
echo "ok 6a 旧包（build 更小）：older、0 次 kill"

# 6b. 旧包的 plist 指着自己那份 run-core，也不能顺手改写成「旧的」—— 只比自己大的才动 plist
reset; touch "$T/loaded" "$T/up"; echo 489649 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
[[ "$(run)" == older && "$(calls bootout)" == 0 && "$(calls bootstrap)" == 0 ]] || fail "older bundle must not rewrite the plist either"
[[ "$(plist_run_core)" == "$OLD_REAL/run-core" ]] || fail "the plist must keep pointing where it was"
echo "ok 6b 旧包不改写 plist"

# 6c. build 相同但 plist 指着别的路径：current，不动（同版本不抢 plist）
reset; touch "$T/loaded" "$T/up"; echo 491642 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
[[ "$(run)" == current && "$(calls bootout)" == 0 && "$(calls kill)" == 0 ]] || fail "same build: leave the plist and the core alone"
[[ "$(plist_run_core)" == "$OLD_REAL/run-core" ]] || fail "same build must not rewrite the plist"
echo "ok 6c 同版本不抢 plist"

# 7. 路径自愈：plist 还指着旧包里的 run-core（旧包写的 PAMManagedBy），本包 build 更大 →
#    先 install_core.py 原子重写 plist 一次（bootout + bootstrap 同一个服务），等新 build 就绪；二次调用 current 不再重写
reset; touch "$T/loaded" "$T/up"; echo 491642 > "$CORE/build"; echo 485821 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
[[ "$(run)" == updated ]] || fail "a newer bundle at a different path should rewrite the plist and renew"
[[ "$(plist_run_core)" == "$CORE_REAL/run-core" ]] || fail "the plist should point at this bundle's run-core: $(plist_run_core)"
[[ "$(calls bootout)" == 1 && "$(calls bootstrap)" == 1 ]] || fail "should bootout + bootstrap exactly once: $(cat "$T/launchctl.log")"
[[ "$(calls kill)" == 0 ]] || fail "the installer stops the old one via bootout, no separate kill"
[[ "$(cat "$DATA/core-build")" == 491642 ]] || fail "the new build should be recorded"
grep -q "启动路径还指着 $OLD_REAL/run-core" "$DATA/pam-core.log" || fail "the reason should go into the core log: $(cat "$DATA/pam-core.log")"
[[ "$(heals)" == 1 ]] || fail "install_core.py should be called once: $(cat "$T/py.log" 2>/dev/null)"
[[ "$(run)" == current ]] || fail "after healing the path: current"
[[ "$(calls bootout)" == 1 && "$(calls bootstrap)" == 1 && "$(heals)" == 1 ]] || fail "the second call must not rewrite the plist again"
echo "ok 7 路径不同：先重写 plist 一次，二次调用 current 且不再重启"

# 8. 别人的服务（同 label 但节点不同）：installer 拒绝覆盖 → failed，plist / 服务都不动
reset; touch "$T/loaded" "$T/up"; echo 491642 > "$CORE/build"; echo 485821 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" familiar-desktop mac-other
if out="$(run 2>/dev/null)"; then fail "a foreign service should not be taken over"; fi
[[ "$out" == failed ]] || fail "should report failed: $out"
[[ "$(plist_run_core)" == "$OLD_REAL/run-core" && "$(calls bootout)" == 0 && -f "$T/up" ]] || fail "a foreign service must be left untouched"
echo "ok 8 别人的服务：拒绝覆盖"

# 9. 包里有 install-core（真 .app 里的入口，按包里 uv 的 Python 3.12 解析）时优先走它，不用 PATH 里的 python3
reset; touch "$T/loaded" "$T/up"; echo 491700 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
cat > "$CORE/install-core" <<EOF
#!/bin/bash
echo "install-core \$*" >> "$T/py.log"
exec "$REAL_PY" -I "$CORE/install_core.py" --runtime "$CORE" "\$@"
EOF
chmod +x "$CORE/install-core"
[[ "$(run)" == updated ]] || fail "install-core should be used when the bundle ships it"
grep -q "^install-core --apply" "$T/py.log" || fail "install-core should be preferred: $(cat "$T/py.log")"
[[ "$(plist_run_core)" == "$CORE_REAL/run-core" ]] || fail "the plist should point at this bundle's run-core"
echo "ok 9 包内 install-core 优先"

# 10. 服务没登记、plist 还指着已经不存在的 run-core（App 被拖进废纸篓再重装）：installer 重写 plist 并重新登记（修 D8）
#     以前这里直接 absent 退出：那台机器上点「启动本机核」永远起不来，用户看不出为什么。
reset; echo 491642 > "$CORE/build"
write_plist "$OLD_REAL/run-core" retired-desktop   # 旧包那份 run-core 已经没了（目录在、文件不在）
[[ ! -e "$OLD_REAL/run-core" ]] || fail "the retired bundle's run-core should not exist"
[[ "$(run)" == updated ]] || fail "a dead plist without a loaded service should be repaired: $(cat "$DATA/pam-core.log" 2>/dev/null)"
[[ "$(plist_run_core)" == "$CORE_REAL/run-core" ]] || fail "the plist should point at this bundle: $(plist_run_core)"
[[ "$(calls bootstrap)" == 1 && "$(calls kill)" == 0 ]] || fail "repair = bootstrap once, no kill: $(cat "$T/launchctl.log")"
grep -q "还指着已经不存在的 $OLD_REAL/run-core" "$DATA/pam-core.log" || fail "the reason should go into the core log"
echo "ok 10 没登记 + plist 指着死路径：重写并重新登记"

# 10b. 服务没登记、plist 指着还活着的路径：照旧 absent，不抢（那可能是另一份装在正常跑）
reset; echo 491642 > "$CORE/build"
write_plist "$CORE_REAL/run-core"
[[ "$(run)" == absent ]] || fail "a live plist without a loaded service is still absent"
[[ "$(calls bootstrap)" == 0 && "$(calls bootout)" == 0 ]] || fail "absent must not touch the service: $(cat "$T/launchctl.log" 2>/dev/null)"
echo "ok 10b 没登记 + plist 路径还活着：absent，不动"

# 10c. 旧包 + 失效路径：数据目录记的是更高版本 → 拒绝自愈（older），绝不重新登记旧代码（run_core.sh 会把 core-build 写回旧值）
reset; echo 485821 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
[[ "$(run)" == older ]] || fail "an older bundle must not re-register itself over a newer recorded build: $(cat "$DATA/pam-core.log" 2>/dev/null)"
[[ "$(plist_run_core)" == "$OLD_REAL/run-core" ]] || fail "an older bundle must not rewrite the plist"
[[ "$(calls bootstrap)" == 0 && "$(calls bootout)" == 0 && "$(calls kill)" == 0 ]] || fail "an older bundle must not touch the service"
[[ "$(cat "$DATA/core-build")" == 491642 ]] || fail "the newer build must stay recorded"
grep -q "更高版本的核（491642 > 485821）" "$DATA/pam-core.log" || fail "the refusal should be logged: $(cat "$DATA/pam-core.log")"
echo "ok 10c 旧包 + 失效路径：单调判定优先，拒绝自愈"

# 10d. 同版本 + 失效路径：照旧自愈（重写并重新登记）
reset; echo 491642 > "$CORE/build"; echo 491642 > "$DATA/core-build"
write_plist "$OLD_REAL/run-core" retired-desktop
[[ "$(run)" == updated ]] || fail "the same build must still be repaired: $(cat "$DATA/pam-core.log" 2>/dev/null)"
[[ "$(plist_run_core)" == "$CORE_REAL/run-core" ]] || fail "the same build should rewrite the plist onto this bundle"
[[ "$(calls bootstrap)" == 1 && "$(calls kill)" == 0 ]] || fail "repair = bootstrap once, no kill"
echo "ok 10d 同版本 + 失效路径：照旧自愈"

# 10e. FIX-MAC-AGENT（用户机上的现场）：服务还登记着、plist 指着已经不存在的 run-core、同版本、端口没答话
#      → launchd 在 spawn 阶段就 chdir 失败（EX_CONFIG=78）、每 ThrottleInterval 重试一次（实测 runs=2276）。
#      以前这里走到「这一版就是记的那一版」只报 down，壳拿到 down 什么都不做，那条坏 plist 永远留着。
reset; echo 491642 > "$CORE/build"; echo 491642 > "$DATA/core-build"
touch "$T/loaded"          # launchd 里登记着这个 label（正在重试），但起不来：没有 $T/up
write_plist "$OLD_REAL/run-core" retired-desktop
[[ ! -e "$OLD_REAL/run-core" ]] || fail "this case needs the recorded run-core to be gone"
[[ "$(run)" == updated ]] || fail "a registered agent on a dead path must be repaired: $(cat "$DATA/pam-core.log" 2>/dev/null)"
[[ "$(plist_run_core)" == "$CORE_REAL/run-core" ]] || fail "the plist should be rewritten onto this bundle: $(plist_run_core)"
[[ "$(calls bootout)" -ge 1 && "$(calls bootstrap)" == 1 ]] || fail "repair = bootout + bootstrap once: $(cat "$T/launchctl.log")"
grep -q "但它已经不在了" "$DATA/pam-core.log" || fail "the reason should go into the core log: $(cat "$DATA/pam-core.log")"
echo "ok 10e 已登记 + plist 指着死路径（用户机现场）：重写 plist 并重新登记，不再只报 down"
echo "PASS test_core_renew.sh"
