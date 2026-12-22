#!/bin/bash
# 干什么：iPhone 标准版传上 TestFlight 之后，把「TestFlight 上最新是哪一版」记进服务器的 ~/.pam/dist/ios-testflight.json，
#   /v1/app/manifest?platform=ios&channel=testflight 带上 version / build，设备页据此给 iPhone 标「不是最新版」（core/src/pam/datalife/app_latest.py）。
#   只在传成功后记：没传上就不记，免得把手机标成落后于一个装不到的版本。不改 ota-manifest.json（那份每次发版整份重写）。
# 怎么跑：ops/ios_testflight_publish.sh <显示版本号> <build 号> [--apply]；不带 --apply 只打印要写什么。
#   发版工具在 GitHub ios.yml 成功（completed success）那一步调：ops/ios_testflight_publish.sh "$VER" "$BUILD" --apply
# 需要：HOST（默认组配置 ops/secrets/ha_group.env 里 HA_SERVERS 的第一台，同 ops/ios_control_publish.sh）。先写临时名再 mv。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
VER="" BUILD="" APPLY=0
for a in "$@"; do case "$a" in --apply) APPLY=1 ;; *) if [[ -z "${VER}" ]]; then VER="$a"; else BUILD="$a"; fi ;; esac; done
[[ "${VER}" =~ ^[0-9]+(\.[0-9]+)+$ && "${BUILD}" =~ ^[1-9][0-9]*$ ]] || { echo "用法：$0 <显示版本号 如 0.3.9.67> <build 号> [--apply]" >&2; exit 2; }
HOST="${HOST:-$(REPO="${REPO}" bash -c 'source "${REPO}/ops/ha_env.sh" >/dev/null; echo "${HA_FIRST_HOST}"' 2>/dev/null)}"
[[ -n "${HOST}" ]] || { echo "设置 HOST=<ssh 别名>，或在 ops/secrets/ha_group.env 写 HA_SERVERS" >&2; exit 2; }
DIST="${PAM_REMOTE_HOME:-~/.pam}/dist"
JSON="$(python3 -c 'import json, sys; print(json.dumps({"version": f"{sys.argv[1]}+{sys.argv[2]}", "build": int(sys.argv[2])}))' "${VER}" "${BUILD}")"
echo "# ${HOST}:${DIST}/ios-testflight.json ← ${JSON}"
if [[ "${APPLY}" != 1 ]]; then echo "# 没带 --apply，只打印"; exit 0; fi
printf '%s' "${JSON}" | ssh "${HOST}" "mkdir -p ${DIST} && cat > ${DIST}/ios-testflight.json.uploading && mv ${DIST}/ios-testflight.json.uploading ${DIST}/ios-testflight.json"
echo "# 已记好：/v1/app/manifest?platform=ios&channel=testflight"
