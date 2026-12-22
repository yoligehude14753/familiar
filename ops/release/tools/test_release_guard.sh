#!/bin/bash
# 干什么：F108 回归测试——发版部署后的三条路径：探针失败要同步回滚并写 RELEASE_FAILED；部署后进程被 TERM（kickstart -k / bootout）要后台回滚；探针通过不回滚。
#         用例 5-7：heyi 连不上 GitHub 时回滚由 Mac 推上一版（真 deploy_pull.sh + 临时目录当 heyi）；已有对象直接 checkout；回滚后 health 坏要报 RELEASE_FAILED 不假装成功。不碰 heyi、不碰真实 release.log。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/test_release_guard.sh   全过退出 0
# 需要：perl、lockf。用桩脚本代替 deploy_pull.sh / ssh，只验证 release_guard.sh + release_rollback.sh 的控制流（和 release_now.sh 里的用法一致）。
set -uo pipefail
TOOLS="$HOME/Documents/pam-muse-ref/tools"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/tools" "$T/bin"
cp "$TOOLS/release_guard.sh" "$TOOLS/release_rollback.sh" "$T/tools/"
printf '#!/bin/bash\necho "deploy_pull $*" >> "%s/calls"\n' "$T" > "$T/tools/deploy_pull.sh"
printf '#!/bin/bash\n:\n' > "$T/tools/dev_event.sh"
# ssh 桩：记调用；回滚校验问 HEAD 回 prev0000，问 health 回 ok
cat > "$T/bin/ssh" <<STUB
#!/bin/bash
echo "ssh \$*" >> "$T/calls"
case "\$*" in *rev-parse*) echo prev0000;; *v1/health*) echo '{"ok": true}';; esac
STUB
chmod +x "$T/bin/ssh"
sed -i '' "s|^TOOLS=.*|TOOLS=\"$T/tools\"|" "$T/tools/release_rollback.sh"
export PATH="$T/bin:$PATH" LOG="$T/release.log" RELEASE_MARKER="$T/marker" GUARD_TOOLS="$T/tools" RLOCK="$T/rlock" STAMP="$T/stamp" HEALTH_SLEEP=0 HEALTH_TRIES=2
FAILS=0
check() { if eval "$2"; then echo "OK   $1"; else echo "FAIL $1"; FAILS=$((FAILS+1)); fi; }

# 模拟 release_now.sh 部署后那一段：$1=probe 退出码，$2=是否在探针中途被 TERM
cat > "$T/fake_release.sh" <<'FAKE'
    set -euo pipefail
    source "$GUARD_TOOLS/release_guard.sh"
    first_error() { echo "RELEASE_FAILED $*" >> "$LOG"; exit 1; }
    trap "guard_on_exit" EXIT
    trap "exit 143" TERM
    guard_mark heyi-lan prev0000 head1111
    if [[ "${2:-}" == term ]]; then sleep 30 & wait $!; fi
    if [[ "$1" != 0 ]]; then
      bash "$GUARD_TOOLS/release_rollback.sh" heyi-lan prev0000 head1111 "云电脑路由抽检失败" || first_error "回滚没做完"
      first_error "RELEASE_BLOCKED: 云电脑路由抽检失败，已回滚到 prev0000"
    fi
    guard_clear
    echo "RELEASED head1111" >> "$LOG"
FAKE
fake_release() { bash "$T/fake_release.sh" "$@"; }

