#!/usr/bin/env python3
"""卸载清单里的身份事实 ← 配置档：`core/src/pam/data/uninstall_manifest.json` 里凡是「这个产品在这台机器上叫什么、
装在哪、数据放哪」的数组，都由这里按 profiles/*.toml 生成的，不再手写维护。

为什么要生成：清单手写时会和配置档各记一份身份，改档名 / 换 bundle id 之后清单悄悄落后——比如 official 档的
`app.familiar.mac` 在 `mac-app` 的 require_text 里匹配不上，卸载时 App 本体删不掉；新增的档（parallel、internal）
的 label / 数据目录 / updater 目录从来没进清单，用户机器上留一堆删不掉的残留。身份只有一个来源（配置档），
清单只是它在卸载面的投影，投影就得算出来。

来源（全部只读）：
  * profiles/*.toml → profiles/compile.py 编译出的 JSON（每次生成当场编译到临时目录，不读 profiles/out：
    那份是构建产物，留在仓库里会过期，读过期的档等于让 --check 说谎）。
    档集合 = profiles/*.toml 的 stem 排序，不写死：新增一档只加一个文件，这里自动认得它。
    编译带 --allow-missing-inject：未补全的 @inject 字段逐项跳过并在清单的 `_uncovered` 段列出来，宁缺勿错。
    子进程只拿到白名单环境变量（PATH / HOME / LANG / TMPDIR）：覆盖层要显式 --overlay DIR 才生效，
    机器上恰好设了 $FAMILIAR_OVERLAY_DIR 不会让 --check 变红，也不会把 internal 的真实 bundle id / label 提交进仓库。
  * core/src/pam/data/pre_rename_identity.json：改名前的历史标识符（旧 .app 名 / bundle id / label / 数据目录 / scheme /
    包名 / 安装目录 / product_name / updater 目录 / 可执行名）。老用户卸载时也要清干净，历史标识符只从这张表来，
    不写死在本文件里。
  * macos/Resources/Info.plist：`mac-app` 的守卫串（CFBundleExecutable）。它必须是一个「我们构建的每个 App 都含有的串」：
    bundle id 每档都不同、internal 档还是 @inject（生成时根本不知道），拿 bundle id 前缀做守卫必然漏；
    可执行文件名由构建脚本固定（macos/scripts/build_app.sh 的 EXE_NAME，各档各变体都是同一个），
    Info.plist 里原样写着它，于是「这个 .app 是不是我们构建的」与身份字段无关，谁也漏不掉。

生成哪些字段（其余内容——步骤顺序、op、patterns、platforms——仍是清单里手写的，本生成器只替换这些数组）：
  ports / vars.mac_apps / vars.mac_bundle_ids / mac-app.paths / mac-app.require_text / mac-lsregister.apps /
  mac-launchd.labels / mac-keychain.services / data-dirs.paths / relay-unclaim.data_dirs / uv-by-familiar.data_dirs /
  mac-app-data.paths / mac-tcc.bundle_ids / mac-defaults.domains /
  win-app-dir.paths / win-uninstaller.dirs+exes+registry_guids / win-credman.match_any / win-profile-data.paths / app-userdata.paths /
  win-protocol.keys / win-autostart.values / port-holder.ports / verify.<平台>
（ports 是全部档 identity.port 的并集：python 执行器的 kill_port 只认步骤自己的 ports，不读清单顶层，两处都写进去。
mac-keychain.services 按 macos/Sources/PamMac/FirstRun.swift 的规则（base + "." + bundleID，中文包沿用裸 base）
从所有档的 bundle id（含历史）派生；verify 段的 label / 数据目录 / 端口也从这同一份并集算，不再手写一份会过期的。）

字段顺序、数组顺序、JSON 排版都是确定的：同一份配置档 + 同一个覆盖层口径两次生成字节一致（--check 就靠这个）。
清单头记着生成口径：`"overlay": "none"` 或 `"overlay": "<路径>"`；--check 只在同一口径下比对。

怎么跑：python3 ops/ci/gen_identity_assets.py          重新生成（改完 profiles/*.toml 或清单结构后跑）
        python3 ops/ci/gen_identity_assets.py --check  生成物与配置档不一致时退出码 1（只比对，不写文件）
        python3 ops/ci/gen_identity_assets.py --overlay DIR   用私有覆盖层补全 internal 的身份（发布机用；
                                                             产出的清单不进仓库）
生成之后 cli/data/uninstall-manifest.json 由 node cli/scripts/sync-data.mjs 从这份复制，别忘了同步。
"""
import argparse
import copy
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MANIFEST = ROOT / "core" / "src" / "pam" / "data" / "uninstall_manifest.json"
LEGACY = ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json"
MAC_PLIST = ROOT / "macos" / "Resources" / "Info.plist"
COMPILE = ROOT / "profiles" / "compile.py"
PROFILES_DIR = ROOT / "profiles"

