#!/usr/bin/env bash
# 用途：APK 装包前五项校验：aapt2 dump badging 能解析出 package/versionCode、包名是配置档声明的包名、apksigner verify 通过、
#   证书 SHA-256 在 proto/android_signing.json 的 sha256_cert_fingerprints 里（签名事实只有那一处；以前只打印 cert= 不比对）、unzip -t 无坏条目。
# 用法：ops/apk_check.sh <apk> [期望包名] [期望 versionCode] [档]；或 source 后调 apk_check <apk> [包名] [versionCode] [档]。通过 exit 0，否则打印第一个错误 exit 1。
#   档默认 open，读 profiles/out/<档>.json（先跑 profiles/compile.py --profile <档>）：APK 的包名必须是该档 android 段声明的包名之一，
#   且 identity.android_app_id 必须在那份名单里。调用方传的「期望包名」只是它以为自己要发的包名，验不出「配的是另一档的身份」——
#   那正是两个档的包抢同一个安装位（覆盖安装）的那一面；档没编译过就直接失败，不猜。
# 需要：Android SDK build-tools（AAPT2 / APKSIGNER 可覆盖）、JDK（JAVA_HOME，默认 Android Studio 自带 jbr）。macOS / Linux 都能跑（发版时也在部署主机上对构建出的 APK 跑）。
export JAVA_HOME="${JAVA_HOME:-/Applications/Android Studio.app/Contents/jbr/Contents/Home}"
APK_BUILD_TOOLS="${APK_BUILD_TOOLS:-${HOME}/Library/Android/sdk/build-tools/36.0.0}"
AAPT2="${AAPT2:-${APK_BUILD_TOOLS}/aapt2}"
APKSIGNER="${APKSIGNER:-${APK_BUILD_TOOLS}/apksigner}"
_APK_CHECK_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# 配置档声明的 Android 包名：第一行是 identity.android_app_id（该档身份的唯一读出点），其余是该档 android 段的全部包名。
# 两个来源对不上（identity 里的包名不在 android 段里）也直接失败：身份有两处写法就会漂。
profile_android_app_ids() {
  python3 -I - "${_APK_CHECK_REPO}/profiles/out/${1:-open}.json" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.is_file():
    sys.exit("没有配置档产物 " + str(p) + "：先跑 profiles/compile.py --profile " + p.stem)
doc = json.loads(p.read_text(encoding="utf-8"))
want = (doc.get("identity") or {}).get("android_app_id")
if not want or str(want).startswith("@inject:"):
    sys.exit(p.name + "：identity.android_app_id 缺失或未补全（" + str(want) + "）")
declared = sorted({v["app_id"] for v in (doc.get("android") or {}).values()
                   if isinstance(v, dict) and isinstance(v.get("app_id"), str)
                   and v["app_id"] and not v["app_id"].startswith("@inject:")})
if want not in declared:
    sys.exit(p.name + "：identity.android_app_id " + str(want) + " 不在 android 段的包名里（" + ", ".join(declared) + "）：身份有两处写法")
print(want)
print("\n".join(declared))
PY
}

# 签名事实只有一处：proto/android_signing.json 的 sha256_cert_fingerprints（ops/ci/gen_site_assets.py 也从它生成两份 assetlinks.json）。
# 这里把它读成可比的形式（小写、去冒号）：只凭实包证书认签名，不从证书名称或 keystore 文件名推断。
norm_cert() { tr -d ':' <<<"${1:-}" | tr 'A-F' 'a-f'; }

