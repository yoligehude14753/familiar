#!/bin/bash
# 干什么：把 GitHub ios-control.yml 出的 iPhone 操控版（artifact familiar-ios-control：ios-control.ipa + ios-control.json）放进服务器的 ~/.pam/dist/，
#   下载页「iPhone 操控版」和 /v1/app/manifest?platform=ios&channel=control 就给这个包（清单格式见 core/src/pam/entry/gateway.py IOS_CONTROL_MANIFEST）。
# 怎么跑：ops/ios_control_publish.sh [<run id>] [--apply]；不给 run id 用 ios-control.yml 最近一次成功的运行；不带 --apply 只下载、校验、打印要做什么。
# 需要：gh 已登录；HOST（默认组配置 ops/secrets/ha_group.env 里 HA_SERVERS 的第一台，同 ops/deploy_group.sh）。
# 先传 .uploading 再 mv：先换包、后换清单，清单和包对不上的那一两秒 Core 回 404，不会给出错的包。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUN="" APPLY=0
for a in "$@"; do case "$a" in --apply) APPLY=1 ;; *) RUN="$a" ;; esac; done
HOST="${HOST:-$(REPO="${REPO}" bash -c 'source "${REPO}/ops/ha_env.sh" >/dev/null; echo "${HA_FIRST_HOST}"' 2>/dev/null)}"
[[ -n "${HOST}" ]] || { echo "设置 HOST=<ssh 别名>，或在 ops/secrets/ha_group.env 写 HA_SERVERS" >&2; exit 2; }
DIST="${PAM_REMOTE_HOME:-~/.pam}/dist"

if [[ -z "${RUN}" ]]; then
  RUN="$(gh run list --workflow ios-control.yml --status success --limit 1 --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)"
  [[ -n "${RUN}" ]] || { echo "ios-control.yml 还没有成功的运行" >&2; exit 1; }
fi
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT
gh run download "${RUN}" -n familiar-ios-control -D "${TMP}" || { echo "下载 run ${RUN} 的 familiar-ios-control 失败" >&2; exit 1; }

python3 - "${TMP}" <<'EOF' || exit 1
import hashlib, json, sys, zipfile
from pathlib import Path
d = Path(sys.argv[1])
m = json.loads((d / "ios-control.json").read_text())
ipa = d / m["file"]
assert m["file"] == "ios-control.ipa" and ipa.is_file(), "清单里的文件名不对或包不在"
assert hashlib.sha256(ipa.read_bytes()).hexdigest() == m["sha256"] and ipa.stat().st_size == m["size"], "包和清单的 sha256 / 大小对不上"
names = set(zipfile.ZipFile(ipa).namelist())
for need in ("Payload/FamiliarControl.app/embedded.mobileprovision", "Payload/FamiliarControl.app/Info.plist",
             "Payload/FamiliarControl.app/PlugIns/FamiliarTunnel.appex/Info.plist"):
    assert need in names, f"包里缺 {need}"
print(f"iPhone 操控版 {m['version']}+{m['build']}，{m['size'] // (1 << 20)} MB，sha256 {m['sha256'][:16]}")
EOF

echo "# 放进 ${HOST}:${DIST}/（run ${RUN}）"
if [[ "${APPLY}" != 1 ]]; then echo "# 没带 --apply，只校验不上传"; exit 0; fi
ssh "${HOST}" "mkdir -p ${DIST}"
rsync -a "${TMP}/ios-control.ipa" "${HOST}:${DIST}/ios-control.ipa.uploading"
rsync -a "${TMP}/ios-control.json" "${HOST}:${DIST}/ios-control.json.uploading"
ssh "${HOST}" "mv ${DIST}/ios-control.ipa.uploading ${DIST}/ios-control.ipa && mv ${DIST}/ios-control.json.uploading ${DIST}/ios-control.json"
echo "# 已放好：/v1/app/manifest?platform=ios&channel=control"