def profile_ids(directory: Path | None = None) -> tuple[str, ...]:
    """档集合 = profiles/*.toml 的 stem 排序（与 profiles/compile.py 的 profile_ids 同一口径），不写死元组：
    新加一个 extra.toml 只加一个文件，这个生成器自动认得它。"""
    return tuple(sorted(p.stem for p in (directory or PROFILES_DIR).glob("*.toml")))


PROFILES = profile_ids()
MAC_VARIANTS = ("zh", "en", "gov")
WIN_VARIANTS = ("zh", "en", "gov")
INJECT = "@inject"
# electron-builder getWindowsInstallationDirName（app-builder-lib/out/targets/targetUtil.js）：productFilename 只有完全
# 由这些字符组成才拿来当安装目录名，否则退回包的 sanitizedName
INSTALL_DIR_SAFE = re.compile(r"[-_+0-9a-zA-Z .]+")

# 调 compile.py 时允许传下去的环境变量：别的（FAMILIAR_OVERLAY_DIR / FAMILIAR_INJECT_* / FAMILIAR_PROFILE）
# 一律不继承——否则同一份配置档在装了覆盖层的机器上编译出另一套身份，「按提示重跑」就把私有身份写进仓库。
CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "TMPDIR")

# App 钥匙串条目按 bundle id 分开（macos/Sources/PamMac/FirstRun.swift:19-21 的 keychainService，CredentialVault 用另一条 base）：
# service = base（裸二进制 / 中文包 dev.yoli.pam.mac）或 base + "." + bundleID。
KEYCHAIN_BASES = ("dev.yoli.pam.refresh_token", "dev.yoli.pam.vault")
KEYCHAIN_BARE_BUNDLE_ID = "dev.yoli.pam.mac"

NOTE = ("身份字段（含 mac-keychain.services 与 verify 段的 label / 数据目录 / 端口）由 ops/ci/gen_identity_assets.py 按 profiles/*.toml 生成，"
        "不要手改：改身份去改配置档再重跑生成器；步骤顺序 / op / patterns 仍是本文件手写的，改结构请连同生成器一起改。"
        "`overlay` 记生成口径（none = 仓库里的投影；路径 = 发布机上用覆盖层补全过的产物，不进仓库），"
        "`_uncovered` 列的是覆盖层还没补的身份字段（那些字段的唯一性与清理范围都没被判定）。")

# App 自己的 ~/Library 目录（缓存 / 日志 / 网络存储 / WebKit / 窗口状态 / 应用支持），按名字与 bundle id 两个维度展开
_LOCATIONS = ("Application Support", "Caches", "Logs", "HTTPStorages", "WebKit", "Saved Application State")

# 不属于任何配置档、但卸载时必须清掉的 mac 身份：旧 HA 本地核（macos/Sources/PamMac/LocalCore.swift 的 label 常量，
# 数据 ~/.pam-core、端口 18810，Variant.usesLegacyCore 为真的变体才会装）。它没有配置档可读，只能在这里声明一次。
EXTRA_LAUNCHD_LABELS = ("uk.yoliyoli.pam-core",)
EXTRA_DATA_DIRS = ("~/.pam-core",)
# CLI 自己装的本机核数据目录（npx @yoliyoli/familiar install 那条路），也不属于任何配置档
CLI_DATA_DIR = "~/.pam-own"
BACKUP_DIR = "~/pam-backups"
INSTALL_SCRIPT = "/tmp/pam_install.sh"
# 生成器读什么：当场编译配置档，不读 profiles/out/*.json（那是构建产物，过期了会让 --check 说谎）
SOURCE_NOTE = "源：profiles/*.toml（当场编译，不读 profiles/out/*.json）"


