#!/bin/bash
# install_core.py 的 launchd 登记测试（修 D8：Mac 把 App 拖进废纸篓后留下的僵尸 launchd）。不碰真的 launchd、不碰 ~/Library。
# 覆盖：
#   1) 首次安装：只写一份 plist 并 bootstrap 一次（不 bootout）；
#   2) OTA 覆盖升级 / 同版本重装：plist 内容一样就不再重写、不重启服务（壳配置与 .pam-solo / .pam-own 都保留）；
#   3) D8-a 失效路径：旧 plist 指着废纸篓里的 run-core → 自动重写成新路径（bootout 一次 + bootstrap 一次）；
#   4) D8-b 僵尸服务：plist 文件没了、launchd 里还登记着这个 label → 先 bootout 再装（以前直接报错，用户从此装不上）；
#   5) D8-c 读不出来的 plist（旧版非原子写留下的半个文件）→ 挪成 .broken-* 再重写；
#   6) D8-d 同一份数据目录上上一版 App 的死服务（另一个 label）→ 注销 + 文件挪成 .zombie-*，活的兄弟不碰；
#   7) 别人的服务（同 label、节点不同）仍然拒绝覆盖，一个 launchctl 动作都不做；
#   8) 不带 --apply 只打印计划（认得出失效 plist / 僵尸兄弟，但不动任何文件、不调 launchctl）；
#   9) 重装后数据目录不动：~/.pam-solo 与 ~/.pam-own 里的文件都还在，旧 ~/.pam 只作保留路径报告。
# 用法：bash macos/scripts/test_install_core_plist.sh
# 依赖：bash、python3、plutil（mac 自带）。launchctl 是 PATH 里的桩。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d /tmp/pam-install-core-plist-XXXXXX)"
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok $*"; }

REAL_PY="$(command -v python3)"
REAL_PLUTIL=/usr/bin/plutil
[[ -x "$REAL_PLUTIL" ]] || REAL_PLUTIL="$(command -v plutil)"

CORE="$T/Familiar.app/Contents/Resources/Core"       # 这一版装在哪
TRASH="$T/.Trash/Familiar.app/Contents/Resources/Core"  # 被拖进废纸篓的那份（路径还在 plist 里，文件已经没了）
DATA="$T/home/.pam-solo"
OWN="$T/home/.pam-own"
HOME_DIR="$T/home"; BIN="$T/bin"
LA="$HOME_DIR/Library/LaunchAgents"
PLIST="$LA/uk.yoliyoli.pam-solo.plist"
mkdir -p "$CORE" "$DATA" "$OWN" "$BIN" "$LA"
CORE_REAL="$(cd "$CORE" && pwd -P)"
# install_core.py 把 user_home / data_home 都 resolve() 成物理路径（macOS 上 /tmp → /private/tmp），断言也按物理路径比
HOME_REAL="$(cd "$HOME_DIR" && pwd -P)"; LA_REAL="$HOME_REAL/Library/LaunchAgents"
cp "$ROOT/macos/scripts/install_core.py" "$CORE/install_core.py"
# 假 run-core：只认 --prepare（真 run-core.sh 在这一步准备数据目录 / 迁移，这里什么都不做）
cat > "$CORE/run-core" <<'EOF'
#!/bin/bash
[[ "${1:-}" != --prepare ]] || exit 0
EOF
chmod +x "$CORE/run-core"
# launchctl 桩：print / bootout / bootstrap 都记账，服务"登记"状态用 $T/loaded-<label> 表示
cat > "$BIN/launchctl" <<EOF
#!/bin/bash
echo "\$*" >> "$T/launchctl.log"
case "\$1" in
  print) k="\${2##*/}"; [[ -f "$T/loaded-\${k%.plist}" ]] ;;
  bootout) k="\${2##*/}"; rm -f "$T/loaded-\${k%.plist}" ;;
  bootstrap) k="\${3##*/}"; touch "$T/loaded-\${k%.plist}" ;;
esac
EOF
chmod +x "$BIN/launchctl"

