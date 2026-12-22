#!/bin/bash
# 名称保留（外部引用太多不重命名）：实际构建主机由 PAM_BUILD_PROFILE 决定（默认 heyi，见 ops/release/tools/release_env.sh；
# 下面出现的 "daheng" 只是子命令/状态目录/环境变量名里的历史词，主机地址与远端路径一律取 profile 的 PAM_BUILD_HOST / PAM_REMOTE_*）。
# 干什么：发版的「Android + Web + Windows 在构建机构建、本机只打 macOS」整套流程（本机长期过载，Gradle 在本机会拖到超时）。
#   Windows 安装包（windows-zh/en.exe）默认在 daheng 上打：网页打完接着打 Windows，和 Android 并行（windows/scripts/build_win.mjs，参数与 release_ota.sh 同：
#   版本 / build / 更新说明 / 首次连接种子；electron-builder 在 Linux 上要 wine，用 $PAM_REMOTE_BUILD_ROOT/tools/wine 便携版，WINEPREFIX 单独一份）。
#   产物留在构建机 $PAM_REMOTE_BUILD_ROOT/win-out/<sha8>/（连同 windows.json：sha / 版本 / build / 种子 / 每个包的 sha256 与字节数），不拉回本机、不从本机上传；
#   本机只拉回 windows.json，launch 时以 PAM_WIN_REMOTE 交给 release_ota.sh 写 manifest，deploy_stage.sh / deploy_pull.sh 在 daheng 本机把包放进 dist（同 SHA256 跳过、先临时名再 mv）。
#   PAM_WIN_BUILD=local 切回本机打（release_ota.sh 照旧在本机交叉构建，本机 electron-builder 自带 wine）。发版 SHA 里还没有 windows/ 时两种方式都不打 Windows，verify 也不查。
#   发版 SHA 的 release_ota.sh 还不认 PAM_WIN_REMOTE 时：是已知旧版（blob 04b0665f）就整份换成同目录 release_ota.win-remote.sh，否则这一轮 Windows 自动退回本机打。
#   Android 两个 APK 默认也留在构建机（PAM_APK_BUILD=daheng）：那边构建完就在构建机上跑 ops/apk_check.sh（含 v3 签名谱系）、核签名证书与种子，放进 $PAM_REMOTE_BUILD_ROOT/apk-out/<sha8>/
#   （连同 android.json，多一份 app-cn-debug.apk 给 /v1/app/android.apk 下载口），本机不拉回、不从本机上传，launch 以 PAM_ANDROID_REMOTE 交给 release_ota.sh；
#   status/apk/ 的正式包拷贝在 verify 时后台从 daheng 拉（先 .part 再 mv）。PAM_APK_BUILD=local 切回拉回本机。发版 SHA 的 release_ota.sh 不认 PAM_ANDROID_REMOTE
#   且不是已知旧版时 launch 再把 APK 拉回本机、照旧流程发。
#   build 一开始就在本机后台预编译 Mac 的 PamMac（macos/scripts/build_app.sh --bin-only，发版 SHA 里有这个参数才做），release_ota.sh 里两个 build_app.sh 直接取缓存。
#   daheng 的 Gradle 带 -Pkotlin.daemon.jvmargs=-Xmx6g：其他会话的分支构建都用同一个 JDK、默认 3g，会挤进同一个 Kotlin 编译守护进程，几个同时编就「Not enough memory」；
#   发版构建要的参数不同，Kotlin 另起一个 6g 的专用守护进程（仍是守护进程，不加 --no-daemon）。
#   不改 release_now.sh 的构建行为：只把预构建产物放进发版 worktree、临时给 worktree 里的 ops/release_ota.sh 打补丁跳过 verify_build / web / gradlew，
#   再照常用 release_now.sh 发（macOS 两行 build_app.sh 不跳过，Mac 包必须本机 Developer ID 签名）。
#
# 用法：release_daheng_build.sh <子命令> [40位SHA]
#   plan    <SHA>  算 build 号（SHA 提交时间推导；不大于线上 manifest 最大 build 时用线上+1，分批发 cherry-pick 分支会遇到）、显示版本（外部传了 PAM_DISPLAY_VERSION 就用它，否则 ops/release_seq.sh next）、NOTES（与 release_now 传给 release_ota 的 PAM_OTA_NOTES 同算法），
#                  写 $STATE/prebuilt-<sha8>.env，后续子命令都读它
#   build   <SHA>  把 SHA 经 ssh 推到构建机的 PAM_REMOTE_REPO（不依赖 gitee），在那里并行构建 Android cn/global 与 web zh/en → Windows zh/en，
#                  拉回发版 worktree（android/app/build/outputs/apk/{cn,global}/<构建类型>、web/dist、web/dist-en），本机校验包名 / versionCode / 签名证书；
#                  构建类型看发版 SHA 里的 android/APK_BUILD_TYPE：写 release 打 assemble*Release（apk-release，11-12 起），没有这个文件打 assemble*Debug（旧提交照旧）
#                  Windows 只拉回 windows.json 到 $STATE/windows-<sha8>.json，并在 daheng 上核对两个包的 sha256 / 字节数
#   launch  <SHA>  发版 worktree 切到 SHA、打补丁、写 RELEASE_FREEZE.md，screen 起 release_now（PAM_PREBUILT=1 PAM_SMOKE=${PAM_SMOKE:-0}，可传 PAM_SMOKE=1 开入口冒烟；IDLE_BUILD=2400 FORCE=1）
#   wait    <SHA>  等 screen 里的 release_now 结束，以 RELEASED 收尾返回 0
#   accept  <SHA>  等日志里的 MAC_ACCEPTANCE_WAIT，解压同一个 archive 验收（codesign、版本号、open -n 稳定运行 + 截图），通过才写回执
#   smoke   <SHA>  部署后从本机跑 ops/smoke_entries.py（SMOKE_ENTRIES 用纯 URL，见下方「冒烟」）
#   finish  <SHA>  手动收尾（照 release_now.sh 部署后的顺序：装 Familiar.app、STAMP、.last_release_*、release_seq commit、清 .app、RELEASED 行）。
#                  只在线上已验证（health sha = SHA）而 release_now 在 guard_mark 之前失败时用；先自动核对 health，不对就拒绝
#   verify  <SHA>  核对 manifest 各端（android / macos，SHA 里有 windows/ 时加 windows-zh/en，且远端 dist 里包在、字节数对）/ health sha / /Applications/Familiar.app / .release_seq / STAMP
#   restore        还原 worktree 的 ops/release_ota.sh，冻结说明标注已解除
#   all     <SHA>  plan → build → launch → accept → 等 release_now 结束 → smoke → verify → restore（失败停在当步，可单独重跑后续子命令）
# 环境：REMOTE_REPO（构建仓库，默认 profile 的 PAM_REMOTE_REPO；已检出目标 SHA 就不推送）、WT（本机发版 worktree，默认 ~/Documents/pam-wt-release-daheng）、SRC（~/Documents/personal-ai-muse）、DAHENG（构建主机，默认 profile 的 PAM_BUILD_HOST）、LOGN（screen 日志名后缀，默认显示版本去点）、
#   PAM_WIN_BUILD / PAM_APK_BUILD（daheng 默认 | local）、PAM_MAC_PRECOMPILE（1 默认 | 0）、PAM_TOOLS_DIR（release_now.sh 等所在目录，默认 ~/Documents/pam-muse-ref/tools；在副本上试新流程时指向副本目录）；PAM_DAHENG_STATE / PAM_FREEZE_FILE 只在试跑时改，默认 ~/.pam/release/daheng 与 status/RELEASE_FREEZE.md。
# 冒烟：~/.pam/release.env 的 SMOKE_ENTRIES=cf=https://... 是 e2e/test_smoke.py 的「名=地址」空格分隔格式，ops/smoke_entries.py 却按逗号分隔纯 URL 解析，
#   直接透传给 deploy_core.sh 的冒烟会报 InvalidUrlClientError、三次部署全判失败（0.3.6 就是这样，不是网络不通）。所以 launch 设 PAM_SMOKE=0 跳过
#   deploy_core 内置冒烟（release_now 自己的 e2e smoke-online 用名=地址格式照常跑），部署后再用 smoke 子命令按纯 URL 补测。
# 不做：不杀别人的进程、不动 /tmp/pam-heavy-build.lock（只等）。
# release_env.sh 用 PAM_ENV_PROFILE_ONLY=1 source：只拿主机 profile，不装它的 ERR trap（那个 trap 会把子 shell 的失败写成假 RELEASE_FAILED）、不覆盖本脚本的 PATH。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -euo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 主机与远端路径默认只有这一个来源；旁边没有 release_env.sh（单文件拷贝）时每一项退回迁移前的默认值，带 legacy-default 标记。
# 远端路径两种约定都支持：profile 给绝对路径，迁移前的默认是远端 ~ 下相对路径（远端那个 shell 自己拼 $HOME）。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then PAM_ENV_PROFILE_ONLY=1 source "$_release_env"; fi
WT="${WT:-$HOME/Documents/pam-wt-release-daheng}"
SRC="${SRC:-$HOME/Documents/personal-ai-muse}"
REF_DIR="$HOME/Documents/pam-muse-ref"
TOOLS_DIR="${PAM_TOOLS_DIR:-$REF_DIR/tools}"
DAHENG="${DAHENG:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"   # 尾值 legacy-default
WIN_MODE="${PAM_WIN_BUILD:-daheng}"
APK_MODE="${PAM_APK_BUILD:-daheng}"
RREPO="${REMOTE_REPO:-${PAM_REMOTE_REPO:-pam-android-build/repo}}"   # 构建机上的仓库：profile 给绝对路径，迁移前的默认是远端 ~ 下相对（尾值 legacy-default）
_PAM_ROOT="${PAM_REMOTE_BUILD_ROOT:-pam-android-build}"                    # legacy-default：产物根（apk-out / win-out / notes / 日志）
_PAM_JDK="${PAM_REMOTE_JDK:-pam-android-build/tools/jdk-17.0.21+9}"        # legacy-default
_PAM_SDK="${PAM_ANDROID_SDK:-pam-android-build/tools/sdk}"                 # legacy-default
_PAM_NODE="${PAM_NODE_BIN:-pam-android-build/tools/node/bin}"              # legacy-default
STATE="${PAM_DAHENG_STATE:-$HOME/.pam/release/daheng}"; STAMP="$STATE/.last_release"
RLOG="$HOME/.pam/logs/release.log"
FREEZE="${PAM_FREEZE_FILE:-$REF_DIR/status/RELEASE_FREEZE.md}"
CERT_SHA=""   # lazy：发版 SHA 的 proto/android_signing.json 里的当前发布证书指纹（v3 轮换后与历史指纹不同，脚本里不写死）
SDK="${ANDROID_SDK:-$HOME/Library/Android/sdk}"
SSHO=(-o BatchMode=yes -o ConnectTimeout=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT)
rssh() { /usr/bin/ssh "${SSHO[@]}" "$DAHENG" "$@"; }
say() { echo "[$(date '+%F %T')] $*"; }
die() { echo "✗ $*" >&2; exit 1; }
# 当前发布证书指纹以发版 SHA 的 proto/android_signing.json 为唯一来源：v3 轮换后当前证书和历史证书不同，
# 脚本里不写死指纹（历史指纹只用于验证旧包的升级关系）。这里只读公开的证书指纹，不碰密钥材料。
cert_sha() {
  [[ -n "$CERT_SHA" ]] && { printf '%s\n' "$CERT_SHA"; return 0; }
  local out
  out="$(git -C "$SRC" show "$SHA:proto/android_signing.json" 2>/dev/null | python3 -c '
import json, re, sys
doc = json.load(sys.stdin)
fps = doc.get("sha256_cert_fingerprints") or []
if doc.get("schema") != 1 or not isinstance(fps, list) or len(fps) != 1:
    sys.exit("proto/android_signing.json 需要 schema 1 和唯一的当前发布证书 SHA-256")
f = fps[0].lower().replace(":", "") if isinstance(fps[0], str) else ""
if not re.fullmatch(r"[0-9a-f]{64}", f):
    sys.exit("proto/android_signing.json 的当前发布证书 SHA-256 不合法")
print(f)
')" || return 1
  [[ -n "$out" ]] || return 1
  CERT_SHA="$out"
  printf '%s\n' "$CERT_SHA"
}

