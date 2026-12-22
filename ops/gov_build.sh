#!/bin/bash
# 治理版三端构建的唯一入口：显示版本（variants.json 的 version_base + version_suffix）、build 号（HEAD 提交时间推导）、提交号都由这里算好，不再手工传环境变量。
# 用法：ops/gov_build.sh info | core | web | mac | windows | android [额外参数…]
#   info     打印本次构建会用的标签名 / 显示版本 / build / sha
#   core     写 core/BUILD_INFO.json（{version: 显示版本, sha, url_scheme: 治理版深链 scheme}；Core 生成加入链接时用它），/health 与 core.status 的 core_version 读它；daheng 治理版验证 Core 起之前跑
#            scheme 取自 profiles/compile.py --profile internal 的 identity.url_scheme（这一档身份的唯一读出点）；--dry-run 只打印、不写文件
#   web      cd web && npm run build:zh（带 PAM_DISPLAY_VERSION=显示版本）
#   mac      macos/scripts/build_app.sh --profile internal --variant gov（建议 PAM_SIGN_IDENTITY=- ；脚本自己拼后缀，所以只传基础版本）
#   windows  node windows/scripts/build_win.mjs --profile internal --variant gov
#   三端都固定带 --profile internal：治理版的身份（app 名 / 包名 / 数据目录 / label / 端口 / scheme / 渠道）只在 internal 档里，
#   漏了 --profile 会落到 open 档，产出一个 zh 身份的包（gov 变体在 open 档里根本不存在，构建会先报错而不是悄悄换产品）。
#   android-install APK [-s 序列号]  覆盖安装治理版并校验授权保留：装前快照→adb install -r→对比→缺项自动补/报告（ops/phone_grants.py，只动 dev.yoli.pam.gov）；手机使用前先在 plan/tasks/手机占用.md 登记
#   android  设了 REMOTE_HOST（如 daheng）时走 daheng_android.sh :app:assembleGovDebug --pull-apk，否则本地 android/gradlew；固定带 -PpamProfile=internal / -PpamBuild / -PpamGitSha
# 冻结线上的树必须干净；HEAD 上若已有 rcN-gov 标签，N 必须等于 variants.json 的 version_suffix（--check-rc）。PAM_GOV_ALLOW_DIRTY=1 可跳过干净检查（仅本地试打）。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"
VV=(python3 -I ops/lib/variant_version.py)
BASE="$("${VV[@]}" --base gov)"
SUFFIX="$("${VV[@]}" --suffix gov)"
DISPLAY="${BASE}${SUFFIX}"
RC="$("${VV[@]}" --rc)"
SHA="$(git rev-parse --short=8 HEAD)"
BUILD=$(( ($(git log -1 --format=%ct) - 1767225600) / 60 ))
cmd="${1:-info}"; [ $# -gt 0 ] && shift

"${VV[@]}" --check-rc HEAD
if [ "$cmd" != info ] && [ -n "$(git status --porcelain --untracked-files=no)" ] && [ "${PAM_GOV_ALLOW_DIRTY:-}" != 1 ]; then
  echo "工作树不干净，治理版构建要对应一个提交（临时试打设 PAM_GOV_ALLOW_DIRTY=1）" >&2; exit 2
fi
echo "治理版 ${RC} 显示版本 ${DISPLAY}+${BUILD} sha ${SHA}" >&2

case "$cmd" in
  info) printf 'rc=%s\ndisplay=%s\nbuild=%s\nsha=%s\n' "$RC" "$DISPLAY" "$BUILD" "$SHA" ;;
  core) # BUILD_INFO 统一由 scripts/lib/write_build_info.py 写（身份 / 版本 / 种子只有一处实现，这里不再手拼 JSON）：
        # --profile-json 让它自动写 profile_id / seed / core_update_channel / url_scheme / launchd_label / app_name（internal 档的 identity 段）。
        # 没有覆盖层时 identity 里的 @inject 值是未知真值，write_build_info 不会把占位符写进包（只在 stderr 提一句）。
        # --dry-run：写到临时文件后打印，不碰 core/BUILD_INFO.json
        dry=0; for a in "$@"; do [ "$a" = "--dry-run" ] && dry=1; done
        cargs=(--profile internal --quiet)
        [ -n "${FAMILIAR_OVERLAY_DIR:-}" ] || cargs+=(--allow-missing-inject)
        python3 profiles/compile.py "${cargs[@]}" || { echo "配置档 internal 编译失败" >&2; exit 2; }
        if [ "$dry" = 1 ]; then
          out_info="$(mktemp "${TMPDIR:-/tmp}/gov-build-info.XXXXXX")"
        else
          out_info=core/BUILD_INFO.json
        fi
        python3 -I scripts/lib/write_build_info.py "$out_info" --version "$DISPLAY" --sha "$SHA" --profile-json profiles/out/internal.json || { rm -f "$out_info"; exit 2; }
        cat "$out_info"
        if [ "$dry" = 1 ]; then rm -f "$out_info"; echo "（--dry-run：不写 core/BUILD_INFO.json）"; fi ;;
  web) (cd web && PAM_DISPLAY_VERSION="$DISPLAY" npm run build:zh "$@") ;;
  mac) PAM_DISPLAY_VERSION="$BASE" PAM_BUILD="$BUILD" bash macos/scripts/build_app.sh --profile internal --variant gov "$@" ;;
  windows) PAM_DISPLAY_VERSION="$BASE" PAM_BUILD="$BUILD" node windows/scripts/build_win.mjs --profile internal --variant gov "$@" ;;
  android)
    props=("-PpamProfile=internal" "-PpamBuild=$BUILD" "-PpamGitSha=$SHA" "-PpamDisplayVersion=$BASE")
    if [ -n "${REMOTE_HOST:-}" ]; then bash ops/release/tools/daheng_android.sh --pull-apk :app:assembleGovDebug "${props[@]}" "$@"
    else (cd android && ./gradlew :app:assembleGovDebug "${props[@]}" "$@"); fi ;;
  android-install) python3 ops/phone_grants.py install "${1:?用法：gov_build.sh android-install APK [-s 序列号]}" "${@:2}" ;;
  *) echo "用法：ops/gov_build.sh info|core|web|mac|windows|android|android-install" >&2; exit 2 ;;
esac