def child_env() -> dict:
    """给 compile.py 的子进程环境：只有白名单里的键，覆盖层与注入变量一律不继承。"""
    return {k: os.environ[k] for k in CHILD_ENV_KEYS if k in os.environ}


def compile_profiles(outdir: Path, overlay: Path | None) -> dict[str, dict]:
    """全部档当场编译到 outdir：@inject 缺了照原样留着（后面逐字段跳过），编译本身失败才停。"""
    cmd_env = child_env()
    docs = {}
    for pid in PROFILES:
        cmd = [sys.executable, str(COMPILE), "--profile", pid, "--allow-missing-inject", "--out", str(outdir), "--quiet"]
        if overlay is not None:
            cmd += ["--overlay", str(overlay)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=cmd_env)
        if r.returncode != 0:
            sys.exit(f"profiles/compile.py 编译 {pid} 失败，清单没生成：\n{r.stderr.strip() or r.stdout.strip()}")
        docs[pid] = json.loads((outdir / f"{pid}.json").read_text(encoding="utf-8"))
    return docs


def guard_marker(legacy: dict) -> str:
    """mac-app 的守卫串：构建脚本固定的可执行文件名，各档各变体都写在 Info.plist 里（cf. 模块注释）。

    守卫串只能是一个字符串（两个执行器都只收一个），所以它必须同时覆盖装出去过的每一个包：
    pre_rename_identity.mac_executables 是历史值的唯一出处，当前值不在里面就说明换过可执行名——
    那老包匹配不上了，不能悄悄漏删，直接失败等人处理（先补历史值，再让执行器支持多值守卫）。
    """
    with open(MAC_PLIST, "rb") as f:
        exe = plistlib.load(f).get("CFBundleExecutable")
    if not isinstance(exe, str) or not exe:
        sys.exit(f"{MAC_PLIST.relative_to(ROOT)} 里没有 CFBundleExecutable：mac-app 的守卫串取不到值，清单没生成")
    history = legacy["mac_executables"]
    if exe not in history:
        sys.exit(f"CFBundleExecutable = {exe!r} 不在 pre_rename_identity.mac_executables {history} 里：可执行名换过，"
                 f"老 .app 会匹配不上【守卫串只收一个字符串】。先把旧值补进 pre_rename_identity.json，"
                 f"再让 uninstall_exec.py / cli/lib/uninstall.mjs 支持多值守卫，然后重跑。清单没生成。")
    return exe


def uniq(items: list) -> list:
    """去重且保序：产物顺序只由配置档顺序决定，两次生成才字节一致。"""
    seen, out = set(), []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def variants(docs: dict[str, dict], plat: str):
    """按配置档顺序、变体声明顺序走该端真实存在的变体（parallel 只有 windows 段，不会出现在 mac 里）。"""
    names = MAC_VARIANTS if plat == "mac" else WIN_VARIANTS
    for pid in PROFILES:
        table = docs[pid].get(plat) or {}
        for v in names:
            if isinstance(table.get(v), dict):
                yield pid, v, table[v]


def pick(pid: str, label: str, table: dict, key: str, missing: list[str]):
    """取一个身份字段：@inject 未补全或没写的跳过并记一行（internal 的 mac.gov.bundle_id 未补全），不用占位串猜值。"""
    val = table.get(key)
    if val is None or (isinstance(val, str) and val.startswith(INJECT)):
        missing.append(f"{pid} 的 {label}.{key} = {val}")
        return None
    return val


def collect(docs: dict[str, dict], missing: list[str]) -> tuple[list[dict], list[dict]]:
    mac, win = [], []
    for pid, v, table in variants(docs, "mac"):
        mac.append({k: pick(pid, f"mac.{v}", table, k, missing) for k in ("app_name", "bundle_id", "launchd_label", "data_dir", "support_dir", "port")})
    for pid, v, table in variants(docs, "windows"):
        win.append({k: pick(pid, f"windows.{v}", table, k, missing)
                    for k in ("product_name", "exe_name", "installer", "app_id", "nsis_guid", "updater_dir", "url_scheme", "data_dir", "port")})
    return mac, win