cmd="${1:-}"; SHA="${2:-}"
[[ "$cmd" == restore || "$SHA" =~ ^[0-9a-f]{40}$ ]] || die "用法：$0 plan|build|launch|accept|smoke|finish|verify|all <40位SHA>；$0 restore"
[[ "$WIN_MODE" == daheng || "$WIN_MODE" == local ]] || die "PAM_WIN_BUILD=${WIN_MODE}：只能是 daheng 或 local"
[[ "$APK_MODE" == daheng || "$APK_MODE" == local ]] || die "PAM_APK_BUILD=${APK_MODE}：只能是 daheng 或 local"
S8="${SHA:0:8}"; ENVF="$STATE/prebuilt-$S8.env"; WINJ="$STATE/windows-$S8.json"; APKJ="$STATE/android-$S8.json"
# 已知可整份替换的 ops/release_ota.sh（git blob）：原版（0.3.9.26～0.3.9.32）与只认 PAM_WIN_REMOTE 的那版（claude/fix-0398-win-on-daheng）；换成同目录 release_ota.remote.sh
OTA_KNOWN="04b0665f09c4060902ae07a3ccd15b5fb35e236c d32f88ee129f8cb1cab4e2ce6adf7f99ebdec4fc"
KOTLIN_ARGS="-Xmx6g"
apk_remote() { [[ "$APK_MODE" == daheng ]]; }
win_remote() { [[ "$WIN_MODE" == daheng ]] && git -C "$SRC" cat-file -e "$SHA:windows/package.json" 2>/dev/null; }
# 这个 SHA 打哪种 APK：android/APK_BUILD_TYPE 写 release 就是 release，没有这个文件（旧提交）或写别的都是 debug。
# release 只认 Gradle 的 PAM_RELEASE_* 正式签名材料，debug 仍走 Gradle 默认的 debug keystore（两者不混用）。
apk_bt() { [[ "$(git -C "$SRC" show "$SHA:android/APK_BUILD_TYPE" 2>/dev/null | tr -d '[:space:]')" == release ]] && echo release || echo debug; }
BT="$(apk_bt)"

# 首次连接种子：**恒为空**。用户 2026-11-12 定的策略——安装包一律不写服务器入口（包会被转给任何人，带入口等于把这台服务器交出去），
# 新装设备首次打开走分流页（扫码 / 填地址 / 认领）。仓库里 ops/release_ota.sh 开头就会调 ops/bootstrap_seed.sh 拦这个。
# 这里不再从 ops/secrets/ha_group.env 的 HA_PUBLIC_URLS 算种子（那是 11-12 之前的做法），否则发版会在 build-ota 被当场打回。
boot_seed() { printf ''; }
need_seed() {
  BOOT=""
  [[ -z "${PAM_BOOTSTRAP:-}" ]] || die "安装包一律不写服务器入口：PAM_BOOTSTRAP 不能设值（现在是 ${PAM_BOOTSTRAP}）"
}
# 提前拦：发版 SHA 里的 ops/bootstrap_seed.sh 也必须判定为「不带入口」。build-ota 用的是同一份脚本，
# 两边口径一旦不一致（脚本又回去从 HA_PUBLIC_URLS 算种子），发版会在构建完成后、上传前才被打回，
# 白跑一轮 Android/Windows 构建。这里在 build/launch 一开始就预演一次，不一致立刻停。
seed_gate() {
  local tmp out
  git -C "$SRC" cat-file -e "$SHA:ops/bootstrap_seed.sh" 2>/dev/null \
    || { say "⚠ ${S8} 里没有 ops/bootstrap_seed.sh（这一步到 build-ota 才查）"; return 0; }
  tmp="$(mktemp -d)"
  mkdir -p "$tmp/ops"
  git -C "$SRC" show "$SHA:ops/bootstrap_seed.sh" > "$tmp/ops/bootstrap_seed.sh"
  out="$(PAM_BOOTSTRAP= bash "$tmp/ops/bootstrap_seed.sh" 2>/dev/null || true)"
  rm -rf "$tmp"
  [[ -z "$out" ]] || die "发版 SHA ${S8} 的 ops/bootstrap_seed.sh 会输出服务器入口（${out}）：发版会在 build-ota 被拒，先修这个提交"
  say "预演：${S8} 的 ops/bootstrap_seed.sh 不带服务器入口"
}

