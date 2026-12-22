#!/bin/bash
# 构建变体（配置档：zh / en 取 open 档，gov 取 internal 档，@inject 用 profiles/testdata/overlay 的假值补全）的隔离测试：治理版与正式版（zh / en）的 bundle id、App 名、数据目录、launchd label、本机核端口、URL scheme、OTA 渠道、钥匙串 service 两两不交叉；
# build_app.sh 读到的参数和表一致；AppVariant（Variant.swift）默认是正式版的值、治理版不碰旧 HA 本地核（~/.pam-core、18810）；install_core.py 按 label / 端口渲染服务；
# 同一份档里 Android / Windows 的治理版也与各自正式版不交叉（Android：scripts/test_variants.sh；Windows：windows/test/variant.test.mjs）。
# 跑法：bash macos/scripts/test_variant.sh；需要 python3 和 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-variant.XXXXXX（私有目录，跑完自动删）。不启动 App、不碰钥匙串和 launchd。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-variant.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
rm -rf "$OUT"; mkdir -p "$OUT"
PROFILES="$OUT/profiles"
python3 ../profiles/compile.py --profile open --out "$PROFILES" --quiet
FAMILIAR_OVERLAY_DIR="$(cd .. && pwd)/profiles/testdata/overlay" python3 ../profiles/compile.py --profile internal --out "$PROFILES" --quiet
# 合并成一份 {mac,android,windows → 变体 → 字段}（zh/en/cn/global 取 open，gov 取 internal）；version_* 取 internal
JSON="$OUT/merged.json"
python3 -I - "$PROFILES/open.json" "$PROFILES/internal.json" "$JSON" <<'PY'
import json, sys
o, i = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
m = {p: {**o.get(p, {}), **i.get(p, {})} for p in ('mac', 'android', 'windows')}
m['version_suffix'], m['version_base'] = i.get('version_suffix', {}), i.get('version_base', {})
json.dump(m, open(sys.argv[3], 'w'))
PY
# 取某变体在对应档里的字段（gov 在 internal 档，其余在 open 档）
vf() { local j=open; [ "$1" = gov ] && j=internal; FAMILIAR_PROFILE_JSON="$PROFILES/$j.json" variant_field "$@"; }

python3 -I - "$JSON" <<'PY'
import json, sys
t = json.load(open(sys.argv[1]))
fails = []
def apart(platform, gov, others, keys):
    for o in others:
        for k in keys:
            if t[platform][gov][k] == t[platform][o][k]:
                fails.append(f"{platform}: {gov}.{k} 与 {o} 相同：{t[platform][gov][k]}")
apart('mac', 'gov', ['zh', 'en'], ['app_name', 'bundle_id', 'data_dir', 'launchd_label', 'port', 'url_scheme', 'ota_channel', 'support_dir'])
apart('android', 'gov', ['cn', 'global'], ['app_id', 'label', 'url_scheme', 'ota_channel'])
apart('windows', 'gov', ['zh', 'en'], ['product_name', 'exe_name', 'app_id', 'nsis_guid', 'installer', 'data_dir', 'port', 'url_scheme', 'updater_dir', 'ota_channel'])
used = {18810, 18811, 18820}
govports = [t['mac']['gov']['port'], t['windows']['gov']['port']]
if used & set(govports) or len(set(govports)) != 2: fails.append(f"治理版端口 {govports} 与 18810/18811/18820 冲突或两端相同")
for p in govports:
    if not 1024 < p < 65536: fails.append(f"端口 {p} 不合法")
if t['mac']['gov']['bundle_id'] in (t['mac']['zh']['bundle_id'] + '.', ''): fails.append('bundle id 不对')
if not t['android']['gov']['app_id'].startswith(t['android']['base_app_id'] + '.') or t['android']['gov']['app_id'] in (t['android']['cn']['app_id'], t['android']['global']['app_id']): fails.append('Android 包名不对')
if t['mac']['zh']['bundle_id'] != 'dev.yoli.pam.mac' or t['mac']['zh']['port'] != 18820 or t['mac']['zh']['data_dir'] != '.pam-solo' or t['mac']['zh']['launchd_label'] != 'uk.yoliyoli.pam-solo':
    fails.append('正式版（zh）的参数被改了')
sfx = t.get('version_suffix', {})
if set(sfx) != {'gov'} or not sfx['gov'].startswith('-gov.'): fails.append(f'version_suffix 只许治理版有（-gov.N）：{sfx}')
for p in ('mac', 'windows'):
    if t[p]['gov'].get('engine_autosetup') is not False or t[p]['gov'].get('relay_auto') is not False: fails.append(f'{p}: 治理版要把引擎自动发现和中继自动登记写成 false')
    for o in ('zh', 'en'):
        if 'engine_autosetup' in t[p][o] or 'relay_auto' in t[p][o]: fails.append(f'{p}: 正式版 {o} 不能带 Core 开关')
print('\n'.join('FAIL ' + f for f in fails) or 'ok   两两不交叉（表）')
sys.exit(1 if fails else 0)
PY