def keychain_services(bundle_ids: list[str]) -> list[str]:
    """按 FirstRun.keychainService 的规则从所有 bundle id（含历史）派生钥匙串 service 名。

    规则：bundleID 为空或是中文包 dev.yoli.pam.mac 时用裸 base（老用户不丢登录、不迁移）；否则 base + "." + bundleID。
    改名后 App 的 service 会从 dev.yoli.pam.refresh_token.dev.yoli.pam.mac.global 变成
    ...app.familiar.mac.global 之类，清单必须替它们也能删，否则令牌留在钥匙串里。
    """
    out: list[str] = []
    for base in KEYCHAIN_BASES:
        out.append(base)
        for bid in bundle_ids:
            if bid == KEYCHAIN_BARE_BUNDLE_ID:
                continue  # 裸 base 已经覆盖它
            out.append(f"{base}.{bid}")
    return uniq(out)


def verify_commands(data_dirs: list[str], app_paths: list[str], labels: list[str], services: list[str],
                    schemes: list[str], app_ids: list[str], updater_dirs: list[str], ports: list[int]) -> dict:
    """三端的「清理干净了吗」自检命令：label / 数据目录 / 端口都从生成用的同一份并集来，不手写第二份。

    形状保持每端 4 条（CLI 只是把它们打印给用户看，见 cli/lib/uninstall.mjs 的 verify 段），只换内容。
    """
    port_csv = ",".join(str(p) for p in ports)
    port_re = "|".join(str(p) for p in ports)
    # 路径都带引号：app 名里有空格（"Familiar 正式版.app"），不加引号这条命令本身就跑不对
    home_paths = [f'"$HOME/{d[2:]}"' for d in data_dirs] + [f'"$HOME/Applications/{n}.app"' for n in app_paths] \
        + [f'"/Applications/{n}.app"' for n in app_paths] + [f'"$HOME/{BACKUP_DIR[2:]}"']
    return {
        "darwin": [
            "launchctl list | grep -F " + " ".join(f"-e {lb}" for lb in labels),
            "ls -d " + " ".join(home_paths),
            "for s in " + " ".join(services) + '; do security find-generic-password -s "$s"; done',
            f"lsof -nP -iTCP:{port_csv} -sTCP:LISTEN",
        ],
        "linux": [
            "systemctl --user list-unit-files | grep -i -E 'pam|familiar'",
            "ls -d " + " ".join(f'"$HOME/{d[2:]}"' for d in data_dirs + [BACKUP_DIR]) + f" {INSTALL_SCRIPT}",
            f"ss -ltnp | grep -E '{port_re}'",
            "loginctl show-user $USER -p Linger",
        ],
        "win32": [
            "for %k in (" + " ".join(schemes) + ") do @reg query HKCU\\Software\\Classes\\%k",
            'reg query "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" | findstr /i '
            + " ".join(f'/C:"{aid}"' for aid in app_ids),
            "dir " + " ".join([f"%USERPROFILE%\\{d[2:]}" for d in data_dirs]
                              + [f"%LOCALAPPDATA%\\{u}" for u in updater_dirs]),
            'netstat -ano | findstr "' + " ".join(str(p) for p in ports) + '"',
        ],
    }


def install_dir_of(w: dict) -> str:
    """这一档 windows 变体装到 %LOCALAPPDATA%/Programs/<哪个目录>。

    算的是 electron-builder 的真实行为（app-builder-lib/out/targets/nsis/NsisTarget.js）：
    APP_FILENAME = getWindowsInstallationDirName(appInfo, !oneClick)，productFilename = executableName（build_win.mjs 把
    variants 的 exe_name 传给 executableName），所以开了 allowToChangeInstallationDirectory（oneClick: false）时安装目录
    就是 exe_name；只有 exe_name 含非法字符（getWindowsInstallationDirName 的 /^[-_+0-9a-zA-Z .]+$/）才退回包的
    sanitizedName（extraMetadata.name = <scheme>-windows）。数据目录名、product_name、installer（安装包文件名）都不参与。
    """
    exe = w.get("exe_name") or ""
    if exe and INSTALL_DIR_SAFE.fullmatch(exe):
        return f"${{LOCALAPPDATA}}/Programs/{exe}"
    return f"${{LOCALAPPDATA}}/Programs/{w['url_scheme']}-windows"