load() { [[ -f "$ENVF" ]] || die "缺 ${ENVF}，先跑 $0 plan $SHA"; source "$ENVF"; LOGF="$HOME/.pam/logs/release-manual-${LOGN:-${VERSION//./}}.log"; }

plan() {
  git -C "$SRC" cat-file -e "$SHA^{commit}" || die "本机仓库没有 $SHA"
  local build version notes last range tmp
  build=$(( ($(git -C "$SRC" log -1 --format=%ct "$SHA") - 1767225600) / 60 ))
  # 分批发版（cherry-pick 分支）时提交时间推导值可能不大于线上：取线上 manifest 最大 build +1，保证 OTA 单调递增
  local online; online="$(rssh 'cat ~/.pam/dist/ota-manifest.json' | python3 -c 'import json,sys; print(max(v["build"] for v in json.load(sys.stdin).values()))')" || die "读不到线上 manifest"
  BUILD_NOTE="提交时间推导 $build"
  if [[ "$build" -le "$online" ]]; then BUILD_NOTE="提交时间推导 $build ≤ 线上 ${online}，改用 $((online + 1))"; build=$((online + 1)); fi
  # 外部传了 PAM_DISPLAY_VERSION（如 0.4.0.1）就用它；launch 会把它原样传给 release_now，预构建包与 Mac 包同号
  # 版本格式权威 ops/lib/variant_version.py 与 release_seq.sh 都按 SHA 取（SRC 工作区可能不是这个提交），保持 ops/ 下的相对布局
  tmp="$(mktemp -d)"; mkdir -p "$tmp/ops/lib"
  git -C "$SRC" show "$SHA:ops/lib/variant_version.py" > "$tmp/ops/lib/variant_version.py" || die "$SHA 里没有 ops/lib/variant_version.py"
  if [[ -n "${PAM_DISPLAY_VERSION:-}" ]]; then
    python3 -I "$tmp/ops/lib/variant_version.py" --check "$PAM_DISPLAY_VERSION" 2>/dev/null || { rm -rf "$tmp"; die "PAM_DISPLAY_VERSION=$PAM_DISPLAY_VERSION 不是 x.y.z 或 x.y.z.n"; }
    version="$PAM_DISPLAY_VERSION"
  else
    git -C "$SRC" show "$SHA:ops/release_seq.sh" > "$tmp/ops/release_seq.sh"; git -C "$SRC" show "$SHA:VERSION" > "$tmp/VERSION"
    version="$(PAM_VERSION_FILE="$tmp/VERSION" bash "$tmp/ops/release_seq.sh" next)"
  fi
  rm -rf "$tmp"
  # 与 release_now.sh 的 NOTES 同口径（RANGE = STAMP..HEAD，STAMP 不在库里就 HEAD~1..HEAD；最多 8 条、总长 300 字）
  # 超长按整条丢尾部，不在条目中间硬切：0.3.7+450962 用 [:300] 把最后一条切成「…模型页平台模型说明改用 Co」（bugs-0.3.7 A6）
  # 标题内部的「；」改「，」：客户端 noteItems 按「；」拆条，不然一条标题会被拆成两条（0.3.7 的 feat(permissions) 就被拆了）
  last="$(cat "$STAMP" 2>/dev/null || true)"; range="$SHA~1..$SHA"
  [[ -n "$last" ]] && git -C "$SRC" cat-file -e "$last^{commit}" 2>/dev/null && range="$last..$SHA"
  # NOTES 直接抽 release_now.sh 里那段 python 跑（在 ${SRC}，RANGE 末端是 SHA），算法永远与 release_now 一致
  local py; py="$(awk '/^NOTES="\$\(python3 - "\$RANGE" <<.PY. \|\| true$/{f=1;next} f&&/^PY$/{exit} f' "$TOOLS_DIR/release_now.sh")"
  [[ -n "$py" ]] || die "release_now.sh 里找不到 NOTES 的 python 段"
  notes="$(cd "$SRC" && python3 -c "$py" "$range" || true)"
  notes="${PAM_NOTES_OVERRIDE:-${notes:-update}}"
  mkdir -p "$STATE"
  { printf 'SHA=%q\nBUILD=%q\nVERSION=%q\nNOTES=%q\nRANGE=%q\nBUILD_NOTE=%q\n' "$SHA" "$build" "$version" "$notes" "$range" "$BUILD_NOTE"; } > "$ENVF"
  say "plan：$version+${build}（${range}；${BUILD_NOTE}）"; echo "NOTES=$notes"
}

build() {
  load
  need_seed
  seed_gate
  cert_sha >/dev/null || die "读不到 ${S8} 的当前发布证书指纹（proto/android_signing.json）"
  local B="$_PAM_ROOT" t0; t0=$(date +%s)
  say "同步 $S8 到 ${DAHENG}（${RREPO}）"
  if [[ "$(rssh "git -C $RREPO rev-parse HEAD" 2>/dev/null)" != "$SHA" ]]; then
    GIT_SSH_COMMAND="/usr/bin/ssh ${SSHO[*]}" git -C "$SRC" -c core.hooksPath=/dev/null push -q -f "$DAHENG:$RREPO" "$SHA:refs/heads/pam-release"
  fi
  printf '%s' "$NOTES" | rssh "mkdir -p $B && cat > $B/notes-$S8.txt"
  # 构建配置文件（官方 /join 登记口令等，不入库）：把本机那份传到 daheng 的同一位置，android / web / windows 构建读它（ops/lib/build_env.sh）；本机没有就不传，用配置表默认值
  # 构建配置文件的读取规则（ops/lib/build_env.sh）随发版 SHA 走：主工作区 $SRC 可能停在旧分支、没有这个文件（0.3.9.77 实测 set -e 下静默退出），所以先把发版 worktree 切到本 SHA 再从那里读。
  git -C "$WT" checkout -q -f --detach "$SHA" || die "发版 worktree 切不到 ${S8}"
  local penv; penv="$(source "$WT/ops/lib/build_env.sh" 2>/dev/null && familiar_build_env_file || true)"
  # 口令值不落 daheng 磁盘：构建配置文件经 ssh 标准输入写到 daheng 的 /dev/shm（内存盘，权限 600），用 FAMILIAR_ENV_FILE 指给构建进程（Gradle / vite / build_win 都认），构建完立刻删；也清掉旧版留在仓库里的那份。
  FAMILIAR_SHM="/dev/shm/pam-familiar-${S8}.env"; FAMILIAR_ENVVAR="FAMILIAR_ENV_FILE_UNSET=1"
  rssh "rm -f $RREPO/ops/secrets/familiar.env"
  if [[ -n "$penv" ]]; then rssh "umask 077; cat > $FAMILIAR_SHM" < "$penv" && FAMILIAR_ENVVAR="FAMILIAR_ENV_FILE=$FAMILIAR_SHM"; fi
  mac_precompile
  local win=0 apk=0; win_remote && win=1; apk_remote && apk=1
  say "构建机 $DAHENG 构建 android + web$([[ $win == 1 ]] && echo ' + windows')（$VERSION+${BUILD}；首次连接种子 ${BOOT:-空}；APK $([[ $apk == 1 ]] && echo '留在构建机' || echo '拉回本机')）"
  rssh env "$FAMILIAR_ENVVAR" bash -s -- "$SHA" "$BUILD" "$VERSION" "$RREPO" "${BOOT:-__EMPTY__}" "$win" "$DAHENG" "$apk" "$CERT_SHA" "$KOTLIN_ARGS" "$BT" "$B" "$_PAM_JDK" "$_PAM_SDK" "$_PAM_NODE" <<'REMOTE' || { rssh "rm -f $FAMILIAR_SHM"; die "构建机 $DAHENG 构建失败（日志 $DAHENG:$B/build-{android,web,windows}.log）"; }
set -uo pipefail
sha=$1 build=$2 version=$3 win=$6 host=$7 apk=$8 cert=$9 kargs=${10:-} bt=${11:-debug}
BTC=Debug; [[ $bt == release ]] && BTC=Release
h() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s' "$HOME/$1" ;; esac; }   # profile 给绝对路径；迁移前的默认是 ~ 下相对
B=$(h "${12:?构建产物根（PAM_REMOTE_BUILD_ROOT）}"); REPO=$(h "$4")
export JAVA_HOME=$(h "${13:?PAM_REMOTE_JDK}") ANDROID_HOME=$(h "${14:?PAM_ANDROID_SDK}")
export PATH=$JAVA_HOME/bin:$(h "${15:?PAM_NODE_BIN}"):$PATH
unset CI GITHUB_ACTIONS
boot=$5; [[ $boot == __EMPTY__ ]] && boot=""   # 空种子经 ssh 拼命令行会被吞掉，用占位符传
export PAM_BOOTSTRAP="$boot"   # 首次连接种子（本机 boot_seed 算好传来）；app/build.gradle.kts 读它写进 BuildConfig.BOOTSTRAP_URLS
NOTES="$(cat "$B/notes-${sha:0:8}.txt")"
# 与 ops/release_ota.sh 同参：PAM_DISPLAY_VERSION / PAM_RELEASE_NOTES 导出给 web 与 gradle。
# 签名只从构建进程环境取 Gradle 已有的 PAM_RELEASE_*（STORE_FILE / STORE_PASSWORD / KEY_ALIAS / KEY_PASSWORD）：
# 本脚本不写死 keystore 路径或口令、不打印任何值；材料不齐时 Gradle 在配置阶段 fail-fast，绝不回落到 debug 证书。
export PAM_DISPLAY_VERSION="$version" PAM_RELEASE_NOTES="$NOTES"
cd "$REPO" && git checkout -q -f --detach "$sha" && [[ "$(git rev-parse HEAD)" == "$sha" ]] || { echo "daheng repo 切不到 $sha"; exit 3; }
rm -f android/app/build/outputs/apk/{cn,global}/{debug,release}/*.apk "$B/build-windows.log"
# APK 留在 daheng：拷进 apk-out/<sha8>.tmp，在这里跑 ops/apk_check.sh（aapt2 包名 / versionCode、apksigner、v3 签名谱系、zip 完整）、
# 核 versionName、签名证书、dex 里的种子；两份都过了 apk_check 才写 signing_lineage 回执，
# 写 android.json 后整目录 mv 成 apk-out/<sha8>；另放一份 app-cn-debug.apk（/v1/app/android.apk 下载口的文件名）；只留最近 3 个
stage_apks() {
  local out="$B/apk-out/${sha:0:8}" p pkg f got btools rc=0
  btools="$(ls -d "$ANDROID_HOME"/build-tools/*/ | sort -V | tail -1)"   # 不能叫 bt：bt 是外层的构建类型（debug/release）
  export APK_BUILD_TOOLS="${btools%/}" AAPT2="${btools}aapt2" APKSIGNER="${btools}apksigner"
  rm -rf "$out.tmp"; mkdir -p "$out.tmp"
  source "$REPO/ops/apk_check.sh" || { echo "apk RC=4 没有 ops/apk_check.sh"; return; }
  for p in cn global; do
    pkg=dev.yoli.pam; [[ $p == global ]] && pkg=dev.yoli.pam.global
    f="$out.tmp/android-$p.apk"; cp "android/app/build/outputs/apk/$p/$bt/app-$p-$bt.apk" "$f" || { rc=1; break; }
    apk_check "$f" "$pkg" "$build" || { rc=2; break; }
    "$AAPT2" dump badging "$f" | sed -n 1p | grep -qF "versionName='$version+$build'" || { echo "android-$p.apk versionName 不是 $version+$build"; rc=2; break; }
    got="$("$APKSIGNER" verify --print-certs "$f" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p')"
    [[ "$got" == "$cert" ]] || { echo "android-$p.apk 签名证书 $got ≠ $cert"; rc=2; break; }
  done
  [[ $rc == 0 ]] && { "$REPO/ops/bootstrap_seed.sh" --check "$out.tmp/android-cn.apk" "$out.tmp/android-global.apk" || rc=2; }
  [[ $rc == 0 ]] && cp "$out.tmp/android-cn.apk" "$out.tmp/app-cn-debug.apk"
  # 只有两份 APK 都过了 apk_check（v3 签名谱系由它验）才写回执；rc != 0 时下面整段不执行，不留下「声称验过谱系」的旧回执
  [[ $rc == 0 ]] && { python3 - "$out.tmp" "$sha" "$version" "$build" "$PAM_BOOTSTRAP" "$host" "${out#$HOME/}" "$cert" <<'PY' || rc=3; }
import hashlib, json, sys
from pathlib import Path
d, sha, ver, build, boot, host, rel, cert = Path(sys.argv[1]), *sys.argv[2:]
files = {}
for k, n in (("android-cn", "android-cn.apk"), ("android-global", "android-global.apk"), ("android-debug", "app-cn-debug.apk")):
    b = (d / n).read_bytes()
    files[k] = {"file": n, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}
json.dump({"sha": sha, "version": ver, "build": int(build), "bootstrap": boot, "host": host, "dir": rel, "cert": cert,
           "checks": ["apk_check", "versionName", "cert", "seed", "signing_lineage"], "files": files}, open(d / "android.json", "w"), indent=1)
PY
  if [[ $rc == 0 ]]; then rm -rf "$out" && mv "$out.tmp" "$out"; ls -dt "$B"/apk-out/*/ | tail -n +4 | xargs -r rm -rf; fi
  echo "apk RC=$rc"
}
# Windows：与 ops/release_ota.sh 同参（PAM_BUILD / PAM_DISPLAY_VERSION / PAM_RELEASE_NOTES / PAM_BOOTSTRAP 上面已导出），zh 用 web/dist、en 用 web/dist-en；
# 产物先写 win-out/<sha8>.tmp，核对 app.asar 的 build 号与种子、MZ 与大小、写 windows.json 后整目录 mv 成 win-out/<sha8>；只留最近 3 个
build_windows() {
  local t out loc asar seed h rc=0; t=$(date +%s); out="$B/win-out/${sha:0:8}"
  export PATH="$B/tools/wine/bin:$PATH" WINEPREFIX="$B/wineprefix" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
  export ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ ELECTRON_BUILDER_BINARIES_MIRROR=https://npmmirror.com/mirrors/electron-builder-binaries/
  unset DISPLAY
  command -v wine >/dev/null || { echo "windows RC=8 缺 $B/tools/wine（electron-builder 在 Linux 上要 wine）"; return; }
  cd "$REPO/windows" || { echo "windows RC=8 没有 windows/"; return; }
  h=$(sha1sum package-lock.json | cut -d' ' -f1)
  if [[ "$(cat node_modules/.lockhash 2>/dev/null)" != "$h" ]]; then
    npm ci --silent --no-audit --no-fund --registry=https://registry.npmmirror.com && echo "$h" > node_modules/.lockhash || { echo "windows RC=7 npm ci 失败"; return; }
  fi
  rm -rf "$out.tmp"; mkdir -p "$out.tmp"
  for loc in zh en; do
    PAM_BUILD="$build" node scripts/build_win.mjs --locale "$loc" --out "$out.tmp/windows-$loc.exe" || { rc=1; break; }
    asar=release/win-unpacked/resources/app.asar
    LC_ALL=C grep -a -q -F "\"build\": $build," "$asar" || { echo "windows-${loc}：app.asar 里的 build-info.json 不是 build $build"; rc=2; break; }
    # 种子只在「档里配了出厂入口」时才校验：open 档的 profiles/open.toml 写的是 bootstrap = ""，build_win.mjs 在这种档里
    # 一律不发种子（package.json 里的 DOWNLOAD_SITES / DEFAULT_SITE 是产品内置常量，不是这个包的出厂入口），所以 open 档
    # 即便算了 PAM_BOOTSTRAP 也不该要求包里出现它——Android / macOS 那边同样是「不带服务器入口」，三端口径一致。
    # 档里配了 bootstrap（official-* 等）时，每个种子仍必须能在包里找到，否则照样失败。
    # 当前档配了出厂入口才校验种子（见上面说明）；open 档这颗开关是空的，跳过
    profile_boot="$(python3 -c 'import json,sys
from pathlib import Path
try:
    doc = json.loads((Path("profiles/out") / (sys.argv[1] + ".json")).read_text(encoding="utf-8"))
    print("1" if (doc.get("network") or {}).get("bootstrap") else "")
except (OSError, ValueError):
    print("")' "${FAMILIAR_PROFILE:-open}" 2>/dev/null || true)"
    if [[ -n "${PAM_BOOTSTRAP//,/}" && -n "$profile_boot" ]]; then
      for seed in ${PAM_BOOTSTRAP//,/ }; do
        LC_ALL=C grep -a -q -F "\"${seed%/}\"" "$asar" || { echo "windows-${loc}：app.asar 里没有首次连接种子 $seed"; rc=2; }
      done
    else
      echo "windows-${loc}：当前档不带出厂入口，跳过种子校验"
    fi
    [[ $rc == 0 ]] || break
  done
  [[ $rc == 0 ]] && { python3 - "$out.tmp" "$sha" "$version" "$build" "$PAM_BOOTSTRAP" "$host" "$B/win-out/${sha:0:8}" <<'PY' || rc=3; }
import hashlib, json, sys
from pathlib import Path
d, sha, ver, build, boot, host, rel = Path(sys.argv[1]), *sys.argv[2:]
files = {}
for k in ("windows-zh", "windows-en"):
    b = (d / f"{k}.exe").read_bytes()
    if b[:2] != b"MZ" or len(b) <= 20 << 20:
        sys.exit(f"{k}.exe 不是 Windows 可执行文件或小于 20MB")
    files[k] = {"file": f"{k}.exe", "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}
json.dump({"sha": sha, "version": ver, "build": int(build), "bootstrap": boot, "host": host, "dir": rel, "files": files}, open(d / "windows.json", "w"), indent=1)
PY
  if [[ $rc == 0 ]]; then rm -rf "$out" && mv "$out.tmp" "$out"; ls -dt "$B"/win-out/*/ | tail -n +4 | xargs -r rm -rf; fi
  echo "windows RC=$rc ELAPSED=$(( $(date +%s)-t ))s"
}
( t=$(date +%s); cd web
  h=$(sha1sum package-lock.json | cut -d' ' -f1)
  if [[ "$(cat node_modules/.lockhash 2>/dev/null)" != "$h" ]]; then npm ci --silent --registry=https://registry.npmmirror.com && echo "$h" > node_modules/.lockhash; fi \
  && rm -rf dist dist-en && PAM_BUILD="$build" npm run -s build:zh && PAM_BUILD="$build" npm run -s build:en
  rc=$?; echo "web RC=$rc ELAPSED=$(( $(date +%s)-t ))s"
  if [[ $win == 1 ]]; then
    if [[ $rc == 0 ]]; then build_windows > "$B/build-windows.log" 2>&1; else echo "windows RC=9 网页没构建成功，没打" > "$B/build-windows.log"; fi
  fi ) > "$B/build-web.log" 2>&1 < /dev/null &
