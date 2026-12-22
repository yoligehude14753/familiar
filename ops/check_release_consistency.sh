#!/usr/bin/env bash
# 用途：发版前的**硬门禁**（不是日志规则）：三条断言任一不成立就 exit 1，把「装上去就出事」的包挡在上传之前。
#   ① macOS 包内 Info.plist 的 CFBundleVersion **必须等于** ota-manifest 里同一渠道的 build
#      —— 杜绝 A2：清单 build=486228 而包内 486225，客户端每次启动都判「有新版本」，下载、安装、又是同一个包，永久升级循环。
#         （不是「大于 / 小于」，是必须相等：清单比包新就无限循环，比包旧就永远不升级，两种都是事故。）
#   ② Release APK 必须不可调试，具有有效 v3 轮换证明，唯一签名者与发布指纹匹配。
#   ③ SHA256SUMS 逐项匹配（一个文件一行 sha256，逐行核；缺文件、对不上、空清单都算失败）。
# 用法：ops/check_release_consistency.sh [--dist DIR] [--manifest FILE] [--sums FILE]
#                                      [--mac-zip FILE]... [--mac-key KEY] [--apk FILE]... [--apk-key KEY]
#                                      [--skip-macos] [--skip-android] [--skip-sums]
#   不带参数 = DIST=${PAM_DIST:-<repo>/build/ota}，清单 DIST/ota-manifest.json，校验和 DIST/SHA256SUMS，
#   包按清单里的 file 在 DIST 下找。清单里一条 macOS / Android 都没有时**不静默放行**：要么补包，
#   要么显式 --skip-macos / --skip-android（写清楚这次不发那个平台）。
#   环境变量：PAM_DIST/DIST、MANIFEST、SUMS、APKSIGNER、APK_BUILD_TOOLS、JAVA_HOME、AAPT2 可覆盖工具与路径。
# 退出码：0 全过；1 有断言不成立；2 用法错误或该查的文件找不到（找不到就明说，不猜）。
# 需要：python3（读 JSON + 解 zip 里的 plist；plistlib 连二进制 plist 也读，Linux CI 不需要 plutil）；
#      Android build-tools（aapt2、apksigner）和 sha256sum 或 shasum（macOS）。
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="${PAM_DIST:-${DIST:-${REPO}/build/ota}}"
MANIFEST="${MANIFEST:-}"
SUMS="${SUMS:-}"
SKIP_MACOS=0; SKIP_ANDROID=0; SKIP_SUMS=0
MAC_ZIPS=(); APK_FILES=(); MAC_KEY=""; APK_KEY=""
OK_MACOS=0; OK_ANDROID=0; OK_SUMS=0
export JAVA_HOME="${JAVA_HOME:-/Applications/Android Studio.app/Contents/jbr/Contents/Home}"
[[ -d "${JAVA_HOME}/bin" ]] && export PATH="${JAVA_HOME}/bin:${PATH}"

die() { echo "✗ $1" >&2; exit "${2:-1}"; }
usage() { sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dist) DIST="${2:?--dist 要一个目录}"; shift 2 ;;
    --dist=*) DIST="${1#--dist=}"; shift ;;
    --manifest) MANIFEST="${2:?--manifest 要一个文件}"; shift 2 ;;
    --manifest=*) MANIFEST="${1#--manifest=}"; shift ;;
    --sums) SUMS="${2:?--sums 要一个文件}"; shift 2 ;;
    --sums=*) SUMS="${1#--sums=}"; shift ;;
    --mac-zip) MAC_ZIPS+=("${2:?--mac-zip 要一个文件}"); shift 2 ;;
    --mac-zip=*) MAC_ZIPS+=("${1#--mac-zip=}"); shift ;;
    --mac-key) MAC_KEY="${2:?--mac-key 要清单里的键}"; shift 2 ;;
    --mac-key=*) MAC_KEY="${1#--mac-key=}"; shift ;;
    --apk) APK_FILES+=("${2:?--apk 要一个文件}"); shift 2 ;;
    --apk=*) APK_FILES+=("${1#--apk=}"); shift ;;
    --apk-key) APK_KEY="${2:?--apk-key 要清单里的键}"; shift 2 ;;
    --apk-key=*) APK_KEY="${1#--apk-key=}"; shift ;;
    --skip-macos) SKIP_MACOS=1; shift ;;
    --skip-android) SKIP_ANDROID=1; shift ;;
    --skip-sums) SKIP_SUMS=1; shift ;;
    -h|--help) usage ;;
    *) die "不认识的参数：$1（用法：$0 [--dist DIR] [--manifest FILE] [--sums FILE] [--mac-zip FILE]... [--apk FILE]... [--skip-macos|--skip-android|--skip-sums]）" 2 ;;
  esac