def uninstallers(win: list[dict], history: dict) -> tuple[list[str], list[str], list[str]]:
    """win-uninstaller 的多档：每档的（安装目录, 卸载程序名, NSIS guid）+ 改名前的那些安装目录，按下标对齐。

    卸载程序名 = NSIS 模板 common.nsh 的 UNINSTALL_FILENAME "Uninstall ${PRODUCT_FILENAME}.exe"，
    PRODUCT_FILENAME 就是 productFilename = exe_name（同上），不是 product_name / 显示名。
    改名前的目录按 pre_rename_identity.windows_install_dirs 来：老 build_win.mjs 用 ${exe_name.toLowerCase()}-windows
    拼目录，所以卸载程序名由目录名反推（Windows 文件系统不分大小写，"Uninstall puseofficial.exe" 命中 PuseOfficial.exe）。

    guid 是卸载面最后一条兜底的路：用户改过安装目录时默认目录里没有卸载程序，执行器按 guid 读
    HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\<guid> 的 UninstallString 才找得到它
    （NsisTarget.js: guid = options.guid；multiUser.nsh:9 UNINSTALL_REGISTRY_KEY）。改名前的那些安装目录没有
    历史 guid 可读（pre_rename_identity.json 里没有这张表），对应位置留空串：宁缺勿错，不拿别的档的 guid 猜。
    """
    rows: list[tuple[str, str, str]] = []
    for w in win:
        exe = w.get("exe_name")
        if not exe:
            continue  # exe_name 没取到（@inject 未补全）→ 记进 _uncovered，不猜
        rows.append((install_dir_of(w), f"Uninstall {exe}.exe", w.get("nsis_guid") or ""))
    for d in history["windows_install_dirs"]:
        stem = d[:-len("-windows")] if d.endswith("-windows") else d
        rows.append((f"${{LOCALAPPDATA}}/Programs/{d}", f"Uninstall {stem}.exe", ""))
    rows = uniq(rows)  # open 的 zh / en 两个变体装的是同一个目录、同一个卸载程序、同一个 guid
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]


