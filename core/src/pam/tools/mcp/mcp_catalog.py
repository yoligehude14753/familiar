# MCP 服务推荐清单（设置 > 服务里「可用」那一组）：新装的 Familiar 里 mcp_servers.toml 是空的，服务页就什么都没有；
# 所以随包带一份基础清单（data/mcp_catalog.json），再联网同步更新，用户点「连接」才把这一项写进 mcp_servers.toml 并起服务。
# 数据来源（后者按 id 覆盖前者）：① 包内 data/mcp_catalog.json（离线也有）② <数据目录>/mcp-catalog-cache.json（联网同步来的，校验过才落盘）。
# 同步源：familiar.env 的 PAM_MCP_CATALOG_URL（配置表，空格分隔，依次试，只收 https），默认公开站点的 /v1/mcp/catalog（任何 Core 都能提供：网关把现在的清单原样给出）。
# 包的下载源：uvx / npx 起服务要从 PyPI / npm 下包，国内常连不上；连上时探一下官方源，连不上才给服务加备用源环境变量（familiar.env 的 PAM_MCP_PYPI_INDEX / PAM_MCP_NPM_REGISTRY，空 = 不换）。
# 同步时机：Core 启动后过一会儿一次，之后每 12 小时一次，失败 1 小时后重试；离线、超时、格式不对都继续用手上的，不影响服务页。
# 安全边界：清单只能写 stdio 的 npx / uvx 命令（参数当 argv，不经 shell）或 https 地址的 http 服务；
# 清单里的东西一律要用户点「连接」/「保存」才写配置、才起进程，同步本身不起任何服务。
# 要密钥的服务（D9）：条目带 "auth"（"none" / "oauth" / "api_key"）和 "fields"（要用户填哪几个变量，secret 的写进密钥文件）；
# 清单里只出现变量名和填写说明（"key_guide"），**值永远不来自清单**：用户填的值写进 <数据目录>/secrets/mcp_<id>.key（0600），
# 配置里只放 `password_file:<那个文件>`，所以同步来的清单改不动路径、也读不到别人的密钥。搜索卡（"kind": "search_provider"）只认随包那份：
# 它要把值写进 familiar.env，同步来的清单不许新增这种卡片（见 _merged）。
# 远程服务用 OAuth 登录：条目可带 "auth": "oauth"（只对 http 服务有意义），表示这个服务用浏览器授权而不是填密钥；
# 点「连接」先起服务，401 就在设置页显示「需要登录」，点「登录」走 /v1/mcp/oauth/*（见 mcp_oauth.py）。
# 默认开启（D10）：条目带 "default": true 的（fli / routeanyday，免 Key）由 ensure_defaults 在新装第一次启动时写进 mcp_servers.toml，
# 之后用户断开就不再自己回来（记在 <数据目录>/mcp-defaults.json）。
# 写进 mcp_servers.toml 的段用 `# familiar-catalog:begin <id>` / `# familiar-catalog:end <id>` 夹住并带 `catalog = "<id>"`：「断开」只删这一段，用户自己写的段不动。
# 用法：mcp_catalog.entries(data_dir) 现在的清单；add_server(data_dir, entry, lang, secrets) / remove_server(data_dir, id)；
#       ensure_defaults(data_dir, lang)；await sync(app)；publish_doc(data_dir)（网关 GET /v1/mcp/catalog）
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import threading
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from ...base import respath

if TYPE_CHECKING:
    from ...app import App

log = logging.getLogger("pam.mcp_catalog")
BUNDLED = respath.pkg_file("data", "mcp_catalog.json")
CACHE_NAME = "mcp-catalog-cache.json"
CONFIG_NAME = "mcp_servers.toml"
DEFAULTS_NAME = "mcp-defaults.json"
SCHEMA = 1
DOC_MAX = 512 * 1024
ENTRIES_MAX = 200
ALLOWED_COMMANDS = ("npx", "uvx")
# 清单（联网同步、不验签）里的 args 不能带这些：-c / --call / --node-options 等会让 npx 去跑任意命令或脚本，--registry / --index* / --from 等把下载源换到别处，
# 带 :// 或 git+ 的是直接指向某个网址 / 仓库的包。包名本身仍是任意的（要根治得给条目签名，排期中），所以「连接」前客户端还要把完整命令摆给用户看
DANGEROUS_FLAGS = frozenset({"-c", "--call", "--node-options", "--shell", "--shell-auto-fallback", "--script-shell", "--userconfig", "--globalconfig", "--prefix",
                             "--cache", "--registry", "--index", "--index-url", "--default-index", "--extra-index-url", "--find-links", "--from", "--with",
                             "--with-requirements", "--with-editable", "--constraint", "--override", "--directory", "--project", "--config-file", "--env-file"})