( t=$(date +%s); export LANG=C.UTF-8 LC_ALL=C.UTF-8   # 不设的话 gradle 进程按 POSIX 解码 -PpamNotes，APK 里的更新说明中文全成乱码（0.3.9.65–.68 都是）
  (cd android && ./gradlew -q -PpamBuild="$build" -PpamDisplayVersion="$version" -PpamNotes="$NOTES" "-Pkotlin.daemon.jvmargs=$kargs" assembleCn$BTC assembleGlobal$BTC)
  rc=$?; echo "android RC=$rc ELAPSED=$(( $(date +%s)-t ))s"
  if [[ $apk == 1 ]]; then if [[ $rc == 0 ]]; then stage_apks; else echo "apk RC=9 Android 没构建成功"; fi; fi ) > "$B/build-android.log" 2>&1 < /dev/null &
wait
tail -1 "$B/build-web.log"; grep -h "^android RC=\|^apk RC=" "$B/build-android.log"; [[ $win == 1 ]] && tail -3 "$B/build-windows.log"
grep -q "web RC=0" "$B/build-web.log" && grep -q "android RC=0" "$B/build-android.log" && { [[ $apk == 0 ]] || grep -q "apk RC=0" "$B/build-android.log"; } \
  && { [[ $win == 0 ]] || grep -q "windows RC=0" "$B/build-windows.log"; }