profile_cert_fingerprints() {
  python3 -I - "${_APK_CHECK_REPO}/proto/android_signing.json" "${1:-sha256_cert_fingerprints}" <<'PY'
import json, re, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.is_file():
    sys.exit("没有签名事实文件 " + str(p) + "：换签名 / 换机器时要先有它（ops/ci/gen_site_assets.py 也读这份）")
doc = json.loads(p.read_text(encoding="utf-8"))
fps = doc.get(sys.argv[2]) or []
if (doc.get("schema") != 1 or not isinstance(fps, list) or len(fps) != 1
        or not isinstance(fps[0], str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){31}[0-9a-fA-F]{2}|[0-9a-fA-F]{64}", fps[0])):
    sys.exit(p.name + "：需要 schema 1 和唯一的发布证书 SHA-256")
print(fps[0].lower().replace(":", ""))
PY
}

# 证书指纹必须在 proto/android_signing.json 里：apk_signing_cert_allowed <SHA-256 指纹> [是什么]；不在就打印两边、返回 1
apk_signing_cert_allowed() {
  local cert allow
  cert="$(norm_cert "${1:-}")"
  [[ -n "${cert}" ]] || { echo "没有证书指纹可比（${2:-}）：apksigner / keytool 没给出 SHA-256" >&2; return 1; }
  allow="$(profile_cert_fingerprints)" || return 1
  [[ "${cert}" == "${allow}" ]] && return 0
  {
    echo "签名证书不在 proto/android_signing.json 里：${2:-这个包} 的 SHA-256 = ${cert}"
    echo "proto/android_signing.json 登记的是："
    sed 's/^/  /' <<<"${allow}"
    echo "请核对签名材料。变更发布证书还需验证旧版覆盖升级和 App Links"
  } >&2
  return 1
}

apk_verify_lineage() {
  local old
  old="$(profile_cert_fingerprints previous_sha256_cert_fingerprints)" || return 1
  "${JAVA_HOME}/bin/java" -cp "${APK_BUILD_TOOLS}/lib/apksigner.jar" \
    "${_APK_CHECK_REPO}/ops/VerifyApkLineage.java" "$1" "${_APK_CHECK_REPO}/proto/android_signing.lineage" "$old" "$2"
}

# 构建、装包和发布都对成品执行相同检查。签名证书的 Subject 不能识别私钥。
apk_release_cert() {
  local apk="$1" badging="$2" sig cert
  if grep -qE '^application-debuggable([[:space:]]|$)' <<<"${badging}"; then
    echo "拒绝可调试 APK：${apk}" >&2; return 1
  fi
  if ! sig="$("${APKSIGNER}" verify --verbose --print-certs "${apk}" 2>&1)"; then
    echo "apksigner verify 失败：${apk}" >&2; head -5 <<<"${sig}" >&2; return 1
  fi
  if ! grep -qE '^Verified using v3 scheme.*: true$' <<<"${sig}" ||
     grep -qE '^Verified using v(1|2|3[.]1) scheme.*: true$' <<<"${sig}" ||
     [[ "$(grep '^Number of signers:' <<<"${sig}")" != 'Number of signers: 1' ]] ||
     [[ "$(grep -cE '^Signer #[0-9]+ certificate SHA-256 digest:' <<<"${sig}")" != 1 ]]; then
    echo "APK 必须为单一 v3 轮换签名：${apk}" >&2; return 1
  fi
  cert="$(sed -n 's/^Signer #1 certificate SHA-256 digest: //p' <<<"${sig}")"
  apk_signing_cert_allowed "${cert}" "${apk##*/}" || return 1
  apk_verify_lineage "${apk}" "$(norm_cert "${cert}")" || return 1
  norm_cert "${cert}"
}

apk_check() {
  local apk="$1" want_pkg="${2:-}" want_code="${3:-}" profile="${4:-open}" out pkg code declared cert
  [[ -s "${apk}" ]] || { echo "APK 不存在或为空：${apk}" >&2; return 1; }
  if ! out="$("${AAPT2}" dump badging "${apk}" 2>&1)"; then
    echo "aapt2 解析失败：${apk}" >&2; echo "${out}" | head -5 >&2; return 1
  fi
  pkg="$(sed -n "s/^package: name='\([^']*\)'.*/\1/p" <<<"${out}" | head -1)"
  code="$(sed -n "s/^package: .*versionCode='\([^']*\)'.*/\1/p" <<<"${out}" | head -1)"
  [[ -n "${pkg}" && -n "${code}" ]] || { echo "aapt2 未解析出 package/versionCode：${apk}" >&2; echo "${out}" | head -3 >&2; return 1; }
  declared="$(profile_android_app_ids "${profile}")" || return 1
  grep -qxF -- "${pkg}" <<<"${declared}" || {
    echo "APK 包名 ${pkg} 不是配置档 ${profile} 声明的包名（$(tail -n +2 <<<"${declared}" | tr '\n' ' ' | sed 's/ *$//')）：${apk}" >&2
    return 1
  }
  [[ -z "${want_pkg}" || "${pkg}" == "${want_pkg}" ]] || { echo "包名 ${pkg} ≠ 期望 ${want_pkg}：${apk}" >&2; return 1; }
  [[ -z "${want_code}" || "${code}" == "${want_code}" ]] || { echo "versionCode ${code} ≠ 期望 ${want_code}：${apk}" >&2; return 1; }
  cert="$(apk_release_cert "${apk}" "${out}")" || return 1
  if ! out="$(unzip -tq "${apk}" 2>&1)"; then
    echo "unzip -t 失败（zip 损坏）：${apk}" >&2; echo "${out}" | head -5 >&2; return 1
  fi
  echo "# APK OK ${apk##*/}: package=${pkg}（档 ${profile} 声明） versionCode=${code} cert=$(norm_cert "${cert}")（已在 proto/android_signing.json 里核对） size=$(wc -c < "${apk}" | tr -d ' ')"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -uo pipefail
  [[ $# -ge 1 ]] || { echo "用法：$0 <apk> [期望包名] [期望 versionCode] [档]" >&2; exit 2; }
  apk_check "$@" || exit 1
fi
