#!/bin/bash
# 构建单语言版本：编译 PamMac → 组装 bundle（Info.plist、只拷一种 lproj 的文案、App 图标）→ 用 Developer ID 证书签名。
# 用法：[PAM_SIGN_IDENTITY=…] [PAM_GROUP=0|1] macos/scripts/build_app.sh [--profile open|official-cn|official-global|internal|parallel] [--locale zh|en | --variant zh|en|gov] [--group 0|1] [--seed <path>] [--public] [--bin-only] [--dry-run] [debug|release]
#   --profile：配置档（默认 open，即不带官方入口的公开构建；档说明见 profiles/schema.md）。官方档与 internal 的 @inject 值取自 FAMILIAR_OVERLAY_DIR 指向的覆盖层或 FAMILIAR_INJECT_<键> 环境变量。
#   --dry-run：只解析档与变体、打印将写进 Info.plist 的值，不编译、不打包、不签名。
#   --seed <path>（D4 双模式打包）：离线全量首装包——把预装好的 runtime（core_env.py seed-pack 的 runtime-seed.tar.gz，
#     或一个装好的 runtime 目录）打进 Core/runtime-seed.tar.gz，首装 0 网络落位；不给就是默认的轻量 OTA 包
#     （只带源码 + uv.lock，首装由本机核联网按 deps-mirror 测速换源装依赖）。
#   PAM_GROUP=0 / --group 0（D6 无 Group 版，docs/design/nogroup-variant.md）：Info.plist 写 PamGroup=false、
#     前端取 web/dist(-en)-nogroup（package_core.sh 强断言 version.json.group 与它一致）、Core/group 写 0，
#     install_core.py 再把它写进 launchd 的 EnvironmentVariables（Core 的 PAM_GROUP，装配层整组不登记团队五个模块）。
#     默认 1（有团队功能）；写了别的值直接 exit 2，不静默出另一个变体的包。
#   编译结果按「工具链 + 编译参数 + 本脚本 + Sources（含 mtime/大小）」缓存在 macos/build/.bin-cache/（留最近 3 份）：中英文两个包的二进制相同（语言只在 bundle 资源和 Info.plist），
#   第二个包和源码没变的下一次构建直接复用；同一时间只编译一个，另一个等它编完取缓存（锁 .bin-cache/.lock：持有者被杀会自动回收，等满约 10 分钟 exit 3 并给清除命令）。
#   --bin-only 只编译进缓存（发版时提前在后台编），PAM_MAC_BIN_CACHE=0 不用缓存。
#   PAM_BOOTSTRAP：首次连接种子（逗号或空白分隔），环境变量优先、其次档的 network.bootstrap；不设则走首次设置，open 档与 --public 恒为空。
# 签名（BUG-02）：证书签名的 designated requirement 只认 bundle id + 团队证书链，不随 cdhash 变，升级后屏幕录制 / 自动化 / 日历 / 辅助功能等 TCC 授权沿用；
#   ad-hoc 的 DR 就是 cdhash，每次构建都变，授权每次失效。PAM_SIGN_IDENTITY 可填证书 SHA-1 或全名（同名多张按 notAfter
#   取最新），填 - 才是显式 ad-hoc。指定的证书不在钥匙串的有效身份里 → exit 2：绝不静默发出 ad-hoc 包。
#   不加 hardened runtime / 时间戳（不做 notarization；加 runtime 还得另配 apple-events 等 entitlements）。
# E6（开源前加固）：签名之后可**选择性**做 Apple 公证（notarytool + stapler），靠环境变量触发，配齐了才跑：
#   PAM_NOTARY_PROFILE=<notarytool keychain profile>（xcrun notarytool store-credentials 建过的那份）
#   或 PAM_NOTARY_KEY=<.p8 路径> PAM_NOTARY_KEY_ID=<Key ID> PAM_NOTARY_ISSUER=<Issuer ID>（ASC Key，已有）
#   PAM_NOTARY_SKIP=1 显式跳过；ad-hoc（PAM_SIGN_IDENTITY=-）永不公证。没有这些变量时脚本行为与本机历史一致。
#   以前这里还会 `xattr -dr com.apple.quarantine`：那等于替 Gatekeeper 放行，公证过的包不需要，
#   没公证的包更不该绕开——已删除（Updater 的替换脚本里那一处也一并删了）。
#   seed 模式末尾还会按 W11 的 CLI 约定调用 scripts/check_seed_offline.py（存在才调，不存在跳过）：
#   10 秒断网自解自证，不通过就 exit 2，绝不让「首装就崩」的种子流到真机。
#   zh（默认）→ macos/build/<档>/Familiar.app（zh-Hans，dev.yoli.pam.mac）；en → "macos/build/<档>/Familiar Global.app"（en，dev.yoli.pam.mac.global）
#   --variant gov（只在 internal 档）→ "macos/build/internal/Familiar 治理版.app"（zh-Hans，数据 ~/.pam-gov、launchd 另一个 label、端口 18860、OTA 渠道 gov）；各变体参数唯一来源 profiles/<档>.toml（编译成 profiles/out/<档>.json）
#   产物目录带档名（macos/build/<档>/<app_name>.app）：两档的 app 名撞车时也只是各自目录里的同名文件，同一个构建机上不会互相覆盖。
#   macos/build/<app_name>.app 是指向最近一次构建的符号链接（老路径照旧可用，指向哪一档见 --dry-run 的 app_link 行）。
#   构建结束断言 Info.plist 的身份 = 本次档与变体声明的身份（bundle id / CFBundleName / CFBundleDisplayName），不等 exit 2。
# 每个包只含一种 lproj、CFBundleDevelopmentRegion 同语言，所以不跟随系统语言。
# 需要：Command Line Tools。swift build 不可用时（本机 CLT 的 PackageDescription 与 SDK 不配套）自动退回直接 swiftc。
set -euo pipefail
_BUILD_APP_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=../../scripts/lib/profile.sh
source "${_BUILD_APP_REPO}/scripts/lib/profile.sh"