# 治理版版本串：后缀只加在 gov；build_app.sh 取自同一份表；plist 的显示版本与 build 号比较互不相干
VV() { python3 -I ../scripts/lib/variant_version.py "$@"; }
SFX="$(FAMILIAR_PROFILE=internal VV --suffix gov)"
case "$SFX" in -gov.[0-9]*) ;; *) echo "FAIL 治理版后缀 $SFX"; exit 1 ;; esac
[ "$(FAMILIAR_PROFILE=internal VV gov 0.3.9.85)" = "0.3.9.85${SFX}" ] || { echo "FAIL 治理版显示版本"; exit 1; }
[ "$(FAMILIAR_PROFILE=internal VV gov)" = "$(FAMILIAR_PROFILE=internal VV --base gov)${SFX}" ] || { echo "FAIL 治理版默认显示版本"; exit 1; }
for v in zh en; do
  [ -z "$(VV --suffix "$v")" ] || { echo "FAIL 正式版 $v 不该有后缀"; exit 1; }
  [ "$(VV "$v" 0.3.9.85)" = "0.3.9.85" ] || { echo "FAIL 正式版 $v 显示版本变了"; exit 1; }
done
grep -q -- '--base "$VARIANT"' scripts/build_app.sh || { echo "FAIL build_app.sh 没取变体基础版本"; exit 1; }
grep -q -- '--suffix "$VARIANT"' scripts/build_app.sh || { echo "FAIL build_app.sh 没取变体后缀"; exit 1; }
echo "ok   治理版版本串（表 / 脚本）"

# build_app.sh 读到的参数和表一致；未知变体报错
source scripts/build_app.sh
for v in zh en gov; do
  for f in app_name bundle_id locale data_dir launchd_label port url_scheme ota_channel support_dir; do
    want="$(python3 -I -c "import json,sys;print(json.load(open(sys.argv[1]))['mac'][sys.argv[2]][sys.argv[3]])" "$JSON" "$v" "$f")"
    got="$(vf "$v" "$f")"
    [ "$got" = "$want" ] || { echo "FAIL build_app.sh ${v}.${f}：${got} ≠ ${want}"; exit 1; }
  done
done
[ "$(vf gov app_name)" = "Familiar 治理版" ] || { echo "FAIL 治理版 App 名"; exit 1; }
if vf nope app_name >/dev/null 2>&1; then echo "FAIL 未知变体应报错"; exit 1; fi
[ "$(FAMILIAR_PROFILE_JSON="$PROFILES/internal.json" variant_switches gov)" = "$(printf 'engine_autosetup=false\nrelay_auto=false')" ] || { echo "FAIL 治理版开关输出"; exit 1; }
for v in zh en; do [ -z "$(FAMILIAR_PROFILE_JSON="$PROFILES/open.json" variant_switches "$v")" ] || { echo "FAIL 正式版 $v 不能有开关输出"; exit 1; }; done
echo "ok   build_app.sh 与表一致"

cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
func info(_ v: String) -> [String: Any] {
    let a = CommandLine.arguments
    func f(_ i: Int) -> String { a[a.firstIndex(of: v)! + i] }
    return ["PamSoloLabel": f(1), "PamSoloHome": f(2), "PamSoloPort": f(3), "PamOtaChannel": f(4), "PamSupportDir": f(5)]
}
let orig = AppVariant(info: nil), zh = AppVariant(info: info("zh")), en = AppVariant(info: info("en")), gov = AppVariant(info: info("gov"))
eq(orig.soloLabel, "uk.yoliyoli.pam-solo", "没有 Pam* 键 = 正式版 label"); eq(orig.soloHome, ".pam-solo", "正式版数据目录"); eq(orig.soloPort, 18820, "正式版端口")
eq(orig.otaChannel, "zh", "正式版渠道"); eq(orig.supportDir, "Familiar", "正式版 Application Support"); eq(orig.tmpSuffix, "", "正式版临时目录不加后缀")
// 一台设备一台 Core（docs/design/one-core-per-user.md A4）：回退地址就是本机核 18820，旧 HA 本地核的 18810 不再当兜底
// （Variant.swift 的 coreFallbackURL = soloURL）。这是 2026-12 的语义，断言以前停在 18810。
eq(orig.coreFallbackURL, "http://127.0.0.1:18820", "正式版回退地址就是本机核"); eq(orig.usesLegacyCore, true, "正式版还认得旧本地核（退休 / 数据清理用）")
eq(AppVariant(info: ["PamLocale": "en"]).otaChannel, "en", "en 包没写 PamOtaChannel 时按语言")
eq(zh, orig, "表里 zh = 默认值"); eq(en.otaChannel, "en", "en 渠道")
eq(gov.soloLabel, "org.example.pam-gov", "治理版 label"); eq(gov.soloHome, ".pam-gov", "治理版数据目录"); eq(gov.soloPort, 18860, "治理版端口")
eq(gov.otaChannel, "gov", "治理版渠道"); eq(gov.tmpSuffix, "-FamiliarGov", "治理版临时目录后缀"); eq(gov.usesLegacyCore, false, "治理版不碰旧 HA 本地核")
eq(gov.coreFallbackURL, "http://127.0.0.1:18860", "治理版回退地址是自己的本机核，不是 18810")
for (o, name) in [(orig, "orig"), (en, "en")] {
    eq(gov.soloLabel != o.soloLabel && gov.soloHome != o.soloHome && gov.soloPort != o.soloPort && gov.otaChannel != o.otaChannel && gov.supportDir != o.supportDir, true, "治理版与 \(name) 的 label / 目录 / 端口 / 渠道 / 支持目录互不相同")
}
let home = URL(fileURLWithPath: "/tmp/pam-test-home")
let govSvc = LocalCoreService.all(home: home, variant: gov), origSvc = LocalCoreService.all(home: home, variant: orig)
eq(govSvc.map(\.label), ["org.example.pam-gov"], "治理版只管自己的服务（退休、停止都不会碰 org.example.pam-solo / pam-core）")
eq(govSvc.map(\.port), [18860], "治理版只看 18860"); eq(govSvc.map { $0.dataDir.path }, ["/tmp/pam-test-home/.pam-gov"], "治理版只动 ~/.pam-gov")
eq(govSvc[0].plist(home: home).path, "/tmp/pam-test-home/Library/LaunchAgents/org.example.pam-gov.plist", "治理版 plist")
eq(origSvc.map(\.label), ["uk.yoliyoli.pam-solo", "uk.yoliyoli.pam-core"], "正式版的服务清单不变")  // 旧 HA 本地核 label 是下游真实标识（LocalBinding.swift 未随上游占位），其余取上游
for g in govSvc { for o in origSvc { eq(g.label == o.label || g.port == o.port || g.dataDir == o.dataDir || g.plist(home: home) == o.plist(home: home), false, "治理版与正式版服务 \(o.label) 不交叉") } }
// 钥匙串 service（按 bundle id 派生）：治理版是全新的名字，不会读写正式版 / 英文版已有的条目
let ids = ["dev.yoli.pam.mac", "dev.yoli.pam.mac.global", "dev.yoli.pam.mac.gov"]
for base in ["dev.yoli.pam.refresh_token", "dev.yoli.pam.vault"] {
    let s = ids.map { FirstRun.keychainService(base, bundleID: $0) }
    eq(Set(s).count, 3, "\(base) 三个包的钥匙串 service 互不相同")
    eq(s[0], base, "正式版沿用旧名"); eq(s[2], base + ".dev.yoli.pam.mac.gov", "治理版 service")
}
print(fails == 0 ? "ok   Variant.swift" : "Variant.swift 有 \(fails) 处失败")
exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -swift-version 5 -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/t" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/Variant.swift Sources/PamMac/LocalBinding.swift Sources/PamMac/FirstRun.swift) "$OUT/main.swift"
args=()
for v in zh en gov; do
  args+=("$v")
  for f in launchd_label data_dir port ota_channel support_dir; do args+=("$(vf "$v" "$f")"); done
done
"$OUT/t" "${args[@]}"

# install_core.py：治理版按 label / 端口 / 数据目录渲染自己的服务，不碰正式版 label（install_core.py 里是下游真实标识）
python3 -I - scripts/install_core.py "$(vf gov launchd_label)" "$(vf gov port)" <<'PY'
import importlib.util, sys, tempfile, pathlib
spec = importlib.util.spec_from_file_location('install_core', sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
label, port = sys.argv[2], int(sys.argv[3])
rt = pathlib.Path(tempfile.mkdtemp()); home = pathlib.Path(tempfile.mkdtemp())
orig = m.service_plist(rt, home / '.pam-solo')
gov = m.service_plist(rt, home / '.pam-gov', label=label, port=port)
fails = []
if orig['Label'] != 'uk.yoliyoli.pam-solo' or orig['EnvironmentVariables']['PAM_PORT'] != '18820': fails.append('默认参数应是正式版')
if gov['Label'] != label or gov['EnvironmentVariables']['PAM_PORT'] != str(port) or gov['EnvironmentVariables']['PAM_CORE_LABEL'] != label: fails.append('治理版服务参数没生效')
if gov['EnvironmentVariables']['PAM_HOME'] == orig['EnvironmentVariables']['PAM_HOME'] or gov['StandardOutPath'] == orig['StandardOutPath']: fails.append('数据目录 / 日志交叉')
if m.owned_service(orig, home / '.pam-solo', label): fails.append('治理版把正式版的服务当成自己的')
if not m.owned_service(gov, home / '.pam-gov', label) or m.owned_service(gov, home / '.pam-gov'): fails.append('owned_service 的 label 判断不对')
plan = m.install(rt, home / '.pam-gov', home, standalone=True, label=label, port=port)
if plan['label'] != label or not plan['plist'].endswith(f'LaunchAgents/{label}.plist') or plan['port'] != port: fails.append('dry-run 计划不对')
print('\n'.join('FAIL ' + f for f in fails) or 'ok   install_core.py')
sys.exit(1 if fails else 0)
PY
echo "全部通过"
