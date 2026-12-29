# 设计单元注册表与加载器（F31）：prompt、policy、人设文件、设计文档都登记在 prompts/REGISTRY.toml，代码按 id / 路径读。
# 用法：design.prompt("reply.style")；design.policy("proactive").get("speak_up", "worth")；design.units() 列出全部单元与当前生效来源。
# 覆盖：<data_dir>/design/（heyi 上即 ~/.pam/design/）放和包内同名的相对路径即覆盖默认值，按 mtime 热加载，下一轮对话生效。只依赖标准库。
from __future__ import annotations

import copy
import json
import logging
import re
import time
import tomllib
from pathlib import Path
from typing import Any, Callable
from . import respath
from .rpc_base import Route

log = logging.getLogger("pam.design")
PROMPTS_DIR = respath.pkg_file("prompts")  # 包内默认值（prompt_block / pipeline_prompt / policy 的 path 相对它）
REPO_DIR = respath.repo_root()  # 仓库根（doc 的 path 相对它）
REGISTRY = "REGISTRY.toml"
KINDS = ("prompt_block", "pipeline_prompt", "policy", "persona_file", "doc")
TEXT_KINDS = ("prompt_block", "pipeline_prompt")
PKG_KINDS = (*TEXT_KINDS, "policy")  # 包内文件、可被 <design_dir> 同名文件覆盖的单元
REQUIRED = ("id", "kind", "path", "used_by", "source", "notes")
ID_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$")
DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_BAD = object()  # 文件读坏了（不是 UTF-8 / TOML 语法错）
_state: dict[str, Any] = {"design_dir": None, "workspace": None, "lang": "zh"}
_cache: dict[Path, tuple[tuple[int, int] | None, Any]] = {}
STAT_TTL_S = 1.0  # 同一个文件两次 stat 之间至少隔这么久：prompt / policy 在热路径上一轮读成千上万次，每次 stat 在 Windows 杀软 / 慢盘上一慢就是秒级、全压在事件循环线程；热加载「下一轮对话生效」1 s 足够
_checked: dict[Path, float] = {}  # 文件上次 stat 的 monotonic 时刻
_errors: dict[Path, dict] = {}  # 覆盖文件 / 注册表读坏的原因（policy_error 读；文件修好或删掉就清）
_policies: dict[str, tuple[tuple, Any, Any, "Policy", tuple[Path, ...]]] = {}
_editable_index: list = [None, {}]  # [注册表 units 对象, {(kind, path): (第几条, editable)}]
_warned: set = set()


def configure(design_dir: Path | None, workspace: Path | None = None, lang: str = "zh") -> None:
    """App 创建时调用：覆盖目录（<data_dir>/design）、工作区（人设文件的运行时副本）和实例语言（人设模板按它选 zh/en）。没配置时只用包内默认值。"""
    _state["design_dir"] = Path(design_dir) if design_dir else None
    _state["workspace"] = Path(workspace) if workspace else None
    _state["lang"] = lang or "zh"


def design_dir() -> Path | None:
    return _state["design_dir"]