# 1. 探针失败 → 同步回滚、RELEASE_FAILED、标记清掉
: > "$T/calls"; : > "$LOG"; fake_release 1; rc=$?
check "探针失败：退出码非 0" '[[ $rc != 0 ]]'
check "探针失败：deploy_pull 回上一版" 'grep -q "deploy_pull heyi-lan prev0000" "$T/calls"'
check "探针失败：重启 pam-core" 'grep -q "restart pam-core" "$T/calls"'
check "探针失败：写 ROLLBACK 和 RELEASE_FAILED" 'grep -q "ROLLBACK head1111 → prev0000" "$LOG" && grep -q "^RELEASE_FAILED" "$LOG"'
check "探针失败：没写 RELEASED" '! grep -q "^RELEASED" "$LOG"'
check "探针失败：标记已清" '[[ ! -f "$RELEASE_MARKER" ]]'
check "探针失败：STAMP 写回上一版" '[[ "$(cat "$T/stamp")" == prev0000 ]]'

# 2. 部署后被 TERM（launchd kickstart -k / bootout）→ 后台回滚
: > "$T/calls"; : > "$LOG"
bash "$T/fake_release.sh" 0 term & pid=$!; sleep 1; kill -TERM $pid; wait $pid 2>/dev/null
for _ in $(seq 1 50); do grep -q "已回滚到" "$LOG" 2>/dev/null && break; sleep 0.2; done
check "被 TERM：后台回滚到上一版" 'grep -q "deploy_pull heyi-lan prev0000" "$T/calls"'
check "被 TERM：写 RELEASE_FAILED" 'grep -q "RELEASE_FAILED.*已回滚到 prev0000" "$LOG"'
check "被 TERM：标记已清" '[[ ! -f "$RELEASE_MARKER" ]]'

# 3. 被 SIGKILL（trap 跑不了）→ 标记留下，下一轮开头回滚
: > "$T/calls"; : > "$LOG"
bash "$T/fake_release.sh" 0 term & pid=$!; sleep 1; pkill -KILL -P $pid sleep 2>/dev/null; kill -KILL $pid; wait $pid 2>/dev/null
check "被 KILL：标记留下" '[[ -f "$RELEASE_MARKER" ]]'
read -r h p n < "$RELEASE_MARKER"; bash "$T/tools/release_rollback.sh" "$h" "$p" "$n" "上一轮部署后未验证就中断"
check "被 KILL：下一轮开头回滚" 'grep -q "deploy_pull heyi-lan prev0000" "$T/calls" && [[ ! -f "$RELEASE_MARKER" ]]'

# 4. 探针通过 → 不回滚、RELEASED
: > "$T/calls"; : > "$LOG"; fake_release 0; rc=$?
check "探针通过：退出码 0、写 RELEASED" '[[ $rc == 0 ]] && grep -q "^RELEASED" "$LOG"'
check "探针通过：没回滚" '[[ ! -s "$T/calls" ]] && [[ ! -f "$RELEASE_MARKER" ]]'

