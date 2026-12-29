# 导出和打包前的敏感内容检查（REV-03 保留段 + REV-07 收口 / WP-06 ⑥）：`ExportRedactionGate`。
#
# 为什么单独一层：`SensitiveGate`（share_sync/sensitive_gate.py）管的是**三条流共同的**敏感面——归档、
# 账本入账、打包上传都过它，L1 路径 / L2 正文 / L3 工具参数三档，命中就记审计。它回答的是
# 「这段内容能不能留在本机 / 能不能进账本」。但「**显式**导出/打包」是另一件事：用户点了「导出」「发布」，
# 东西要离开这台机器（同事的核、U 盘、对方邮箱）。同一个字节串在两个场景下的处置不一样：
#
#   - 入账：密钥出现在会话原文里 → 记审计 + 该会话降级，**不删本地内容**（T-124 禁止自动删除）；
#   - 导出/打包：密钥出现在要发出去的包里 → **整包拒发**（block），或先换成 `hsurr:<规则>` 替身再发（redact）。
#
# 所以这里不重写正则（R-06 明令禁止各处各写一套）：密钥/令牌/私钥的**特征表直接取** `DEFAULT_TEXT_RULES`，
# 本模块只补一条导出场景独有的、SensitiveGate 里没有的规则——**绝对家目录路径**（`/Users/<user>/…`、
# `/home/<user>/…`、`C:\Users\<user>\…`）：它不一定机密，但它把「这台机器上是谁」连同用户名带出本机，
# 而导出包最终会落到别人机器上，路径毫无用处、只会泄漏本机结构。替换成 `<user>` 就够定位了。
#
# 裁决三档（与 SensitiveGate 的 clean/block/redact 同名，便于审计表统一）：
#   clean  —— 包里没有疑似凭据 / 家目录路径；
#   block  —— 有命中，且闸在 block 档：抛 `export_blocked_sensitive`，**一个对象都不落盘**；
#   redact —— 有命中，闸在 redact 档：正文换成 `hsurr:<规则>` / `<user>`，清单里重算 sha256 与字节数，
#             并把替换记录写进 `manifest["export_redactions"]`（谁被换了几处，可按规则追）。
#
# 用法：
#   gate = ExportRedactionGate.for_publish()           # 用户发布时默认隐藏敏感内容，组织可以强制拒发
#   decision = gate.inspect(root, manifest)            # 只看不动作（预览「这个包发不发得出去」）
#   manifest = gate.enforce(root, manifest)            # block 档命中 → raise；干净 → 原样回
#   gate = ExportRedactionGate(mode="redact")
#   manifest = gate.redact_manifest(root, manifest)    # 重算 sha/bytes + 记 export_redactions
#   gate.redacted_bytes                                # {rel: bytes}：调用方据此写对象（替身版）
#
# 权限 / 边界：
#   - 只读（除 redact_manifest 在内存里改清单对象）；不改项目里的任何文件，不删命中内容；
#   - 二进制附件沿用附件策略，无法完整扫描的文本拒绝导出；
#   - 回执里的 `quote` 是**已打码**的片段（密钥换成 `hsurr:<规则>`、用户名换成 `<user>`），审计表可存。
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..base import design
from ..conf import enterprise_policy
from ..group_core.errors import GroupError
from .sensitive_gate import BINARY_HEAD, MAX_SCAN_BYTES, QUOTE_MAX, DEFAULT_TEXT_RULES, _looks_binary

SURROGATE = "hsurr:"
"""正文里的密钥替身前缀（与 SensitiveGate 的 L3 同一套记号，读日志的人一眼能认）。"""

USER_MASK = "<user>"
"""家目录路径里的用户名替身：`/Users/<user>/a.md` → `/Users/<user>/a.md`。"""

VERDICTS = ("clean", "block", "redact")
MODES = ("block", "redact")
ERROR_CODE = "export_blocked_sensitive"