def _read(p: Path | None, parse: Callable[[str], Any], *, strict: bool) -> Any:
    """包内文件随进程缓存，覆盖文件按 (mtime_ns, size) 热加载。文件不存在返回 None。
    strict=False（覆盖文件、注册表）读坏时返回 _BAD 并只记一次警告；strict=True（包内默认值）直接抛错。"""
    if p is None:
        return None
    hit = _cache.get(p)
    if hit and p.is_relative_to(PROMPTS_DIR):
        return hit[1]
    now = time.monotonic()
    if hit and now - _checked.get(p, -STAT_TTL_S) < STAT_TTL_S:
        return hit[1]
    try:
        st = p.stat()
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not strict and p.parent.name == "policies":
            # 大多策略没有覆盖。缺失也只在同一复查窗口查一次，进程内写入仍由 write_override 立即失效。
            _cache[p] = (None, None)
            _checked[p] = now
            _errors.pop(p, None)
        else:
            forget(p)
        return None
    _checked[p] = now
    key = (st.st_mtime_ns, st.st_size)
    if hit and hit[0] == key:
        return hit[1]
    try:
        val = parse(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        if strict:
            raise
        log.warning("设计文件读不了，按缺失处理：%s（%s）", p, e)
        val = _BAD
        _errors[p] = {"file": str(p), "reason": str(e), "at": int(time.time() * 1000)}
    else:
        _errors.pop(p, None)
    _cache[p] = (key, val)
    return val


def policy_error(domain: str) -> dict | None:
    """这个领域的覆盖文件现在是不是读坏了：{file, reason, at(毫秒)}；没坏（或没有覆盖文件）返回 None。只读出口，policy() 的行为不变（读坏照旧按没有覆盖）。"""
    dd = design_dir()
    rel = f"policies/{domain}.toml"
    if dd is None or not DOMAIN_RE.match(domain or "") or not _editable(("policy",), rel):
        return None
    _read(dd / rel, tomllib.loads, strict=False)  # 按 mtime 复查：文件修好后这里清掉错误
    return _errors.get(dd / rel)


def _safe_rel(rel: str) -> str:
    parts = Path(rel).parts
    if not rel or Path(rel).is_absolute() or ".." in parts:
        raise ValueError(f"路径必须是包内相对路径：{rel!r}")
    return rel


def _raw_units() -> list[dict]:
    data = _read(PROMPTS_DIR / REGISTRY, tomllib.loads, strict=False)
    if data is None or data is _BAD:
        raise ValueError(f"{REGISTRY} 缺失或语法错误：{PROMPTS_DIR / REGISTRY}")
    return data.get("unit") or []


def registry() -> list[dict]:
    """REGISTRY.toml 里登记的全部单元（按文件顺序，返回副本）。"""
    return [dict(u) for u in _raw_units()]


def _unit(uid: str) -> dict:
    for u in _raw_units():
        if u.get("id") == uid:
            return dict(u)
    raise KeyError(f"没有设计单元 {uid}（pam design list 查看全部）")


def _editable(kind_group: tuple[str, ...], rel: str) -> bool:
    """editable = false 的单元不吃覆盖文件。注册表本身读坏时不拖垮对话：按可覆盖处理（错误由 pam design list 报出）。"""
    try:
        units = _raw_units()
    except ValueError:
        return True
    if _editable_index[0] is not units:  # 注册表文件变了（_read 换了新对象）才重建；每次取参数都扫一遍几百个单元太慢
        index: dict = {}
        for i, u in enumerate(units):
            index.setdefault((u.get("kind"), u.get("path")), (i, u.get("editable", True) is not False))
        _editable_index[:] = [units, index]
    hits = [h for k in kind_group if (h := _editable_index[1].get((k, rel)))]
    return min(hits)[1] if hits else True  # 按文件顺序第一条


def _text_state(rel: str) -> dict:
    """一个包内文本文件当前生效的来源：override / default / missing，附两处路径与回退原因。"""
    rel = _safe_rel(rel)
    dd = design_dir()
    default_p, override_p = PROMPTS_DIR / rel, (dd / rel if dd else None)
    st = {"effective": "missing", "active_path": None, "default_path": default_p, "override_path": override_p, "error": None, "text": None}
    if override_p is not None and override_p.exists():
        if not _editable(TEXT_KINDS, rel):
            st["error"] = "editable = false，覆盖文件不生效"
        else:
            t = _read(override_p, str, strict=False)
            if t is _BAD:
                st["error"] = "覆盖文件读不了（不是 UTF-8？），已回退默认值"
            elif t is not None:
                miss = _missing_sections(t, default_p)
                if miss:  # 结构契约（## <工具名> 一节一个，tools.browser_tool_descs）：缺的节由代码回退包内默认，这里报出来
                    st["error"] = f"覆盖文件缺这几节，用包内默认：{', '.join(miss)}"
                return {**st, "effective": "override", "active_path": override_p, "text": t}
    t = _read(default_p, str, strict=True)
    if t is not None:
        return {**st, "effective": "default", "active_path": default_p, "text": t}
    return st


_SECTION = re.compile(r"^## +([a-z_-]+(?:\.[a-z_]+)?)\s*$", re.M)  # 工具名（browser、browser.act）和过验证指南名（slider-puzzle）


def _missing_sections(over: str, default_p: Path) -> list[str]:
    """包内默认文本按 `## <名字>` 分节时（浏览器工具描述、过验证指南），覆盖文件少了哪几节。"""
    try:
        want = _SECTION.findall(_read(default_p, str, strict=True) or "")
    except OSError:
        return []
    have = set(_SECTION.findall(over))
    return [x for x in want if x not in have]


# 文件最开头的出处注释（`<!-- 出处：… -->`，第三方许可要求的署名）不发给模型。只认“出处：”开头的这一种，
# 别的开头注释（persona_dials 等按 `<!-- 标记 -->` 分段的块）原样保留。
_ATTRIBUTION = re.compile(r"\A<!--\s*出处：.*?-->[ \t]*\n?", re.S)


def text(rel: str) -> str:
    """包内 prompt 文件（相对 prompts/，带扩展名）当前生效的文本：覆盖文件优先，没有就用包内默认值，都没有抛 FileNotFoundError。
    prompts.load / render / assemble 都走这里，所以改了覆盖文件，下一轮拼提示时就生效。开头的出处注释会被剥掉。"""
    st = _text_state(rel)
    if st["text"] is None:
        raise FileNotFoundError(f"没有这个 prompt 文件：{rel}")
    return _ATTRIBUTION.sub("", st["text"], count=1)


class Policy:
    """一个领域的可调参数：policies/<领域>.toml（包内默认）叠加 <design_dir>/policies/<领域>.toml（覆盖，按键深合并）。
    get("a.b", 默认值)：点号取嵌套表；没有这个键、或值的类型和默认值对不上时返回默认值（int 可当 float 用）。"""

    def __init__(self, domain: str, data: dict, sources: list[str]):
        self.domain, self.data, self.sources = domain, data, sources

    def _lookup(self, key: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        if default is not None and not _same_type(cur, default):
            if (self.domain, key) not in _warned:
                _warned.add((self.domain, key))
                log.warning("policy %s.%s 的值 %r 和默认值类型不符，改用默认值 %r", self.domain, key, cur, default)
            return default
        return cur

    def get(self, key: str, default: Any = None) -> Any:
        cur = self._lookup(key, default)
        return copy.deepcopy(cur) if isinstance(cur, (dict, list)) else cur  # 同一个 Policy 会被多次取用（policy() 有缓存），调用方改了也不串

    def raw(self, key: str, default: Any = None) -> Any:
        """只读取值：同一套类型判定，但不复制表 / 数组；调用方约定不修改返回值。"""
        return self._lookup(key, default)

    def as_dict(self) -> dict:
        return copy.deepcopy(self.data)


def _same_type(v: Any, default: Any) -> bool:
    if isinstance(default, bool) or isinstance(v, bool):
        return isinstance(v, bool) and isinstance(default, bool)
    if isinstance(default, float):
        return isinstance(v, (int, float))
    return isinstance(v, type(default))


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise ValueError(f"不支持写进 TOML 的值：{v!r}")


def dump_toml(data: dict, header: str = "") -> str:
    """只支持 bool、int、float、str、数组和嵌套表；顶层标量写在第一个 [表] 之前；header 是调用方的文件头（原样放在最前面）。"""
    lines: list[str] = []

    def table(d: dict, prefix: str) -> None:
        scalars = [(k, v) for k, v in d.items() if not isinstance(v, dict)]
        subs = [(k, v) for k, v in d.items() if isinstance(v, dict)]
        if prefix and scalars:
            lines.append(f"\n[{prefix}]")
        for k, v in scalars:
            lines.append(f"{k} = {_toml_value(v)}")
        for k, v in subs:
            table(v, f"{prefix}.{k}" if prefix else k)

    table(data, "")
    return header + "\n".join(lines).lstrip("\n") + "\n"


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def policy(domain: str) -> Policy:
    """读一个领域的参数。进程内写入立即生效，外部改动按原有间隔复查 mtime，在用到的地方现取。
    两个文件都没有时返回空 Policy，get() 一律回退到调用方给的默认值。"""
    if not DOMAIN_RE.match(domain or ""):
        raise ValueError(f"领域名只能是小写字母、数字、下划线：{domain!r}")
    rel = f"policies/{domain}.toml"
    base_p = PROMPTS_DIR / rel
    dd = design_dir()
    key = (str(base_p), str(dd) if dd is not None else None)
    now = time.monotonic()
    hit = _policies.get(domain)
    if (hit and hit[0] == key and all(now - _checked.get(p, -STAT_TTL_S) < STAT_TTL_S for p in hit[4])):
        return hit[3]
    over_p = dd / rel if dd is not None and _editable(("policy",), rel) else None
    base = _read(base_p, tomllib.loads, strict=True)
    over = _read(over_p, tomllib.loads, strict=False) if over_p is not None else None
    files = (over_p,) if over_p is not None else ()
    # _read 按 (mtime, size) 缓存解析结果：两个文件都没变时拿到的是同一对对象，直接复用上次合好的 Policy。
    # 列表接口每条记录要取好几次参数（goals.list 900 个目标约 5000 次），每次深拷贝 + 合并占了大半耗时。
    if hit and hit[1] is base and hit[2] is over:
        _policies[domain] = (key, base, over, hit[3], files)
        return hit[3]
    data = copy.deepcopy(base) if isinstance(base, dict) else {}
    sources = [str(PROMPTS_DIR / rel)] if isinstance(base, dict) else []
    if isinstance(over, dict):
        data = merge(data, copy.deepcopy(over))
        sources.append(str(dd / rel))
    pol = Policy(domain, data, sources)
    _policies[domain] = (key, base, over, pol, files)
    return pol


def forget(p: Path) -> None:
    """让一个设计文件的缓存失效：下一次读一定重新 stat、重新解析。同进程里刚写完马上要读的地方必须经过这里，
    否则 STAT_TTL_S 内拿到的是写之前的值（写完返回旧状态、事件和联动都按旧值走）。"""
    _cache.pop(p, None)
    _checked.pop(p, None)
    _errors.pop(p, None)
    if p.is_relative_to(PROMPTS_DIR):
        _policies.clear()


def write_override(rel: str, text: str) -> Path:
    """往覆盖目录（<data_dir>/design/<rel>）写一个文件的唯一入口：原子换名，写完立刻让这个路径的缓存失效。
    没有数据目录（只用包内默认）时抛 RuntimeError。"""
    from . import oscompat

    dd = design_dir()
    if dd is None:
        raise RuntimeError("没有数据目录，改不了设计文件")
    target = dd / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        oscompat.write_atomic(target, text)
    finally:
        forget(target)
    return target


def write_policy(domain: str, values: dict, header: str = "") -> Path:
    """改一个领域的运行时覆盖：读出覆盖文件现有的键，合进 values，整份写回（write_override）。读坏的覆盖文件按空的改写。
    读之前先 forget：读改写要以磁盘上此刻的内容为底，不能用 STAT_TTL_S 内的缓存——否则另一个进程（daemon / serve）
    或手工刚改的键会被这次整份写回盖掉。"""
    if not DOMAIN_RE.match(domain or ""):
        raise ValueError(f"领域名只能是小写字母、数字、下划线：{domain!r}")
    rel = f"policies/{domain}.toml"
    dd = design_dir()
    if dd is not None:
        forget(dd / rel)
    current = _read(dd / rel, tomllib.loads, strict=False) if dd is not None else None
    merged = merge(current if isinstance(current, dict) else {}, values)
    return write_override(rel, dump_toml(merged, header))


def overridden(domain: str, key: str) -> bool:
    """运行时覆盖文件（<design_dir>/policies/<领域>.toml）里有没有写这个键（点号取嵌套表）：写了就照写的，不再由别的设置推出（pam.concurrency）。"""
    rel, dd = f"policies/{domain}.toml", design_dir()
    if dd is None or not DOMAIN_RE.match(domain or "") or not _editable(("policy",), rel):
        return False
    cur = _read(dd / rel, tomllib.loads, strict=False)
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def units() -> list[dict]:
    """全部单元和各自当前生效的来源（开发者面板 / pam design list 用）。字段：登记的字段 + effective（override / default /
    workspace / template / missing / doc）、active_path、default_path、override_path、error（为什么没用上覆盖文件）。"""
    return [_state_of(u) for u in registry()]


def _str(p: Any) -> str | None:
    return str(p) if p is not None else None


def _state_of(u: dict) -> dict:
    kind, rel = u.get("kind"), u.get("path") or ""
    out = {**u, "editable": u.get("editable", True) is not False}
    try:
        if kind in TEXT_KINDS:
            st = _text_state(rel)
        elif kind == "policy":
            st = _policy_state(rel)
        elif kind == "persona_file":
            st = _persona_state(rel)
        elif kind == "doc":
            p = REPO_DIR / _safe_rel(rel)
            st = {"effective": "doc" if p.exists() else "missing", "active_path": p if p.exists() else None, "default_path": p, "override_path": None, "error": None}
        else:
            st = {"effective": "missing", "active_path": None, "default_path": None, "override_path": None, "error": f"未知 kind {kind!r}"}
    except (ValueError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        st = {"effective": "missing", "active_path": None, "default_path": None, "override_path": None, "error": str(e)}
    out.update({k: _str(st.get(k)) if k.endswith("_path") else st.get(k) for k in ("effective", "active_path", "default_path", "override_path", "error")})
    return out


def _policy_state(rel: str) -> dict:
    rel = _safe_rel(rel)
    dd = design_dir()
    default_p, override_p = PROMPTS_DIR / rel, (dd / rel if dd else None)
    st = {"effective": "missing", "active_path": None, "default_path": default_p, "override_path": override_p, "error": None}
    if _read(default_p, tomllib.loads, strict=True) is not None:
        st.update(effective="default", active_path=default_p)
    if override_p is not None and override_p.exists():
        over = _read(override_p, tomllib.loads, strict=False)
        if not _editable(("policy",), rel):
            st["error"] = "editable = false，覆盖文件不生效"
        elif isinstance(over, dict):
            st.update(effective="override", active_path=override_p)  # 按键叠在默认值上，覆盖文件没写的键仍取默认
        else:
            st["error"] = "覆盖文件 TOML 语法错误，已回退默认值"
    return st


def _persona_state(rel: str) -> dict:
    """人设文件的运行时副本在工作区（memory.files.put 或直接改文件）；workspace.py 的模板只在工作区还没有这个文件时写入。"""
    from ..store.workspace import CORE_FILES, template_dir

    rel = _safe_rel(rel)
    ws = _state["workspace"]
    live = ws / rel if ws else None
    tpl = str(template_dir(_state["lang"]) / rel)  # 按实例语言选模板（P-LOC-1），和 workspace.init 种下的一致
    st = {"effective": "missing", "active_path": None, "default_path": tpl if rel in CORE_FILES else None, "override_path": live, "error": None}
    if live is not None and live.exists():
        st.update(effective="workspace", active_path=live)
    elif rel in CORE_FILES:
        st.update(effective="template", active_path=tpl)
    return st


def prompt(uid: str) -> str:
    """按 id 读一个文本单元当前生效的原文（模板变量 {{x}} 不渲染，渲染用 prompts.fill）。policy 单元用 policy(领域)。"""
    u = _unit(uid)
    kind, rel = u.get("kind"), u.get("path") or ""
    if kind in TEXT_KINDS:
        return text(rel)
    if kind == "persona_file":
        from ..store.workspace import CORE_FILES, core_files

        st = _persona_state(rel)
        if st["effective"] == "workspace":
            return Path(st["active_path"]).read_text(encoding="utf-8")
        if rel in CORE_FILES:
            return core_files(_state["lang"])[rel]
        raise FileNotFoundError(f"{uid}：工作区和模板里都没有 {rel}")
    if kind == "doc":
        return (REPO_DIR / _safe_rel(rel)).read_text(encoding="utf-8")
    raise ValueError(f"{uid} 是 {kind}，用 design.policy(领域) 读参数")


def where(uid: str) -> dict:
    """一个单元的登记信息 + 当前生效来源与路径（pam design where 用）。"""
    return _state_of(_unit(uid))


def check() -> list[str]:
    """注册表自检，返回问题列表（空 = 没问题）：字段齐全、id 不重复、路径存在、包内 prompt/policy 文件都已登记、
    workspace.py 的人设模板都已登记、blocks 的 used_by 与 prompts.LAYOUTS 一致。tests/test_design.py 跑它。"""
    from .. import prompts
    from ..store.workspace import CORE_FILES

    try:
        units_ = registry()
    except ValueError as e:
        return [str(e)]
    problems, seen = [], set()
    for i, u in enumerate(units_):
        uid = u.get("id") or f"#{i}"
        miss = [k for k in REQUIRED if k not in u]
        if miss:
            problems.append(f"{uid}：缺字段 {', '.join(miss)}")
        if not ID_RE.match(str(u.get("id") or "")):
            problems.append(f"{uid}：id 要写成 <领域>.<名字>（小写、数字、下划线）")
        if uid in seen:
            problems.append(f"{uid}：id 重复")
        seen.add(uid)
        kind, rel = u.get("kind"), str(u.get("path") or "")
        if kind not in KINDS:
            problems.append(f"{uid}：kind 必须是 {' | '.join(KINDS)}")
            continue
        if not isinstance(u.get("used_by", []), list):
            problems.append(f"{uid}：used_by 要写成列表")
        try:
            _safe_rel(rel)
        except ValueError as e:
            problems.append(f"{uid}：{e}")
            continue
        exists = {"persona_file": rel in CORE_FILES, "doc": (REPO_DIR / rel).exists()}.get(kind, (PROMPTS_DIR / rel).exists())
        if not exists:
            problems.append(f"{uid}：{kind} 的 path 不存在：{rel}")
    paths = {(u.get("kind"), u.get("path")) for u in units_}
    for p in sorted(PROMPTS_DIR.rglob("*")):
        rel = p.relative_to(PROMPTS_DIR).as_posix()
        if rel.startswith("persona/templates/"):  # 人设模板按 persona_file 登记（下面按 CORE_FILES 查），许可证声明按 doc 登记
            continue
        if p.is_file() and p.suffix in (".md", ".toml") and p.name not in (REGISTRY, "README.md", "THIRD_PARTY_NOTICES.md"):  # 许可证声明按 doc 登记（REPO 相对路径）
            kind_ok = ("policy",) if rel.startswith("policies/") else TEXT_KINDS
            if not any((k, rel) in paths for k in kind_ok):
                problems.append(f"{rel}：包内文件没登记到 {REGISTRY}")
    for name in CORE_FILES:
        if ("persona_file", name) not in paths:
            problems.append(f"{name}：workspace.py 的人设模板没登记到 {REGISTRY}")
    want: dict[str, set[str]] = {}
    for layout in prompts.LAYOUTS:
        for b in prompts.blocks_of(layout):
            want.setdefault(f"blocks/{b}.md", set()).add(layout)
    for u in units_:
        rel = u.get("path")
        if u.get("kind") in TEXT_KINDS and rel in want:
            got = set(u.get("used_by") or []) & set(prompts.LAYOUTS)
            if got != want[rel]:
                problems.append(f"{u.get('id')}：used_by 的会话类型 {sorted(got)} 和 prompts.LAYOUTS {sorted(want[rel])} 不一致")
    return problems


def stray_overrides() -> list[dict]:
    """<design_dir> 里不会生效的文件：没登记的路径（多半是写错了路径，只有代码恰好读这个路径时才生效）或 editable = false 的单元。"""
    dd = design_dir()
    if dd is None or not dd.is_dir():
        return []
    units_ = {u.get("path"): u for u in registry() if u.get("kind") in PKG_KINDS}
    out = []
    for p in sorted(dd.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(dd).as_posix()
        u = units_.get(rel)
        if u is None:
            out.append({"path": str(p), "reason": "没登记的路径，多半写错了"})
        elif u.get("editable", True) is False:
            out.append({"path": str(p), "reason": f"{u.get('id')} 是 editable = false"})
    return out


def list_units() -> dict:
    return {"design_dir": _str(design_dir()), "units": units(), "stray_overrides": stray_overrides()}


# ---------- 只读接口：RPC design.list（proto/CONTRACT.md「设计单元」）与 CLI pam design list|show|where ----------


def routes(app) -> "list[Route]":
    async def design_list(p, conn):
        return list_units()

    return [Route("design.list", design_list, owner="U05-llm", kind="read")]


def add_cli(sub) -> None:
    d = sub.add_parser("design", help="设计单元（prompt / policy / 人设 / 设计文档）：只读查看")
    ds = d.add_subparsers(dest="op", required=True)
    x = ds.add_parser("list", help="全部单元与当前生效来源")
    x.add_argument("--json", action="store_true")
    ds.add_parser("show", help="打印当前生效的内容（policy 打印合并后的参数）").add_argument("id")
    ds.add_parser("where", help="生效来源、默认值路径、覆盖文件路径").add_argument("id")


async def cmd_design(app, a) -> None:
    if a.op == "list":
        data = list_units()
        if a.json:
            print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
            return
        print(f"覆盖目录：{data['design_dir'] or '（未配置）'}")
        for u in data["units"]:
            flag = f"  ! {u['error']}" if u["error"] else ""
            print(f"{u['id']:<34} {u['kind']:<16} {u['effective']:<9} {u['path']}{flag}")
        for s in data["stray_overrides"]:
            print(f"不生效的覆盖文件：{s['path']}（{s['reason']}）")
        for msg in check():
            print(f"注册表问题：{msg}")
    elif a.op == "show":
        u = _unit(a.id)
        if u.get("kind") == "policy":
            print(json.dumps(policy(Path(u["path"]).stem).as_dict(), ensure_ascii=False, indent=2, default=str), flush=True)
        else:
            print(prompt(a.id).rstrip("\n"), flush=True)
    elif a.op == "where":
        u = where(a.id)
        for k in ("id", "kind", "effective", "active_path", "default_path", "override_path", "error", "source", "used_by", "notes"):
            if u.get(k) not in (None, "", []):
                print(f"{k:<14} {u[k]}", flush=True)