REMOTE
rssh "rm -f $FAMILIAR_SHM"   # 口令文件用完即删（失败路径上面也删）
  say "拉回产物到 $WT"
  local p
  if [[ $apk == 1 ]]; then
    rm -f "$WT"/android/app/build/outputs/apk/{cn,global}/{debug,release}/*.apk   # 本机不留旧 APK：deploy_core.sh 见到 app-cn-debug.apk 就会上传
    rsync -a -e "/usr/bin/ssh ${SSHO[*]}" "$DAHENG:$B/apk-out/$S8/android.json" "$APKJ.tmp" && mv "$APKJ.tmp" "$APKJ"
  else rm -f "$APKJ"; pull_apks; fi
  for p in dist dist-en; do rsync -a --delete -e "/usr/bin/ssh ${SSHO[*]}" "$DAHENG:$RREPO/web/$p/" "$WT/web/$p/"; done
  if [[ $win == 1 ]]; then
    rsync -a -e "/usr/bin/ssh ${SSHO[*]}" "$DAHENG:$B/win-out/$S8/windows.json" "$WINJ.tmp" && mv "$WINJ.tmp" "$WINJ"
  else rm -f "$WINJ"; fi
  check_apks; check_web; check_win
  say "build 完成 $(( $(date +%s)-t0 ))s"
}

pull_apks() {
  local A=android/app/build/outputs/apk p
  for p in cn global; do mkdir -p "$WT/$A/$p/$BT"; rsync -a -e "/usr/bin/ssh ${SSHO[*]}" "$DAHENG:$RREPO/$A/$p/$BT/app-$p-$BT.apk" "$WT/$A/$p/$BT/"; done
}

# 本机后台预编译 PamMac：发版 worktree 先切到 SHA（与 launch 同样的检查，不干净就不预编译），build_app.sh --bin-only 编进 macos/build/.bin-cache；
# 最长 40 分钟；不拿 /tmp/pam-heavy-build.lock：release_ota.sh 里的 build_app.sh 由缓存锁（macos/build/.bin-cache/.lock）等它编完再直接取缓存。日志 macos/build/precompile.log
mac_precompile() {
  [[ "${PAM_MAC_PRECOMPILE:-1}" == 1 ]] || return 0
  ( cd "$WT" && git checkout -q -- ops/release_ota.sh && [[ -z "$(git status --porcelain --untracked-files=no)" ]] && git checkout -q --detach "$SHA" ) \
    || { say "⚠ 发版 worktree 不干净或切不到 ${S8}，不预编译 Mac（release_ota.sh 里照常编）"; return 0; }
  grep -q -- '--bin-only' "$WT/macos/scripts/build_app.sh" || { say "Mac：${S8} 的 build_app.sh 没有 --bin-only，不预编译"; return 0; }
  mkdir -p "$WT/macos/build"
  ( cd "$WT" && exec "$TOOLS_DIR/with_timeout.sh" 2400 macos/scripts/build_app.sh --bin-only ) > "$WT/macos/build/precompile.log" 2>&1 < /dev/null &
  say "Mac：后台预编译 PamMac（日志 $WT/macos/build/precompile.log）"
}

# 留在 daheng 的包（windows.json / android.json）：本机核对与本次一致，并在 daheng 上逐个算 sha256、量字节数
read -r -d '' CHECK_REMOTE_PY <<'PY' || true
import json, re, sys
j = json.load(open(sys.argv[1])); kind, sha, ver, build, boot, host, cert = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), sys.argv[6], sys.argv[7], sys.argv[8]
seeds = lambda s: [u.rstrip("/") for u in re.split(r"[,\s]+", s.strip()) if u]
bad = [f"{k}={j.get(k)!r}≠{w!r}" for k, w in (("sha", sha), ("version", ver), ("build", build), ("host", host)) if j.get(k) != w]
if seeds(j.get("bootstrap", "")) != seeds(boot): bad.append(f"bootstrap={j.get('bootstrap')!r}≠{boot!r}")
want = ["windows-en", "windows-zh"] if kind == "windows" else ["android-cn", "android-debug", "android-global"]
if sorted(j.get("files", {})) != want: bad.append(f"files={sorted(j.get('files', {}))}")
if kind == "android" and j.get("cert") != cert: bad.append(f"cert={j.get('cert')!r}≠{cert!r}")
if kind == "android" and not {"apk_check", "seed", "signing_lineage"} <= set(j.get("checks", [])):
    bad.append(f"checks={j.get('checks')!r}（要有 apk_check、signing_lineage、seed；缺 signing_lineage 的旧回执不用）")
if bad: sys.exit(f"{kind}.json 与本次不符：" + "；".join(bad))
for e in j["files"].values(): print(e["sha256"], e["size"], j["dir"] + "/" + e["file"])
PY
check_remote() {  # check_remote <json> windows|android <名字>
  need_seed
  local want have
  want="$(python3 -c "$CHECK_REMOTE_PY" "$1" "$2" "$SHA" "$VERSION" "$BUILD" "$BOOT" "$DAHENG" "$CERT_SHA")" || die "${1##*/} 核对没过"
  have="$(rssh "cd ~ && for f in $(awk '{print $3}' <<< "$want" | tr '\n' ' '); do echo \"\$(sha256sum \$f | cut -d' ' -f1) \$(stat -c %s \$f) \$f\"; done")" || die "daheng 上读不到 ${3}"
  [[ "$(sort <<< "$want")" == "$(sort <<< "$have")" ]] || die "daheng 上的 ${3}与 ${1##*/} 不符：$have"
  say "$3 OK（留在 daheng，不经本机）：$(awk '{printf "%s %s 字节；", $3, $2}' <<< "$want")"
}
check_win() {
  win_remote || { say "Windows：$([[ "$WIN_MODE" == local ]] && echo 'PAM_WIN_BUILD=local，本机打' || echo "$S8 里没有 windows/，不打")"; return 0; }
  [[ -f "$WINJ" ]] || die "缺 ${WINJ}：先跑 $0 build ${SHA}（或 PAM_WIN_BUILD=local 切回本机打）"
  check_remote "$WINJ" windows "Windows 安装包"
}