def build(docs: dict[str, dict], legacy: dict, overlay: str) -> dict:
    """把全部档 + 历史标识符算成清单里那几组数组。返回 {字段路径: 值}，由 apply() 塞进清单。"""
    missing: list[str] = []
    mac, win = collect(docs, missing)

    app_names = uniq([m["app_name"] for m in mac if m["app_name"]])
    bundle_ids = uniq([m["bundle_id"] for m in mac if m["bundle_id"]])
    legacy_app_files = list(legacy["mac_app_names"])  # 带 .app 后缀的文件名
    legacy_app_names = uniq([n[:-4] if n.endswith(".app") else n for n in legacy_app_files])
    legacy_bundle_ids = list(legacy["mac_bundle_ids"])
    all_bundle_ids = uniq(bundle_ids + legacy_bundle_ids)
    all_names = uniq(app_names + legacy_app_names)

    mac_apps = []
    for name in app_names:
        mac_apps += [f"${{SYS_APPS}}/{name}.app", f"~/Applications/{name}.app"]
    for name in legacy_app_files:
        mac_apps += [f"${{SYS_APPS}}/{name}", f"~/Applications/{name}"]
    mac_apps = uniq(mac_apps)

    labels = uniq([m["launchd_label"] for m in mac if m["launchd_label"]] + list(legacy["launchd_labels"]) + list(EXTRA_LAUNCHD_LABELS))
    data_dir_names = uniq([m["data_dir"] for m in mac if m["data_dir"]] + [w["data_dir"] for w in win if w["data_dir"]]
                          + list(legacy["data_dirs"]))
    data_dirs = uniq([f"~/{d}" for d in data_dir_names] + [CLI_DATA_DIR] + list(EXTRA_DATA_DIRS))

    support_dirs = uniq([m["support_dir"] for m in mac if m["support_dir"]])
    mac_app_data = []
    for loc in _LOCATIONS:
        suffix = ".savedState" if loc == "Saved Application State" else ""
        dims = (support_dirs if loc == "Application Support" else []) + all_names + all_bundle_ids
        for d in dims:
            mac_app_data.append(f"~/Library/{loc}/{d}{suffix}")
    mac_app_data = uniq(mac_app_data)

    products = uniq([w["product_name"] for w in win if w["product_name"]])
    schemes = uniq([w["url_scheme"] for w in win if w["url_scheme"]])
    app_ids = uniq([w["app_id"] for w in win if w["app_id"]])
    updaters = uniq([w["updater_dir"] for w in win if w["updater_dir"]])
    services = keychain_services(all_bundle_ids)

    run_key = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"
    approved = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved\\Run"
    autostart = []
    for aid in uniq(app_ids + list(legacy["windows_app_ids"])):
        # 本体与看护两条开机项（windows/src/core-keeper.ts 的 KEEPER_LOGIN_NAME = "<app id>.core"）
        for name in (aid, f"{aid}.core"):
            autostart += [{"key": run_key, "name": name}, {"key": approved, "name": name}]

    # 端口：全部档 identity.port 的并集（python 的 kill_port 只认步骤自己的 ports，顶层 ports 是给 Node 的兜底）
    ports = sorted({p for p in [m["port"] for m in mac] + [w["port"] for w in win] if isinstance(p, int)})
    if not ports:
        sys.exit("一档端口都没取到：port-holder 会退回硬编码的 18820，清单没生成")

    uninstaller_dirs, uninstaller_exes, uninstaller_guids = uninstallers(win, legacy)
    if not uninstaller_dirs:
        sys.exit("一档 windows 卸载程序都没推出来（exe_name 都缺？）：win-uninstaller 不会跑，清单没生成")

    # 真实安装目录是 electron-builder 的 `Programs/<exe_name>`（APP_FILENAME 取 executableName，见 build_win.mjs 的 executableName），
    # 不是 `<scheme>-windows`；win-app-dir 与卸载程序的 dirs 必须是同一批，否则删的是不存在的目录。
    win_install_dirs = uniq(list(uninstaller_dirs))
    updater_all = uniq(updaters + list(legacy["windows_updater_dirs"]) + list(legacy["windows_updater_dirs_legacy"]))
    product_all = uniq(products + list(legacy["windows_product_names"]))
    scheme_all = uniq(schemes + list(legacy["url_schemes"]))
    app_id_all = uniq(app_ids + list(legacy["windows_app_ids"]))

    return {
        "overlay": overlay,
        "uncovered": missing,
        "ports": ports,
        "vars.mac_apps": mac_apps,
        "vars.mac_bundle_ids": all_bundle_ids,
        "mac-app.paths": mac_apps,
        "mac-app.require_text": {"file": "Contents/Info.plist", "contains": guard_marker(legacy)},
        "mac-lsregister.apps": mac_apps,
        "mac-launchd.labels": [{"label": lb, "plist": f"~/Library/LaunchAgents/{lb}.plist"} for lb in labels],
        "mac-keychain.services": services,
        "data-dirs.paths": data_dirs,
        "relay-unclaim.data_dirs": data_dirs,
        "uv-by-familiar.data_dirs": data_dirs,
        "mac-app-data.paths": mac_app_data,
        "mac-tcc.bundle_ids": all_bundle_ids,
        "mac-defaults.domains": all_bundle_ids,
        # 归属判据的根也写进 kill 步骤：Core 的清理进程（machine.uninstall）只拿得到非 app_level 的步骤，
        # 拿不到 mac-app / win-app-dir，roots 不能只从那两步推（否则自家 App 里的进程会被判成「不是我们的」）
        "mac-kill.own_roots": mac_apps,
        "win-kill.own_roots": uniq(win_install_dirs + uninstaller_dirs),
        "win-app-dir.paths": win_install_dirs,
        "win-uninstaller.dirs": uninstaller_dirs,
        "win-uninstaller.exes": uninstaller_exes,
        "win-uninstaller.registry_guids": uninstaller_guids,
        "win-profile-data.paths": [f"${{LOCALAPPDATA}}/{u}" for u in updater_all],
        "app-userdata.paths": [f"${{{env}}}/{p}" for p in product_all for env in ("APPDATA", "LOCALAPPDATA")],
        "win-protocol.keys": [f"HKCU\\Software\\Classes\\{s}" for s in scheme_all],
        "win-autostart.values": autostart,
        "port-holder.ports": ports,
        "win-credman.match_any": app_id_all,
        "verify": verify_commands(data_dirs, all_names, labels, services, scheme_all, app_id_all, updater_all, ports),
    }


