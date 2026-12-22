# 统一敏感闸（Group §1.3 R-06 / §2.2 抽象 3 / §5.3；T-124）。
#
# 为什么存在：归档、账本入账、打包上传三处原本各写一遍脱敏正则（R-06 明令禁止）。这里做成唯一入口，
# 三层扫描，裁决只有三档：
#   L1 路径   —— 文件名/目录已经说明这是凭据（`.env`、`id_rsa*`、`*credential*`、`.aws/`…）→ 阻断
#   L2 正文   —— 内容里有密钥/内网地址/口令赋值（`sk-`、`AKIA`、`BEGIN PRIVATE KEY`、`ghp_`、`xoxb-`、
#                 RFC1918 地址、`password=`、`token=`）→ 阻断（带行号）
#   L3 工具参数 —— 工具入参里的同一批特征 → 不阻断，替换成 `hsurr:<规则>` 替身再落盘/上传
#
# 裁决：`verdict()` 返回 "block"（有 L1/L2）/ "redact"（只有 L3）/ "clean"。
#       调用方拿到 block 时把会话降级 private、写 audit_events（规则名 + 文件 + 行号），并中断后续入账；
#       本地会话不删（T-124 禁止自动删除）。白名单放行也要留审计（谁被放过、按哪条规则）。
#
# 复用而不重写：L3 的 URL 口径直接用 `pam.guard.egress.redact`（去掉 user:pass@），再套 `hsurr:` 替身；
# 本文件不复制它的实现。依赖：标准库 + group_core.errors（仅错误码常量）。
#
# 用法：
#   gate = SensitiveGate()
#   gate.scan_path(".familiar/sessions/sess_02.jsonl")     # None
#   gate.scan_path("deploy/prod.env")                      # Hit(layer="L1", rule="env_file", …)
#   gate.scan_text('token=abc123\nlet ok = 1', path="a.js") # [Hit(layer="L2", rule="token_assignment", line=1, …)]
#   gate.redact_args({"url": "socks5h://u:p@192.0.2.2:1080"})# {"url": "socks5h://…@192.0.2.2:1080"}
#   gate.verdict()                                          # "block"
#   gate.receipt()                                          # 写 audit_events 的结构化回执
from __future__ import annotations

import fnmatch
import ipaddress
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..guard.egress import redact as _egress_redact

SURROGATE = "hsurr:"
"""L3 替身前缀：`hsurr:openai_key` —— 一眼能看出「这里原来是密钥，已被替换」。"""

LAYERS = ("L1", "L2", "L3")
VERDICTS = ("clean", "block", "redact")
QUOTE_MAX = 120
"""回执里引用的片段上限（字符）：够定位，不把整段密钥抄进审计表。"""

MAX_SCAN_BYTES = 8 << 20
"""单个文件最多扫这么多字节（8MB）：再大的按二进制/附件处理，不整块读进内存。"""

BINARY_HEAD = 8192
"""判断「这是不是文本」看的头部长度：头部有 NUL 就当二进制跳过。"""

SECRET_ARG_KEYS: tuple[str, ...] = (
    "password", "passwd", "pwd", "passphrase", "secret", "token", "access_token", "refresh_token",
    "api_key", "apikey", "authorization", "cookie", "set-cookie", "private_key", "client_secret",
    "session_key", "bearer",
)
"""参数名本身就是凭据线索（L3）：值整体换成替身，键名保留，调用方还能看出这里原来有个密钥。"""


# ---------------------------------------------------------------------------
# 规则
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hit:
    """一次命中。`quote` 是脱敏后的片段（密钥已换成 `hsurr:<规则>`），可以直接进审计表。"""

    layer: str
    rule: str
    path: str = ""
    line: int = 0
    quote: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"layer": self.layer, "rule": self.rule, "path": self.path, "line": self.line, "quote": self.quote}

    def __str__(self) -> str:
        where = self.path or "?"
        return f"{self.layer}:{self.rule} @ {where}" + (f":{self.line}" if self.line else "")


@dataclass(frozen=True, slots=True)
class _Rule:
    """一条文本规则。`check` 用来给正则再加一道确定性判定（例如内网地址要逐段核 octet）。"""

    name: str
    pattern: re.Pattern[str]
    check: Callable[[re.Match[str]], bool] | None = None

    def finditer(self, text: str) -> list[re.Match[str]]:
        out = []
        for m in self.pattern.finditer(text):
            if self.check is None or self.check(m):
                out.append(m)
        return out


def _ip_check(match: re.Match[str]) -> bool:
    """正则只负责框形状，是不是内网地址由 ipaddress 判定（不误伤 123.10.0.1 这类公网地址）。

    环回地址（127.0.0.1）不算：项目里到处写着它，本身不泄漏任何东西，算进来只会制造噪声。
    """
    try:
        addr = ipaddress.ip_address(match.group(0))
    except ValueError:
        return False
    if addr.is_loopback:
        return False
    return addr.is_private or addr.is_link_local