check_apks() {
  cert_sha >/dev/null || die "读不到 ${S8} 的当前发布证书指纹（proto/android_signing.json）"
  if [[ -f "$APKJ" ]] && apk_remote; then check_remote "$APKJ" android "Android APK"; return; fi
  local A="$WT/android/app/build/outputs/apk" aapt2 signer p pkg got
  need_seed
  aapt2="$(ls -d "$SDK"/build-tools/*/aapt2 | sort -V | tail -1)"; signer="$(ls -d "$SDK"/build-tools/*/apksigner | sort -V | tail -1)"
  for p in cn global; do
    pkg=dev.yoli.pam; [[ $p == global ]] && pkg=dev.yoli.pam.global
    got="$("$aapt2" dump badging "$A/$p/$BT/app-$p-$BT.apk" | sed -n 1p)"
    [[ "$got" == *"name='$pkg'"* && "$got" == *"versionCode='$BUILD'"* && "$got" == *"versionName='$VERSION+$BUILD'"* ]] || die "$p APK 包名/版本不对：$got"
    (export APK_BUILD_TOOLS="${signer%/apksigner}" APKSIGNER="$signer" AAPT2="$aapt2"
     source "$WT/ops/apk_check.sh" && apk_check "$A/$p/$BT/app-$p-$BT.apk" "$pkg" "$BUILD") || die "$p APK 签名轮换检查失败"
    got="$(JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}" "$signer" verify --print-certs "$A/$p/$BT/app-$p-$BT.apk" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p')"
    [[ "$got" == "$CERT_SHA" ]] || die "$p APK 签名证书 $got ≠ $CERT_SHA"
    # 种子真的打进包里了才算过（BuildConfig.BOOTSTRAP_URLS 是 dex 里的一个字符串常量）
    if [[ -n "$BOOT" ]]; then
      # grep -c 读完整个流（-q 命中即退出会让 unzip 吃 SIGPIPE，pipefail 下误判失败）
      got="$(unzip -p "$A/$p/$BT/app-$p-$BT.apk" 'classes*.dex' | LC_ALL=C grep -a -c -F -- "$BOOT" || true)"
      [[ "${got:-0}" -gt 0 ]] || die "$p APK 里没有首次连接种子 ${BOOT}（daheng 构建没带 PAM_BOOTSTRAP）"
    fi
    say "APK $p OK：$pkg versionCode=$BUILD 证书 ${got:0:12}… 种子 ${BOOT:-空}"
  done
}
check_web() {
  local d
  for d in dist dist-en; do
    [[ -f "$WT/web/$d/index.html" ]] && ls "$WT/web/$d/assets/"index-*.js >/dev/null 2>&1 || die "web/$d 不完整"
    grep -rqs "$BUILD" "$WT/web/$d/assets/" || die "web/$d 里找不到 build 号 $BUILD"
  done
  say "web dist / dist-en OK（含 build ${BUILD}）"
}

