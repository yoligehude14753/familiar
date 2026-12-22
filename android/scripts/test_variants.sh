#!/bin/bash
# Android 渠道 / 变体（配置档的 android 段：cn / global 取 open 档，gov 取 internal 档，其 @inject 用 profiles/testdata/overlay 的假值补全）的静态核对，不跑 gradle：cn / global / gov 三个包的包名、桌面名、深链 scheme、OTA 渠道两两不交叉（gov 与另两者），
# build.gradle.kts 真的从这份档取 gov / global 的参数、清单里所有 provider authority 都跟着 ${applicationId}、没有自定义权限 / sharedUserId / 固定进程名（否则同装会冲突）。
# 跑法：bash android/scripts/test_variants.sh（只需 python3）。
set -euo pipefail
cd "$(dirname "$0")/.."
TMP="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-variants.XXXXXX")"; trap 'rm -rf "$TMP"' EXIT
python3 ../profiles/compile.py --profile open --out "$TMP" --quiet
FAMILIAR_OVERLAY_DIR="$(cd .. && pwd)/profiles/testdata/overlay" python3 ../profiles/compile.py --profile internal --out "$TMP" --quiet
python3 -I - "$TMP/open.json" "$TMP/internal.json" <<'PY'
import json, re, sys, pathlib
_open, _internal = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
t = {**{k: v for k, v in _open['android'].items() if isinstance(v, dict)}, **{k: v for k, v in _internal['android'].items() if isinstance(v, dict)}}
base_open, base_internal = _open['android']['base_app_id'], _internal['android']['base_app_id']
app = pathlib.Path('app'); src = app / 'src'
gradle = (app / 'build.gradle.kts').read_text()
manifest = (src / 'main/AndroidManifest.xml').read_text()
fails = []
def need(cond, msg):
    if not cond: fails.append(msg)

for o in ('cn', 'global'):
    for k in ('app_id', 'label', 'url_scheme', 'ota_channel'):
        need(t['gov'][k] != t[o][k], f'gov.{k} 与 {o} 相同：{t["gov"][k]}')
need(t['gov']['site_host'] and t['gov']['site_host'] != t['cn']['site_host'], 'gov 的 https 分享域名应是占位（不抢 cn 的 App Link）')
need('applicationId = pamAndroidBaseId' in gradle and t['cn']['app_id'] == base_open, 'cn 包名应是档的 base_app_id')
need(re.search(r'create\("global"\)[\s\S]*?applicationIdSuffix = pamChSuffix\("global"\)', gradle) and t['global']['app_id'] == base_open + '.global', 'global 包名应是 base_app_id + .global')
gov = re.search(r'create\("gov"\) \{([\s\S]*?)\n        \}', gradle)
need(gov is not None, 'build.gradle.kts 没有 gov 渠道')
if gov:
    b = gov.group(1)
    need('dimension = "channel"' in b, 'gov 不在 channel 维度里')
    need('applicationIdSuffix = pamChSuffix("gov")' in b, 'gov 包名后缀没取自档')
    for key, field in (('urlScheme', 'url_scheme'), ('siteHost', 'site_host')):
        need(f'manifestPlaceholders["{key}"] = v["{field}"]' in b, f'gov 的 {key} 没取自档')
    need('OTA_CHANNEL' in b and 'v["ota_channel"]' in b, 'gov 的 OTA_CHANNEL 没取自档')
for f in ('cn', 'global', 'gov'):
    need(f'pamChField("{f}", "url_scheme"' in gradle or (f == 'gov' and 'v["url_scheme"]' in gradle), f'{f} 的 urlScheme / BuildConfig.URL_SCHEME 没取自档（不许硬编码）')
need(gradle.count('"URL_SCHEME"') == 3, 'BuildConfig.URL_SCHEME 应在 cn（默认）/ global / gov 各注入一次')
need('manifestPlaceholders["urlScheme"] = "' not in gradle, 'manifestPlaceholders urlScheme 不许写死字面量')
need('${urlScheme}' in manifest and 'android:scheme="familiar' not in manifest, '清单 intent-filter 的 scheme 必须是 ${urlScheme}')
need('profiles/compile.py' in gradle and 'pamCh("gov")' in gradle, '没有读配置档')
need(t['gov']['app_id'].removeprefix(base_internal) == '.gov', 'gov 后缀应是 .gov')
suffix = _internal.get('version_suffix', {})
need(set(suffix) == {'gov'} and suffix['gov'].startswith('-gov.'), f'version_suffix 只许 gov 有：{suffix}')
need('versionName = "$govBase${pamVersionSuffix["gov"] ?: ""}+$pamBuild"' in (gov.group(1) if gov else ''), 'gov 的 versionName 没带档里的基础版本和后缀')
need('pamVersionBase["gov"]' in (gov.group(1) if gov else ''), 'gov 没给显示版本时没落到档里的 version_base（会变成 dev-gov.N）')
need('versionName = "$pamVersion+$pamBuild"' in gradle, 'cn / global 的 versionName 应保持 显示版本+build')
need('pamChField("global", "ota_channel"' in gradle, 'global 的 OTA_CHANNEL 没取自档')
need('pamChField("cn", "ota_channel", "cn")' in gradle and t['cn']['ota_channel'] == 'cn', 'cn 的 OTA_CHANNEL 应是 cn（取自档）')
need('BuildConfig.OTA_CHANNEL' in (src / 'main/java/dev/yoli/pam/ota/Updater.kt').read_text(), 'Updater 没用 BuildConfig.OTA_CHANNEL')

need('pamCh(name)["label"]?.let { resValue("string", "app_name", it) }' in gradle, '桌面名须由每个发行档的 label 生成')
need(not any('name="app_name"' in f.read_text() for f in src.glob('*/res/values*/strings.xml')), '渠道资源不能覆盖发行档名')
need('android:label="@string/app_name"' in manifest, '清单桌面名应来自 app_name')

schemes = re.findall(r'android:scheme="([^"]+)"', manifest)
need('${urlScheme}' in schemes and 'familiar' not in schemes, '深链 scheme 应走 ${urlScheme} 占位，不写死 familiar')
need('android:host="${siteHost}"' in manifest, 'https 分享域名应走 ${siteHost}')
auth = re.findall(r'android:authorities="([^"]+)"', manifest)
need(auth and all(a.startswith('${applicationId}.') for a in auth), f'provider authority 必须跟 applicationId：{auth}')
need('<permission' not in manifest, '清单里有自定义权限：同装会 INSTALL_FAILED_DUPLICATE_PERMISSION')
need('sharedUserId' not in manifest and not re.search(r'android:process="[^":]*\.[^"]*"', manifest), '清单里有 sharedUserId 或固定进程名')
need(all(not (src / d / 'AndroidManifest.xml').exists() for d in ('gov', 'global')), '渠道目录不该另有清单')
print('\n'.join('FAIL ' + f for f in fails) or 'ok   Android 变体隔离（静态）')
sys.exit(1 if fails else 0)
PY