def apply(manifest: dict, gen: dict) -> dict:
    """把生成的数组塞回清单：只替换这些字段，其余键与顺序原样保留。"""
    manifest = copy.deepcopy(manifest)  # 不就地改：--check 要拿原文件比对
    out = {"_generated": NOTE, "overlay": gen["overlay"], "_uncovered": gen["uncovered"]}
    for k, v in manifest.items():
        if k not in out:
            out[k] = v
    by_id = {s["id"]: s for s in out["steps"]}
    out["vars"]["mac_apps"] = gen["vars.mac_apps"]
    out["vars"]["mac_bundle_ids"] = gen["vars.mac_bundle_ids"]
    out["ports"] = gen["ports"]
    out["verify"] = gen["verify"]
    for path in ("port-holder.ports", "mac-app.paths", "mac-app.require_text", "mac-lsregister.apps", "mac-launchd.labels",
                 "mac-keychain.services", "data-dirs.paths", "relay-unclaim.data_dirs", "uv-by-familiar.data_dirs",
                 "mac-app-data.paths", "mac-tcc.bundle_ids", "mac-defaults.domains", "win-app-dir.paths",
                 "mac-kill.own_roots", "win-kill.own_roots",
                 "win-uninstaller.dirs", "win-uninstaller.exes", "win-uninstaller.registry_guids", "win-credman.match_any",
                 "win-profile-data.paths", "app-userdata.paths",
                 "win-protocol.keys", "win-autostart.values"):
        step, key = path.split(".", 1)
        if step not in by_id:
            sys.exit(f"清单里没有步骤 {step}（字段 {path} 的落点）：先补步骤再生成")
        by_id[step][key] = gen[path]
    # 换了形状就别把旧槽位留在清单里（dir/exe、match）：执行器两种形状都读，两套值同时存在只会让「哪份是真」说不清
    for stale in (("win-uninstaller", "dir"), ("win-uninstaller", "exe"), ("win-credman", "match")):
        by_id.get(stale[0], {}).pop(stale[1], None)
    return out


def render(manifest: dict, docs: dict[str, dict], legacy: dict, overlay: str) -> tuple[dict, str, dict]:
    """清单 → (生成后的清单, 要写出的字节, 生成结果)；生成结果里的 uncovered 是要打印的未覆盖项。"""
    gen = build(docs, legacy, overlay)
    data = apply(manifest, gen)
    return data, json.dumps(data, ensure_ascii=False, indent=2) + "\n", gen


def selfcheck(data: dict, docs: dict[str, dict], legacy: dict) -> list[str]:
    """生成完自己核一遍：每档 identity 里补全了的 app 名 / bundle id / label / 数据目录，产物里都得找得到。
    宁缺勿错不等于可以漏：漏了就是清单又一次悄悄落后于配置档，正是这个生成器要消掉的东西。"""
    body = {k: v for k, v in data.items() if k != "_uncovered"}  # _uncovered 那段就是「没补全」的清单本身
    text = json.dumps(body, ensure_ascii=False)
    problems = []
    for pid in PROFILES:
        doc = docs[pid]
        for plat, keys in (("mac", ("app_name", "bundle_id", "launchd_label", "support_dir")),
                           ("windows", ("product_name", "app_id", "url_scheme", "updater_dir"))):
            table = doc.get(plat) or {}
            names = MAC_VARIANTS if plat == "mac" else WIN_VARIANTS
            for v in names:
                variant = table.get(v)
                if not isinstance(variant, dict):
                    continue
                for key in keys:
                    val = variant.get(key)
                    if not isinstance(val, str) or val.startswith(INJECT):
                        continue  # 未补全的字段不参与（build() 已经记进 _uncovered）
                    if val not in text:
                        problems.append(f"{pid} 的 {plat}.{v}.{key} = {val!r} 没进产物")
                data_dir = variant.get("data_dir")
                if isinstance(data_dir, str) and not data_dir.startswith(INJECT) and f"~/{data_dir}" not in text:
                    problems.append(f"{pid} 的 {plat}.{v}.data_dir = {data_dir!r} 没进产物")
    legacy_needles = {
        "mac_executables": [next(s for s in data["steps"] if s["id"] == "mac-app")["require_text"]["contains"]],
        "windows_install_dirs": [f"${{LOCALAPPDATA}}/Programs/{d}" for d in legacy["windows_install_dirs"]],
        "windows_product_names": [f"${{APPDATA}}/{p}" for p in legacy["windows_product_names"]],
        "windows_updater_dirs_legacy": [f"${{LOCALAPPDATA}}/{d}" for d in legacy["windows_updater_dirs_legacy"]],
    }
    for w in (v for _pid, _v, v in variants(docs, "windows")):
        exe_name = w.get("exe_name")
        if isinstance(exe_name, str) and not exe_name.startswith(INJECT) and f"Uninstall {exe_name}.exe" not in text:
            problems.append(f"windows 变体的卸载程序 Uninstall {exe_name}.exe 没进产物")
    for field, needles in legacy_needles.items():
        for needle in needles:
            if needle not in text:
                problems.append(f"pre_rename_identity.{field} 的 {needle!r} 没进产物")
    if INJECT in text:
        problems.append(f"产物里带了未补全的占位串 {INJECT}：宁缺勿错，跳过它而不是写进清单")
    return problems