done

DIST="$(cd "${DIST}" 2>/dev/null && pwd)" || die "DIST 目录不存在或进不去：${DIST}（用 --dist 指到放包与 ota-manifest.json 的目录）" 2
MANIFEST="${MANIFEST:-${DIST}/ota-manifest.json}"
SUMS="${SUMS:-${DIST}/SHA256SUMS}"
command -v python3 >/dev/null 2>&1 || die "没有 python3：读清单 / 解 Info.plist 都要它" 2
[[ -f "${MANIFEST}" ]] || die "找不到 OTA 清单：${MANIFEST}（--manifest 指一份；清单是 build 号的唯一真源）" 2

ROWS="$(mktemp "${TMPDIR:-/tmp}/w11-manifest-rows.XXXXXX")" || die "mktemp 失败" 2
cleanup() { rm -f "${ROWS}"; }
trap cleanup EXIT

# ── 清单条目：键<TAB>build<TAB>file（只取含 file 的条目；file 里的空格靠 TAB 保留） ──────────
manifest_rows() {
  python3 -I - "${MANIFEST}" > "${ROWS}" <<'PY'
import json, sys
try:
    doc = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError) as e:
    sys.exit(f"读不了清单 {sys.argv[1]}：{e}")
if not isinstance(doc, dict):
    sys.exit(f"{sys.argv[1]} 不是 JSON 对象（OTA 清单形如 {{\"macos-zh\": {{\"build\": …, \"file\": …}}}}）")
for key, ent in doc.items():
    if isinstance(ent, dict) and ent.get("file"):
        print(f"{key}\t{ent.get('build', '')}\t{ent['file']}")
PY
}
manifest_rows || die "读清单失败：${MANIFEST}（上面是 python3 给的原因）" 2

# ── 读 zip 里 *.app/Contents/Info.plist 的 CFBundleVersion（plistlib 连二进制 plist 也读，Linux CI 不需要 plutil） ──
plist_build() {
  python3 -I - "$1" <<'PY'
import plistlib, sys, zipfile
p = sys.argv[1]
try:
    z = zipfile.ZipFile(p)
except (OSError, zipfile.BadZipFile) as e:
    sys.exit(f"打不开 {p}：{e}")
apps = [n for n in z.namelist() if n.endswith("Contents/Info.plist") and n.split("Contents/Info.plist")[0].endswith(".app/")]
if not apps:
    sys.exit(f"{p} 里找不到 *.app/Contents/Info.plist（这不是 macOS 包的结构）")
if len(apps) > 1:
    sys.exit(f"{p} 里有 {len(apps)} 个 .app 的 Info.plist：{'、'.join(apps)}（分不清哪个是主包）")
try:
    doc = plistlib.loads(z.read(apps[0]))
except Exception as e:  # noqa: BLE001  plist 坏法很多，统一报「解不开」
    sys.exit(f"解不开 {p} 里的 {apps[0]}：{e}")
val = doc.get("CFBundleVersion")
if val is None:
    sys.exit(f"{p} 的 Info.plist 没有 CFBundleVersion（客户端拿什么跟清单比新旧？）")
print(str(val).strip())
PY
}

# ── build 号比较：必须是整数且相等（"486228" 与 486228 都接受；缺了或不是数字直接失败） ──
builds_equal() {
  python3 -I - "$1" "$2" <<'PY'
import sys
def num(v):
    try:
        return int(str(v).strip())
    except ValueError:
        return None
w, h = num(sys.argv[1]), num(sys.argv[2])
sys.exit(0 if (w is not None and h is not None and w == h) else 1)
PY
}