PLAN="$T/plan.json"
run() {  # run [--apply] [--label L] [--port P]
  PATH="$BIN:$PATH" PAM_LAUNCHCTL="$BIN/launchctl" PAM_PLUTIL="$REAL_PLUTIL" \
    "$REAL_PY" -I "$CORE/install_core.py" --runtime "$CORE" --standalone --user-home "$HOME_DIR" \
    --data-home "$DATA" --label uk.yoliyoli.pam-solo --port 18820 --locale zh "$@" > "$PLAN" 2>&1
}
calls() { local n; n="$(grep -c "^$1" "$T/launchctl.log" 2>/dev/null || true)"; echo "${n:-0}"; }
plan() { "$REAL_PY" -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get(sys.argv[2]))' "$PLAN" "$1"; }
reset() {
  rm -f "$T"/launchctl.log "$T"/loaded-* "$PLAN"
  rm -f "${LA:?}"/*.plist "${LA:?}"/*.plist.zombie-* "${LA:?}"/*.plist.broken-*
  mkdir -p "$LA"
}
# 写一份 launchd plist（形状同 install_core.py 渲染出来的；label / 节点 / 数据目录可换，用来写「别人的服务」）
write_plist() {  # <文件> <run-core 路径> <label> <node> <PAM_HOME>
  "$REAL_PY" -I - "$@" <<'PY'
import plistlib, sys
target, run_core, label, node, home = sys.argv[1:6]
plist = {
    "Label": label, "PAMManagedBy": "familiar-desktop",
    "ProgramArguments": ["/bin/bash", run_core],
    "WorkingDirectory": run_core.rsplit("/", 1)[0],
    "EnvironmentVariables": {"PAM_HOME": home, "PAM_NODE_ID": node, "PAM_LOCALE": "zh",
                             "PAM_STANDALONE": "1", "PAM_PORT": "18820", "PAM_CORE_LABEL": label},
    "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Standard", "ExitTimeOut": 20,
    "StandardOutPath": home + "/pam-core.log", "StandardErrorPath": home + "/pam-core.log",
}
open(target, "wb").write(plistlib.dumps(plist, sort_keys=False))
PY
}
# 同上，但 ProgramArguments 完全自定义（用来造「别人的正常服务」「带输出文件参数的自家服务」）
write_plist_args() {  # <文件> <label> <node> <PAM_HOME> <arg0> [arg1 ...]
  "$REAL_PY" -I - "$@" <<'PY2'
import os, plistlib, sys
target, label, node, home = sys.argv[1:5]
args = list(sys.argv[5:])
plist = {
    "Label": label, "PAMManagedBy": "familiar-desktop",
    "ProgramArguments": args,
    "WorkingDirectory": home,
    "EnvironmentVariables": {"PAM_HOME": home, "PAM_NODE_ID": node, "PAM_LOCALE": "zh",
                             "PAM_STANDALONE": "1", "PAM_PORT": "18820", "PAM_CORE_LABEL": label},
    "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Standard", "ExitTimeOut": 20,
    "StandardOutPath": home + "/pam-core.log", "StandardErrorPath": home + "/pam-core.log",
}
open(target, "wb").write(plistlib.dumps(plist, sort_keys=False))
PY2
}
plist_prog() { "$REAL_PY" -I -c 'import plistlib,sys; print(plistlib.load(open(sys.argv[1],"rb"))["ProgramArguments"][1])' "$1"; }
plist_count() { ls -1 "$LA"/*.plist 2>/dev/null | wc -l | tr -d ' '; }

# 数据目录里的东西（.pam-solo 的会话数据、.pam-own 的远端核数据）安装前后必须一模一样：重装不许碰它们
echo secret > "$DATA/core-build"; echo dirs > "$DATA/nodes.json"; echo own > "$OWN/familiar.env"

# 1. 首次安装：写一份 plist、bootstrap 一次，不 bootout
reset
run --apply || fail "first install should succeed: $(tail -3 "$PLAN")"
[[ -f "$PLIST" ]] || fail "should write the plist"
[[ "$(plist_prog "$PLIST")" == "$CORE_REAL/run-core" ]] || fail "plist should point at this bundle: $(plist_prog "$PLIST")"
[[ "$(calls bootstrap)" == 1 && "$(calls bootout)" == 0 ]] || fail "first install: exactly one bootstrap, no bootout: $(cat "$T/launchctl.log")"
[[ "$(plan stale_plist)" == None && "$(plan plist_rewritten)" == True ]] || fail "fresh install: nothing stale, nothing to compare against"
ok "1 首次安装：一份 plist + bootstrap 一次"

# 2. OTA 覆盖升级 / 同版本重装：plist 已经指着本包、内容一样 → 不重写、不重启（不进首屏、不重弹导览的壳侧前提）
reset
run --apply || fail "first install should succeed: $(tail -3 "$PLAN")"
: > "$T/launchctl.log"                          # 清掉上一次的记账
run --apply || fail "reinstall should succeed"
[[ "$(plan plist_rewritten)" == False ]] || fail "installing over itself must not rewrite the plist"
[[ "$(calls bootout)" == 0 && "$(calls bootstrap)" == 0 ]] || fail "OTA 覆盖：不许停服务 / 重新 bootstrap: $(cat "$T/launchctl.log")"
[[ "$(plan stale_plist)" == None ]] || fail "OTA 覆盖：plist 不失效"
ok "2 OTA 覆盖升级 / 同版本重装：不动 plist、不重启服务"

# 3. D8-a：旧 plist 指着废纸篓里的 run-core（App 被拖进废纸篓 + 重装）→ 自动重写成新路径
reset
write_plist "$PLIST" "$TRASH/run-core" uk.yoliyoli.pam-solo mac-solo "$DATA"
touch "$T/loaded-uk.yoliyoli.pam-solo"
run --apply || fail "a plist pointing into the Trash must be repaired, not reported: $(tail -3 "$PLAN")"
[[ "$(plan stale_plist)" != None ]] || fail "should report the stale plist"
[[ "$(plist_prog "$PLIST")" == "$CORE_REAL/run-core" ]] || fail "the plist should be rewritten onto this bundle: $(plist_prog "$PLIST")"
[[ "$(calls bootout)" == 1 && "$(calls bootstrap)" == 1 ]] || fail "repair = bootout + bootstrap once: $(cat "$T/launchctl.log")"
[[ "$(plan booted_out)" == "['uk.yoliyoli.pam-solo']" ]] || fail "plan should say what was booted out: $(plan booted_out)"
[[ -f "$T/loaded-uk.yoliyoli.pam-solo" ]] || fail "the service should be registered again after the repair"
[[ "$(plist_count)" == 1 ]] || fail "only one LaunchAgent may be left: $(ls -1 "$LA")"
ok "3 D8-a 失效路径的旧 plist：自动重写 + 重挂"

# 4. D8-b：plist 文件已经没了、launchd 里还登记着这个 label（僵尸）→ 先 bootout 再装
reset
touch "$T/loaded-uk.yoliyoli.pam-solo"   # 服务登记着，文件被删了
run --apply || fail "a loaded zombie label must be booted out and reinstalled: $(tail -3 "$PLAN")"
[[ -f "$PLIST" ]] || fail "should write a fresh plist for the zombie label"
[[ "$(calls bootout)" == 1 && "$(calls bootstrap)" == 1 ]] || fail "zombie: bootout the dead registration, then bootstrap: $(cat "$T/launchctl.log")"
[[ "$(plan booted_out)" == "['uk.yoliyoli.pam-solo']" ]] || fail "plan should list the booted-out zombie"
ok "4 D8-b 僵尸服务（只删了 plist）：bootout 后再装，不再卡死"

# 5. D8-c：同一个 label 上一份读不出来的 plist（旧版非原子写留下的半个文件）→ 挪成 .broken-* 再重写
reset
printf 'bplist00half written garbage' > "$PLIST"
run --apply || fail "an unreadable plist must be moved aside, not block the install: $(tail -3 "$PLAN")"
[[ "$(plan unreadable_plist)" == True ]] || fail "should report the unreadable plist"
[[ -f "$PLIST" ]] && [[ "$(plist_prog "$PLIST")" == "$CORE_REAL/run-core" ]] || fail "should have rewritten a valid plist"
ls -1 "$LA"/*.broken-* >/dev/null 2>&1 || fail "the broken plist should be kept as .broken-<ts>, not deleted: $(ls -1 "$LA")"
[[ "$(plist_count)" == 1 ]] || fail "a .broken-* file must not count as a second LaunchAgent: $(ls -1 "$LA")"
ok "5 D8-c 读不出来的 plist：挪到一边后重写"

# 6. D8-d：同一份数据目录上上一版 App 留下的死服务（另一个 label）→ 注销 + 挪走；活的兄弟不碰
reset
DEAD="$LA/app.familiar.core.plist"       # 上一版 App 的 label，程序路径已经不存在
write_plist "$DEAD" "$TRASH/run-core" app.familiar.core mac-solo "$DATA"
touch "$T/loaded-app.familiar.core"
LIVE="$LA/dev.yoli.pam.mac.solo.plist"   # 另一个变体在正常跑（程序还在）：不许动
write_plist "$LIVE" "$CORE_REAL/run-core" dev.yoli.pam.mac.solo mac-solo "$DATA"
touch "$T/loaded-dev.yoli.pam.mac.solo"
run --apply || fail "a dead sibling agent on the same data dir must be cleared: $(tail -3 "$PLAN")"
[[ "$(plan zombie_agents)" == "['$LA_REAL/app.familiar.core.plist']" ]] || fail "should report the dead sibling only: $(plan zombie_agents)"
grep -q "^bootout gui/$(id -u)/app.familiar.core$" "$T/launchctl.log" || fail "should bootout the dead sibling: $(cat "$T/launchctl.log")"
[[ ! -f "$T/loaded-app.familiar.core" ]] || fail "the dead sibling should be unregistered"
ls -1 "$LA"/app.familiar.core.plist.zombie-* >/dev/null 2>&1 || fail "the dead sibling's plist should be moved aside: $(ls -1 "$LA")"
[[ -f "$LIVE" && -f "$T/loaded-dev.yoli.pam.mac.solo" ]] || fail "a live sibling agent must be left alone"
ok "6 D8-d 同一数据目录上的死服务：注销并挪走；活的兄弟不碰"

# 7. 别人的服务（同 label、节点不同）：仍然拒绝覆盖，一个 launchctl 动作都不做
reset
write_plist "$PLIST" "$TRASH/run-core" uk.yoliyoli.pam-solo mac-other "$DATA"
if run --apply; then fail "a foreign service must not be taken over"; fi
grep -q "拒绝覆盖" "$PLAN" || fail "should say why: $(cat "$PLAN")"
[[ "$(plist_prog "$PLIST")" == "$TRASH/run-core" ]] || fail "a foreign plist must be left untouched"
[[ "$(calls bootout)" == 0 && "$(calls bootstrap)" == 0 ]] || fail "a foreign service must not be touched: $(cat "$T/launchctl.log" 2>/dev/null)"
ok "7 别人的服务：拒绝覆盖，不动任何服务"

# 8. 不带 --apply：只打印计划，认得出失效 plist 与僵尸兄弟，但不写文件、不调 launchctl
reset
write_plist "$PLIST" "$TRASH/run-core" uk.yoliyoli.pam-solo mac-solo "$DATA"
write_plist "$LA/app.familiar.core.plist" "$TRASH/run-core" app.familiar.core mac-solo "$DATA"
run || fail "dry run should succeed: $(tail -3 "$PLAN")"
[[ "$(plan stale_plist)" != None && "$(plan plist_rewritten)" == True ]] || fail "dry run should report the stale plist"
[[ "$(plan zombie_agents)" == "['$LA_REAL/app.familiar.core.plist']" ]] || fail "dry run should report the dead sibling: $(plan zombie_agents)"
[[ "$(plan apply)" == False ]] || fail "dry run should not claim to apply"
[[ "$(plist_prog "$PLIST")" == "$TRASH/run-core" ]] || fail "dry run must not rewrite anything"
[[ ! -f "$T/launchctl.log" ]] || fail "dry run must not call launchctl: $(cat "$T/launchctl.log")"
ok "8 不带 --apply：只报告，不动文件、不调 launchctl"

# 9. 重装后数据目录不动：.pam-solo / .pam-own 的文件都在，旧 ~/.pam 只作保留路径报告
reset
run --apply || fail "reinstall should succeed: $(tail -3 "$PLAN")"
[[ "$(cat "$DATA/nodes.json")" == dirs && "$(cat "$OWN/familiar.env")" == own ]] || fail "reinstall must keep ~/.pam-solo and ~/.pam-own intact"
[[ "$(plan legacy_data_preserved)" == "$HOME_REAL/.pam" ]] || fail "旧 ~/.pam 只作保留路径报告: $(plan legacy_data_preserved)"
[[ -f "$DATA/core-build" ]] || fail "core-build 也要留着（renew-core 靠它判单调升级）"
ok "9 重装 / OTA：壳数据（~/.pam-solo、~/.pam-own）原样保留"


# 10. 别人的坏 plist 不影响本机安装：遍历 LaunchAgents 时单个文件的嵌套字段类型不对（EnvironmentVariables 是字符串 /
#     ProgramArguments 不是数组）只跳过它，不许把整次安装中断（以前会抛 AttributeError 直接失败），也不许动那个文件
reset
BAD1="$LA/other.app.plist"; BAD2="$LA/another.app.plist"
"$REAL_PY" -I -c 'import plistlib,sys; open(sys.argv[1],"wb").write(plistlib.dumps({"Label":"other.app","EnvironmentVariables":"不是字典","ProgramArguments":["/usr/bin/true"]}))' "$BAD1"
"$REAL_PY" -I -c 'import plistlib,sys; open(sys.argv[1],"wb").write(plistlib.dumps({"Label":"another.app","ProgramArguments":42}))' "$BAD2"
run --apply || fail "a foreign malformed plist must not break the install: $(tail -3 "$PLAN")"
[[ -f "$PLIST" ]] || fail "install should still write our plist"
[[ "$(plist_prog "$PLIST")" == "$CORE_REAL/run-core" ]] || fail "our plist should point at this bundle"
[[ "$(plan zombie_agents)" == "[]" ]] || fail "a malformed foreign plist is not a zombie sibling: $(plan zombie_agents)"
[[ -f "$BAD1" && -f "$BAD2" ]] || fail "foreign plists must be left untouched: $(ls -1 "$LA")"
[[ "$(plan stale_plist)" == None ]] || fail "a foreign malformed plist must not make ours look stale"
ok "10 别人的坏 plist：跳过，不影响本机安装、也不动它"

# 11. P1：同一 PAM_HOME 下另一个非 Familiar label 的正常服务（带一个还没创建的输出文件参数）→ 不动它。
#     以前只比 PAM_HOME + 「任意不存在的绝对路径」，这种服务会被 bootout 并把 plist 挪走——关掉用户的正常服务
reset
OTHER="$LA/com.example.backup.plist"
write_plist_args "$OTHER" com.example.backup backup-1 "$DATA" /usr/bin/true "$T/output/not-created-yet.log"
touch "$T/loaded-com.example.backup"
# 只命中「家族前缀」一个信号的服务也不算自家人（1/3）
WEAK="$LA/uk.yoliyoli.pam-helper.plist"
write_plist_args "$WEAK" uk.yoliyoli.pam-helper helper-1 "$DATA" /usr/bin/true
touch "$T/loaded-uk.yoliyoli.pam-helper"
run --apply || fail "a foreign service on the same data dir must not break the install: $(tail -3 "$PLAN")"
[[ "$(plan zombie_agents)" == "[]" ]] || fail "no foreign service may be swept: $(plan zombie_agents)"
grep -q "不像 Familiar 旧版核（家族特征 0/3）" "$PLAN" || fail "the skip reason should be in the plan: $(plan zombie_skipped)"
grep -q "不像 Familiar 旧版核（家族特征 1/3）" "$PLAN" || fail "one family signal alone is not enough: $(plan zombie_skipped)"
[[ -f "$OTHER" && -f "$WEAK" ]] || fail "foreign plists must stay where they are: $(ls -1 "$LA")"
[[ -f "$T/loaded-com.example.backup" && -f "$T/loaded-uk.yoliyoli.pam-helper" ]] || fail "foreign services must not be booted out: $(cat "$T/launchctl.log")"
[[ "$(calls bootout)" == 0 ]] || fail "nothing should be booted out here: $(cat "$T/launchctl.log")"
ok "11 P1 别人的服务（同 PAM_HOME / 带输出文件参数 / 只命中一个家族信号）：一律不动"

# 12. P1：能确认是 Familiar 旧版核（3/3 家族特征）且启动脚本已失效 → 照旧自愈；
#     ProgramArguments 里那个还不存在的输出文件参数不算「失效」，也不该因为它被认成别人的服务
reset
OLDAGENT="$LA/uk.yoliyoli.pam-old.plist"
write_plist_args "$OLDAGENT" uk.yoliyoli.pam-old mac-solo "$DATA" /bin/bash "$TRASH/run-core" --out "$T/output/not-created-yet.json"
touch "$T/loaded-uk.yoliyoli.pam-old"
run --apply || fail "a dead Familiar-family agent must still be repaired: $(tail -3 "$PLAN")"
[[ "$(plan zombie_agents)" == "['$LA_REAL/uk.yoliyoli.pam-old.plist']" ]] || fail "the dead family agent should be swept: $(plan zombie_agents)"
grep -q "^bootout gui/$(id -u)/uk.yoliyoli.pam-old$" "$T/launchctl.log" || fail "should bootout the dead family agent: $(cat "$T/launchctl.log")"
ls -1 "$LA"/uk.yoliyoli.pam-old.plist.zombie-* >/dev/null 2>&1 || fail "its plist should be moved aside: $(ls -1 "$LA")"
[[ "$(plist_prog "$PLIST")" == "$CORE_REAL/run-core" ]] || fail "our own plist should still be the live one"
ok "12 P1 Familiar 家族的死服务（含未创建的输出文件参数）：照旧自愈"

# 13. FIX-MAC-AGENT：这一版 .app 里没有 run-core（拿错了包 / 缺件）→ 不写 plist，并先把「指向死路径」的自家旧登记
#     bootout + 挪成 .dead-*。留着它就是一台永远起不来的机器：launchd 在 spawn 阶段就 chdir 失败，
#     每 ThrottleInterval 重试一次（用户机上实测 runs=2276）。
reset
EMPTY="$T/Empty.app/Contents/Resources/Core"; mkdir -p "$EMPTY"
write_plist "$PLIST" "$TRASH/run-core" uk.yoliyoli.pam-solo mac-solo "$DATA"   # 指着已经不存在的路径
touch "$T/loaded-uk.yoliyoli.pam-solo"
if PATH="$BIN:$PATH" PAM_LAUNCHCTL="$BIN/launchctl" PAM_PLUTIL="$REAL_PLUTIL" \
   "$REAL_PY" -I "$CORE/install_core.py" --runtime "$EMPTY" --standalone --user-home "$HOME_DIR" \
   --data-home "$DATA" --label uk.yoliyoli.pam-solo --port 18820 --locale zh --apply > "$PLAN" 2>&1; then
  fail "a bundle without run-core must not install: $(tail -3 "$PLAN")"
fi
grep -q "跑不了本机核" "$PLAN" || fail "should say why: $(cat "$PLAN")"
[[ ! -f "$PLIST" ]] || fail "no plist may be left for a bundle that cannot run: $(ls -1 "$LA")"
ls -1 "$LA"/uk.yoliyoli.pam-solo.plist.dead-* >/dev/null 2>&1 || fail "the dead own plist should be moved aside: $(ls -1 "$LA")"
grep -q "^bootout gui/$(id -u)/uk.yoliyoli.pam-solo$" "$T/launchctl.log" || fail "the dead own agent should be booted out: $(cat "$T/launchctl.log")"
[[ ! -f "$T/loaded-uk.yoliyoli.pam-solo" ]] || fail "the dead own agent must not stay registered"
[[ "$(calls bootstrap)" == 0 ]] || fail "nothing may be bootstrapped here: $(cat "$T/launchctl.log")"
ok "13 这一版跑不了（没有 run-core）：不写 plist，先拔掉指向死路径的自家登记"

# 14. 同一个场景下别人的那份（同 label、节点不同）一条都不许动：跑不了的是我们，不是它
reset
write_plist "$PLIST" "$TRASH/run-core" uk.yoliyoli.pam-solo mac-other "$DATA"
if PATH="$BIN:$PATH" PAM_LAUNCHCTL="$BIN/launchctl" PAM_PLUTIL="$REAL_PLUTIL" \
   "$REAL_PY" -I "$CORE/install_core.py" --runtime "$EMPTY" --standalone --user-home "$HOME_DIR" \
   --data-home "$DATA" --label uk.yoliyoli.pam-solo --port 18820 --locale zh --apply > "$PLAN" 2>&1; then
  fail "a foreign plist must not make an uninstallable bundle succeed"
fi
[[ -f "$PLIST" ]] || fail "a foreign plist must be left where it is"
[[ "$(plist_prog "$PLIST")" == "$TRASH/run-core" ]] || fail "a foreign plist must not be rewritten"
[[ "$(calls bootout)" == 0 ]] || fail "a foreign service must not be booted out: $(cat "$T/launchctl.log" 2>/dev/null)"
ok "14 跑不了的是我们：别人的 plist 一条都不动"
echo "PASS test_install_core_plist.sh"