def lookup(doc: dict, path: str):
    """按生成器的字段路径取值：ports（清单顶层）/ vars.<键> / <步骤 id>.<键> / <顶层段>.<键>（verify）"""
    head, _, tail = path.partition(".")
    if not tail:
        return doc.get(head)
    if head == "vars":
        return (doc.get("vars") or {}).get(tail)
    steps = {s["id"]: s for s in doc.get("steps", [])}
    if head in steps:
        return steps[head].get(tail)
    return (doc.get(head) or {}).get(tail)


def drift(current: dict, data: dict, gen_fields: list[str]) -> list[str]:
    """--check 不一致时指出是哪几段漂了（按字段报，不整份 diff）"""
    out = [path for path in gen_fields if lookup(current, path) != lookup(data, path)]
    if current.get("_generated") != data.get("_generated"):
        out.append("_generated（文件头的生成说明）")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="按配置档生成卸载清单里的身份字段（App 路径 / bundle id / label / 数据目录 / 缓存 / updater 目录 / 协议键 / 钥匙串 service / verify）。")
    ap.add_argument("--check", action="store_true", help="只比对：清单与配置档不一致时退出码 1，并列出漂移的字段")
    ap.add_argument("--overlay", default=None, help="覆盖层目录（补全 @inject；不传就是 none，不继承 $FAMILIAR_OVERLAY_DIR）")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)

    overlay_path = Path(a.overlay).resolve() if a.overlay else None
    overlay_label = "none" if overlay_path is None else str(overlay_path)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    legacy = json.loads(LEGACY.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        docs = compile_profiles(Path(tmp), overlay_path)
    data, text, gen = render(manifest, docs, legacy, overlay_label)
    for line in gen["uncovered"]:
        print(f"跳过：{line} 未补全")
    print(SOURCE_NOTE)
    print(f"覆盖层：{overlay_label}")
    if overlay_path is not None and not a.check:
        print("！这份清单是用覆盖层生成的：它含真实身份，只给发布机用，不要把这份产物提交进仓库。"
              "（仓库里那份必须是 --overlay 不传、overlay=none 的投影）")
    problems = selfcheck(data, docs, legacy)
    if problems:
        print("生成结果自检失败（清单会漏身份，没写出）：\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1

    if a.check:
        current_overlay = manifest.get("overlay")
        if current_overlay != overlay_label:
            print(f"清单是在 overlay={current_overlay} 下生成的，这次 overlay={overlay_label}：口径不同不比对。"
                  f"要改用同一口径（不传 --overlay 就是 none）后重跑。", file=sys.stderr)
            return 1
        stale = drift(manifest, data, [k for k in gen if k != "uncovered"] + ["_uncovered"])
        if stale or MANIFEST.read_text(encoding="utf-8") != text:
            print("清单和配置档不一致，运行 python3 ops/ci/gen_identity_assets.py：" + ("\n  " + "\n  ".join(stale) if stale else "（只有排版差异）"))
            return 1
        print(f"卸载清单：一致（{len(PROFILES)} 档身份，overlay={overlay_label}，"
              f"{len(gen['uncovered'])} 项未补全记在 _uncovered；字段按 profiles/*.toml 生成）")
        return 0

    MANIFEST.write_text(text, encoding="utf-8")
    print(f"卸载清单：已生成（{MANIFEST.relative_to(ROOT)}；{len(PROFILES)} 档，overlay={overlay_label}，"
          f"{len(gen['uncovered'])} 项未补全记在 _uncovered）")
    print("cli/data/uninstall-manifest.json 记得同步：node cli/scripts/sync-data.mjs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