# 导出场景独有的规则：绝对家目录路径（macOS / Linux / Windows 三种写法）。
HOME_PATH_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("home_dir_path", re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/([\w.-]+)")),
    ("home_dir_path", re.compile(r"[A-Za-z]:\\\\?Users\\\\?([\w.-]+)")),
)
r"""排除 `../Users/…` 这类相对路径。组 1 为用户名，可紧跟在中文描述后。"""

SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (str(r["rule"]), re.compile(str(r["pattern"])))
    for r in DEFAULT_TEXT_RULES
    if str(r.get("rule")) != "internal_ip"  # 内网地址不算导出阻断项（排错记录里到处都有）
)
"""密钥 / 令牌 / 私钥的特征表：**取** gate 模块的那一份，不复制（R-06）。"""


@dataclass(frozen=True, slots=True)
class ExportHit:
    """一次命中。`quote` 已打码（密钥 → `hsurr:`，用户名 → `<user>`），可以直接进审计表。"""

    rule: str
    path: str
    line: int
    quote: str
    action: str = "block"

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "path": self.path, "line": self.line, "quote": self.quote,
                "action": self.action}

    def __str__(self) -> str:  # 审计/报错里的一行
        return f"{self.path}:{self.line} {self.rule}"


@dataclass
class ExportDecision:
    """一次导出扫描的裁决：`verdict` 三档 + 命中清单 + 按规则汇总（人看的摘要用）。"""

    verdict: str = "clean"
    hits: list[ExportHit] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.verdict == "block"

    def by_rule(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for h in self.hits:
            out[h.rule] = out.get(h.rule, 0) + 1
        return dict(sorted(out.items()))

    def files(self) -> list[str]:
        return sorted({h.path for h in self.hits})

    def to_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "by_rule": self.by_rule(), "files": self.files(),
                "hits": [h.to_dict() for h in self.hits]}


def export_error(zh: str, en: str) -> GroupError:
    return GroupError(ERROR_CODE, en if design._state["lang"] == "en" else zh)


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= QUOTE_MAX else text[: QUOTE_MAX - 1] + "…"


def _redact_user(match: re.Match[str]) -> str:
    """家目录路径 → 用户名换成 `<user>`（前缀与后半段保留，读者还能看出这是本机路径）。"""
    start, end = match.span(1)
    return match.group(0)[:start - match.start()] + USER_MASK + match.group(0)[end - match.start():]