_SHORT_CLUSTER = re.compile(r"-[A-Za-z]*c[A-Za-z]*")  # -yc 这种合并写法里带 -c
_PRIOR_BRAND_NAMES = tuple(json.loads((Path(__file__).resolve().parents[2] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"])
_PRIOR_BRAND_RE = re.compile(r"(?<![A-Za-z0-9_./@+\\-])(?:" + "|".join(re.escape(n) for n in _PRIOR_BRAND_NAMES) + r")(?=(?:\.(?:\s|$)|[^A-Za-z0-9_./@+\\-]|$))")


def visible_text(value: str) -> str:
    """规范化已持久化的用户可见品牌名；不改带连字符的内部标识。"""
    return _PRIOR_BRAND_RE.sub("Familiar", value)


def dangerous_arg(a: str) -> bool:
    """这个参数是不是不许出现在清单条目里（见 DANGEROUS_FLAGS）。"""
    flag = a.split("=", 1)[0]
    if flag in DANGEROUS_FLAGS or (not a.startswith("--") and _SHORT_CLUSTER.fullmatch(flag)):
        return True
    return "://" in a or a.lower().startswith(("git+", "file:", "github:", "gitlab:", "bitbucket:", ".", "/", "~"))
ID_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
# 图标概念名（客户端 design/icons 里那一套）：小写字母数字加短横，最长 40。客户端不认识就回插头。
ICON_RE = re.compile(r"[a-z][a-z0-9-]{0,39}")
# 卡片上的填写项（D9）：变量名就是写进 familiar.env / 密钥文件的那个名字，只认大写加下划线的 PAM_* / 服务自己的变量名。
# 清单只能声明名字和说明，值由用户在服务页里填（搜索卡写 familiar.env，MCP 卡写 secrets/mcp_<id>.key）。
FIELD_RE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
KINDS = ("mcp", "search_provider")
CATEGORIES = ("search", "travel", "workspace")
AUTHS = ("none", "oauth", "api_key")
FIRST_SYNC_DELAY_S = 20.0
SYNC_EVERY_S = 12 * 3600.0
RETRY_AFTER_S = 3600.0
FETCH_TIMEOUT_S = 15.0
_lock = threading.Lock()


def _text(v, limit: int) -> str | None:
    return v if isinstance(v, str) and v.strip() and len(v) <= limit and not any(ord(c) < 32 or ord(c) == 127 for c in v) else None


def _loc(v, limit: int) -> dict | None:
    """{"zh": …, "en": …}（zh 必填，en 可省）→ 校验后的两段；不合格回 None"""
    if not isinstance(v, dict) or (zh := _text(v.get("zh"), limit)) is None:
        return None
    en = v.get("en")
    if en is not None and _text(en, limit) is None:
        return None
    zh, en = visible_text(zh), visible_text(en or zh)
    return {"zh": zh, "en": en} if _text(zh, limit) is not None and _text(en, limit) is not None else None


def _fields(v) -> list[dict] | None:
    """卡片上的填写项：[{key, label{zh,en}, placeholder{zh,en}, secret, required}]；形状不对回 None。
    label / placeholder 两种语言都给（端上自己挑），key 就是提交给 connectors.configure 的键名。"""
    if not isinstance(v, list) or len(v) > 8:
        return None
    out = []
    for f in v:
        label = _loc(f.get("label") if isinstance(f, dict) else None, 40)
        if label is None or not FIELD_RE.fullmatch(str(f.get("key") or "")):
            return None
        secret, required = f.get("secret", True), f.get("required", True)
        if not isinstance(secret, bool) or not isinstance(required, bool):
            return None
        ph = _loc(f["placeholder"], 60) if f.get("placeholder") is not None else {"zh": "", "en": ""}
        if ph is None:
            return None
        out.append({"key": f["key"], "label": label, "placeholder": ph, "secret": secret, "required": required})
    return out


def _guide(v) -> dict | None:
    """"去哪拿 Key"（key_guide）：{zh, en, url}；url 只收 https（服务页直接开外链），写成空串 = 没有直达链接。"""
    if v is None:
        return None
    base = _loc(v, 300)
    if base is None:
        return None
    url = v.get("url")
    if url and (_text(url, 500) is None or not str(url).startswith("https://")):
        return None
    return {**base, "url": url or ""}


def clean(raw, trusted: bool = False) -> dict | None:
    """一条清单项的校验和规整；不合格回 None。{"id", "retired": true} 表示把这个 id 从清单里撤掉。
    trusted=True 只给随包那份清单（bundled）：它的 args 允许 `--from`（fli 的 `uvx --from flights fli-mcp`），
    联网同步来的清单仍然按 DANGEROUS_FLAGS 一概不许（见 dangerous_arg）。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not ID_RE.fullmatch(raw["id"]):
        return None
    cid = raw["id"]
    if raw.get("retired") is True:
        return {"id": cid, "retired": True}
    kind, category = raw.get("kind", "mcp"), raw.get("category", "workspace")
    name, summary = _loc(raw.get("name"), 60), _loc(raw.get("summary"), 300)
    aliases = raw.get("aliases", [])
    order = raw.get("order", 1_000_000)
    if not name or not summary or not isinstance(aliases, list) or len(aliases) > 20 or not all(isinstance(a, str) for a in aliases) \
            or not isinstance(order, int) or isinstance(order, bool) or kind not in KINDS or category not in CATEGORIES:
        return None
    aliases = [visible_text(a) for a in aliases]
    if not all(_text(a, 40) for a in aliases):
        return None
    out = {"id": cid, "order": order, "kind": kind, "category": category, "name": name, "summary": summary, "aliases": list(aliases)}
    # 服务页那颗图标：给的是客户端图标集里的概念名（见 design/icons/manifest.tsv），不是图片地址。
    # 清单来自联网同步、不验签，所以只放行这个形状（小写字母数字短横，≤40），客户端认不出就回插头，与不认识的 icon 同一条路。
    icon = raw.get("icon")
    if icon is not None:
        if not isinstance(icon, str) or not ICON_RE.fullmatch(icon):
            return None
        out["icon"] = icon
    fields = _fields(raw.get("fields", []))
    guide = _guide(raw.get("key_guide"))
    if fields is None or (raw.get("key_guide") is not None and guide is None):
        return None
    if raw.get("default") is not None:
        if not isinstance(raw["default"], bool):
            return None
        out["default"] = raw["default"]
    login = raw.get("login")
    if login is not None:
        # 内置连接器（飞书）：官方 SDK 直连、令牌由 Core 保管，不是 MCP 服务，所以不要求 transport / url；只认白名单里的登录方式
        return {**out, "login": login} if login in BUILTIN_LOGINS else None
    auth = raw.get("auth", "none")
    if auth not in AUTHS or (kind == "search_provider" and auth == "oauth"):
        return None
    if kind == "search_provider":  # 搜索卡：只描述「哪个后端、填哪几个变量」，真正写 familiar.env 的是 connectors.configure
        if raw.get("transport") is not None or raw.get("command") is not None or raw.get("url") is not None \
                or not ID_RE.fullmatch(str(raw.get("backend") or "")):
            return None
        return {**out, "auth": auth, "backend": raw["backend"], "fields": fields, **({"key_guide": guide} if guide else {})}
    if (auth == "api_key") != bool(fields):  # 要 Key 的卡片必须写出要填哪几个变量；不要 Key 的不许塞 fields
        return None
    transport = raw.get("transport")
    if auth == "oauth" and transport != "http":
        return None
    if transport == "stdio":
        args = raw.get("args", [])
        if raw.get("command") not in ALLOWED_COMMANDS or not isinstance(args, list) or len(args) > 16 \
                or not all(_text(a, 200) and (trusted or not dangerous_arg(a)) for a in args):
            return None
        return {**out, "auth": auth, "transport": "stdio", "command": raw["command"], "args": list(args),
                "fields": fields, **({"key_guide": guide} if guide else {})}
    if transport == "http":
        url = raw.get("url")
        if _text(url, 500) is None or not url.startswith("https://") or any(c.isspace() for c in url):
            return None
        return {**out, "transport": "http", "url": url, "auth": auth,
                "fields": fields, **({"key_guide": guide} if guide else {})}
    return None


def parse(raw: bytes | str, trusted: bool = False) -> list[dict]:
    """一份清单文档 → 校验过的条目（含 retired 标记）；整份结构不对抛 ValueError，单条不合格丢掉并记日志。
    trusted 见 clean()：只有随包那份清单为 True。"""
    if len(raw) > DOC_MAX:
        raise ValueError("清单太大")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("version") != SCHEMA or not isinstance(doc.get("entries"), list) or len(doc["entries"]) > ENTRIES_MAX:
        raise ValueError("清单格式不对")
    out: dict[str, dict] = {}
    for row in doc["entries"]:
        e = clean(row, trusted)
        if e is None:
            log.warning("MCP 清单丢弃无效条目：%s", row.get("id") if isinstance(row, dict) else type(row).__name__)
        elif e["id"] not in out:
            out[e["id"]] = e
    return list(out.values())


def bundled() -> list[dict]:
    try:
        return parse(BUNDLED.read_bytes(), trusted=True)  # 随包、经过审查的那份：只有它允许 `--from` 这类参数
    except (OSError, ValueError) as e:
        log.error("包内 MCP 清单读不了：%s", e)
        return []


def cached(data_dir: Path) -> list[dict]:
    try:
        return parse((Path(data_dir) / CACHE_NAME).read_bytes())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        log.warning("MCP 清单缓存不可用，只用包内的：%s", e)
        return []


# 内置连接器（不是 MCP 服务）支持的登录方式：飞书走 lark-cli 那套建应用 + 设备码
BUILTIN_LOGINS = frozenset({"feishu_one_click"})
BUNDLED_RETIRED = frozenset({"context7"})


def _merged(data_dir: Path) -> dict[str, dict]:
    base = {e["id"]: e for e in bundled()}
    # 内置连接器（带 login，目前是飞书）：定义随包走，同步来的清单不许覆盖——它已经不是 MCP 服务，缓存里那份旧定义会让它又变回远程 MCP
    builtin = {cid for cid, e in base.items() if e.get("login")}
    out = dict(base)
    for e in cached(data_dir):
        if e["id"] in BUNDLED_RETIRED or e["id"] in builtin:
            continue
        # 搜索卡只能来自随包那份：它要把用户填的值写进 familiar.env（PAM_* 变量），同步来的清单不许凭空加这种卡片
        if e.get("kind", "mcp") != "mcp":
            continue
        bundled_entry = base.get(e["id"])
        if bundled_entry and "icon" not in e and "icon" in bundled_entry and not e.get("retired"):
            e = {**e, "icon": bundled_entry["icon"]}
        out[e["id"]] = e
    for cid in BUNDLED_RETIRED:
        out[cid] = {"id": cid, "retired": True}
    return out


def entries(data_dir: Path) -> list[dict]:
    """现在的清单（包内 + 同步来的，同 id 后者覆盖；撤掉的不列），按 order、id 排好"""
    return sorted((e for e in _merged(data_dir).values() if not e.get("retired")), key=lambda e: (e["order"], e["id"]))


def get(data_dir: Path, cid: str) -> dict | None:
    e = _merged(data_dir).get(cid)
    return None if e is None or e.get("retired") else e


def publish_doc(data_dir: Path) -> dict:
    """网关 GET /v1/mcp/catalog 给出的文档：现在的清单（撤掉的带 retired 标记，下游包里有这一项也能撤）"""
    rows = sorted(_merged(data_dir).values(), key=lambda e: (e.get("order", 1_000_000), e["id"]))
    return {"version": SCHEMA, "entries": rows}


def pick(e: dict, field: str, language: str) -> str:
    """name / summary 按界面语言取（global 渠道是英文）"""
    return e[field]["en" if language == "en" else "zh"]


def key_guide(e: dict | None) -> dict:
    """"去哪拿 Key"：{"zh", "en", "url"}（界面两种语言都拿到，端上自己挑；没有这项就是空的）。"""
    g = (e or {}).get("key_guide") or {}
    return {"zh": str(g.get("zh") or ""), "en": str(g.get("en") or ""), "url": str(g.get("url") or "")}


def field_specs(e: dict | None) -> list[dict]:
    """要用户填的那几项（服务页的表单）：[{key, label{zh,en}, placeholder{zh,en}, secret, required}]。
    key 就是提交给 connectors.configure 的键名。"""
    return [{"key": f["key"], "label": dict(f["label"]), "placeholder": dict(f["placeholder"]),
             "secret": f["secret"], "required": f["required"]} for f in (e or {}).get("fields") or []]


# ---------- mcp_servers.toml 里的目录项 ----------
def _begin(cid: str) -> str:
    return f"# familiar-catalog:begin {cid}"


def _end(cid: str) -> str:
    return f"# familiar-catalog:end {cid}"


def block(e: dict, language: str, secrets: dict[str, str] | None = None) -> str:
    """一条清单项写进 mcp_servers.toml 的文本。字符串用 JSON 写法（对 TOML 也是合法的基本字符串）。
    secrets = {环境变量名: "password_file:<密钥文件>"}（要 Key 的服务才有）：值只放文件路径，Key 本身不进 mcp_servers.toml。"""
    q = lambda s: json.dumps(s, ensure_ascii=False)  # noqa: E731
    lines = [_begin(e["id"]), f"[servers.{e['id']}]", f"catalog = {q(e['id'])}", f"name = {q(pick(e, 'name', language))}",
             f"description = {q(pick(e, 'summary', language))}", f"transport = {q(e['transport'])}"]
    if e["transport"] == "stdio":
        lines += [f"command = {q(e['command'])}", f"args = [{', '.join(q(a) for a in e['args'])}]"]
    else:
        lines.append(f"url = {q(e['url'])}")
        if e.get("auth") == "oauth":
            lines.append('auth = "oauth"')
    if secrets:
        lines.append("env = {" + ", ".join(f"{q(k)} = {q(v)}" for k, v in secrets.items()) + "}")
    return "\n".join(lines + [_end(e["id"]), ""])


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mcp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def configured(data_dir: Path) -> dict[str, dict]:
    try:
        servers = tomllib.loads((Path(data_dir) / CONFIG_NAME).read_text(encoding="utf-8")).get("servers", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return servers if isinstance(servers, dict) else {}


def add_server(data_dir: Path, e: dict, language: str = "zh", secrets: dict[str, str] | None = None) -> None:
    """把清单项写进 mcp_servers.toml（追加一段，原有内容不动）。配置里已经有同名服务（用户自己写的）抛 FileExistsError；
    mcp_servers.toml 本身解析不了抛 ValueError（不去改一个坏掉的文件）；搜索卡不是 MCP 服务，也抛 ValueError。"""
    if e.get("kind", "mcp") != "mcp":
        raise ValueError("这项不是 MCP 服务")
    path = Path(data_dir) / CONFIG_NAME
    with _lock:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if old.strip():
            try:
                servers = tomllib.loads(old).get("servers", {})
            except tomllib.TOMLDecodeError as exc:
                raise ValueError("mcp_servers.toml 解析不了") from exc
            if isinstance(servers, dict) and e["id"] in servers:
                raise FileExistsError(e["id"])
        new = (old if not old or old.endswith("\n") else old + "\n") + ("\n" if old.strip() else "") + block(e, language, secrets)
        tomllib.loads(new)  # 写之前自己再验一遍
        _write(path, new)


# ---------- 默认开启（D10：免 Key 的机票服务，装完就能用） ----------
def default_entries() -> list[dict]:
    """随包清单里标了 default 的服务（fli / routeanyday）：免 Key、默认开启、不设限额。
    只认包内那份：同步来的清单能改名字、改图标，但不许把某个服务改成「用户没点过就自己配上」。"""
    return [e for e in bundled() if e.get("default")]


def ensure_defaults(data_dir: Path, language: str = "zh") -> list[str]:
    """把默认开启的服务写进 mcp_servers.toml，只做一次（记在 mcp-defaults.json）：新装第一次启动就配上，
    之后用户点「断开」删掉那一段，它不会自己回来。回写进去的 id；文件写不了抛 OSError（调用方记日志，不拦启动）。"""
    marker = Path(data_dir) / DEFAULTS_NAME
    if marker.exists():
        return []
    have = configured(data_dir)
    added = []
    for e in default_entries():
        if e["id"] in have:
            continue
        try:
            add_server(Path(data_dir), e, language)
        except (FileExistsError, ValueError) as exc:  # 用户自己写了同名段 / 文件坏了：这一项先不加，别的照加
            log.warning("默认开启的 %s 没写进配置：%s", e["id"], exc)
            continue
        added.append(e["id"])
    _write(marker, json.dumps({"version": SCHEMA, "seeded": added}, ensure_ascii=False))
    return added


def remove_server(data_dir: Path, cid: str) -> bool:
    """删掉 add_server 写的那一段（只认两行标记夹住的、带 catalog 键的）；用户自己写的同名段不动。删了回 True，没有这一段回 False。"""
    path = Path(data_dir) / CONFIG_NAME
    with _lock:
        try:
            old = path.read_text(encoding="utf-8")
        except OSError:
            return False
        m = re.search(rf"^{re.escape(_begin(cid))}\n.*?^{re.escape(_end(cid))}\n?", old, re.S | re.M)
        if not m:
            return False
        new = (old[:m.start()] + old[m.end():]).rstrip("\n")
        new = re.sub(r"\n{3,}", "\n\n", new) + "\n" if new.strip() else ""
        if new:
            tomllib.loads(new)
        _write(path, new)
        return True


# ---------- 已经连上的清单项跟着包内清单走 ----------
def _launch_fields(e: dict) -> dict:
    """清单项里「决定怎么拉起这个服务」的几个字段：transport + stdio 的 command/args 或 http 的 url。"""
    if e.get("transport") == "stdio":
        return {"transport": "stdio", "command": e.get("command"), "args": list(e.get("args") or [])}
    return {"transport": e.get("transport"), "url": e.get("url")}


def refresh_managed(data_dir: Path, language: str = "zh") -> list[str]:
    """配置里「从清单连上的」那几段（带 catalog 键）和随包清单对齐，启动方式变了就整段重写；回这次改写的 id。
    为什么要有：老版本给免费机票写的是 `uvx --from flights fli-mcp`，包缺 mcp 依赖、进程一拉就退出（FIX-FLI 把参数改成
    `flights[mcp]`），可配置在第一次启动时就落盘了 —— 只改包内清单不会动到老用户那份 mcp_servers.toml，不刷新他们就一直起不来。
    规矩：只碰带 catalog 键、且标记夹得住的那一段（用户自己写的、点过「断开」的都不动）；只认随包那份清单（联网同步来的
    不许改本机配置）；env 里已有的密钥引用（password_file:…）原样搬过去；整份文本先拼好、验过 TOML 才落盘，
    写不了抛 OSError，调用方记日志、不拦启动。"""
    bundled_entries = {e["id"]: e for e in bundled()}
    path = Path(data_dir) / CONFIG_NAME
    with _lock:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return []
        changed: list[str] = []
        for cid, srv in configured(data_dir).items():
            if not isinstance(srv, dict):
                continue
            e = bundled_entries.get(str(srv.get("catalog") or ""))
            if e is None or e.get("kind", "mcp") != "mcp" or e.get("retired"):
                continue
            if _launch_fields(srv) == _launch_fields(e):
                continue
            secrets = {str(k): v for k, v in (srv.get("env") or {}).items() if isinstance(v, str) and v.startswith("password_file:")}
            m = re.search(rf"^{re.escape(_begin(cid))}\n.*?^{re.escape(_end(cid))}\n?", text, re.S | re.M)
            if not m:  # 标记夹不住的段（手工改过 / 老格式）：不动，下次点「连接」自然重写
                log.info("MCP 服务 %s 的启动方式变了，但配置里的段不是清单写的，没动它", cid)
                continue
            text = text[:m.start()] + block(e, language, secrets or None) + text[m.end():]
            changed.append(cid)
        if not changed:
            return []
        try:
            tomllib.loads(text)  # 落盘前再验一遍：拼坏了宁可不动
        except tomllib.TOMLDecodeError as exc:
            log.warning("MCP 服务配置没跟上包内清单（拼出来的 TOML 不合法）：%s", exc)
            return []
        _write(path, text)
        log.info("MCP 服务配置已跟上包内清单：%s", ", ".join(changed))
        return changed


# ---------- 包的下载源 ----------
PROBES = {"uvx": "https://pypi.org/simple/pip/", "npx": "https://registry.npmjs.org/"}
PROBE_TIMEOUT_S = 3.0
PROBE_KEEP_S = 600.0
_probed: dict[str, tuple[float, bool]] = {}


async def _reachable(url: str) -> bool:
    import aiohttp

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=PROBE_TIMEOUT_S), trust_env=True) as s:
            async with s.get(url) as r:
                return r.status < 500
    except Exception:  # noqa: BLE001  连不上就是不可达
        return False


async def mirror_env(data_dir: Path, command: str) -> dict[str, str]:
    """起 uvx / npx 服务时要加的环境变量：官方源连得上（或没配备用源）= 空；连不上 = 备用源。探测结果记 10 分钟。"""
    from ...conf import familiar_env

    key = {"uvx": "PAM_MCP_PYPI_INDEX", "npx": "PAM_MCP_NPM_REGISTRY"}.get(command)
    mirror = familiar_env.get(key, data_dir).strip() if key else ""
    if not mirror or not mirror.startswith("https://"):
        return {}
    import time

    now = time.monotonic()
    hit = _probed.get(command)
    if hit is None or now - hit[0] > PROBE_KEEP_S:
        hit = (now, await _reachable(PROBES[command]))
        _probed[command] = hit
    if hit[1]:
        return {}
    return {"UV_DEFAULT_INDEX": mirror} if command == "uvx" else {"npm_config_registry": mirror}


# ---------- 联网同步 ----------
def urls(data_dir: Path) -> list[str]:
    from ...conf import familiar_env

    return [u.rstrip("/") for u in familiar_env.get("PAM_MCP_CATALOG_URL", data_dir).split() if u.startswith("https://")]


async def _get(url: str) -> bytes:
    import aiohttp

    from ...base.bodyread import read_capped

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S), trust_env=True) as s:
        async with s.get(url, headers={"Cache-Control": "no-cache"}) as r:
            if r.status != 200:
                raise ValueError(f"HTTP {r.status}")
            data = await read_capped(r.content, DOC_MAX)
    if len(data) > DOC_MAX:
        raise ValueError("清单太大")
    return data


async def sync(app: "App") -> dict:
    """依次试同步源，第一个拿到合格清单的为准，校验过才原子写进缓存；都不行保持现状。回 {ok, changed?, count?, reason?}。"""
    if not app.modules.enabled("connectors"):
        return {"ok": False, "reason": "off"}
    src = urls(app.cfg.data_dir)
    if not src:
        return {"ok": False, "reason": "no_source"}
    last = ""
    for u in src:
        try:
            raw = await _get(u)
            rows = parse(raw)
        except Exception as e:  # noqa: BLE001  一个源不通换下一个
            last = f"{type(e).__name__}: {e}"[:200]
            log.info("MCP 清单同步 %s 失败：%s", u, last)
            continue
        path = Path(app.cfg.data_dir) / CACHE_NAME
        body = json.dumps({"version": SCHEMA, "entries": rows}, ensure_ascii=False, indent=1).encode()
        changed = not path.is_file() or path.read_bytes() != body
        if changed:
            await asyncio.to_thread(_write_cache, path, body)
        return {"ok": True, "changed": changed, "count": len(rows)}
    return {"ok": False, "reason": last or "unreachable"}


def _write_cache(path: Path, body: bytes) -> None:
    _write(path, body.decode("utf-8"))


async def sync_beat(app: "App") -> float:
    """一拍：同步一次，返回下一拍等多久（成功或没配来源 12 小时，失败 1 小时）。gateway 里经 app.job_manager.loop 登记，first_delay_s = FIRST_SYNC_DELAY_S。出错不往外抛。"""
    try:
        r = await sync(app)
    except Exception:
        log.exception("MCP 清单同步出错")
        r = {"ok": False}
    return SYNC_EVERY_S if r.get("ok") or r.get("reason") in ("off", "no_source") else RETRY_AFTER_S


def services() -> list:
    from ...base.lifecycle import Service

    return [Service("mcp.catalog_sync", "U15-tool-registry", "background",
                    lambda app, ctx: ctx.jm.loop("mcp_catalog_sync", lambda: sync_beat(app), every_s=SYNC_EVERY_S, first_delay_s=FIRST_SYNC_DELAY_S, stop=ctx.stop),
                    kind="loop", needs_gateway=True)]