DEFAULT_PATH_RULES: tuple[tuple[str, str], ...] = (
    ("env_file", ".env"),
    ("env_file", "*.env"),
    ("env_file", ".env.*"),
    ("ssh_private_key", "id_rsa*"),
    ("ssh_private_key", "id_ed25519*"),
    ("ssh_private_key", "id_ecdsa*"),
    ("ssh_private_key", "id_dsa*"),
    ("dot_secret_file", ".git-credentials"),
    ("dot_secret_file", ".netrc"),
    ("dot_secret_file", ".npmrc"),
    ("dot_secret_file", ".pypirc"),
    ("credential_file", "*credential*"),
    ("credential_file", "*credentials*"),
    ("aws_dir", ".aws/*"),
    ("aws_dir", "*/.aws/*"),
    ("ssh_dir", ".ssh/*"),
    ("ssh_dir", "*/.ssh/*"),
    ("private_key_file", "*.pem"),
    ("private_key_file", "*.p12"),
    ("private_key_file", "*.pfx"),
)
"""L1：路径即凭据。比对时同时看相对路径与文件名（`config/prod.env` 与 `prod.env` 都算）。"""

DEFAULT_TEXT_RULES: tuple[dict[str, Any], ...] = (
    {"rule": "openai_key", "pattern": r"\bsk-(?:live|proj|test|ant)?-?[A-Za-z0-9_\-]{16,}\b"},
    {"rule": "aws_access_key", "pattern": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"},
    {"rule": "private_key_block", "pattern": r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"},
    {"rule": "github_token", "pattern": r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"},
    {"rule": "slack_token", "pattern": r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"},
    {"rule": "internal_ip", "pattern": r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", "check": "ip"},
    {"rule": "password_assignment", "pattern": r"(?i)[A-Za-z0-9_]*(?:password|passwd|pwd|passphrase)\s*[:=]\s*\S+"},
    {"rule": "token_assignment", "pattern": r"(?i)[A-Za-z0-9_]*(?:access_token|refresh_token|api_key|apikey|secret|token)\s*[:=]\s*\S+"},
)
"""L2/L3 特征。顺序即回执顺序；同一行命中多条就各记一条（审计要看全）。"""


def _compile(entry: Any, index: int) -> _Rule:
    """自定义规则：dict（rule/pattern/flags/check）或裸正则字符串。"""
    if isinstance(entry, str):
        return _Rule(f"custom_{index}", re.compile(entry))
    if not isinstance(entry, Mapping):
        raise TypeError(f"第 {index} 条规则既不是字符串也不是对象：{type(entry).__name__}")
    pattern = entry.get("pattern") or entry.get("re")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"第 {index} 条规则缺少 pattern")
    flags = entry.get("flags", 0)
    if isinstance(flags, str):
        flags = sum(getattr(re, f.upper()) for f in flags) if flags else 0
    check = entry.get("check")
    fn = _ip_check if check == "ip" else (check if callable(check) else None)
    return _Rule(str(entry.get("rule") or entry.get("name") or f"custom_{index}"), re.compile(pattern, int(flags)), fn)


def _clip(text: str, limit: int = QUOTE_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _norm_path(path: str | Path) -> str:
    text = str(path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _looks_binary(head: bytes) -> bool:
    return b"\x00" in head[:BINARY_HEAD]


# ---------------------------------------------------------------------------
# 闸门
# ---------------------------------------------------------------------------


@dataclass
class SensitiveGate:
    """三层敏感闸。实例是有状态的（累计 hits + 审计），一个回合/一个包用一个新的。"""

    rules: dict[str, Any] | None = None
    max_scan_bytes: int = MAX_SCAN_BYTES
    hits: list[Hit] = field(default_factory=list)
    audit: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        r = dict(self.rules or {})
        self.rules = r
        self._path_rules: tuple[tuple[str, str], ...] = self._build_path_rules(r)
        self._text_rules: tuple[_Rule, ...] = self._build_text_rules(r.get("text") or r.get("l2"), "text")
        self._arg_rules: tuple[_Rule, ...] = self._build_text_rules(r.get("args") or r.get("l3"), "args")
        self._whitelist: tuple[dict[str, str], ...] = tuple(self._build_whitelist(r.get("whitelist")))
        if "max_scan_bytes" in r:
            self.max_scan_bytes = int(r["max_scan_bytes"])

    # -- 构造 ---------------------------------------------------------------

    def _build_path_rules(self, r: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
        extra = r.get("path") or r.get("l1") or ()
        out = [] if r.get("replace") else list(DEFAULT_PATH_RULES)
        for entry in extra:
            if isinstance(entry, str):
                out.append(("custom_path", entry))
            elif isinstance(entry, Mapping) and entry.get("pattern"):
                out.append((str(entry.get("rule") or "custom_path"), str(entry["pattern"])))
            else:
                raise TypeError(f"L1 规则要么是 glob 字符串要么带 pattern：{entry!r}")
        return tuple(out)

    def _build_text_rules(self, extra: Any, layer: str) -> tuple[_Rule, ...]:
        out: list[_Rule] = []
        if not (self.rules or {}).get("replace"):
            for i, d in enumerate(DEFAULT_TEXT_RULES):
                out.append(_compile(d, i))
        for i, entry in enumerate(extra or ()):
            out.append(_compile(entry, i))
        return tuple(out)

    def _build_whitelist(self, entries: Any) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for entry in entries or ():
            if isinstance(entry, str):
                out.append({"pattern": entry, "why": "", "layer": ""})
            elif isinstance(entry, Mapping):
                pat = entry.get("pattern") or entry.get("glob") or entry.get("path")
                if not pat:
                    raise ValueError(f"白名单条目缺少 pattern：{entry!r}")
                out.append({"pattern": str(pat), "why": str(entry.get("why") or entry.get("reason") or ""),
                            "layer": str(entry.get("layer") or "")})
            else:
                raise TypeError(f"白名单条目要么是 glob 字符串要么带 pattern：{entry!r}")
        return out

    # -- L1 ----------------------------------------------------------------

    def scan_path(self, path: str | Path) -> Hit | None:
        """文件路径扫描。命中返回 Hit（layer="L1"），白名单放行返回 None 并留审计。"""
        rel = _norm_path(path)
        if not rel:
            return None
        base = rel.rsplit("/", 1)[-1]
        for rule, glob in self._path_rules:
            if not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(base, glob)):
                continue
            if self._allow(rel, "L1", rule):
                return None
            hit = Hit("L1", rule, rel, 0, _clip(rel))
            self.hits.append(hit)
            return hit
        return None

    # -- L2 ----------------------------------------------------------------

    def scan_text(self, text: str, path: str | Path = "") -> list[Hit]:
        """正文扫描：逐行给出行号；`quote` 已把密钥换成 `hsurr:<规则>`，可以安全写审计。"""
        rel = _norm_path(path)
        out: list[Hit] = []
        for lineno, line in enumerate(str(text).splitlines(), 1):
            for rule in self._text_rules:
                for m in rule.finditer(line):
                    if self._allow(rel, "L2", rule.name):
                        break
                    hit = Hit("L2", rule.name, rel, lineno, _mask_line(line, m, rule.name))
                    out.append(hit)
                    self.hits.append(hit)
        return out

    def scan_file(self, file: str | Path, rel: str | Path | None = None) -> list[Hit]:
        """文本文件扫描：超 max_scan_bytes 或头部有 NUL 的直接跳过（按附件处理，不整块读）。"""
        p = Path(file)
        where = _norm_path(rel if rel is not None else p)
        try:
            size = p.stat().st_size
        except OSError:
            return []
        if size > self.max_scan_bytes or not p.is_file():
            return []
        try:
            data = p.read_bytes()
        except OSError:
            return []
        if _looks_binary(data):
            return []
        return self.scan_text(data.decode("utf-8", "ignore"), where)

    # -- L3 ----------------------------------------------------------------

    def redact_args(self, args: Any, path: str = "args") -> Any:
        """工具参数脱敏：不阻断原文流程，只把凭据换成 `hsurr:<规则>` 替身。

        字典里键名本身像凭据的（`api_key` / `password` / `authorization`…）整值换替身；
        其余字符串按 L3 规则逐处替换；URL 先过 `guard.egress.redact` 去掉 user:pass@。
        """
        return self._walk(args, path)

    # 归档器（T-121）用的名字，语义同一个：只做 L3。
    def redact_tool_args(self, args: Any, path: str = "args") -> Any:
        return self.redact_args(args, path)

    def _walk(self, value: Any, path: str) -> Any:
        if isinstance(value, Mapping):
            out: dict[Any, Any] = {}
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if isinstance(key, str) and self._secret_key(key) and isinstance(item, str) and item:
                    out[key] = self._hit_arg(child, item, f"arg_{key.lower().replace('-', '_')}")
                else:
                    out[key] = self._walk(item, child)
            return out
        if isinstance(value, (list, tuple)):
            seq = [self._walk(item, f"{path}[{i}]") for i, item in enumerate(value)]
            return type(value)(seq) if isinstance(value, tuple) else seq
        if isinstance(value, str):
            return self._redact_str(value, path)
        return value

    def _secret_key(self, key: str) -> bool:
        k = key.strip().lower()
        return k in SECRET_ARG_KEYS or any(k.endswith("_" + s) or k.startswith(s + "_") for s in SECRET_ARG_KEYS)

    def _redact_str(self, text: str, path: str) -> str:
        out = text
        if "://" in out:
            cleaned = _egress_redact(out)
            if cleaned and cleaned != out:
                self._hit_arg(path, out, "url_credentials")
                out = cleaned
        for rule in self._arg_rules:
            matches = rule.finditer(out)
            if not matches:
                continue
            self._hit_arg(path, out, rule.name)
            out = rule.pattern.sub(f"{SURROGATE}{rule.name}", out)
        return out

    def _hit_arg(self, path: str, value: str, rule: str) -> str:
        hit = Hit("L3", rule, path, 0, _clip(f"{SURROGATE}{rule} ← {_preview(value)}"))
        self.hits.append(hit)
        return f"{SURROGATE}{rule}"

    # -- 裁决 --------------------------------------------------------------

    def verdict(self) -> str:
        """L1/L2 命中 → block（降级 private）；只有 L3 → redact（照常走）；一条没有 → clean。"""
        if any(h.layer in ("L1", "L2") for h in self.hits):
            return "block"
        return "redact" if self.hits else "clean"

    @property
    def blocked(self) -> bool:
        return self.verdict() == "block"

    def receipt(self) -> dict[str, Any]:
        """写 audit_events 的回执：裁决 + 命中的文件/规则/行号 + 白名单放行记录。"""
        files: list[dict[str, Any]] = []
        seen: set[tuple[str, str, int]] = set()
        for h in self.hits:
            if h.layer == "L3":
                continue
            key = (h.path, h.rule, h.line)
            if key in seen:
                continue
            seen.add(key)
            files.append({"path": h.path, "rule": h.rule, "line": h.line, "layer": h.layer})
        return {"verdict": self.verdict(), "hits": [h.to_dict() for h in self.hits], "files": files,
                "allowed": list(self.audit)}

    def reset(self) -> None:
        self.hits.clear()
        self.audit.clear()

    def to_audit_event(self, *, project_id: str = "", session_id: str = "", member_id: str = "") -> dict[str, Any]:  # default-ok: 审计事件的归属字段：空=这次是打包前的通用扫描，不属于具体项目/会话
        """`audit_events` 一行（team 模块直接落库）：降级动作 + 规则名 + 文件/行号。"""
        rec = self.receipt()
        return {"kind": "sensitive.blocked" if rec["verdict"] == "block" else "sensitive.redacted",
                "project_id": project_id, "session_id": session_id, "member_id": member_id,
                "verdict": rec["verdict"], "files": rec["files"], "hits": len(rec["hits"]),
                "rule": rec["files"][0]["rule"] if rec["files"] else ""}

    # -- 白名单 ------------------------------------------------------------

    def _allow(self, path: str, layer: str, rule: str) -> bool:
        """命中白名单 → 放行并留审计（谁放的、按哪条、为什么）。"""
        base = path.rsplit("/", 1)[-1] if path else ""
        for entry in self._whitelist:
            if entry["layer"] and entry["layer"] != layer:
                continue
            pat = entry["pattern"]
            if fnmatch.fnmatch(path, pat) or (base and fnmatch.fnmatch(base, pat)):
                self.audit.append({"path": path, "layer": layer, "rule": rule, "why": entry["why"], "pattern": pat})
                return True
        return False


def _preview(value: str, limit: int = 24) -> str:
    """替身回执里的原文预览：只留头几个字符，够认出是哪种凭据，不能还原。"""
    text = " ".join(str(value).split())
    return text[:limit] + ("…" if len(text) > limit else "") if text else "…"


def _mask_line(line: str, match: re.Match[str], rule: str) -> str:
    """把命中段换成 `hsurr:<规则>` 后截断，审计里不出现原文密钥。"""
    return _clip((line[: match.start()] + SURROGATE + rule + line[match.end():]).strip())


def scan_tree(root: str | Path, gate: SensitiveGate | None = None) -> tuple[SensitiveGate, list[Hit]]:
    """整棵树扫一遍（路径 + 正文），打包前的便捷入口；返回 (gate, hits)。"""
    g = gate or SensitiveGate()
    base = Path(root)
    hits: list[Hit] = []
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(base).as_posix()
        h = g.scan_path(rel)
        if h is not None:
            hits.append(h)
            continue
        hits.extend(g.scan_file(p, rel))
    return g, hits


__all__ = [
    "DEFAULT_PATH_RULES", "DEFAULT_TEXT_RULES", "Hit", "LAYERS", "MAX_SCAN_BYTES", "QUOTE_MAX",
    "SECRET_ARG_KEYS", "SURROGATE", "SensitiveGate", "VERDICTS", "scan_tree",
]