# 把当前档的远程安装入口写到 Resources 与 Resources/own_machine（0755）；只绑定公开的配置档和 Core 更新渠道，不带口令。
# 源文件不存在（分支上还没写）只打警告，不让构建失败。用法：copy_install_core <App>.app <core/scripts 目录>
copy_install_core() {
  local src="$2/install_core.sh" dst="$1/Contents/Resources/own_machine/install_core.sh"
  if [ -f "$src" ]; then
    mkdir -p "$(dirname "$dst")"
    python3 -I - "$src" "$dst" "${FAMILIAR_PROFILE_JSON:-}" <<'PY'
import json, pathlib, re, sys
src, dst, profile = sys.argv[1:]
text = pathlib.Path(src).read_text(encoding='utf-8')
if profile:
    doc = json.loads(pathlib.Path(profile).read_text(encoding='utf-8'))
    pid, channel = doc['id'], doc['core']['ota_channel']
    valid = lambda v: isinstance(v, str) and re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', v)
    if not valid(pid) or (channel and not valid(channel)):
        raise SystemExit('远程安装入口的配置档或 Core 更新渠道无效')
    if not channel:
        text = '#!/bin/bash\n' + f'echo "配置档 {pid} 未提供远程 Core 安装包，请使用该档的桌面安装包。" >&2\nexit 2\n'
    else:
        for key, value in (('BOOTSTRAP_PROFILE', pid), ('BOOTSTRAP_CORE_CHANNEL', channel)):
            old = key + '=\"\"'
            if text.count(old) != 1:
                raise SystemExit(f'安装脚本缺少唯一占位：{key}')
            text = text.replace(old, key + '=\"' + value + '\"', 1)
pathlib.Path(dst).write_text(text, encoding='utf-8')
PY
    chmod 0755 "$dst"
    cp "$dst" "$1/Contents/Resources/install_core.sh"
    echo "已复制 install_core.sh → Resources/own_machine/"
  else
    echo "警告：$src 不存在，跳过（own_machine/install_core.sh 未打入 bundle）" >&2
  fi
}
configure_bootstrap() {
  python3 -I - "$1" "$2" <<'PY'
import os, pathlib, plistlib, re, sys
from urllib.parse import urlsplit
path = pathlib.Path(sys.argv[1])
urls = []
if sys.argv[2] != '1':
    for value in re.split(r'[,\s]+', os.environ.get('PAM_BOOTSTRAP', '').strip()):
        url = value.rstrip('/')
        if not url:
            continue
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise SystemExit('PAM_BOOTSTRAP 必须是无凭据、查询参数或片段的 HTTP(S) 入口')
        if url not in urls:
            urls.append(url)
with path.open('rb') as stream:
    data = plistlib.load(stream)
data['PamBootstrap'] = urls
with path.open('wb') as stream:
    plistlib.dump(data, stream, sort_keys=False)
PY
}

# 构建变体参数（当前档的 mac 段，profiles/out/<档>.json）：variant_field <变体> <字段>；档没编译过就先按 FAMILIAR_PROFILE（默认 open）编译
# 缺变体 / 缺字段都打印「档里有哪几个变体 / 哪个字段」并返回 1：KeyError traceback 只说「有个键没有」，看不出是漏了 --profile 还是档本身没写。
variant_field() {
  [ -n "${FAMILIAR_PROFILE_JSON:-}" ] || familiar_profile_compile "${FAMILIAR_PROFILE:-open}" || return 1
  python3 -I - "$FAMILIAR_PROFILE_JSON" "$1" "$2" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8'))
t = d.get('mac', {})
if sys.argv[2] not in t:
    raise SystemExit('未知变体 ' + sys.argv[2] + '：同时确认 --profile 是不是选错了。档 ' + d['id'] + ' 的 mac 变体只有 ' + ('/'.join(t) or '（无）'))
v = t[sys.argv[2]]
if sys.argv[3] not in v:
    raise SystemExit('档 ' + d['id'] + ' 的 mac.' + sys.argv[2] + ' 缺字段 ' + sys.argv[3] + '（有：' + '/'.join(sorted(v)) + '）')
x = v[sys.argv[3]]
print(('true' if x else 'false') if isinstance(x, bool) else x)
PY
}

# 变体里可选的 Core 开关（engine_autosetup / relay_auto）：表里没写 = 不输出（open 档的 zh/en 不带，Core 照自己的 config.toml）；写了输出 key=true|false 各一行
variant_switches() {
  [ -n "${FAMILIAR_PROFILE_JSON:-}" ] || familiar_profile_compile "${FAMILIAR_PROFILE:-open}" || return 1
  python3 -I - "$FAMILIAR_PROFILE_JSON" "$1" <<'PY'
import json, sys
v = json.load(open(sys.argv[1], encoding='utf-8'))['mac'][sys.argv[2]]
for k in ('engine_autosetup', 'relay_auto'):
    if k in v:
        print(f"{k}={'true' if v[k] else 'false'}")
PY
}

