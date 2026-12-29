#!/bin/bash
# 用真实 Mac 入口状态、WKWebView、桥和 web/dist 逐进程验证冷启、点击及重试。
# 在已构建 web/dist 的仓库运行 bash macos/scripts/smoke_shell_webview.sh，需 macOS 14+、CLT、Python 3 和图形会话。
# 可传场景名，PAM_WK_EVIDENCE 指定截图目录。所有启动数据和测试应用都在临时目录内。
set -euo pipefail
cd "$(dirname "$0")/.."
DIST="$(cd "${PAM_WK_DIST:-../web/dist}" && pwd)"
test -r "$DIST/index.html" || { echo '请先在 web 下构建 dist' >&2; exit 1; }
source ../scripts/lib/profile.sh
PROFILE="${FAMILIAR_PROFILE:-open}"
VARIANT="${FAMILIAR_VARIANT:-zh}"
familiar_profile_compile "$PROFILE" || exit 2
export PAM_WK_SCHEME
PAM_WK_SCHEME="$(familiar_profile_get "mac.$VARIANT.url_scheme")" || exit 2
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-wk.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
APP="$OUT/ShellProbe.app/Contents"
mkdir -p "$APP/MacOS" "$APP/Resources/Core"
ARGS=(); . scripts/lib/clt_overlay.sh; clt_overlay "$OUT"
FILES=()
for file in Sources/PamMac/*.swift; do
  [[ "$file" == Sources/PamMac/PamMacApp.swift ]] || FILES+=("$file")
done
# 仅替换 @main，避开登录项、更新、通知授权及生产服务。产品的 AppState 和 Coordinator 按原样编译。
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" -Onone -whole-module-optimization \
  ${ARGS[@]+"${ARGS[@]}"} -module-name PamMac "${FILES[@]}" scripts/smoke_shell_webview.swift -o "$APP/MacOS/ShellProbe"
python3 -I - "$APP" "$DIST" "$@" <<'PY'
import os, pathlib, plistlib, subprocess, sys, time, uuid
app, dist = map(pathlib.Path, sys.argv[1:3])
scheme = os.environ["PAM_WK_SCHEME"]
if not scheme or any(ch.isspace() for ch in scheme): raise SystemExit("macOS profile has no valid url_scheme")
cases = ('clean', 'prefs-only', 'missing-local', 'missing-token', 'corrupt', 'missing-web', 'missing-js', 'cold-link', 'warm-link', 'slow-link', 'slow-ready', 'offline', 'reset')
for case in sys.argv[3:] or cases:
    if case not in cases: raise SystemExit('未知场景 ' + case)
    home = app.parents[1] / case
    home.mkdir()
    bundle = 'dev.yoli.pam.wkprobe.' + uuid.uuid4().hex
    info = dict(CFBundleIdentifier=bundle, CFBundleExecutable='ShellProbe', CFBundlePackageType='APPL',
                CFBundleName='ShellProbe', PamSoloLabel=bundle+'.solo', PamSoloHome='.wk-solo', PamSupportDir='ShellProbe',
                CFBundleURLTypes=[dict(CFBundleURLSchemes=[scheme])])
    (app / 'Info.plist').write_bytes(plistlib.dumps(info))
    root = app / 'Resources/Core/web'
    if root.is_symlink(): root.unlink()
    if case == 'missing-js':
        root.mkdir()
        (root / 'index.html').write_bytes((dist / 'index.html').read_bytes())
    elif case != 'missing-web':
        root.symlink_to(dist)
    env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), PATH='/usr/bin:/bin', TMPDIR=str(home) + '/',
               PAM_WK_DIST=str(dist), PAM_WK_EVIDENCE=os.getenv('PAM_WK_EVIDENCE', ''))
    for phase in ([case, 'after-reset'] if case == 'reset' else [case]):
        env['PAM_WK_START'] = str(time.clock_gettime(time.CLOCK_UPTIME_RAW) if hasattr(time, 'CLOCK_UPTIME_RAW') else time.monotonic())
        subprocess.run([app / 'MacOS/ShellProbe', phase], env=env, timeout=20, check=True)
PY