check_apk_cert() {
  local apk="$1" key="$2" out cert
  [[ -s "${apk}" ]] || die "断言② ${key}：找不到 APK ${apk}"
  out="$("${AAPT2}" dump badging "${apk}")" || die "断言② ${key}：aapt2 解析失败"
  [[ "${out}" == *"package: name='"* ]] || die "断言② ${key}：无法读取 APK 包名"
  cert="$(apk_release_cert "${apk}" "${out}")" || die "断言② ${key}：签名或构建类型不符合发布要求"
  echo "${apk##*/} cert=${cert}"
}

# ══════════════════════════ 断言①：macOS 包内 build == 清单 build ══════════════════════════
assert_macos() {
  local key build file zip have want n=0
  if [[ ${#MAC_ZIPS[@]} -gt 0 ]]; then
    for zip in "${MAC_ZIPS[@]}"; do
      [[ -f "${zip}" ]] || die "断言① 找不到 macOS 包：${zip}"
      want=""
      while IFS=$'\t' read -r key build file; do
        [[ "${key}" == macos* || "${key}" == *macos* ]] || continue
        if [[ -n "${MAC_KEY}" && "${key}" == "${MAC_KEY}" ]] || [[ -z "${MAC_KEY}" && "$(basename "${zip}")" == "${file}" ]]; then want="${build}"; break; fi
        [[ -z "${want}" && -z "${MAC_KEY}" ]] && want="${build}"   # 只有一个 macos 条目时就是它
      done < "${ROWS}"
      [[ -n "${want}" ]] || die "断言① 分不清 $(basename "${zip}") 对应清单里哪个 macos 键：用 --mac-key 指定"
      have="$(plist_build "${zip}")" || die "断言① $(basename "${zip}")：${have}"
      builds_equal "${want}" "${have}" \
        || die "断言① $(basename "${zip}")：包内 CFBundleVersion=${have}，清单 build=${want}（必须相等：清单比包新 = 永久升级循环 A2，比包旧 = 永远收不到更新）"
      echo "  ① $(basename "${zip}")：CFBundleVersion=${have} == build=${want}"
      OK_MACOS=$((OK_MACOS + 1)); n=$((n + 1))
    done
    [[ ${n} -gt 0 ]] && return 0
  fi
  if ! grep -qE '^[^[:space:]]*macos' "${ROWS}"; then
    die "断言① 清单 ${MANIFEST} 里没有任何 macos-* 条目：这次不发 macOS 就显式加 --skip-macos，别让「没包可查」冒充「查过了」"
  fi
  while IFS=$'\t' read -r key build file; do
    [[ "${key}" == macos* || "${key}" == *macos* ]] || continue
    [[ -n "${file}" ]] || die "断言① 清单 ${key} 没有 file 字段"
    zip="${DIST}/${file}"
    [[ -f "${zip}" ]] || die "断言① 清单 ${key} 指向的 macOS 包不在：${zip}（dist=${DIST}）"
    have="$(plist_build "${zip}")" || die "断言① ${key}：${have}"
    builds_equal "${build}" "${have}" \
      || die "断言① ${key}：包内 CFBundleVersion=${have}，清单 build=${build}（必须相等：A2 就是这里 486228≠486225 漏过去的）"
    echo "  ① ${key}：CFBundleVersion=${have} == build=${build}"
    OK_MACOS=$((OK_MACOS + 1))
  done < "${ROWS}"
}

# ══════════════════════════ 断言②：APK 发布签名及构建类型 ══════════════════════════
assert_android() {
  source "${REPO}/ops/apk_check.sh" || die "无法加载 APK 校验脚本"
  local key build file apk
  if [[ ${#APK_FILES[@]} -gt 0 ]]; then
    for apk in "${APK_FILES[@]}"; do
      echo -n "  ② "
      check_apk_cert "${apk}" "${APK_KEY:-（--apk 显式指定）}"
      OK_ANDROID=$((OK_ANDROID + 1))
    done
    return 0
  fi
  if ! grep -qE '^android|\.apk' "${ROWS}"; then
    die "断言② 清单 ${MANIFEST} 里没有任何 apk 条目：这次不发 Android 就显式加 --skip-android"
  fi
  while IFS=$'\t' read -r key build file; do
    [[ "${key}" == android* || "${file}" == *.apk ]] || continue
    apk="${DIST}/${file}"
    [[ -f "${apk}" ]] || die "断言② 清单 ${key} 指向的 APK 不在：${apk}（dist=${DIST}）"
    echo -n "  ② "
    check_apk_cert "${apk}" "${key}"
    OK_ANDROID=$((OK_ANDROID + 1))
  done < "${ROWS}"
}

# ══════════════════════════ 断言③：SHA256SUMS 逐项匹配 ══════════════════════════
assert_sums() {
  local n out rc
  [[ -f "${SUMS}" ]] || die "断言③ 找不到校验和文件：${SUMS}（用 --sums 指到那份 SHA256SUMS；没有校验和就等于没验过完整性）"
  SUMS="$(cd "$(dirname "${SUMS}")" && pwd)/$(basename "${SUMS}")"
  n="$(grep -cvE '^[[:space:]]*(#|$)' "${SUMS}")" || true
  [[ "${n:-0}" -gt 0 ]] || die "断言③ ${SUMS} 里一条有效记录都没有（空清单不算通过）"
  if command -v sha256sum >/dev/null 2>&1; then
    out="$(cd "${DIST}" && sha256sum -c "${SUMS}" 2>&1)"; rc=$?
    TOOL=sha256sum
  elif command -v shasum >/dev/null 2>&1; then
    out="$(cd "${DIST}" && shasum -a 256 -c "${SUMS}" 2>&1)"; rc=$?
    TOOL="shasum -a 256"
  else
    out="$(python3 -I - "${SUMS}" "${DIST}" <<'PY'
import hashlib, sys
from pathlib import Path
sums, dist = Path(sys.argv[1]), Path(sys.argv[2])
bad = 0
for line in sums.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    want, _, name = line.partition("  ") if "  " in line else line.partition(" ")
    name = name.lstrip("*").strip()
    f = Path(name) if Path(name).is_absolute() else dist / name
    if not f.is_file():
        print(f"{name}: 缺文件"); bad += 1; continue
    got = hashlib.sha256(f.read_bytes()).hexdigest()
    if got != want.strip().lower():
        print(f"{name}: FAILED（{got}≠{want.strip()}）"); bad += 1
print(f"{sums}: {bad} 项不匹配" if bad else f"{sums}: 全部匹配")
sys.exit(1 if bad else 0)
PY
)"; rc=$?
    TOOL="python3 hashlib"
  fi
  if [[ ${rc} -ne 0 ]]; then
    grep -viE ': OK$' <<<"${out}" | grep -vE '^[[:space:]]*$' | head -12 >&2
    die "断言③ SHA256SUMS 有项对不上（${SUMS}，dist=${DIST}）：包和清单说的不是同一份"
  fi
  echo "  ③ ${n} 项逐项匹配（${TOOL} -c，cwd=${DIST}）"
  OK_SUMS=${n}
}

# ══════════════════════════ 跑 ══════════════════════════
echo "发版一致性硬门禁：dist=${DIST} manifest=${MANIFEST}"
if [[ ${SKIP_MACOS} -eq 1 ]]; then echo "断言① macOS CFBundleVersion == 清单 build：--skip-macos 跳过"
else echo "断言① macOS 包内 CFBundleVersion 必须等于清单 build"; assert_macos; fi
if [[ ${SKIP_ANDROID} -eq 1 ]]; then echo "断言② APK 发布签名：--skip-android 跳过"
else echo "断言② Release APK 不可调试且签名匹配发布指纹"; assert_android; fi
if [[ ${SKIP_SUMS} -eq 1 ]]; then echo "断言③ SHA256SUMS 逐项匹配：--skip-sums 跳过"
else echo "断言③ SHA256SUMS 逐项匹配"; assert_sums; fi

[[ ${SKIP_MACOS} -eq 1 || ${OK_MACOS} -gt 0 ]] || die "断言① 一个 macOS 包都没验（内部状态异常）"
[[ ${SKIP_ANDROID} -eq 1 || ${OK_ANDROID} -gt 0 ]] || die "断言② 一个 APK 都没验（内部状态异常）"
echo "✓ 发版一致性硬门禁全过：macOS ${OK_MACOS} 个、APK ${OK_ANDROID} 个、SHA256SUMS ${OK_SUMS} 项"