# ── 身份断言（M-04）──────────────────────────────────────────────────────────
# 打包出来的身份必须等于配置档声明的身份。签名链只证明「谁签的」，证明不了「包里是哪一档」：两档同名时旧包被原地替换，
# DR 照样通过，装上的是另一个产品（data_dir / launchd label / scheme 全不同）。
#
# check_profile_identity：构建前跑，读 profiles/out/*.json，不碰产物。
#   1) identity 段与 mac 代表变体的声明一致（身份有两处写法就会漂）；
#   2) 本档这次要用的 app_name / bundle_id 不与其他已编译档的 mac 变体重复（同名 = 产物路径与安装位置互相覆盖）。
check_profile_identity() {
  python3 -I - "$FAMILIAR_PROFILE_JSON" "$PROFILE" "$VARIANT" "$(dirname "$FAMILIAR_PROFILE_JSON")" <<'PY'
import json, sys
from pathlib import Path
prof, profile_id, variant, out = sys.argv[1:5]
doc = json.loads(Path(prof).read_text(encoding='utf-8'))
ident = doc.get('identity')
if not isinstance(ident, dict):
    raise SystemExit(prof + '：没有 identity 段，先跑 profiles/compile.py --profile ' + profile_id)
mac = doc.get('mac') or {}
if variant not in mac:
    raise SystemExit('档 ' + profile_id + ' 的 mac 变体只有 ' + ('/'.join(mac) or '（无）') + '，没有 ' + variant + '：--profile / --variant 选错档了')
rep = 'zh' if 'zh' in mac else next(iter(mac), '')
if rep and (ident.get('app_name') != mac[rep].get('app_name') or ident.get('bundle_id') != mac[rep].get('bundle_id')):
    raise SystemExit('档 ' + profile_id + ' 的 identity 段（' + str(ident.get('app_name')) + ' / ' + str(ident.get('bundle_id')) + '）与 mac.' + rep + ' 声明的不一致：产物名与包名只有一处能写')
mine = {k: mac[variant].get(k) for k in ('app_name', 'bundle_id')}
dupes, peers = [], 0
for f in sorted(Path(out).glob('*.json')):
    if f.resolve() == Path(prof).resolve():
        continue
    try:
        other = json.loads(f.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        continue
    for name, entry in (other.get('mac') or {}).items():
        if not isinstance(entry, dict):
            continue
        peers += 1
        for key, value in mine.items():
            if value and entry.get(key) == value and not str(value).startswith('@inject:'):
                dupes.append(str(other.get('id')) + '.mac.' + name + '.' + key + ' = ' + str(value))
if dupes:
    raise SystemExit('档 ' + profile_id + ' 的 mac.' + variant + ' 与别的档撞了同一份身份（产物会互相覆盖）：' + '；'.join(dupes))
print('identity ' + str(ident.get('app_name')) + ' / ' + str(ident.get('bundle_id')) + '（' + profile_id + ' 代表变体 ' + rep + '）；与其他 ' + str(peers) + ' 个已编译 mac 变体无重名')
PY
}

# assert_app_identity：签名之后跑，从成品 Info.plist 读回身份（plutil -extract raw）与本次档/变体声明的值比对，不等 exit 2。
# 断言三条：CFBundleIdentifier = mac.<变体>.bundle_id；CFBundleName / CFBundleDisplayName = mac.<变体>.app_name。
assert_app_identity() {
  local app="$1" plist got
  plist="$app/Contents/Info.plist"
  if [ ! -f "$plist" ]; then
    echo "构建出的身份与配置档不一致：${app} 里没有 Contents/Info.plist" >&2
    exit 2
  fi
  got="$(plutil -extract CFBundleIdentifier raw "$plist" 2>/dev/null || true)"
  if [ "$got" != "$BUNDLE_ID" ]; then
    echo "构建出的身份与配置档不一致：${app} 的 CFBundleIdentifier 是「${got:-读不出}」，档 ${PROFILE} 的 mac.${VARIANT} 声明的是「${BUNDLE_ID}」" >&2
    exit 2
  fi
  got="$(plutil -extract CFBundleName raw "$plist" 2>/dev/null || true)"
  if [ "$got" != "$APP_NAME" ]; then
    echo "构建出的身份与配置档不一致：${app} 的 CFBundleName 是「${got:-读不出}」，档 ${PROFILE} 的 mac.${VARIANT} 声明的是「${APP_NAME}」" >&2
    exit 2
  fi
  got="$(plutil -extract CFBundleDisplayName raw "$plist" 2>/dev/null || true)"
  if [ "$got" != "$APP_NAME" ]; then
    echo "构建出的身份与配置档不一致：${app} 的 CFBundleDisplayName 是「${got:-读不出}」，档 ${PROFILE} 的 mac.${VARIANT} 声明的是「${APP_NAME}」" >&2
    exit 2
  fi
  echo "身份 OK：CFBundleIdentifier=${BUNDLE_ID} CFBundleName=CFBundleDisplayName=${APP_NAME}"
}

# ── seed 模式的离线自证挂点（契约 5 / W11 的 scripts/check_seed_offline.py）────────────────────
# 打法：打完包（Core/ 里已经有 runtime-seed.tar.gz + seed-manifest.json）就叫一次 W11 的自证脚本。
# 它自己在隔离临时空目录 + UV_OFFLINE=1 + 无效代理下做 seed-manifest 校验 + 单遍解压 + core_env.py ensure --seed-dir +
# <env_python> -c "import pam"，不通过就非 0。这样「种子缺件 / lock_hash 对不上 / 首装就 0xC0000135」在打包机上就红了，
# 不会等到用户第一次装才发现。脚本不存在（W11 还没落地）就跳过——两边不改同一个文件，避免 build_app.sh 冲突。
seed_offline_check() {  # <Core 目录> <check_seed_offline.py 路径>
  local core="$1" checker="$2"
  if [ "${PAM_SEED_CHECK:-1}" = 0 ]; then echo "已跳过种子离线自证（PAM_SEED_CHECK=0）" >&2; return 0; fi
  if [ ! -f "$core/runtime-seed.tar.gz" ]; then
    echo "这是轻量 OTA 包（没有 runtime-seed.tar.gz）：跳过种子离线自证" >&2
    return 0
  fi
  if [ ! -f "$checker" ]; then
    echo "没有 scripts/check_seed_offline.py（W11 尚未落地）：跳过种子离线自证" >&2
    return 0
  fi
  echo "种子离线自证：python3 $checker --seed-dir $core" >&2
  if ! python3 -I "$checker" --seed-dir "$core"; then
    echo "种子离线自证没通过：这个包在真机上首装会失败（原因见上面的输出）" >&2
    return 2
  fi
}

# ── E6：可选 Apple 公证（notarytool + stapler）──────────────────────────────────────────────
# 只签名不公证的 Developer ID 包，用户首次打开仍会看到「Apple 无法验证」；公证一次之后 Gatekeeper 直接放行，
# 也不再需要（也绝不该）用 `xattr -dr com.apple.quarantine` 绕过去。
# 触发条件（一条都不满足就跳过，脚本行为与历史一致）：
#   PAM_NOTARY_PROFILE=<notarytool 的 keychain profile>（xcrun notarytool store-credentials 建过的那份），或
#   PAM_NOTARY_KEY=<.p8 路径> + PAM_NOTARY_KEY_ID + PAM_NOTARY_ISSUER（ASC Key，运维已有）。
# ad-hoc 签名永远不公证（那本来就不是可发布的包）。可用 PAM_NOTARY_SKIP=1 显式跳过。
notarize_app() {  # <app> <临时 zip 路径>
  local app="$1" zip="$2" args=()
  if [ "${PAM_NOTARY_SKIP:-0}" = 1 ]; then echo "已跳过公证（PAM_NOTARY_SKIP=1）" >&2; return 0; fi
  if [ -n "${PAM_NOTARY_PROFILE:-}" ]; then
    args=(--keychain-profile "$PAM_NOTARY_PROFILE")
  elif [ -n "${PAM_NOTARY_KEY:-}" ] && [ -n "${PAM_NOTARY_KEY_ID:-}" ] && [ -n "${PAM_NOTARY_ISSUER:-}" ]; then
    args=(--key "$PAM_NOTARY_KEY" --key-id "$PAM_NOTARY_KEY_ID" --issuer "$PAM_NOTARY_ISSUER")
  else
    echo "跳过公证：没有 ASC Key（PAM_NOTARY_PROFILE 或 PAM_NOTARY_KEY / _KEY_ID / _ISSUER 都没配）" >&2
    return 0
  fi
  rm -f "$zip"
  # notarytool 只收 zip / dmg / pkg：整包压一份（--keepParent，解出来还是 <名称>.app）
  /usr/bin/ditto -c -k --keepParent "$app" "$zip" || { echo "公证前打 zip 失败：$app" >&2; return 2; }
  if ! xcrun notarytool submit "$zip" "${args[@]}" --wait --timeout "${PAM_NOTARY_TIMEOUT:-20m}"; then
    echo "公证没通过（zip 留在 $zip 供排查：xcrun notarytool log <submission-id> …）" >&2
    return 2
  fi
  if ! xcrun stapler staple "$app"; then
    echo "公证通过但票据装不进包（stapler）：$app" >&2
    return 2
  fi
  rm -f "$zip"
  xcrun stapler validate "$app" || { echo "票据校验失败：$app" >&2; return 2; }
  echo "已公证并装订票据：$app"
}

# ── 二进制缓存锁（macos/build/.bin-cache/.lock）────────────────────────────────
# 锁就是一个文件，内容是持锁进程的 pid。用 noclobber（`set -C`，底层 O_CREAT|O_EXCL）一次写完：写成功就是拿到锁，
# 失败说明别人正持锁。这样锁一出现就带 pid，不存在「有锁但还没写 pid」的窗口（老写法 mkdir 后再写 pid，两步之间被杀
# 就留下无 pid 的锁，后面的构建永远卡在等待，只能手工 rm -rf）。
# 也不能用 mkdir / mv / ln 抢占后改名：这三种在目标已经是同名目录时都不报错，而是把源放进去（mv 目录→挪进目标里，
# ln→在目标目录里建链接），两个进程都会以为自己拿到了锁。
# 回收判据见 cache_lock_alive；等锁上限 300×2 秒（约 10 分钟），超时 exit 3 并打印能照抄的清除命令。
CACHE_LOCK_HELD=""
CACHE_LOCK_TRIES="${PAM_BUILD_LOCK_TRIES:-300}"  # 等锁次数上限（×CACHE_LOCK_SLEEP 秒）；测试用它把等待缩短
CACHE_LOCK_SLEEP="${PAM_BUILD_LOCK_SLEEP:-2}"    # 每次等多久；测试用它把等待缩短
CACHE_LOCK_WAITED=""
CACHE_LOCK_STUCK=""                              # 回收删不掉时只解释一次（每轮都打会把 300 行日志刷满）

# 持有者命令名是不是构建脚本自己：ps -o comm= 对 `#!/bin/bash` 脚本报的是解释器（bash 或 /bin/bash），不报脚本名，两个都认。
cache_lock_owner_ok() {
  local comm="${1##*/}" self
  self="$(basename "${BASH_SOURCE[0]:-$0}")"
  [ "$comm" = "$self" ] || [ "$comm" = bash ]
}

# 读锁里的 pid：新形状是一个文件；旧版本留在别人机器上的锁是目录 + pid 文件（正在跑的旧构建也认）
cache_lock_pid() {
  if [ -d "$1" ]; then cat "$1/pid" 2>/dev/null || true; else cat "$1" 2>/dev/null || true; fi
}

# 锁里的构建进程是否还活着（0 活着，继续等；1 已死，可回收）：pid 为空 / 不是数字 / 进程不存在 / 命令名不对
# （重启后低位 pid 几乎必撞别的进程，kill -0 照样成功，只能看命令名）都算死。
# 别的用户的锁**当成活着**：共享家目录里既杀不掉也删不掉它，判死只会白等到超时（以前更糟：回收删不掉会忙等）。
cache_lock_alive() {
  local lock="$1" pid user comm
  pid="$(cache_lock_pid "$lock")"; pid="${pid//[[:space:]]/}"
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  user="$(ps -o user= -p "$pid" 2>/dev/null | tr -d '[:space:]' || true)"
  [ -n "$user" ] || return 1                               # 进程不存在（被杀 / 重启后没了）
  [ "$user" = "$(id -un)" ] || return 0                    # 别人的锁：等它（等满上限 exit 3 并给清除提示）
  comm="$(ps -o comm= -p "$pid" 2>/dev/null || true)"
  [ -n "${comm//[[:space:]]/}" ] || return 1
  cache_lock_owner_ok "$comm"
}

# 回收死锁：锁文件、旧版本留下的 .lock 目录、被人换成的符号链接都照删（rm -rf 三种都能处理）。
# rm 失败（别的用户 / 只读卷）不能让它冒到 set -e 上（那会把构建直接 exit 1，连清除提示都不打）：由调用方复验锁还在不在。
cache_lock_reclaim() {
  rm -rf -- "$1" 2>/dev/null || true
}

# 拿缓存锁。成功时 CACHE_LOCK_HELD 是锁文件路径；等满上限 exit 3 并打印清除命令；锁建不出来（目录不可写）exit 4。
acquire_cache_lock() {
  local cache="$1" lock="$1/.lock" tried=0 odd=0
  while :; do
    if (set -C; printf '%s\n' "$$" >"$lock") 2>/dev/null; then CACHE_LOCK_HELD="$lock"; return 0; fi
    if [ ! -e "$lock" ] && [ ! -L "$lock" ]; then
      # 建不出来又没有锁：缓存目录不可写 / 只读文件系统（偶发竞争时重试几次）
      odd=$((odd + 1))
      [ "$odd" -le 3 ] || { echo "无法创建缓存锁 ${lock}（缓存目录不可写或不是普通文件）" >&2; exit 4; }
      continue
    fi
    odd=0
    if ! cache_lock_alive "$lock"; then
      cache_lock_reclaim "$lock"
      [ -e "$lock" ] || [ -L "$lock" ] || continue       # 回收掉了：立刻再抢
      # 删不掉（别的用户 / 只读卷 / 无权限）：不能 continue 忙等，按「等不到」走，最终由下面的 exit 3 收口
      [ -n "$CACHE_LOCK_STUCK" ] || {
        echo "缓存锁删不掉（无权限 / 只读卷）：${lock}，属主 $(ps -o user= -p "$(cache_lock_pid "$lock" | tr -d '[:space:]')" 2>/dev/null || echo ?)" >&2
        CACHE_LOCK_STUCK=1
      }
    fi
    [ -n "$CACHE_LOCK_WAITED" ] || { echo "等另一个构建编完 PamMac（${lock}，pid $(cache_lock_pid "$lock" | tr -d '[:space:]')）…"; CACHE_LOCK_WAITED=1; }
    if [ "$tried" -ge "$CACHE_LOCK_TRIES" ]; then
      echo "等缓存锁超时（$((${CACHE_LOCK_TRIES} * ${CACHE_LOCK_SLEEP})) 秒，锁 ${lock}，pid $(cache_lock_pid "$lock" | tr -d '[:space:]')，属主 $(ps -o user= -p "$(cache_lock_pid "$lock" | tr -d '[:space:]')" 2>/dev/null || echo ?)）：另一个构建可能卡住了。" >&2
      echo "确认没有别的构建在跑之后，删掉锁再重试：rm -rf '${cache:?}'/.lock*（锁属主不是你时，请让属主删）" >&2
      exit 3
    fi
    sleep "$CACHE_LOCK_SLEEP"
    tried=$((tried + 1))
  done
}

# 释放缓存锁（EXIT trap 用；重复调用无害）。只删自己的：锁可能已被别人当死锁回收并接管，删了别人的就等于双持锁。
release_cache_lock() {
  [ -n "$CACHE_LOCK_HELD" ] || return 0
  [ "$(cache_lock_pid "$CACHE_LOCK_HELD")" != "$$" ] || rm -f -- "$CACHE_LOCK_HELD"
  CACHE_LOCK_HELD=""
}

# 缓存留最近 3 份（含刚写的这份）：跳过 .lock*（锁，以及旧版本留下的 .lock.<pid>/）与当前 KEY，别删正在用的缓存
prune_bin_cache() {
  local cache="$1" key="$2" old
  while IFS= read -r old; do
    [ -z "$old" ] || rm -rf "${cache:?}/$old"
  done <<<"$(ls -t "$cache" 2>/dev/null | grep -v '^\.lock' | grep -vx -- "$key" | tail -n +3)"
}

# 被 source 时（测试）只定义函数，不构建
if [ "${BASH_SOURCE[0]}" != "$0" ]; then return 0; fi

# ── 签名身份解析与校验（BUG-02）──────────────────────────────────────────────
# 以前这里用 `security find-identity -v -p codesigning | grep -qF "$SIGN_IDENTITY"` 判有没有证书：子串命中就算有
# （名字里带同一串、或者列表里其实是另一个团队），同名多张时 codesign 报 ambiguous 或者干脆签成另一张；最糟的是
# 证书不在时静默退回 ad-hoc —— 发出去的包 DR 每次构建都变，升级后 TCC 授权全失效，用户只看到「又坏了」。
# 现在的口径：
#   1. 只认 `security find-identity -v -p codesigning` 列出的有效身份，SHA-1 / 名字都精确比对；
#   2. 同一个名字下有多张有效证书（续期后新旧并存）→ 取 notAfter 最新的那张；任何一张读不出到期时间就显式报错；
#   3. 显式给的非 `-` 身份解析不出来 → exit 2（不发 ad-hoc 包）；
#   4. 签完 codesign -dvv 回读：Identifier 必须是本档 bundle id，证书签名还必须有 Authority= 且不是 adhoc。
sign_identities() { security find-identity -v -p codesigning 2>/dev/null || true; }
# 有效身份的 SHA-1，一行一个（大写，和 codesign 的显示一致）
identity_shas() {
  sign_identities | sed -nE 's/^[[:space:]]*[0-9]+\)[[:space:]]*([0-9A-Fa-f]{40}).*/\1/p' | tr 'a-f' 'A-F'
}
# 名字**精确相等**的有效身份（证书名里有空格括号，按整段引号内容比，不做子串）
named_identity_shas() {
  sign_identities | sed -nE 's/^[[:space:]]*[0-9]+\)[[:space:]]*([0-9A-Fa-f]{40})[[:space:]]+"(.*)"[[:space:]]*$/\1\t\2/p' \
    | while IFS="$(printf '\t')" read -r sha name; do [ "$name" != "$1" ] || printf '%s\n' "$sha"; done | tr 'a-f' 'A-F'
}
# 这个名字下的所有证书（含已过期）→ "<SHA-1>\t<notAfter 秒>"，只用来在同名多张时挑到期最晚的一张
named_cert_ends() {
  local dir f sha end
  dir="$(mktemp -d "${TMPDIR:-/tmp}/pam-sign-certs.XXXXXX")"
  security find-certificate -a -c "$1" -p 2>/dev/null | awk -v d="$dir" '
    /BEGIN CERTIFICATE/ { n += 1; f = sprintf("%s/%03d.pem", d, n) }
    f != "" { print > f }
    /END CERTIFICATE/ { close(f); f = "" }'
  for f in "$dir"/*.pem; do
    [ -f "$f" ] || continue
    sha="$(openssl x509 -in "$f" -noout -fingerprint -sha1 2>/dev/null | sed -nE 's/.*=//p' | tr -d ':' | tr 'a-f' 'A-F')"
    end="$(openssl x509 -in "$f" -noout -enddate 2>/dev/null | sed -nE 's/^notAfter=//p')"
    [ -z "$sha" ] || [ -z "$end" ] || printf '%s\t%s\n' "$sha" "$(date -j -f '%b %d %T %Y %Z' "$end" +%s 2>/dev/null || echo 0)"
  done
  rm -rf "$dir"
}
# PAM_SIGN_IDENTITY（40 位 SHA-1 或证书全名）→ 唯一的 SHA-1；解析不出来打印原因并返回 1
resolve_sign_identity() {
  local want sha cands n ends best best_end end
  if printf '%s' "$1" | grep -qxE '[0-9A-Fa-f]{40}'; then
    want="$(printf '%s' "$1" | tr 'a-f' 'A-F')"
    if identity_shas | grep -qx "$want"; then printf '%s\n' "$want"; return 0; fi
    echo "钥匙串里没有可用的签名身份 ${want}（它不是 find-identity -v -p codesigning 里的有效身份）" >&2
    return 1
  fi
  want="$1"
  cands="$(named_identity_shas "$want")"
  if [ -z "$cands" ]; then
    echo "钥匙串里没有可用的签名身份「${want}」；这台机器上的有效身份：$(identity_shas | tr '\n' ' ')" >&2
    return 1
  fi
  n="$(printf '%s\n' "$cands" | grep -c .)"
  if [ "$n" = 1 ]; then printf '%s\n' "$cands"; return 0; fi
  ends="$(named_cert_ends "$want")"
  best=""; best_end=-1
  for sha in $cands; do
    end="$(printf '%s\n' "$ends" | awk -F "$(printf '\t')" -v s="$sha" '$1 == s { print $2 }')"
    if [ -z "$end" ]; then
      echo "「${want}」下有 ${n} 张有效证书，但 ${sha} 的 notAfter 读不出来：请直接给 40 位 SHA-1 指定要签哪一张" >&2
      return 1
    fi
    if [ "$end" -gt "$best_end" ]; then best="$sha"; best_end="$end"; fi
  done
  echo "「${want}」下有 ${n} 张有效证书，按 notAfter 取到期最晚的一张 ${best}" >&2
  printf '%s\n' "$best"
}
# 签完回读：Identifier 必须是本档 bundle id；证书签名必须有 Authority= 且不是 adhoc；显式 ad-hoc 只校 adhoc + Identifier
verify_signature() {
  local app="$1" out
  out="$(codesign -dvv "$app" 2>&1 || true)"
  if ! printf '%s\n' "$out" | grep -qx "Identifier=$BUNDLE_ID"; then
    echo "签名校验失败：${app} 的 Identifier 不是 ${BUNDLE_ID}【$(printf '%s\n' "$out" | grep '^Identifier=' || echo 读不出)】：这个包的身份不是本次构建的档" >&2
    exit 2
  fi
  if [ "$SIGN_IDENTITY" = "-" ]; then
    printf '%s\n' "$out" | grep -qx 'Signature=adhoc' || { echo "签名校验失败：显式要求 ad-hoc，但 ${app} 没有 ad-hoc 签名" >&2; exit 2; }
    echo "签名：ad-hoc（显式指定；DR 就是 cdhash，每次构建都变，升级后 TCC 授权要重新点）"
    return 0
  fi
  if printf '%s\n' "$out" | grep -qx 'Signature=adhoc'; then
    echo "签名校验失败：${app} 是 ad-hoc 签的，不是证书 ${SIGN_SHA}；这个包的 TCC 授权升级后必失效" >&2
    exit 2
  fi
  if ! printf '%s\n' "$out" | grep -q '^Authority='; then
    echo "签名校验失败：${app} 的 codesign -dvv 里没有 Authority=（没签上证书链）" >&2
    exit 2
  fi
  echo "签名 OK：$(printf '%s\n' "$out" | sed -n 's/^Authority=//p' | head -1)（${SIGN_SHA}）"
}

# 默认签名身份：钥匙串里 Developer ID Application: BIN HAN (<APPLE_TEAM_ID>)（同名有两张，按 SHA-1 取到期较晚的那张，避免 codesign 报 ambiguous）
DEFAULT_SIGN_IDENTITY="15704D36EDEFFDA648200ABE206617316B71243F"
SIGN_IDENTITY="${PAM_SIGN_IDENTITY:-$DEFAULT_SIGN_IDENTITY}"

LOCALE=""; VARIANT=""; CONFIG="release"; PUBLIC=0; BIN_ONLY=0; DRY_RUN=0; SEED=""; PROFILE="${FAMILIAR_PROFILE:-open}"
while [ $# -gt 0 ]; do
  case "$1" in
    --locale) LOCALE="${2:-}"; shift 2 ;;
    --locale=*) LOCALE="${1#--locale=}"; shift ;;
    --variant) VARIANT="${2:-}"; shift 2 ;;
    --variant=*) VARIANT="${1#--variant=}"; shift ;;
    --profile) PROFILE="${2:-}"; shift 2 ;;
    --profile=*) PROFILE="${1#--profile=}"; shift ;;
    --seed) SEED="${2:-}"; shift 2 ;;
    --seed=*) SEED="${1#--seed=}"; shift ;;
    --group) PAM_GROUP="${2:-}"; shift 2 ;;
    --group=*) PAM_GROUP="${1#--group=}"; shift ;;
    --public) PUBLIC=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --bin-only) BIN_ONLY=1; shift ;;
    debug|release) CONFIG="$1"; shift ;;
    *) echo "未知参数：$1（用法：build_app.sh [--profile 档] [--locale zh|en] [--group 0|1] [--seed <path>] [--public] [--bin-only] [--dry-run] [debug|release]）" >&2; exit 2 ;;
  esac
done
# 无 Group 版（D6）：PAM_GROUP=0|1，默认 1（有团队功能）。写错值直接失败——静默按 1 打出来的包会带着团队入口，
# 而那份包的前端可能取的是 -nogroup 产物，两边说法不一致。
PAM_GROUP="${PAM_GROUP:-1}"
case "$PAM_GROUP" in
  0|1) ;;
  *) echo "PAM_GROUP / --group 只能是 0 或 1（收到「${PAM_GROUP}」）：0 = 无团队版，1 = 有团队功能" >&2; exit 2 ;;
esac
# 离线全量首装包：路径这里只验存在，打进去的内容由 package_core.sh 决定（目录 → tar，tar.gz → 原样拷）
[ -z "$SEED" ] || [ -e "$SEED" ] || { echo "缺少离线种子 ${SEED}（core_env.py seed-pack 的 runtime-seed.tar.gz，或一个装好的 runtime 目录）" >&2; exit 2; }
[ -n "$VARIANT" ] || VARIANT="${LOCALE:-zh}"
familiar_profile_compile "$PROFILE" || exit 2
# open 档恒不带出厂入口（与原 --public 一致）
[ "$PROFILE" != open ] || PUBLIC=1
LOCALE="$(variant_field "$VARIANT" locale)"
APP_NAME="$(variant_field "$VARIANT" app_name)"; BUNDLE_ID="$(variant_field "$VARIANT" bundle_id)"
case "$LOCALE" in
  zh) LPROJ="zh-Hans" ;;
  en) LPROJ="en" ;;
  *) echo "locale 只能是 zh 或 en" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build"
# 产物按档隔离：macos/build/<档>/<app_name>.app；老路径 macos/build/<app_name>.app 做成指向最近一次构建的符号链接。
# 缓存锁与编译日志仍然留在 macos/build/（二进制与档无关，跨档共用一份缓存）。
APP="$OUT/$PROFILE/$APP_NAME.app"
APP_LINK="$OUT/$APP_NAME.app"
EXE_NAME="PamMac"
MIN_MACOS="14.0"
if [ "$DRY_RUN" = 1 ]; then
  echo "dry-run：档 ${PROFILE}，变体 ${VARIANT}（不编译、不打包、不签名）"
  for kv in app_name bundle_id locale data_dir launchd_label port url_scheme support_dir ota_channel; do printf '  %-14s %s\n' "$kv" "$(variant_field "$VARIANT" "$kv")"; done
  printf '  %-14s %s\n' switches "$(variant_switches "$VARIANT" | tr '\n' ' ')"
  printf '  %-14s %s\n' public_bootstrap "$PUBLIC"
  printf '  %-14s %s\n' app_path "$APP"
  printf '  %-14s %s\n' app_link "$APP_LINK -> $PROFILE/$APP_NAME.app"
  printf '  %-14s %s\n' pam_group "${PAM_GROUP}（0 = 无团队版：PamGroup=false、web/dist(-en)-nogroup、Core/group=0）"
  printf '  %-14s %s\n' package_mode "$([ -n "$SEED" ] && echo "离线全量首装（--seed ${SEED}）" || echo "轻量 OTA（首装联网装依赖）")"
  printf '  %-14s %s\n' seed_manifest "$([ -n "$SEED" ] && echo "会写 Core/seed-manifest.json（与 tar 内 manifest.json 一致）" || echo "不带")"
  printf '  %-14s %s\n' seed_offline_check "$([ -n "$SEED" ] && { [ -f "$ROOT/../scripts/check_seed_offline.py" ] && echo "末尾调用 scripts/check_seed_offline.py --seed-dir Core" || echo "脚本还没落地（W11），末尾跳过"; } || echo "只在 seed 模式跑")"
  printf '  %-14s %s\n' notarize "$([ "$SIGN_IDENTITY" = "-" ] && echo "ad-hoc 不公证" || { [ -n "${PAM_NOTARY_PROFILE:-}" ] || { [ -n "${PAM_NOTARY_KEY:-}" ] && [ -n "${PAM_NOTARY_KEY_ID:-}" ] && [ -n "${PAM_NOTARY_ISSUER:-}" ]; } && echo "ASC Key 齐了：签名后 notarytool submit --wait + stapler staple" || echo "跳过（没配 PAM_NOTARY_*；配了才公证）"; })"
  printf '  %-14s %s\n' identity "$(check_profile_identity)"
  echo "  assert_targets（构建完按这三条断言，不等 exit 2）："
  printf '  %-18s %s\n' CFBundleIdentifier "$BUNDLE_ID"
  printf '  %-18s %s\n' CFBundleName "$APP_NAME"
  printf '  %-18s %s\n' CFBundleDisplayName "$APP_NAME"
  exit 0
fi
mkdir -p "$OUT"
# 先确认要打的是这一档的身份、且不与别的档撞名（构建前失败，不浪费时间编译）
check_profile_identity

compile() {
BIN=""
if swift build -c "$CONFIG" --package-path "$ROOT" >"$OUT/swift-build.log" 2>&1; then
  BIN="$(swift build -c "$CONFIG" --package-path "$ROOT" --show-bin-path)/$EXE_NAME"
  echo "swift build 成功"
else
  echo "swift build 失败（见 $OUT/swift-build.log），改用 swiftc"
  # CLT 里残留的 usr/include/swift/module.modulemap 与 bridging.modulemap 重复定义 SwiftBridging，
  # 会让 SwiftUI/CoreData 模块构建失败；用 vfsoverlay 把它遮成空文件（不改系统文件）。
  ARGS=()
  . "$ROOT/scripts/lib/clt_overlay.sh"
  clt_overlay "$OUT"
  OPT=(-Onone -g -D DEBUG); [ "$CONFIG" = release ] && OPT=(-O)
  BIN="$OUT/$EXE_NAME"
  swiftc -parse-as-library -swift-version 5 -target "arm64-apple-macosx$MIN_MACOS" "${OPT[@]}" "${ARGS[@]}" \
    -module-name PamMac "$ROOT"/Sources/PamMac/*.swift -o "$BIN"
fi
}

if [ "${PAM_MAC_BIN_CACHE:-1}" = 1 ]; then
  CACHE="$OUT/.bin-cache"; mkdir -p "$CACHE"
  KEY="$(export LC_ALL=C; { xcrun swiftc --version 2>&1; xcode-select -p; echo "$CONFIG $MIN_MACOS"; cat "$0" "$ROOT/Package.swift" 2>/dev/null
          for f in "$ROOT"/Sources/PamMac/*.swift; do echo "== ${f##*/}"; stat -f "%m %z" "$f"; cat "$f"; done; } | shasum -a 256 | cut -c1-24)"
  # 同一时间只编译一个：抢锁（.lock 文件里就是持锁 pid，原子创建；持有者死了就回收，见 acquire_cache_lock）
  acquire_cache_lock "$CACHE"
  trap 'release_cache_lock' EXIT
  if [ -x "$CACHE/$KEY/$EXE_NAME" ]; then
    BIN="$CACHE/$KEY/$EXE_NAME"; echo "PamMac 复用缓存 ${KEY}（工具链、参数、源码都没变）"
  else
    compile
    mkdir -p "$CACHE/$KEY.tmp" && cp "$BIN" "$CACHE/$KEY.tmp/$EXE_NAME" && rm -rf "$CACHE/$KEY" && mv "$CACHE/$KEY.tmp" "$CACHE/$KEY"
    BIN="$CACHE/$KEY/$EXE_NAME"
    # 缓存留最近 3 份（含刚写的这份），跳过锁和正在用的 KEY（见 prune_bin_cache）
    prune_bin_cache "$CACHE" "$KEY"
  fi
  release_cache_lock; trap - EXIT
else
  compile
fi
if [ "$BIN_ONLY" = 1 ]; then echo "已编译 PamMac：$BIN"; exit 0; fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/$EXE_NAME"
# 双模式打包（D4）+ Group 变体（D6）交给 package_core.sh：它按 PAM_GROUP 取 web/dist(-en)(-nogroup) 并强断言
# version.json.group 一致、写 Core/group；--seed 时把预装 runtime 打成 Core/runtime-seed.tar.gz（默认不带 = 轻量 OTA）。
PACK_ARGS=(--group "$PAM_GROUP")
[ -z "$SEED" ] || PACK_ARGS+=(--seed "$SEED")
PAM_LOCALE="$LOCALE" PAM_GROUP="$PAM_GROUP" "$ROOT/scripts/package_core.sh" "$APP/Contents/Resources/Core" "$(variant_switches "$VARIANT")" "${PACK_ARGS[@]}"
# 打完核一遍 Core/group：install_core.py 与 run-core 都拿它当 PAM_GROUP 的唯一来源（launchd env / 手工起），
# 目录里写成别的值等于包自己说自己是另一种变体。
[ "$(tr -d '[:space:]' < "$APP/Contents/Resources/Core/group")" = "$PAM_GROUP" ] \
  || { echo "打包出来的 Core/group 与本次 PAM_GROUP=$PAM_GROUP 不一致：$(cat "$APP/Contents/Resources/Core/group" 2>/dev/null || echo 读不出)" >&2; exit 2; }
# 契约 5 / W11：seed 模式末尾的断网自证（core/scripts/check_seed_offline.py 存在才调，不存在跳过）。
# 放在签名之前：种子有问题时直接失败，不产出「签好了但装不上」的包。
seed_offline_check "$APP/Contents/Resources/Core" "$ROOT/../scripts/check_seed_offline.py" || exit 2
PLIST="$APP/Contents/Info.plist"
cp "$ROOT/Resources/Info.plist" "$PLIST"
cp -R "$ROOT/Resources/$LPROJ.lproj" "$APP/Contents/Resources/"  # 只放本版本语言：Localizable.strings、InfoPlist.strings

# 用自己的机器当 Core：Mac 代用户 ssh 安装时上传的脚本（OwnMachineInstaller.bundledScript；没有就运行时下载）
# 有 GPU 没引擎时上传去装推理引擎（OwnMachineInstaller.bundledEngineScript）
if [ -f "$ROOT/../core/scripts/install_engine.sh" ]; then cp "$ROOT/../core/scripts/install_engine.sh" "$APP/Contents/Resources/install_engine.sh"; fi
# 写登录项的原文（FIX-MAC-AGENT）：install_engine.sh 按相对的 lib/ 找它，缺了就宁可不写 plist（不会手拼一份指向死路径的）
if [ -d "$ROOT/../core/scripts/lib" ]; then rm -rf "$APP/Contents/Resources/lib"; cp -R "$ROOT/../core/scripts/lib" "$APP/Contents/Resources/lib"; fi
plutil -replace CFBundleIdentifier -string "$BUNDLE_ID" "$PLIST"
for kv in PamSoloLabel:launchd_label PamSoloHome:data_dir PamSoloPort:port PamOtaChannel:ota_channel PamSupportDir:support_dir; do
  plutil -replace "${kv%%:*}" -string "$(variant_field "$VARIANT" "${kv#*:}")" "$PLIST"
done
plutil -replace PamAppTitle -string "$APP_NAME" "$PLIST"
plutil -replace PamVariant -string "$VARIANT" "$PLIST"
# 无 Group 版标记（D6）：壳的 nativeJSON 按它注入 group 布尔（WebView.swift），网页据此不画团队入口；
# 服务端的那一半在 Core/group → launchd 的 PAM_GROUP（见 package_core.sh / install_core.py）。
if [ "$PAM_GROUP" = 1 ]; then plutil -replace PamGroup -bool YES "$PLIST"; else plutil -replace PamGroup -bool NO "$PLIST"; fi
# 深链 scheme：当前档的 scheme + 该档在改名前的历史别名（真源 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes）。
# 改名前的旧包发出去的链接（那时注册的是别的 scheme）还要能打开，所以别名必须一起注册；表里没写就只注册当前 scheme。
_CUR_SCHEME="$(variant_field "$VARIANT" url_scheme)"
_SCHEMES_JSON="$(python3 - "$PROFILE" "$_CUR_SCHEME" "$_BUILD_APP_REPO/core/src/pam/data/pre_rename_identity.json" <<'PY_SCHEMES'
import json, sys
profile, cur, ident = sys.argv[1:4]
try:
    doc = json.load(open(ident, encoding="utf-8"))
except OSError:
    doc = {}
legacy = (doc.get("profile_url_schemes") or {}).get(profile) or []
out = [cur]
for s in legacy:
    if isinstance(s, str) and s and s not in out:
        out.append(s)
print(json.dumps(out, separators=(",", ":")))
PY_SCHEMES
)"
plutil -replace CFBundleURLTypes.0.CFBundleURLSchemes -json "$_SCHEMES_JSON" "$PLIST"
plutil -replace CFBundleName -string "$APP_NAME" "$PLIST"
plutil -replace CFBundleDisplayName -string "$APP_NAME" "$PLIST"
plutil -replace CFBundleDevelopmentRegion -string "$LPROJ" "$PLIST"
plutil -replace CFBundleLocalizations -json "[\"$LPROJ\"]" "$PLIST"
plutil -replace PamLocale -string "$LOCALE" "$PLIST"
[ -n "${PAM_BOOTSTRAP+x}" ] || PAM_BOOTSTRAP="$(familiar_profile_get network.bootstrap)"  # 环境变量优先，其次档的出厂入口
export PAM_BOOTSTRAP
configure_bootstrap "$PLIST" "$PUBLIC"
# 本机能力三档的默认（配置档 defaults.permissions.mac，整张表）→ Info.plist PamPermDefaults；Store.policy 没设过时读它（PermDefaults.swift）
configure_perm_defaults() {  # 权限三档 + 数据源默认两张表
  python3 -I - "$1" "${FAMILIAR_PROFILE_JSON:?先调用 familiar_profile_compile}" <<'PY'
import json, plistlib, sys
with open(sys.argv[2], encoding='utf-8') as f:
    defaults = json.load(f)['defaults']
table = defaults['permissions']['mac']
with open(sys.argv[1], 'rb') as stream:
    data = plistlib.load(stream)
data['PamPermDefaults'] = table
data['PamSourceDefaults'] = {'read': bool(defaults['sources']['read'])}  # 数据源默认（IngestFlags.packageDefaultRead）；新装默认关，Core 回过的以 Core 为准
with open(sys.argv[1], 'wb') as stream:
    plistlib.dump(data, stream, sort_keys=False)
PY
}
configure_perm_defaults "$PLIST"
# OTA 版本号：CFBundleVersion = PAM_BUILD（发版脚本传入，与 Android versionCode 同号），没给就用 2026-01-01 起的分钟数（单调递增）
PAM_BUILD="${PAM_BUILD:-$(( ($(date +%s) - 1767225600) / 60 ))}"
plutil -replace CFBundleVersion -string "$PAM_BUILD" "$PLIST"
# 本机核按它认更新前起的旧代码（run-core 记进数据目录，renew-core 比对）
printf '%s\n' "$PAM_BUILD" > "$APP/Contents/Resources/Core/build"
# 显示版本号：PAM_DISPLAY_VERSION（发版序号脚本算的版本号），没给就用 VERSION；PAM_RELEASE_NOTES 是这一版的更新说明，设置 → 关于显示
VERSION_SUFFIX="$(python3 -I "$ROOT/../scripts/lib/variant_version.py" --suffix "$VARIANT")"
DISPLAY_VERSION="${PAM_DISPLAY_VERSION:-$(python3 -I "$ROOT/../scripts/lib/variant_version.py" --base "$VARIANT" 2>/dev/null || echo 0.0.0)}${VERSION_SUFFIX}"
plutil -replace CFBundleShortVersionString -string "$DISPLAY_VERSION" "$PLIST"
# 本机核的 core/BUILD_INFO.json：版本（带变体后缀）、sha、深链 scheme，以及配置档的 id 与新装默认值种子（seed）——Core 在新建 config.toml 时据它写 auto_login / relay_auto / 数据源 / 策略类默认
# （core/src/pam/conf/profile_seed.py；老数据目录不受影响）
mkdir -p "$APP/Contents/Resources/Core/core"
python3 -I "$ROOT/../scripts/lib/write_build_info.py" "$APP/Contents/Resources/Core/core/BUILD_INFO.json" --version "$DISPLAY_VERSION" \
  --sha "$(git -C "$ROOT" rev-parse --short=8 HEAD 2>/dev/null || true)" --url-scheme "$(variant_field "$VARIANT" url_scheme)" --profile-json "${FAMILIAR_PROFILE_JSON:?先调用 familiar_profile_compile}" \
  --launchd-label "$(variant_field "$VARIANT" launchd_label)" --app-name "$(variant_field "$VARIANT" app_name)"
plutil -replace PamReleaseNotes -string "${PAM_RELEASE_NOTES:-}" "$PLIST"
if [ "$LOCALE" = en ]; then  # Info.plist 里的默认权限提示也换成英文（InfoPlist.strings 之外再兜一层）
  while IFS= read -r line; do
    k="$(printf '%s' "$line" | sed -nE 's/^"?([A-Za-z]+)"? *= *"(.*)"; *$/\1/p')"
    v="$(printf '%s' "$line" | sed -nE 's/^"?([A-Za-z]+)"? *= *"(.*)"; *$/\2/p')"
    [ -n "$k" ] && plutil -replace "$k" -string "$v" "$PLIST"
  done < "$ROOT/Resources/en.lproj/InfoPlist.strings"
fi

copy_install_core "$APP" "$ROOT/../core/scripts"

# 占位图标：Resources/AppIcon.icns 存在就用；否则用系统通用 App 图标
if [ -f "$ROOT/Resources/AppIcon.icns" ]; then
  cp "$ROOT/Resources/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
else
  cp /System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/GenericApplicationIcon.icns \
     "$APP/Contents/Resources/AppIcon.icns" 2>/dev/null || true
fi

# 签名（BUG-02）：非 `-` 的身份必须解析成钥匙串里**唯一**一张有效证书，解析不出来 exit 2；
# 只有显式 PAM_SIGN_IDENTITY=- 才 ad-hoc（开发机自测），绝不因为「找不到证书」悄悄降级。
if [ "$SIGN_IDENTITY" = "-" ]; then
  SIGN_SHA=""
  echo "签名：ad-hoc（显式 PAM_SIGN_IDENTITY=-；这个包不能发给别人）" >&2
else
  SIGN_SHA="$(resolve_sign_identity "$SIGN_IDENTITY")" \
    || { echo "签名证书解析失败：不发 ad-hoc 包。要么换一张在钥匙串里的证书（PAM_SIGN_IDENTITY=<40 位 SHA-1 或全名>），要么显式 PAM_SIGN_IDENTITY=-" >&2; exit 2; }
  SIGN_IDENTITY="$SIGN_SHA"
fi
codesign --force --deep --timestamp=none -s "${SIGN_SHA:--}" "$APP"
codesign --verify --deep --strict "$APP"
# 签名成品回读：Identifier 必须是本档 bundle id；证书签名还必须有 Authority=、不能是 adhoc（BUG-02）
verify_signature "$APP"
# 成品身份断言：签完再读一遍 Info.plist（不是读脚本里的变量），bundle id / 名字对不上就 exit 2，不产出可发布的包
assert_app_identity "$APP"
# E6：证书签名的包可按环境变量补一道公证（ASC Key 齐了才跑；ad-hoc 包永远不公证）
if [ "$SIGN_IDENTITY" != "-" ]; then
  notarize_app "$APP" "$OUT/$PROFILE/.notarize-$(basename "$APP").zip" || exit 2
fi
# 老路径 macos/build/<app_name>.app 指回最近一次构建的档目录：脚本与文档照旧找得到，但只有一份真产物（链接不占空间）
if [ -e "$APP_LINK" ] && [ ! -L "$APP_LINK" ]; then rm -rf "$APP_LINK"; fi
ln -sfn "$PROFILE/$APP_NAME.app" "$APP_LINK"
if [ "$SIGN_IDENTITY" = "-" ]; then echo "已构建并 ad-hoc 签名：$APP"; else echo "已构建并用证书签名（${SIGN_SHA}）：${APP}"; fi
echo "变体：PAM_GROUP=${PAM_GROUP}（$( [ "$PAM_GROUP" = 1 ] && echo '含团队功能' || echo '无团队版' )）；打包模式：$( [ -n "$SEED" ] && echo '离线全量首装（带 runtime-seed.tar.gz）' || echo '轻量 OTA' )"
echo "最近一次构建：${APP_LINK} -> ${PROFILE}/${APP_NAME}.app"
codesign -dr - "$APP" 2>/dev/null | sed -n 's/^designated => /DR: /p'