patch_ota() {
  # 先定 Windows 在哪打：发版 SHA 的 release_ota.sh 认 PAM_WIN_REMOTE 就用；是已知旧版就整份换成认它的版本；都不是就这一轮退回本机打
  # 同理 Android：认 PAM_ANDROID_REMOTE 才把 APK 留在 daheng，否则这里把 APK 拉回本机
  WIN_OTA_OK=0; APK_OTA_OK=0
  local cur; cur="$(git -C "$WT" hash-object ops/release_ota.sh)"
  if { win_remote || [[ -f "$APKJ" ]]; } && ! grep -q 'PAM_ANDROID_REMOTE' "$WT/ops/release_ota.sh" \
     && [[ " $OTA_KNOWN " == *" $cur "* && -f "$TOOLS_DIR/release_ota.remote.sh" ]]; then
    cp "$TOOLS_DIR/release_ota.remote.sh" "$WT/ops/release_ota.sh"
    say "release_ota.sh 是已知旧版（${cur:0:8}），换成 $TOOLS_DIR/release_ota.remote.sh（认 PAM_WIN_REMOTE / PAM_ANDROID_REMOTE）"
  fi
  if win_remote; then
    if grep -q 'PAM_WIN_REMOTE' "$WT/ops/release_ota.sh"; then WIN_OTA_OK=1
    else say "⚠ 发版 SHA 的 release_ota.sh（${cur:0:8}）不认 PAM_WIN_REMOTE、也不是已知旧版：这一轮 Windows 退回本机打"; fi
  fi
  if [[ -f "$APKJ" ]]; then
    if grep -q 'PAM_ANDROID_REMOTE' "$WT/ops/release_ota.sh"; then APK_OTA_OK=1
    else say "⚠ 发版 SHA 的 release_ota.sh（${cur:0:8}）不认 PAM_ANDROID_REMOTE：把 APK 拉回本机照旧发"; rm -f "$APKJ"; pull_apks; check_apks; fi
  fi
  python3 - "$WT/ops/release_ota.sh" <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read(); G = '[[ -n "${PAM_PREBUILT:-}" ]] || '
pats = [r'^"\$\{REPO\}/ops/verify_build\.sh" --quick', r'^\(cd "\$\{REPO\}/web" ', r'^\(cd "\$\{REPO\}/android" && \./gradlew ']
lines = s.split("\n"); n = 0
for i, l in enumerate(lines):
    if any(re.match(x, l) for x in pats): lines[i] = G + l; n += 1
if n != 3: sys.exit(f"release_ota.sh 补丁命中 {n} 行（应为 3），脚本结构变了，先人工看")
open(p, "w").write("\n".join(lines)); print("release_ota.sh 已打 PAM_PREBUILT 补丁（3 行；macOS build_app.sh 两行不动）")
PY
}

launch() {
  load
  seed_gate
  cd "$WT"
  git checkout -q -- ops/release_ota.sh
  local dirty; dirty="$(git status --porcelain --untracked-files=no)"
  [[ -z "$dirty" ]] || die "发版 worktree 有已跟踪改动，checkout 会冲突：$dirty"
  git checkout -q --detach "$SHA"
  check_apks; check_web; check_win
  patch_ota
  local winenv="PAM_WIN_REMOTE=" apkenv="PAM_ANDROID_REMOTE="
  [[ $WIN_OTA_OK == 1 ]] && winenv="PAM_WIN_REMOTE=$WINJ"
  [[ $APK_OTA_OK == 1 ]] && apkenv="PAM_ANDROID_REMOTE=$APKJ"
  say "Windows：$([[ $WIN_OTA_OK == 1 ]] && echo "daheng 已打好，release_now 不在本机打、不传（${WINJ}）" || echo '本机 release_ota.sh 打')"
  say "Android：$([[ $APK_OTA_OK == 1 ]] && echo "APK 留在 daheng，不经本机（${APKJ}）" || echo 'APK 在本机发版 worktree')"
  screen -ls | grep -q "familiar-release-${VERSION//./}" && die "screen familiar-release-${VERSION//./} 已在跑"
  cat > "$FREEZE" <<EOF
# 发版冻结中（$(date '+%F %T')）：发版最高优先级

正在发 daheng ${VERSION}+${BUILD}（${SHA}）。本机其他会话请暂停 Gradle / swiftc / 全量 pytest 等重构建，release_now 需要 /tmp/pam-heavy-build.lock。
日志 ${LOGF}。发完会在这里标注已解除。
EOF
  say "启动 release_now（screen familiar-release-${VERSION//./}，日志 ${LOGF}）"
  : > "$LOGF"  # 清掉同版本上次失败日志，accept 不把旧结果当本轮失败
  screen -dmS "familiar-release-${VERSION//./}" bash -lc "export PAM_BOOTSTRAP=$BOOT PAM_PREBUILT=1 PAM_BUILD=$BUILD PAM_DISPLAY_VERSION=$VERSION IDLE_BUILD=2400 PAM_SMOKE=${PAM_SMOKE:-0} $winenv $apkenv PAM_TOOLS_DIR=$TOOLS_DIR; RELEASE_REF=$SHA FORCE=1 bash $TOOLS_DIR/release_now.sh > $LOGF 2>&1"
}

accept() {
  load
  local line archive digest receipt tmp app pid wid shot deadline=$(( $(date +%s) + 3*3600 ))
  say "等 MAC_ACCEPTANCE_WAIT（${LOGF}）"
  until line="$(grep -a "^MAC_ACCEPTANCE_WAIT ref=$SHA " "$LOGF" 2>/dev/null | tail -1)" && [[ -n "$line" ]]; do
    grep -aq "^RELEASE_FAILED" "$LOGF" 2>/dev/null && die "release_now 已失败：$(grep -a -m1 '^RELEASE_FAILED' "$LOGF")"
    [[ $(date +%s) -lt $deadline ]] || die "3 小时没等到 MAC_ACCEPTANCE_WAIT"
    sleep 20
  done
  archive="$(sed -E 's/.* archive=([^ ]+) .*/\1/' <<< "$line")"; digest="$(sed -E 's/.* sha256=([0-9a-f]+) .*/\1/' <<< "$line")"; receipt="$(sed -E 's/.* receipt=(.+)$/\1/' <<< "$line")"
  [[ "$(shasum -a 256 "$archive" | cut -d' ' -f1)" == "$digest" ]] || die "archive sha256 与日志不一致"
  tmp="/tmp/familiar-accept-$S8"; rm -rf "$tmp"; mkdir -p "$tmp"; ditto -x -k "$archive" "$tmp"; app="$tmp/Familiar.app"
  codesign --verify --deep --strict "$app" || die "codesign 校验失败"
  [[ "$(defaults read "$app/Contents/Info.plist" CFBundleShortVersionString)" == "$VERSION" && "$(defaults read "$app/Contents/Info.plist" CFBundleVersion)" == "$BUILD" ]] \
    || die "Info.plist 版本不是 $VERSION / $BUILD"
  say "codesign 通过、版本 $VERSION+${BUILD}；open -n 启动验收副本"
  # 启动检查用独立节点并固定到不提供 Core 的回环入口，避免验收副本挤掉日常 App 的连接；参数仅在该进程生效。
  open -n "$app" --args -node_id "release-accept-${S8}" -pin_entry "http://127.0.0.1:9" -public_only YES; sleep 25
  pid="$(LC_ALL=C pgrep -f "$app/Contents/MacOS/" | head -1)"; [[ -n "$pid" ]] || die "验收副本启动后 25s 内退出"
  sleep 20; kill -0 "$pid" 2>/dev/null || die "验收副本 45s 内退出（闪退）"
  wid=$(osascript -l JavaScript -e "ObjC.import('CoreGraphics'); const l = ObjC.deepUnwrap(ObjC.castRefToObject(\$.CGWindowListCopyWindowInfo(0, 0))); const w = l.filter(w => w.kCGWindowOwnerPID == $pid && w.kCGWindowLayer == 0 && w.kCGWindowName).sort((x, y) => y.kCGWindowBounds.Width * y.kCGWindowBounds.Height - x.kCGWindowBounds.Width * x.kCGWindowBounds.Height)[0]; w ? w.kCGWindowNumber : ''" 2>/dev/null || true)
  shot="/tmp/familiar-accept-$S8.png"
  if [[ -n "$wid" ]]; then screencapture -x -o -l "$wid" "$shot"; else screencapture -x "$shot"; fi
  say "截图 ${shot}（窗口 ${wid:-无，截全屏}）——人工看一眼界面已渲染"
  kill "$pid" 2>/dev/null || true; sleep 3; kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
  [[ "$(shasum -a 256 "$archive" | cut -d' ' -f1)" == "$digest" ]] || die "验收期间 archive 变了"
  printf '%s %s' "$SHA" "$digest" > "$receipt"
  say "回执已写 $receipt"
}

