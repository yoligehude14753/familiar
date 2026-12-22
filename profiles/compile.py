#!/usr/bin/env python3
"""配置档编译器（仅标准库，需要 Python ≥ 3.11 的 tomllib）。

读 profiles/<档>.toml → 校验必填项 → 用覆盖层补全 @inject:<键> 占位 → 输出各端构建脚本读的文件：
  <out>/<档>.json   各端读这份（macOS build_app.sh、Android build.gradle.kts、Windows build_win.mjs、web、版本脚本）；
                    其中 identity 段是这一档身份的唯一读出点（app 名 / 包名 / 数据目录 / label / 端口 / scheme / 变体）
  <out>/<档>.env    构建配置文件（familiar.env 写法，只含非空的地址与口令；含口令，权限 600）；build_env.sh / build_env.mjs 读它
默认输出目录 profiles/out/（已在 .gitignore）。

用法：
  python3 profiles/compile.py --profile open                 编译一个档（默认 open）
  python3 profiles/compile.py --profile open --get mac.zh.bundle_id   编译后只打印一个字段（构建脚本用，加 --quiet 免日志）
  python3 profiles/compile.py --check --all                  只校验（不写文件）：结构 + 跨档身份唯一；缺 @inject 即非 0
  python3 profiles/compile.py --check --all --allow-missing-inject    同上，但缺的 @inject 只报告、不判失败
  python3 profiles/compile.py --check --all --allow-missing-inject --strict   发布口径：唯一性还有「未判定」项就非 0
  python3 profiles/compile.py --profile internal --allow-missing-inject --out /tmp/x   缺的 @inject 原样保留，JSON 里 complete=false

--check 与 --allow-missing-inject 是两件事，不要混：
  --check                什么都不写，只判（结构、跨档唯一性、@inject 是否补齐）。缺 @inject 一律非 0，跟真正打包时的口径一致。
  --allow-missing-inject 唯一的放行开关：缺的 @inject 原样留在结果里（complete=false），退出码不受它影响。
                         只给端上静态测试与本地预览用；构建 / 发版脚本不许带它，否则会把没补全的身份打进产物。

@inject 的来源（后者覆盖前者）：
  1. $FAMILIAR_OVERLAY_DIR/profiles/inject.toml                 所有档共用的键
  2. $FAMILIAR_OVERLAY_DIR/profiles/<档>.inject.toml            只给这个档的键（出现本档没声明的键 = 报错，覆盖层只补洞、不加东西）
  3. 环境变量 FAMILIAR_INJECT_<键名大写>
规则：open 档不允许出现任何 @inject；官方档与 internal 的 @inject 必须全部补全，否则退出 1（--check 同样退出 1）。
覆盖层不能改上游已写定的值，只能补 @inject 占位。
跨档唯一性只在 --all 时判（需要全集）：mac / windows 按 (平台, 字段, 值) 比，变体不进键（变体不是安装位置）；
端口按 (平台, 端口) 单独判；android 保留变体（包名就是独立 App）。覆盖层补出来的值同样参与判定；
还是 @inject 的字段记「未判定」并在结论行里列出，--strict 下未判定即非 0。
档集合不写死：profiles/*.toml 的 stem 排序就是这个集合（新增一档只加一个文件）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
try:  # 3.11+ 自带；构建机（daheng）仍是 3.10，退回 tomli
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        # 调用方常用 python3 -I（隔离模式，不加载 user site-packages），daheng 上 tomli 是 pip3 install --user 装的：
        # 这里显式补一次用户目录，让 -I 也能用。
        import site
        import sys as _sys
        for _p in {site.getusersitepackages(), *site.getsitepackages()}:
            if _p and _p not in _sys.path:
                _sys.path.append(_p)
        import tomli as tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCHEMA = 1


def profile_ids() -> tuple[str, ...]:
    """档集合 = profiles/*.toml 的 stem 排序：新增一档只加一个文件，编译器 / 两个生成器同时认得它。

    手写元组会让新档「文件在、谁也不认」——--check --all 全绿而新档根本不进任何全集。
    """
    return tuple(sorted(p.stem for p in HERE.glob("*.toml")))


# 模块级快照给只读的调用方（scripts/lib/variant_version.py、core/tests/test_ratchet_scheme.py）；
# main() 每次重新 glob，同进程里新加一个档文件也能立刻生效。
PROFILES = profile_ids()
INJECT_PREFIX = "@inject"
INJECT_RE = re.compile(r"^@inject:([a-z][a-z0-9_]*)$")
# 口令类键：只写进 <档>.env，不进 <档>.json
SECRET_KEYS = {"relay_join_token"}

# network 键 → 配置表（core/src/pam/data/config_table.json）里的变量名；bootstrap 是构建选项，不进 familiar.env
# PAM_PUBLIC_BASE（公开安装包前缀）只由私有覆盖层的发布脚本读取，不编译进任何档。
NETWORK_ENV = {
    "site_url": "PAM_SITE_URL",
    "relay_url": "PAM_RELAY_URL",
    "relay_backup_urls": "PAM_RELAY_BACKUP_URLS",
    "share_relay_url": "PAM_SHARE_RELAY_URL",
    "free_compute_relay_url": "PAM_FREE_COMPUTE_RELAY_URL",
    "dist_urls": "PAM_DIST_URL",
    "inspiration_url": "PAM_INSPIRATION_URL",
    "mcp_catalog_url": "PAM_MCP_CATALOG_URL",
    "update_sites": "PAM_UPDATE_SITES",
    "relay_join_token": "PAM_RELAY_JOIN_TOKEN",
    "report_upload_url": "PAM_REPORT_UPLOAD_URL",  # D8：问题报告上传入口（阿里云 FC 预签名），开源档留空 = 只存本机
}
NETWORK_KEYS = tuple(NETWORK_ENV) + ("bootstrap",)

REQUIRED = {
    "mac": {"app_name": str, "bundle_id": str, "locale": str, "data_dir": str, "launchd_label": str, "port": int,
            "url_scheme": str, "support_dir": str, "ota_channel": str},
    "android": {"app_id": str, "label": str, "url_scheme": str, "site_host": str, "ota_channel": str},
    "windows": {"product_name": str, "exe_name": str, "app_id": str, "nsis_guid": str, "installer": str, "data_dir": str,
                "port": int, "url_scheme": str, "updater_dir": str, "ota_channel": str},
}
OPTIONAL_BOOL = {"mac": ("engine_autosetup", "relay_auto"), "android": (), "windows": ("engine_autosetup", "relay_auto", "public_update")}
VARIANTS = {"mac": ("zh", "en", "gov"), "android": ("cn", "global", "gov"), "windows": ("zh", "en", "gov")}
PLATFORMS = ("mac", "android", "windows")
# 跨档必须唯一的身份字段（--all 判）。都决定「构建机上的产物路径」或「用户机上的安装位置 / 后台服务」：
#   app_name（mac）/ product_name（windows）：.app 目录名、Windows 安装目录与快捷方式；bundle_id / app_id：系统里的产品标识；
#   launchd_label：后台服务；data_dir：数据与配置；url_scheme：深链注册；updater_dir：Windows 更新包目录。
# 不在此列的都不是身份：android.label 与 windows 的 exe_name / installer 只决定图标下的文字与目录内的文件名（产物路径由打包脚本按档分目录）。
#
# 键是 (平台, 字段, 值)，变体不进键——变体不是安装位置：同一档里的 zh / en 是同一产品的两种语言构建
# （open 的 zh / en 共用同一个数据目录、后台服务与端口是有意的）。两档之间只要值是同一个，
# 就是两个产品抢同一个安装位置 / 后台服务 / 产物路径，跟它挂在哪个变体上无关。
# 唯一保留变体的是 android：包名就是独立 App，同机可以并存，同名是不同变体各自的包名。
IDENTITY_KEYS = {
    "mac": ("app_name", "bundle_id", "launchd_label", "data_dir", "url_scheme"),
    "android": ("app_id", "url_scheme"),
    # exe_name 决定 electron-builder 的安装目录与卸载程序名（Programs\\<exe_name>、Uninstall <exe_name>.exe），
    # installer 决定 Setup 包名与残留；两者都与「装在哪」直接相关，不能只在各自档里自洽。
    "windows": ("product_name", "app_id", "data_dir", "url_scheme", "updater_dir", "exe_name"),
}
# port 是整机资源，单独判：同一平台上两档不能占同一个端口（mac 与 windows 不会在同一台机器上同时跑核，
# 所以按平台判；同一档的两个语言变体共用一个端口是有意的）。
PORT_KEY = "port"
# 同一档同一端里，两个变体声明了不同的系统身份（bundle_id / app_id）就是两个独立的 App：
# 这时同名会让两个构建产物写到同一个路径（macos/build/<app_name>.app、Windows 安装目录）。
VARIANT_IDENTITY = {"mac": "bundle_id", "windows": "app_id"}
SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*$")
APPID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_-]+)+$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# 默认值集（[defaults]，B10 / B36）：端上三档的能力清单必须与各端代码一致（core/tests/test_profile_defaults.py 逐项核对）
ANDROID_PERM_GROUPS = ("contacts", "contacts_write", "calendar", "calendar_write", "sms", "sms_send", "call_log", "phone_call",
                       "photos", "notifications", "notifications_action", "health", "browser", "screen_read", "screen_control", "location")
MAC_PERM_CAPS = ("computer_control", "system_run", "files_read", "files_write", "clipboard_read", "clipboard_write", "location")
PERM_MODES = ("ask", "allow", "deny")


class ProfileError(Exception):
    pass


def load_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ProfileError(f"{path}：读不了或不是合法 TOML：{e}") from e


def walk(node, path=()):
    """遍历所有叶子，产出 (路径元组, 值)。"""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, path + (k,))
    else:
        yield path, node


def set_path(node: dict, path: tuple, value) -> None:
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value


def collect_injects(doc: dict) -> dict[str, tuple]:
    """键名 → 路径。占位只允许 @inject:<键名>（小写字母、数字、下划线），别的 @inject 写法报错。"""
    found: dict[str, tuple] = {}
    for path, v in walk(doc):
        if isinstance(v, str) and v.startswith(INJECT_PREFIX):
            m = INJECT_RE.match(v)
            if not m:
                raise ProfileError(f"{'.'.join(path)}：占位只允许 @inject:<键名> 的写法，实际是 {v!r}")
            key = m.group(1)
            if key in found:
                raise ProfileError(f"{'.'.join(path)}：@inject 键 {key} 在档里出现了两次（{'.'.join(found[key])}）")
            found[key] = path
    return found


def overlay_values(profile_id: str, overlay_dir: Path | None, declared: set[str]) -> dict[str, object]:
    vals: dict[str, object] = {}
    if overlay_dir:
        shared = overlay_dir / "profiles" / "inject.toml"
        per = overlay_dir / "profiles" / f"{profile_id}.inject.toml"
        for f, strict in ((shared, False), (per, True)):
            if not f.is_file():
                continue
            doc = load_toml(f)
            doc = doc.get("inject", doc) if isinstance(doc.get("inject"), dict) else doc
            for k, v in doc.items():
                if not isinstance(v, (str, int, bool)):
                    raise ProfileError(f"{f}：{k} 只能是字符串、整数或布尔")
                if strict and k not in declared:
                    raise ProfileError(f"{f}：{k} 不是档 {profile_id} 声明的 @inject 键（覆盖层只能补占位，不能新增）")
                vals[k] = v
    for key in declared:
        env = os.environ.get("FAMILIAR_INJECT_" + key.upper())
        if env is not None:
            vals[key] = env
    return vals


def validate_url_list(label: str, value: str, origin_only: bool = False) -> None:
    for u in re.split(r"[,\s]+", value.strip()):
        if not u:
            continue
        m = re.match(r"^(https?)://([^/?#@]+)(/[^?#]*)?$", u)
        if not m:
            raise ProfileError(f"{label}：不是合法地址（要 https://域名，无凭据、查询、片段）：{u}")
        host = m.group(2).split(":")[0]
        if m.group(1) == "http" and host not in ("localhost", "127.0.0.1", "[::1]"):
            raise ProfileError(f"{label}：要写成 https://域名：{u}")
        if origin_only and m.group(3) not in (None, "", "/"):
            raise ProfileError(f"{label}：只写 https://域名，不带路径：{u}")


def validate(doc: dict, profile_id: str, complete: bool) -> None:
    """结构与取值校验。complete=False 时 @inject 占位的字段只检查「占位合法」，不检查取值。"""
    if doc.get("schema") != SCHEMA:
        raise ProfileError(f"schema 必须是 {SCHEMA}")
    if doc.get("id") != profile_id:
        raise ProfileError(f"档内 id={doc.get('id')!r} 与文件名 {profile_id!r} 不一致")
    core = doc.get("core")
    channel = core.get("ota_channel") if isinstance(core, dict) else None
    if not isinstance(channel, str) or set(core) != {"ota_channel"} or (channel and not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", channel)):
        raise ProfileError("[core] 必须含 ota_channel（小写字母、数字、连字符；空串停用 Core 更新）")
    if profile_id != "open" and channel == "src":
        raise ProfileError("非 open 档不能使用 core-src 更新渠道")
    net = doc.get("network")
    if not isinstance(net, dict) or set(net) != set(NETWORK_KEYS):
        raise ProfileError(f"[network] 必须恰好含这些键：{', '.join(NETWORK_KEYS)}")
    pending = lambda v: isinstance(v, str) and v.startswith(INJECT_PREFIX)  # noqa: E731
    for k, v in net.items():
        if not isinstance(v, str):
            raise ProfileError(f"network.{k} 必须是字符串")
        if pending(v):
            continue
        if k == "relay_join_token":
            if v and not TOKEN_RE.match(v):
                raise ProfileError("network.relay_join_token 只能含字母、数字、. _ -")
        elif k == "bootstrap" or k.endswith("urls") or k == "update_sites":
            validate_url_list(f"network.{k}", v)
        else:
            validate_url_list(f"network.{k}", v, origin_only=k in ("site_url", "relay_url"))
    seen_any = False
    for plat, req in REQUIRED.items():
        table = doc.get(plat)
        if table is None:
            continue
        seen_any = True
        if not isinstance(table, dict):
            raise ProfileError(f"[{plat}] 必须是表")
        if plat == "android":
            base = table.get("base_app_id")
            if not isinstance(base, str) or not base:
                raise ProfileError("android.base_app_id 必填（各渠道 app_id 都必须以它开头，后缀＝渠道差异）")
        for vname, v in table.items():
            if plat == "android" and vname == "base_app_id":
                continue
            if vname not in VARIANTS[plat]:
                raise ProfileError(f"{plat}.{vname}：变体名只能是 {'/'.join(VARIANTS[plat])}")
            if not isinstance(v, dict):
                raise ProfileError(f"{plat}.{vname} 必须是表")
            for field, typ in req.items():
                if field not in v:
                    raise ProfileError(f"{plat}.{vname}.{field} 必填")
                x = v[field]
                if pending(x):
                    continue
                if not isinstance(x, typ) or isinstance(x, bool):
                    raise ProfileError(f"{plat}.{vname}.{field} 必须是 {typ.__name__}，实际 {x!r}")
                if field == "url_scheme" and not SCHEME_RE.match(x):
                    raise ProfileError(f"{plat}.{vname}.url_scheme 不合法：{x!r}")
                if field == "app_id" and plat == "android" and not APPID_RE.match(x):
                    raise ProfileError(f"{plat}.{vname}.app_id 不合法：{x!r}")
                if field in ("port",) and not (1024 <= x <= 65535):
                    raise ProfileError(f"{plat}.{vname}.port 超出 1024-65535：{x}")
                if field in ("locale",) and x not in ("zh", "en"):
                    raise ProfileError(f"{plat}.{vname}.locale 只能是 zh / en")
            extra = set(v) - set(req) - set(OPTIONAL_BOOL[plat])
            if extra:
                raise ProfileError(f"{plat}.{vname}：未知字段 {sorted(extra)}")
            for b in OPTIONAL_BOOL[plat]:
                if b in v and not isinstance(v[b], bool):
                    raise ProfileError(f"{plat}.{vname}.{b} 必须是布尔")
            if plat == "android" and complete and not pending(v["app_id"]) and not pending(table["base_app_id"]):
                if not v["app_id"].startswith(table["base_app_id"]):
                    raise ProfileError(f"android.{vname}.app_id 必须以 base_app_id（{table['base_app_id']}）开头")
    if not seen_any:
        raise ProfileError("至少要有 mac / android / windows 之一")
    for tname in ("version_base", "version_suffix"):
        t = doc.get(tname, {})
        if not isinstance(t, dict) or not all(isinstance(x, str) for x in t.values()):
            raise ProfileError(f"[{tname}] 必须是 变体名 → 字符串")
    validate_defaults(doc.get("defaults"))
    allowed = {"schema", "id", "description", "network", "core", "defaults", "mac", "android", "windows", "version_base", "version_suffix"}
    if set(doc) - allowed:
        raise ProfileError(f"未知顶层键：{sorted(set(doc) - allowed)}")
    if profile_id == "open":
        for field in ("bootstrap", "relay_join_token"):
            if net[field] != "":
                raise ProfileError(f"open 档的 network.{field} 必须为空（不带官方入口与口令）")


DEFAULTS_KEYS = {"policy_version", "permissions", "sources", "agent_ingest", "auth", "gateway", "engines", "feed", "modules", "policies"}
# 新数据目录 config.toml 的种子键（表 → 键 → 类型）：值写在档的 [defaults.<表>]，Core 在新建 config.toml 时叠上去（core/src/pam/conf/profile_seed.py）
CORE_CONFIG_KEYS = {
    "auth": {"auto_login": bool},
    "gateway": {"relay_auto": bool},
    "engines": {"autosetup": bool},
    "feed": {"include_machine_status": bool},
}
POLICY_DIR = ROOT / "core" / "src" / "pam" / "prompts" / "policies"
REGISTRY = ROOT / "core" / "src" / "pam" / "modules" / "REGISTRY.toml"


def registry_modules() -> dict[str, dict]:
    return {m["id"]: m for m in load_toml(REGISTRY).get("module", [])}


def policy_leaf(domain: str, dotted: str):
    """包内策略文件里这个键的当前值；文件或键不存在抛 ProfileError（档里写的策略键必须真实存在，防止拼错或包里改名后档悬空）。"""
    f = POLICY_DIR / f"{domain}.toml"
    if not f.is_file():
        raise ProfileError(f"defaults.policies.{domain}：包里没有 policies/{domain}.toml")
    cur = load_toml(f)
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ProfileError(f"defaults.policies.{domain}.{dotted}：policies/{domain}.toml 里没有这个键")
        cur = cur[part]
    return cur


def validate_defaults(d) -> None:
    """[defaults]：policy_version、permissions（mode + android / mac 逐项覆盖）、sources.read、agent_ingest.enabled、
    auth / gateway / engines / feed（新数据目录 config.toml 种子）、modules（与注册表默认不同的模块开关）、policies（新数据目录策略默认），全部必填。"""
    if not isinstance(d, dict):
        raise ProfileError("缺 [defaults]（默认值集：权限三档、数据源、读其他 AI 工具会话、认证、中继、模块、策略）")
    if set(d) != DEFAULTS_KEYS:
        raise ProfileError(f"[defaults] 必须恰好含 {', '.join(sorted(DEFAULTS_KEYS))}")
    pv = d["policy_version"]
    if not isinstance(pv, int) or isinstance(pv, bool) or pv < 1:
        raise ProfileError("defaults.policy_version 必须是 ≥1 的整数")
    perm = d["permissions"]
    if not isinstance(perm, dict) or perm.get("mode") not in PERM_MODES:
        raise ProfileError(f"defaults.permissions.mode 必须是 {'/'.join(PERM_MODES)}")
    for plat, names in (("android", ANDROID_PERM_GROUPS), ("mac", MAC_PERM_CAPS)):
        t = perm.get(plat)
        if not isinstance(t, dict):
            raise ProfileError(f"缺 [defaults.permissions.{plat}]（没有例外也要写空表）")
        for k, v in t.items():
            if k not in names:
                raise ProfileError(f"defaults.permissions.{plat}.{k}：不认识的{'组' if plat == 'android' else '能力'}（可选：{', '.join(names)}）")
            if v not in PERM_MODES:
                raise ProfileError(f"defaults.permissions.{plat}.{k} 必须是 {'/'.join(PERM_MODES)}")
    if set(perm) != {"mode", "android", "mac"}:
        raise ProfileError("[defaults.permissions] 只能含 mode、android、mac")
    for sec, key in (("sources", "read"), ("agent_ingest", "enabled")):
        t = d[sec]
        if not isinstance(t, dict) or set(t) != {key} or not isinstance(t[key], bool):
            raise ProfileError(f"[defaults.{sec}] 必须恰好含布尔 {key}")
    for sec, keys in CORE_CONFIG_KEYS.items():
        t = d[sec]
        if not isinstance(t, dict) or set(t) != set(keys) or not all(isinstance(t[k], typ) for k, typ in keys.items()):
            raise ProfileError(f"[defaults.{sec}] 必须恰好含 {', '.join(f'{k}（{typ.__name__}）' for k, typ in keys.items())}")
    mods = d["modules"]
    if not isinstance(mods, dict):
        raise ProfileError("[defaults.modules] 必须是表（模块 id → 布尔；只写与注册表默认不同或需要写明的项）")
    reg = registry_modules()
    for mid, v in mods.items():
        if mid not in reg:
            raise ProfileError(f"defaults.modules.{mid}：注册表（REGISTRY.toml）里没有这个模块")
        if reg[mid].get("core"):
            raise ProfileError(f"defaults.modules.{mid}：基础模块不能关")
        if not isinstance(v, bool):
            raise ProfileError(f"defaults.modules.{mid} 必须是布尔")
    if "agent_ingest" in mods:
        raise ProfileError("defaults.modules.agent_ingest 不要写：由 [defaults.agent_ingest] enabled 决定（避免两处写同一个值）")
    pols = d["policies"]
    if not isinstance(pols, dict):
        raise ProfileError("[defaults.policies] 必须是表（领域 → 键 → 值）")
    for domain, doc in pols.items():
        if not isinstance(doc, dict):
            raise ProfileError(f"defaults.policies.{domain} 必须是表")
        for dotted, v in walk(doc):
            key = ".".join(dotted)
            cur = policy_leaf(domain, key)
            if isinstance(cur, dict) or type(v) is not type(cur):
                raise ProfileError(f"defaults.policies.{domain}.{key}：类型要和包内默认一致（包内是 {type(cur).__name__}，档里是 {type(v).__name__}）")


# 策略是否开着的「询问类」新装默认（B10 / Q5 Q7）：mode=allow 才是旧行为，ask / deny 都按「新装先问」写
def core_permission_seed(mode: str) -> dict:
    if mode == "allow":  # internal：旧行为（升级前的默认）
        return {"exec_ask_all": False, "images_cloud_default": "allow", "share_link_ask": False, "share_link_ttl_days": 0, "skill_install_ask": False,
                "calendar_write_ask": False, "voice_model_ask": False}
    return {"exec_ask_all": True, "images_cloud_default": "ask", "share_link_ask": True, "share_link_ttl_days": 7, "skill_install_ask": True,
            "calendar_write_ask": True, "voice_model_ask": True}


def core_seed(d: dict) -> dict:
    """档 → Core 新数据目录种子：{"config": {表: {键: 值}}, "policies": {领域: {...}}}（随包写进 core/BUILD_INFO.json 的 seed）。"""
    read = d["sources"]["read"]
    cfg: dict = {t: dict(d[t]) for t in CORE_CONFIG_KEYS}
    cfg["sources"] = {"default_read": read, "default_sync": read, "media_text_default": read}
    cfg["permissions"] = core_permission_seed(d["permissions"]["mode"])
    cfg["modules"] = {**d["modules"], "agent_ingest": d["agent_ingest"]["enabled"]}
    return {"config": cfg, "policies": json.loads(json.dumps(d["policies"]))}


def resolve_defaults(d: dict) -> dict:
    """展开成各端直接读的完整表：每组 / 每项一个确定的档位（mode 打底，逐项覆盖）。"""
    mode = d["permissions"]["mode"]
    return {
        "policy_version": d["policy_version"],
        "permissions": {
            "mode": mode,
            "android": {k: d["permissions"]["android"].get(k, mode) for k in ANDROID_PERM_GROUPS},
            "mac": {k: d["permissions"]["mac"].get(k, mode) for k in MAC_PERM_CAPS},
        },
        "sources": {"read": d["sources"]["read"]},
        "agent_ingest": {"enabled": d["agent_ingest"]["enabled"]},
    }


def config_table_names() -> set[str]:
    t = json.loads((ROOT / "core/src/pam/data/config_table.json").read_text(encoding="utf-8"))
    return {v["name"] for g in t["groups"] for v in g["vars"]}


def compile_profile(profile_id: str, overlay_dir: Path | None, check_only: bool, allow_missing: bool) -> tuple[dict, list[str]]:
    """返回 (合并结果, 未补全的 @inject 键)。

    check_only 只表示「这次不落盘」（由调用方决定写不写文件）；缺 @inject 是否放行只看 allow_missing，
    两者不再互相顶替：--check 缺 @inject 也必须非 0，否则校验路径与真正打包的路径口径不一致。
    """
    src = HERE / f"{profile_id}.toml"
    if not src.is_file():
        raise ProfileError(f"没有档 {profile_id}（可选：{', '.join(PROFILES)}）")
    doc = load_toml(src)
    validate(doc, profile_id, complete=False)
    injects = collect_injects(doc)
    if profile_id == "open" and injects:
        raise ProfileError(f"open 档不允许 @inject（发现 {sorted(injects)}）")
    vals = overlay_values(profile_id, overlay_dir, set(injects)) if injects else {}
    missing = sorted(k for k in injects if k not in vals)
    for key, path in injects.items():
        if key in vals:
            v = vals[key]
            if path[-1] == "port" and isinstance(v, str) and v.isdigit():
                v = int(v)
            set_path(doc, path, v)
    if not missing:
        validate(doc, profile_id, complete=True)
    elif not allow_missing:
        raise ProfileError(f"档 {profile_id} 有 {len(missing)} 个 @inject 没被覆盖层补全：{', '.join(missing)}\n"
                           f"  提供方式：$FAMILIAR_OVERLAY_DIR/profiles/{profile_id}.inject.toml，或环境变量 FAMILIAR_INJECT_<键名大写>")
    names = config_table_names()
    for k, env in NETWORK_ENV.items():
        if env not in names:
            raise ProfileError(f"network.{k} 对应的 {env} 不在配置表里")
    return doc, missing


def pick_variant(plat: str, table: dict) -> str | None:
    """该端「代表变体」：多语言档优先 zh（open 的 zh/en 是同一个产品的两种语言），没有 zh 取档里写的第一个变体。"""
    present = [v for v in VARIANTS[plat] if isinstance(table.get(v), dict)]
    if not present:
        return None
    return "zh" if "zh" in present else present[0]


def identity_section(doc: dict) -> dict:
    """档的 identity 段（C1 契约）：各端构建脚本与清单 / assetlinks 生成器读身份的唯一入口。

    顶层值按 mac → windows → android 取首个真实存在的端（该端取 pick_variant），其余端留在自己的字段里；
    某端不存在时对应字段是 null（形状固定，消费者不用判键是否存在）。display_name 就是顶层那端的 app 名，
    不另立字段——多一份手写副本就多一处会漂的第二真相。
    variants 列该档真实存在的变体（不含 android 的 base_app_id，它不是变体）。
    未补全的 @inject 原样保留成 "@inject:<键>"，同时由 pending_inject 列出；这里不猜值。
    """
    variants = {plat: [v for v in VARIANTS[plat] if isinstance((doc.get(plat) or {}).get(v), dict)] for plat in PLATFORMS}
    top = {plat: pick_variant(plat, doc.get(plat) or {}) for plat in PLATFORMS}

    def field(plat: str, key: str):
        name = top[plat]
        return None if name is None else doc[plat][name].get(key)

    def first(*pairs):
        for plat, key in pairs:
            v = field(plat, key)
            if v is not None:
                return v
        return None

    app_name = first(("mac", "app_name"), ("windows", "product_name"), ("android", "label"))
    return {
        "profile": doc["id"],
        "display_name": app_name,
        "app_name": app_name,
        "bundle_id": first(("mac", "bundle_id")),
        "data_dir": first(("mac", "data_dir"), ("windows", "data_dir")),
        "launchd_label": first(("mac", "launchd_label")),
        "port": first(("mac", "port"), ("windows", "port")),
        "url_scheme": first(("mac", "url_scheme"), ("windows", "url_scheme"), ("android", "url_scheme")),
        "support_dir": first(("mac", "support_dir")),
        "android_app_id": first(("android", "app_id")),
        "windows_app_id": first(("windows", "app_id")),
        "updater_dir": first(("windows", "updater_dir")),
        "ota_channel": first(("mac", "ota_channel"), ("windows", "ota_channel"), ("android", "ota_channel")),
        "variants": {plat: variants[plat] for plat in PLATFORMS if variants[plat]},
    }


def variant_name_collisions(docs: dict[str, dict]) -> list[str]:
    """同一档同一端里两个变体同名、却是两个独立 App（bundle id / app id 不同）→ 构建产物写到同一个路径。"""
    problems: list[str] = []
    for pid in sorted(docs):
        for plat, ident_key in VARIANT_IDENTITY.items():
            name_key = "app_name" if plat == "mac" else "product_name"
            table = docs[pid].get(plat) or {}
            seen: dict[str, tuple[str, str]] = {}
            for vname in VARIANTS[plat]:
                variant = table.get(vname)
                if not isinstance(variant, dict):
                    continue
                name, ident = variant.get(name_key), variant.get(ident_key)
                if not isinstance(name, str) or name.startswith(INJECT_PREFIX):
                    continue
                if not isinstance(ident, str) or ident.startswith(INJECT_PREFIX):
                    continue
                prev = seen.get(name)
                if prev is None:
                    seen[name] = (vname, ident)
                elif prev[1] != ident:
                    problems.append(f"{pid} 的 {plat}.{prev[0]} 与 {plat}.{vname} 同名 {name!r}，"
                                    f"但 {ident_key} 不同（{prev[1]} / {ident}）：两个独立 App 会写进同一个产物路径")
    return problems


def identity_report(docs: dict[str, dict]) -> dict:
    """跨档身份唯一性判定结果：{"checked": 已判定项数, "unchecked": [未判定项], "conflicts": [冲突说明]}。

    checked 是参与比较的「档 × 平台 × 变体 × 字段」声明数；unchecked 是值还是 @inject（覆盖层没补）的声明，
    真值未知，比出来的是假冲突，所以只记「未判定」并原样列出——不许静默当「没冲突」。
    """
    records: list[dict] = []
    unchecked: list[str] = []
    for pid in sorted(docs):
        doc = docs[pid]
        for plat, keys in IDENTITY_KEYS.items():
            table = doc.get(plat) or {}
            for vname in VARIANTS[plat]:
                variant = table.get(vname)
                if not isinstance(variant, dict):
                    continue
                for key, typ in [(k, str) for k in keys] + [(PORT_KEY, int)]:
                    val = variant.get(key)
                    if isinstance(val, str) and val.startswith(INJECT_PREFIX):
                        unchecked.append(f"{pid} 的 {plat}.{vname}.{key}（{val}）")
                        continue
                    if not isinstance(val, typ) or isinstance(val, bool):
                        continue
                    records.append({"plat": plat, "variant": vname, "key": key, "value": val, "pid": pid})
    groups: dict[tuple, list[dict]] = {}
    ports: dict[tuple, list[dict]] = {}
    for r in records:
        if r["key"] == PORT_KEY:
            ports.setdefault((r["plat"], r["value"]), []).append(r)
            continue
        key = (r["plat"], r["variant"], r["key"], r["value"]) if r["plat"] == "android" \
            else (r["plat"], r["key"], r["value"])
        groups.setdefault(key, []).append(r)
    conflicts: list[str] = []
    for rs in groups.values():
        owners = {r["pid"] for r in rs}
        if len(owners) < 2:
            continue
        first = rs[0]
        label = f"{first['plat']}.{first['variant']}.{first['key']}" if first["plat"] == "android" \
            else f"{first['plat']}.{first['key']}"
        where = " / ".join(f"{r['pid']} 的 {r['plat']}.{r['variant']}.{r['key']}" for r in rs)
        conflicts.append(f"{label} = {first['value']!r}：{where} 重复"
                         f"（变体不是安装位置：同一个值就是抢同一个安装位置 / 后台服务 / 产物路径）")
    for (plat, port), rs in ports.items():
        if len({r["pid"] for r in rs}) < 2:
            continue
        where = " / ".join(f"{r['pid']} 的 {r['plat']}.{r['variant']}.port" for r in rs)
        conflicts.append(f"{plat}.port = {port}：{where} 重复（端口是整机资源，两档不能占同一个）")
    conflicts += variant_name_collisions(docs)
    return {"checked": len(records), "unchecked": unchecked, "conflicts": conflicts}


def check_identity_unique(docs: dict[str, dict]) -> dict:
    """跨档唯一性（只有 --all 有全集，单档比较不出冲突）：有冲突抛 ProfileError，否则返回判定结果。

    判据见 IDENTITY_KEYS 的注释：mac / windows 按 (平台, 字段, 值) 比，变体不进键；端口按 (平台, 端口) 单独比。
    未补全的 @inject 记进 unchecked 并原样列出（--strict 下未判定即非 0）。
    """
    report = identity_report(docs)
    if report["conflicts"]:
        raise ProfileError("跨档身份重复（同一安装位置 / 后台服务 / 产物路径会被两个产品抢）：\n  "
                           + "\n  ".join(report["conflicts"]))
    return report


def render(doc: dict, missing: list[str]) -> tuple[dict, str]:
    net = doc["network"]
    out = {"schema": SCHEMA, "id": doc["id"], "description": doc.get("description", ""), "complete": not missing,
           "network": {k: v for k, v in net.items() if k not in SECRET_KEYS}}
    out["identity"] = identity_section(doc)
    out["defaults"] = resolve_defaults(doc["defaults"])
    out["core_seed"] = core_seed(doc["defaults"])
    out["core"] = doc["core"]
    for plat in ("mac", "android", "windows"):
        if plat in doc:
            out[plat] = doc[plat]
    for t in ("version_base", "version_suffix"):
        if t in doc:
            out[t] = doc[t]
    if missing:
        out["pending_inject"] = missing
    lines = [f"# 由 profiles/compile.py 生成（档 {doc['id']}），不要手改；含口令，权限 600。"]
    for k, env in NETWORK_ENV.items():
        v = net[k]
        if v != "" and not str(v).startswith(INJECT_PREFIX):
            lines.append(f"{env}={v}")
    return out, "\n".join(lines) + "\n"


def get_field(data: dict, dotted: str):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ProfileError(f"编译结果里没有 {dotted}（在 {part} 处断开）")
        cur = cur[part]
    return cur


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="编译配置档", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--profile", default=os.environ.get("FAMILIAR_PROFILE", "open"))
    ap.add_argument("--all", action="store_true", help="全部档处理（配合 --check；跨档身份唯一性只有全集才能判）")
    ap.add_argument("--check", action="store_true", help="只校验不写文件：结构 + 跨档唯一性；非 open 档缺 @inject 即非 0（与打包同一口径）")
    ap.add_argument("--allow-missing-inject", action="store_true",
                    help="唯一放行开关：缺的 @inject 原样保留、不判失败（端上静态测试与本地预览用，构建脚本不带）")
    ap.add_argument("--get", metavar="路径", help="编译后只打印这个字段，如 mac.zh.bundle_id、identity.app_name、network.site_url")
    ap.add_argument("--out", default=None, help="输出目录，默认 profiles/out")
    ap.add_argument("--overlay", default=os.environ.get("FAMILIAR_OVERLAY_DIR"), help="覆盖层目录，默认 $FAMILIAR_OVERLAY_DIR")
    ap.add_argument("--strict", action="store_true",
                    help="发布口径：唯一性还有「未判定」项（缺覆盖层的 @inject）即非 0；不加时未判定只打印、退出码不动")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    overlay = Path(a.overlay) if a.overlay else None
    out_dir = Path(a.out) if a.out else HERE / "out"
    todo = profile_ids() if a.all else (a.profile,)
    # --check --all 要判跨档唯一性，得先收齐每一档：缺 @inject 先不抛，统一在循环后按 fail-closed 报（否则唯一性检查会因为缺一个档而静默跳过）。
    # 单档编译与 --all 的落盘（--check 之外）不走这条路：缺 @inject 立刻抛，绝不把没补全的身份写进 profiles/out/。
    collect = a.all and a.check
    rc = 0
    docs: dict[str, dict] = {}
    pending: dict[str, list[str]] = {}
    for pid in todo:
        try:
            doc, missing = compile_profile(pid, overlay, a.check, a.allow_missing_inject or collect)
            data, env_text = render(doc, missing)
            docs[pid] = doc
            pending[pid] = missing
            if not a.check:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{pid}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                envf = out_dir / f"{pid}.env"
                envf.write_text(env_text, encoding="utf-8")
                os.chmod(envf, 0o600)
            if a.get:
                v = get_field(data, a.get)
                print(("true" if v else "false") if isinstance(v, bool) else v)
            elif not a.quiet:
                tail = f"（{len(missing)} 个 @inject 待覆盖层补全：{', '.join(missing)}）" if missing else ""
                print(f"{'检查' if a.check else '编译'} {pid}：{'结构通过' if missing else '通过'}{tail}", file=sys.stderr)
        except ProfileError as e:
            print(f"profiles/compile.py：档 {pid} 失败：{e}", file=sys.stderr)
            rc = 1
            if a.get:
                break
    if not a.allow_missing_inject:
        for pid in sorted(pending):
            if pending[pid]:
                print(f"profiles/compile.py：档 {pid} 有 {len(pending[pid])} 个 @inject 没被覆盖层补全：{', '.join(pending[pid])}", file=sys.stderr)
                print("  提供方式：$FAMILIAR_OVERLAY_DIR/profiles/inject.toml 或 profiles/<档>.inject.toml、环境变量 FAMILIAR_INJECT_<键名大写>；"
                      "只做静态测试 / 本地预览时显式加 --allow-missing-inject。", file=sys.stderr)
                rc = 1
    if a.all and len(docs) == len(todo):
        report = identity_report(docs)
        if report["conflicts"]:
            print("profiles/compile.py：跨档身份重复（同一安装位置 / 后台服务 / 产物路径会被两个产品抢）：\n  "
                  + "\n  ".join(report["conflicts"]), file=sys.stderr)
            rc = 1
        line = f"唯一性：已判定 {report['checked']} 项，未判定 {len(report['unchecked'])} 项"
        if report["unchecked"]:
            line += "（缺覆盖层的 @inject）"
        print(line)
        for item in report["unchecked"]:
            print(f"  未判定：{item}")
        if report["unchecked"]:
            print(f"  唯一性在 {len(report['unchecked'])} 项上没被判定：补覆盖层（$FAMILIAR_OVERLAY_DIR 或 --overlay）后重跑；"
                  f"发布用 --strict 让未判定变成非 0。", file=sys.stderr)
            if a.strict:
                print(f"profiles/compile.py：--strict 下未判定项必须为 0（现在 {len(report['unchecked'])} 项）。", file=sys.stderr)
                rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