class ExportRedactionGate:
    """导出和打包前的敏感内容检查。实例无状态累积（每次 inspect / enforce 只读入参）。"""

    def __init__(self, *, mode: str = "block", max_scan_bytes: int = MAX_SCAN_BYTES,
                 secret_rules: Iterable[tuple[str, re.Pattern[str]]] | None = None,
                 home_rules: Iterable[tuple[str, re.Pattern[str]]] | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"mode 只能是 {MODES}，给的是 {mode!r}")
        self.mode = mode
        self.max_scan_bytes = int(max_scan_bytes)
        self._secret_rules: tuple[tuple[str, re.Pattern[str]], ...] = tuple(secret_rules or SECRET_RULES)
        self._home_rules: tuple[tuple[str, re.Pattern[str]], ...] = tuple(home_rules or HOME_PATH_RULES)
        self.redacted_bytes: dict[str, bytes] = {}  # redact 档：被替换过的正文（rel → bytes）
        self._last: ExportDecision = ExportDecision()

    @classmethod
    def for_publish(cls, requested: str = "redact") -> ExportRedactionGate:
        """发布时默认隐藏敏感内容。用户或组织要求拦截时取更严格的一档，策略读取失败则不发布。"""
        if requested not in MODES:
            raise ValueError("export_mode 只能是 redact 或 block")
        try:
            forced = enterprise_policy.load().raw.get("export_mode")
        except enterprise_policy.PolicyError:
            raise export_error("无法读取组织的导出设置，已停止导出。", "Export stopped because the organization’s export settings could not be read.") from None
        if forced is not None and forced not in MODES:
            raise export_error("组织的导出设置无效，已停止导出。", "Export stopped because the organization’s export settings are invalid.")
        return cls(mode="block" if forced == "block" else requested)

    # -- 扫描 ---------------------------------------------------------------

    def scan_text(self, text: str, path: str = "") -> list[ExportHit]:
        """逐行扫正文，每次匹配单独计数。

        `quote` 是**整行打码后**的片段：这一行不管命中的是哪条规则，其它规则的命中也一并换成替身——
        否则「同一行既有 sk- 又有 AKIA」时，第一条的回执会把第二条的原文漏进审计表。"""
        out: list[ExportHit] = []
        for lineno, line in enumerate(text.splitlines(), 1):
            masked: str | None = None
            for rule, rx in (*self._secret_rules, *self._home_rules):
                for _ in rx.finditer(line):
                    if masked is None:
                        masked = _clip(self._masked(line))
                    out.append(ExportHit(rule, path, lineno, masked, self.mode))
        return out

    def _masked(self, line: str) -> str:
        """整行打码：所有密钥规则换 `hsurr:<规则>`、所有家目录路径换 `<user>`（回执里绝不出现原文）。"""
        out = line
        for rule, rx in self._secret_rules:
            out = rx.sub(f"{SURROGATE}{rule}", out)
        for _rule, rx in self._home_rules:
            out = rx.sub(_redact_user, out)
        return out

    def scan_file(self, file: str | Path, rel: str | None = None) -> list[ExportHit]:
        """只跳过二进制附件。文本读不全或不能解码，不能给出干净回执。"""
        p = Path(file)
        rel_path = str(rel if rel is not None else p.name)
        try:
            with open(p, "rb") as fh:
                head = fh.read(BINARY_HEAD)
                if _looks_binary(head):
                    return []
                size = p.stat().st_size
                if size > self.max_scan_bytes:
                    raise export_error("文件过大，请拆分后再导出。", "The file is too large to check. Split it before exporting.")
                raw = head + fh.read(max(0, size + 1 - len(head)))
                if len(raw) != size:
                    raise export_error("检查期间文件已更改，请重新导出。", "The file changed during the check. Export again.")
                text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            raise export_error("无法读取完整文件，已停止导出。", "Export stopped because the entire file could not be read.") from None
        return self.scan_text(text, rel_path)

    def redact_text(self, text: str, path: str = "") -> tuple[str, list[ExportHit]]:
        """隐藏正文中的敏感内容：密钥换 `hsurr:<规则>`、家目录用户名换 `<user>`；返回（替身版正文，命中清单）。"""
        hits = self.scan_text(text, path)
        # 这里只能识别私钥头，不能把余下的密钥正文当作普通文本发出去。
        if any(h.rule == "private_key_block" for h in hits):
            text = re.sub(r"-----BEGIN ((?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY)-----.*?"
                          r"-----END \1-----", f"{SURROGATE}private_key_block", text, flags=re.DOTALL)
            if any(h.rule == "private_key_block" for h in self.scan_text(text, path)):
                raise export_error("密钥不完整，无法隐藏全部敏感内容。请先移除密钥。", "The key is incomplete. Remove it before exporting.")
        out = text
        for rule, rx in self._secret_rules:
            out = rx.sub(f"{SURROGATE}{rule}", out)
        for _rule, rx in self._home_rules:
            out = rx.sub(_redact_user, out)
        return out, hits

    # -- 裁决 ---------------------------------------------------------------

    def inspect(self, root: str | Path, manifest: Mapping[str, Any]) -> ExportDecision:
        """只扫清单里的对象（不落盘、不改清单）；verdict 按闸的 mode 给 block 或 redact。"""
        hits: list[ExportHit] = []
        for rel in _object_paths(manifest):
            hits.extend(self.scan_file(Path(root) / rel, rel))
        verdict = "clean" if not hits else ("block" if self.mode == "block" else "redact")
        self._last = ExportDecision(verdict=verdict, hits=hits)
        return self._last

    def enforce(self, root: str | Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
        """block 档：命中即 raise（`export_blocked_sensitive`，一个对象都不发）；干净则原样返回清单。
        redact 档：等价于 `redact_manifest`（重算 sha/bytes + 记 export_redactions）。"""
        self.redacted_bytes = {}
        decision = self.inspect(root, manifest)
        if decision.verdict == "clean":
            return dict(manifest)
        if decision.blocked:
            raise GroupError(ERROR_CODE, _detail(manifest, decision))
        return self.redact_manifest(root, manifest, decision=decision)

    def redact_manifest(self, root: str | Path, manifest: Mapping[str, Any], *,
                        decision: ExportDecision | None = None) -> dict[str, Any]:
        """把命中文件的正文换成替身版并重算清单：`objects[].sha256/bytes` 跟着变，替换记录进
        `export_redactions[]`。替身版正文留在 `self.redacted_bytes`（rel → bytes），由调用方写对象。
        未命中的对象一个字节都不动。"""
        d = decision or self.inspect(root, manifest)
        hit_paths = set(d.files())
        out = dict(manifest)
        objects: list[dict[str, Any]] = []
        self.redacted_bytes = {}
        for obj in manifest.get("objects") or ():
            item = dict(obj)
            rel = str(item.get("path") or "")
            if rel in hit_paths:
                try:
                    raw = (Path(root) / rel).read_bytes()
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    raise export_error("无法读取已隐藏敏感内容的副本，已停止导出。", "Export stopped because the copy with sensitive information hidden could not be read.") from None
                if not item.get("redacted") and item.get("sha256") and _sha256(raw) != item["sha256"]:
                    raise export_error("检查期间文件已更改，请重新导出。", "The file changed during the check. Export again.")
                new_text, _hits = self.redact_text(text, rel)
                if self.scan_text(new_text, rel):
                    raise export_error("副本中仍有敏感内容，已停止导出。", "Export stopped because the copy still contains sensitive information.")
                data = new_text.encode("utf-8")
                self.redacted_bytes[rel] = data
                item["sha256"] = _sha256(data)
                item["bytes"] = len(data)
                item["redacted"] = True
            objects.append(item)
        out["objects"] = objects
        out["bytes"] = sum(int(o.get("bytes") or 0) for o in objects)
        out["export_redactions"] = _redaction_rows(d)
        out["export_verdict"] = d.verdict
        return out

    # -- 回执 ---------------------------------------------------------------

    def receipt(self) -> dict[str, Any]:
        """最近一次 inspect / enforce 的结构化回执（写审计用；不含原文，只有打码片段）。"""
        return {"gate": "export_redaction", "mode": self.mode, **_last_dict(self._last)}


def _last_dict(d: ExportDecision) -> dict[str, Any]:
    return d.to_dict()


def _object_paths(manifest: Mapping[str, Any]) -> list[str]:
    return [str(o.get("path") or "") for o in manifest.get("objects") or () if o.get("path")]


def _redaction_rows(d: ExportDecision) -> list[dict[str, Any]]:
    """按文件 + 规则汇总替换记录：一条 = 某个文件里某条规则命中几处（不抄原文）。"""
    counts: dict[tuple[str, str], int] = {}
    for h in d.hits:
        counts[(h.path, h.rule)] = counts.get((h.path, h.rule), 0) + 1
    return [{"path": path, "rule": rule, "count": n, "action": "redact"}
            for (path, rule), n in sorted(counts.items())]


def _detail(manifest: Mapping[str, Any], d: ExportDecision) -> str:
    """报错详情：按文件列规则名与行号（不给原文，包还没发出去，别把密钥写进日志）。"""
    return json.dumps({
        "verdict": d.verdict, "why": "export_scan", "error": ERROR_CODE,
        "bundle_id": str(manifest.get("bundle_id") or ""),
        "project_id": str(manifest.get("project_id") or ""),
        "by_rule": d.by_rule(),
        "files": [{"path": h.path, "rule": h.rule, "line": h.line} for h in d.hits],
    }, ensure_ascii=False, sort_keys=True)


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


__all__ = ["ERROR_CODE", "ExportDecision", "ExportHit", "ExportRedactionGate", "HOME_PATH_RULES", "MODES",
           "SECRET_RULES", "SURROGATE", "USER_MASK", "VERDICTS"]