wait_done() {
  load
  say "等 release_now 结束（${LOGF}）"
  while screen -ls | grep -q "familiar-release-${VERSION//./}"; do sleep 30; done
  grep -a -E "^(RELEASED|RELEASE_FAILED|RELEASE_BLOCKED|SMOKE_)" "$LOGF" | tail -5
  grep -aq "^RELEASED .* $SHA " "$LOGF"
}

health_ok() {
  rssh "curl -fsS -m 15 --noproxy '*' http://127.0.0.1:18810/v1/health" | python3 -c 'import json,sys; h=json.load(sys.stdin); s=sys.argv[1][:8]; c=h.get("core_version",{}).get("sha"); w=h.get("web_version",{}).get("sha"); print("health core_id=%s core=%s web=%s" % (h.get("core_id"), c, w)); sys.exit(0 if h.get("ok") and c==s and w==s else 1)' "$SHA"
}

smoke() {
  load
  # BIND 置空：macOS 默认绑 en0 直连会绕开本机代理，本机直连 Cloudflare 常超时。
  # 入口默认只给公网那条（工作机内网地址不再写死在这里）：要加局域网入口就 SMOKE_URLS="http://<构建机内网IP>:18810,https://familiar.yoliyoli.uk"
  (cd "$WT/core" && BIND="${BIND-}" SMOKE_ENTRIES="${SMOKE_URLS:-https://familiar.yoliyoli.uk}" HA_SERVERS='' uv run python ../ops/smoke_entries.py --host "$DAHENG")
}

finish() {
  load
  health_ok || die "线上 health 不是 ${S8}，不能手动收尾"
  cd "$WT"
  [[ "$(git rev-parse HEAD)" == "$SHA" && -f build/ota/macos-zh.zip ]] || die "worktree 不在 $SHA 或缺 build/ota/macos-zh.zip"
  osascript -e 'quit app "Familiar"' 2>/dev/null || true; sleep 2
  local tmp; tmp="$(mktemp -d)"
  ditto -x -k build/ota/macos-zh.zip "$tmp"; codesign --verify --deep --strict "$tmp/Familiar.app"
  rm -rf /Applications/Familiar.app; ditto "$tmp/Familiar.app" /Applications/Familiar.app; codesign --verify --deep --strict /Applications/Familiar.app; rm -rf "$tmp"
  sleep 2; open -a /Applications/Familiar.app || true
  echo "$SHA" > "$STAMP"
  local p; for p in android macos core web; do echo "$SHA" > "$STATE/.last_release_$p"; done
  [[ -f build/ota/windows-zh.exe || -f "$WINJ" ]] && echo "$SHA" > "$STATE/.last_release_windows"
  ops/release_seq.sh commit "$VERSION" || echo "警告：release_seq.sh commit $VERSION 失败（发版 SHA 的 release_seq 不认这个号？），计数器没更新，verify 会报 ✗ release_seq"
  rm -rf "$WT"/macos/build/*.app
  echo "RELEASED $BUILD $SHA $(date '+%F %T')（手动收尾：${FINISH_REASON:-release_now 部署后步骤失败，线上 health core/web=$S8 已确认}）" >> "$RLOG"
  say "手动收尾完成"
}

verify() {
  load
  local ok=0 win=0 m
  git -C "$SRC" cat-file -e "$SHA:windows/package.json" 2>/dev/null && win=1
  m="$(rssh 'cat ~/.pam/dist/ota-manifest.json')" || m='{}'
  python3 -c 'import json,sys; m=json.loads(sys.argv[3]); v=sys.argv[1]; b=int(sys.argv[2]); keys=["android-cn","android-global","macos-zh","macos-en"]+(["windows-zh","windows-en"] if sys.argv[4]=="1" else []); bad=[k for k in keys if m.get(k,{}).get("version")!=v or m.get(k,{}).get("build")!=b]; [print("manifest %s: %s build=%s" % (k, e.get("version"), e.get("build"))) for k, e in m.items()]; [print("✗ manifest 缺或不是本版：%s" % k) for k in bad]; sys.exit(1 if bad else 0)' "$VERSION+$BUILD" "$BUILD" "$m" "$win" || { echo "✗ manifest"; ok=1; }
  # manifest 登记的每个包远端都在、字节数对得上（Windows 包是新加的，最容易漏传）
  local want have missing
  want="$(python3 -c 'import json,sys; [print(e["size"], e["file"]) for e in json.loads(sys.argv[1]).values() if isinstance(e, dict) and e.get("file")]' "$m" 2>/dev/null || true)"
  have="$(rssh "cd ~/.pam/dist && wc -c $(printf '%s\n' "$want" | awk '{print $2}' | tr '\n' ' ') 2>/dev/null" | awk '$2 != "total" {print $1, $2}' || true)"
  missing="$(comm -23 <(printf '%s\n' "$want" | sort) <(printf '%s\n' "$have" | sort))"
  if [[ -n "$want" && -z "$missing" ]]; then echo "dist：manifest 列的 $(printf '%s\n' "$want" | wc -l | tr -d ' ') 个包都在、大小一致"; else echo "✗ dist 缺包或大小不对：${missing:-manifest 为空}"; ok=1; fi
  health_ok || { echo "✗ health"; ok=1; }
  local v; v="$(defaults read /Applications/Familiar.app/Contents/Info.plist CFBundleShortVersionString)+$(defaults read /Applications/Familiar.app/Contents/Info.plist CFBundleVersion)"
  echo "Familiar.app $v"; [[ "$v" == "$VERSION+$BUILD" ]] || { echo "✗ Familiar.app"; ok=1; }
  echo ".release_seq $(cat "$REF_DIR/status/.release_seq")"; [[ "$(tr -d '[:space:]' < "$REF_DIR/status/.release_seq")" == "$VERSION" ]] || { echo "✗ release_seq"; ok=1; }
  echo "STAMP $(cat "$STAMP")"; [[ "$(cat "$STAMP")" == "$SHA" ]] || { echo "✗ STAMP"; ok=1; }
  # APK 留在 daheng 时：主仓库 status/apk/ 的正式包（手机升级用）后台从 daheng 拉，先 .part 再 mv，不占发版时间
  if [[ -f "$APKJ" ]]; then
    local dst="$REF_DIR/status/apk/familiar-cn-$VERSION+$BUILD.apk"
    mkdir -p "${dst%/*}"
    ( nohup bash -c 'rsync -a --partial -e "$1" "$2" "$3.part" && mv "$3.part" "$3"' _ "/usr/bin/ssh ${SSHO[*]}" "$DAHENG:$_PAM_ROOT/apk-out/$S8/android-cn.apk" "$dst" > /dev/null 2>&1 & )
    echo "status/apk：后台从 daheng 拉 ${dst##*/}"
  fi
  return $ok
}

restore() {
  git -C "$WT" checkout -q -- ops/release_ota.sh && say "已还原 $WT/ops/release_ota.sh"
  # publish_public.sh --site-only 会改写已跟踪的 site/public/_site/dl.json（线上已部署），不还原下一轮 launch 会因 worktree 脏而停
  git -C "$WT" checkout -q -- site/public/_site/dl.json 2>/dev/null || true
  if [[ -f "$FREEZE" ]] && grep -q "发版冻结中" "$FREEZE"; then
    { echo "# 已解除（$(date '+%F %T')）"; echo; sed '1d' "$FREEZE"; } > "$FREEZE.tmp" && mv "$FREEZE.tmp" "$FREEZE"
  fi
}

case "$cmd" in
  plan|build|launch|accept|smoke|finish|verify) "$cmd" ;;
  wait) wait_done ;;
  restore) restore ;;
  all) plan; build; launch; accept; wait_done || echo "release_now 未以 RELEASED 结束：看日志，线上已验证时可 $0 finish $SHA"; smoke || true; verify; restore ;;
  *) die "未知子命令 $cmd" ;;
esac