# 5. heyi 连不上 GitHub（origin 指向不可达地址）、本地也没有上一版对象 → 用真 deploy_pull.sh 从 Mac 本机仓库推过去，回滚成功
#    「heyi」是临时目录：ssh 桩在 HOME=$T/heyi 下本地执行命令；systemctl/curl 是 heyi 侧桩
H="$T/heyi"; MAC="$T/macrepo"; mkdir -p "$H/bin" "$H/personal-ai-muse/core"
git init -q "$MAC"; ( cd "$MAC"; mkdir core; echo v1 > core/ver; git add .; git -c user.email=t@t -c user.name=t commit -qm v1; echo v2 > core/ver; git -c user.email=t@t -c user.name=t commit -qam v2 )
PREV5="$(git -C "$MAC" rev-parse HEAD~1)"; HEAD5="$(git -C "$MAC" rev-parse HEAD)"
git init -q "$H/.pam/src"; ( cd "$H/.pam/src"; echo other > x; git add .; git -c user.email=t@t -c user.name=t commit -qm unrelated; git remote add origin https://127.0.0.1:9/unreachable.git )
printf '#!/bin/bash\necho "systemctl $*" >> "%s/calls"\n' "$T" > "$H/bin/systemctl"
printf '#!/bin/bash\n[[ -f "%s/health_bad" ]] && exit 7; echo "{\\"ok\\": true}"\n' "$T" > "$H/bin/curl"
printf '#!/bin/bash\necho "git-fetch-attempt" >> "%s/calls"; exit 1\n' "$T" > "$H/bin/timeout"   # heyi 连 GitHub 一律失败
chmod +x "$H/bin/"*
mkdir -p "$T/bin5"; cat > "$T/bin5/ssh" <<STUB
#!/bin/bash
while [[ "\$1" == -o ]]; do shift 2; done; shift   # 去掉 -o 选项和主机名
echo "ssh5 \$*" | head -c 200 >> "$T/calls"; echo >> "$T/calls"
cd "$H" && HOME="$H" PATH="$H/bin:\$PATH" bash -c "\$*"
STUB
chmod +x "$T/bin5/ssh"
cp "$TOOLS/deploy_pull.sh" "$T/tools/deploy_pull.sh"
run5() { : > "$T/calls"; : > "$LOG"; echo "heyi-lan $PREV5 $HEAD5" > "$RELEASE_MARKER"; echo "$PREV5" > "$T/stamp"
  PATH="$T/bin5:$PATH" PAM_LOCAL_REPO="$MAC" bash "$T/tools/release_rollback.sh" heyi-lan "$PREV5" "$HEAD5" "云电脑路由抽检失败"; }
run5; rc=$?
echo "----- 用例 5 release.log -----"; cat "$LOG"; echo "-----"
check "断网回滚：退出码 0" '[[ $rc == 0 ]]'
check "断网回滚：没让 heyi 连 GitHub" '! grep -q git-fetch-attempt "$T/calls"'
check "断网回滚：Mac 推送了上一版" 'grep -q "PUSH_OK ${PREV5:0:8}" "$LOG"'
check "断网回滚：heyi HEAD == 上一版" '[[ "$(git -C "$H/.pam/src" rev-parse HEAD)" == "$PREV5" ]]'
check "断网回滚：线上目录是上一版代码" '[[ "$(cat "$H/personal-ai-muse/core/ver")" == v1 ]]'
check "断网回滚：重启了 pam-core" 'grep -q "systemctl --user restart pam-core" "$T/calls"'
check "断网回滚：STAMP == 上一版、标记已清" '[[ "$(cat "$T/stamp")" == "$PREV5" && ! -f "$RELEASE_MARKER" ]]'
check "断网回滚：remote 仍是不可达地址" '[[ "$(git -C "$H/.pam/src" remote get-url origin)" == https://127.0.0.1:9/unreachable.git ]]'

# 6. heyi 已有上一版对象 → 直接 checkout，不推送、不连 GitHub
git -C "$H/.pam/src" checkout -q --force "$HEAD5" 2>/dev/null || { git -C "$MAC" push -q "$H/.pam/src" "$HEAD5:refs/pam/h"; git -C "$H/.pam/src" checkout -q --force "$HEAD5"; }
run5; rc=$?
check "已有对象：回滚成功且未推送、未连 GitHub" '[[ $rc == 0 ]] && ! grep -q PUSH_OK "$LOG" && ! grep -q git-fetch-attempt "$T/calls" && [[ "$(git -C "$H/.pam/src" rev-parse HEAD)" == "$PREV5" ]]'

# 7. 回滚后 health 不正常 → exit 1、RELEASE_FAILED 写清线上实际版本、标记保留，不假装成功
touch "$T/health_bad"; run5; rc=$?; rm -f "$T/health_bad"
check "health 坏：退出码 1、标记保留" '[[ $rc == 1 && -f "$RELEASE_MARKER" ]]'
check "health 坏：日志写清线上停在哪、没写已回滚" 'grep -q "回滚没做完：线上实际停在 ${PREV5:0:8}（health=fail）" "$LOG" && ! grep -q "已回滚到" "$LOG"'

echo "release_guard 测试：失败 $FAILS"
exit $FAILS
