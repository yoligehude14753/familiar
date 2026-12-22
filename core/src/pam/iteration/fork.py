# 从某一版重跑（Fork）+ 两线对比（Compare）：Group 设计 §10 / Review §2.6 §3 FIX-10。
#
# 这是什么：把「某个项目在 v0.1 结束时的那份文件树」搬到一个**新项目目录**里，按选择恢复检查点输入，开一条互不干扰的线
# （新 project_id、新账本、首行 parent 指向源迭代、version = "<ver>-r1"），然后把原项目冻结成只读。
# 冻结不是删权限：原项目还能看、能导出、能对账；只是它的内容不再被就地改写 —— 要改就改 fork 出来的那条线。
#
# 三条硬规则：
#   1) **版本库只走 VersionedRoot 的公开 API**：产品语义里没有分支/合并，fork 是「按 sha 检出到新目录」，
#      不是 `git branch` / `git merge` / `git checkout`。这里用的是 tree() / show() / raw_git(log) / commit_files()，
#      没有一条是分支操作。
#   2) **两条取快照的路，都不许假装成功**：版本库在、这一版有 `it_id:` 提交 → 按提交逐字节检出（原路径）；
#      版本库不在（夹具导入 / 老版本建出来的项目）→ 按**账本里这一版的文件清单** + 当前工作区构造派生项目，
#      清单里有、工作区已经没有的文件如实记进 `missing[]`；连账本都没有（或这一版没有文件清单）才
#      ForkRefused("not_implemented")，人话指向「先跑一次 iterations.rebuild」。
#   3) 冻结写在原项目的 project.json（`frozen` / `frozen_reason` / `forked_to`），并同步进 projects 投影与
#      PolicyEngine 的内存表：写入口（iteration/rpc.py）先按 project_frozen 拦，PolicyEngine.authorize 再拦一道。
#
# 用法：
#   from pam.iteration.fork import fork_from_iteration, compare_two_lines
#   res = fork_from_iteration(pid, "it_0001", me, "复核线", root=根目录, db=app.db, engine=engine_of(app))
#   res.project_id, res.version, res.prefill["inputs"][0]["sha_status"]
#   cmp = compare_two_lines(pid, res.project_id, base_root=根目录, fork_root=res.root)
#   cmp.changes[0]["diff"]
#
# 依赖：iteration.checkpoint（检查点事实）、iteration.ledger（账本折叠）、iteration.pipeline（入账 + 渲染）、
#       project.service（目录即项目、project.json 原子写与投影）、project.policy（鉴权与冻结拦截）、
#       store.versioned_root（版本库，惰性导入）。不 import app / 网关。
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..group_core.errors import CODES, GroupError
from ..group_core.principal import Action
from ..identity.principal import Principal
from ..base import oscompat
from ..base.oscompat import posix  # 路径归一只有一份
from ..project import service
from ..project.policy import ProjectPolicyEngine
from . import checkpoint as checkpoint_mod
from . import ledger, pipeline
from .project_paths import rel_to_root  # 「记录里怎么存项目内路径」只有一份

log = logging.getLogger("pam.iteration.fork")

FORK_MARK = "#fork-"
"""派生目录名里的分隔标记：`<parent>/<name>#fork-<ver>-<n>/`（§10）。"""

FORK_FLAG = "fork"
"""派生基线行在账本里的 flags 标记（渲染器照常显示，检索用）。"""

DEFAULT_INPUT_MODE = "pinned"
INPUT_MODES = ("pinned", "latest")
"""预填时输入的取用方式：pinned = 沿用当时那份（按 sha 从版本库取回），latest = 用磁盘上现在这份。"""

SHA_MATCH, SHA_CHANGED, SHA_MISSING = "match", "changed", "missing"
SHA_STATUSES = (SHA_MATCH, SHA_CHANGED, SHA_MISSING)

SNAPSHOT_COMMIT = "commit"
SNAPSHOT_LEDGER = "ledger"
"""快照来源：commit = 按版本库提交逐字节检出（原路径）；ledger = 按账本里这一版的文件清单 + 当前工作区构造（库不在时）。

为什么要第二条路（WP-07 收口）：夹具导入 / 老版本建出来的项目**从来没有版本库**（`create_project` 以前不建库，
夹具入口又拿 `build_changes(None, …)` 记账），于是 `has_git()` 为假 → fork 直接 not_implemented，
端上「从这一版重跑」连入口都没有。而账本里每一行都记着 `changes[]`（path + op），
把截至这一版的 changes 按 add/modify/delete 折一遍就是「这一版结束时该有哪些文件」——
仍留在工作区里的复制过去，已经不在的记进 `missing[]` 随回包交回（不报错、不拿别的文件冒充）。
"""

SKIP_PREFIXES = (".familiar/",)
"""派生时不带过去的路径前缀：新项目的元数据是它自己的一份（project.json / iterations.jsonl / 检查点）。"""

SKIP_FILES = ("ITERATION.md",)
"""派生时不带过去的根级派生视图：新线的 ITERATION.md 由它自己的账本重新渲染（带过去就是在伪造历史）。"""

CHANGES_MAX = 50
"""派生基线行里最多列这么多条变更（再多就只靠版本历史，别让一行 JSONL 变成文件清单）。"""

DIFF_MAX_CHARS = 200_000
"""单份 unified diff 的字符上限：超了就截断并标 truncated，不把 RPC 帧撑爆。"""

PREFILL_PROMPT_MAX = 4000


class ForkRefused(Exception):
    """fork / compare 明确拒绝（带对外码与人话）。

    - `not_implemented`：这台机器上这件事现在做不了（没装 git / 这一版当时没有文件快照）；
    - `not_found`：要 fork 的那一版 / 那个项目不在账本或库里；
    - `bad_request`：参数不认识（比如 input_mode 不在枚举里）。

    网关层（iteration/rpc.py）把 code 原样交给端上。**不是** GroupError：这三个码都不是 §3.4 的契约码，
    而契约码表（group_core.errors.CODES）不归本模块改。
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- DTO


@dataclass(slots=True)
class ForkPrefillDTO:
    """重跑预填：原检查点里「当时看到了什么」，以及每个输入**现在**还是不是当时那份（§10 第 4 步）。"""

    source_project_id: str
    source_it_id: str
    source_version: str
    prompt: str
    inputs: list[dict[str, Any]] = field(default_factory=list)
    model: dict[str, Any] | None = None  # default-ok: 预填的模型选择：None=沿用源项目
    tools_allowed: list[str] = field(default_factory=list)
    external_actions: list[dict[str, Any]] = field(default_factory=list)
    input_mode: str = DEFAULT_INPUT_MODE

    def drift(self) -> dict[str, int]:
        """三种状态的计数：`{"match": n, "changed": n, "missing": n}`。"""
        out = {status: 0 for status in SHA_STATUSES}
        for item in self.inputs:
            status = str(item.get("sha_status") or SHA_MISSING)
            out[status] = out.get(status, 0) + 1
        return out

    def chosen(self) -> list[dict[str, Any]]:
        """按 input_mode 挑出「新检查点该记的那份」：pinned 用当时 sha，latest 用现在磁盘上那份。"""
        out: list[dict[str, Any]] = []
        for item in self.inputs:
            if self.input_mode == "latest":
                sha = str(item.get("current_sha") or "")
                size = item.get("current_bytes")
                present = bool(item.get("current_present"))
            else:
                sha = str(item.get("sha") or "")
                size = item.get("bytes")
                present = bool(item.get("present"))
            out.append({"path": item["path"], "sha": sha, "sha256": sha, "bytes": size,
                        "present": present, "sha_status": item.get("sha_status")})
        return out

    def to_payload(self) -> dict[str, Any]:
        return {"source_project_id": self.source_project_id, "source_it_id": self.source_it_id,
                "source_version": self.source_version, "prompt": self.prompt,
                "inputs": [dict(x) for x in self.inputs], "drift": self.drift(),
                "model": dict(self.model) if isinstance(self.model, Mapping) else self.model,
                "tools_allowed": list(self.tools_allowed),
                "external_actions": [dict(x) for x in self.external_actions],
                "input_mode": self.input_mode}


@dataclass(slots=True)
class ForkResult:
    """一次派生的事实：新项目在哪、首条迭代是什么、原项目被冻成什么样、预填里有什么。"""

    project_id: str
    origin_project_id: str
    root: str
    name: str
    it_id: str
    version: str
    parent: str
    target_it_id: str
    target_version: str
    target_commit: str
    files: int
    snapshot: str
    frozen: dict[str, Any]
    prefill: ForkPrefillDTO
    at: str
    missing: list[str] = field(default_factory=list)
    """账本清单里有、但当前工作区里已经没有的文件（只有 snapshot=ledger 这条路才可能非空）。"""

    def to_payload(self) -> dict[str, Any]:
        return {"project_id": self.project_id, "origin_project_id": self.origin_project_id,
                "root": self.root, "name": self.name, "it_id": self.it_id,
                "version": self.version, "parent": self.parent,
                "target_it_id": self.target_it_id, "target_version": self.target_version,
                "target_commit": self.target_commit, "files": self.files,
                "snapshot": self.snapshot, "missing": list(self.missing),
                "frozen": dict(self.frozen), "prefill": self.prefill.to_payload()}


@dataclass(slots=True)
class CompareDTO:
    """两线对比：按迭代版本对齐的元信息 + 变更文件清单 + 文本交付物的 unified diff。"""

    base: dict[str, Any]
    fork: dict[str, Any]
    aligned_version: str | None
    pairs: list[dict[str, Any]] = field(default_factory=list)
    changes: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {"base": dict(self.base), "fork": dict(self.fork),
                "aligned_version": self.aligned_version,
                "pairs": [dict(x) for x in self.pairs],
                "changes": [dict(x) for x in self.changes],
                "summary": dict(self.summary)}


# ---------------------------------------------------------------- 小工具


def _iso(now: Callable[[], float] | None = None) -> str:
    return datetime.fromtimestamp((now or time.time)()).astimezone().isoformat(timespec="seconds")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


SHA_HEX_RE = re.compile(r"^[0-9a-f]{32,128}$")
"""归一后的 sha 文法：裸小写 hexdigest（sha256 是 64 位，放宽到 32–128 以便容纳别的算法长度）。"""


def _norm_sha(value: Any) -> str:
    """把 sha 的三种写法归一成**裸小写 hex**：`sha256:<hex>` / `sha256-<base64>` / 裸 hex。

    为什么要归一（B4）：Golden 夹具与评审侧把输入 sha 写成 `sha256:<64 hex>`，而产品侧
    `checkpoint.input_entry` 写裸 hexdigest；只按裸 hex 比会把**同一份文件**判成「后来改过」
    （`sha_status=changed`），重跑预填就给出一个假的漂移结论。

    - OpenSSL 风格 `sha256:329b…` → `329b…`；
    - SRI 风格 `sha256-<base64>` → 先 base64 解回摘要字节，再 `bytes.hex()`；
    - 裸 hexdigest（产品侧写的就是这个）→ 小写原样。

    认不出来的写法返回**空串**：那就是「没有可比的同一份」，由调用方按 `missing` 记
    （检查点契约里 sha 为空 = 当时没读到），**绝不静默当成 match**。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered.startswith("sha256:"):
        body = lowered[len("sha256:"):].strip()
    elif lowered.startswith("sha256-"):
        encoded = text[len("sha256-"):].strip()
        try:
            raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        except ValueError:  # 不是合法 base64（binascii.Error 是 ValueError 的子类）
            return ""
        if not 16 <= len(raw) <= 128:
            return ""
        return raw.hex()
    else:
        body = lowered
    return body if SHA_HEX_RE.match(body) else ""


def _records(root: Path) -> list[dict[str, Any]]:
    """账本 → 当前记录（折叠后，时间升序）；坏行由 read_events 单独交回，这里不吞。"""
    events, _bad = ledger.read_events(service.ledger_path(str(root)))
    return ledger.fold(events)


def _versioned_root(root: Path, override: Any = None) -> Any:
    """按项目根取 VersionedRoot：显式给了就用它（测试注入），否则按同一约定旁挂 git 目录。"""
    if override is not None:
        return override
    from ..store.versioned_root import VersionedRoot

    return VersionedRoot(root)


def _project_root(db: Any, project_id: str) -> Path:
    """库里 projects 投影的 root；没有这一行就当项目不存在。"""
    if db is None:
        raise ForkRefused("not_found", f"没有项目的落点信息：{project_id}")
    row = db.one("SELECT root FROM projects WHERE project_id=?", (str(project_id or ""),))
    root = (row or {}).get("root")
    if not root:
        raise ForkRefused("not_found", f"找不到项目 {project_id}")
    return Path(str(root))


def _engine_of(db: Any, engine: ProjectPolicyEngine | None) -> ProjectPolicyEngine | None:
    if engine is not None:
        return engine
    if db is None:
        return None
    return ProjectPolicyEngine().load_from_db(db)


def _as_principal(actor: Any) -> Principal:
    """actor 认 Principal，也认成员 id 字符串（测试与脚本里直接给 id 更顺手）。"""
    if isinstance(actor, Principal):
        return actor
    return Principal.owner(display_name=str(actor or ""))


def _authorize(engine: ProjectPolicyEngine | None, actor: Principal, project_id: str) -> None:
    """§10 第 1 步：写权限。**冻结不算「没权限」**：fork 是冻结项目的正当出口，第二次 fork 也要能过。"""
    if engine is None:
        return
    decision = engine.authorize(actor, Action.PROJECT_WRITE, project_id=project_id, allow_frozen=True)
    if decision.allowed:
        return
    code = decision.code or "role_insufficient"
    raise GroupError(code if code in CODES else "project_forbidden", decision.reason)


def _commit_for_it(vr: Any, it_id: str) -> str | None:
    """这一版对应的提交 sha：提交信息里带 `it_id: <id>`（VersionedRoot.commit_message 的约定）。

    从新到旧扫一遍；认不出来返回 None（那一版当时没有文件变更，或版本库不可用）。
    """
    if not str(it_id or "") or not vr.has_git():
        return None
    try:
        vr.flush()
        out = vr.raw_git("-c", "core.quotePath=false", "log", "--format=%H%x1f%B%x1e", check=False).stdout
    except Exception:  # 版本库读不动：当作没有快照，由调用方回 not_implemented
        log.exception("读版本历史失败")
        return None
    label = f"it_id: {it_id}"
    for block in str(out).split("\x1e"):
        head, _, body = block.partition("\x1f")
        sha = head.strip()
        if not sha:
            continue
        if any(line.strip() == label for line in body.splitlines()):
            return sha
    return None


def _tree_files(vr: Any, commit: str) -> list[str]:
    """某个提交里的全部文件（相对工作根，去掉本模块不带过去的元数据路径）。"""
    try:
        names = vr.tree(commit, ".")
    except Exception:  # best-effort: fork 的派生落盘失败降级，账本才是真相、可重建
        log.exception("列提交 %s 的文件失败", commit)
        return []
    return [rel for rel in (posix(n) for n in names)
            if rel and not rel.startswith(SKIP_PREFIXES) and rel not in SKIP_FILES]


CHANGE_OPS_GONE = ("delete",)
"""账本 changes[] 里「这一版之后这份文件不在了」的 op（其余 add / modify / rename 都算「在」）。"""

CHANGE_OPS_LIVE = ("add", "modify", "rename")


def _manifest_at(records: Sequence[Mapping[str, Any]], target_it: str,
                 root: str | os.PathLike[str] | None = None) -> list[str]:  # default-ok: 项目根：不传=只按记录里的写法列清单（夹具/纯内存用例）
    """账本里「`target_it` 这一版结束时」的文件清单（相对工作根，已排好序）。

    做法是把截至该版的所有 `changes[]` 按 op 折一遍：add / modify / rename 记在，delete 去掉 ——
    账本行本身记的就是文件级增量（不是全量树），折出来的才是这一版的清单。派生时不带过去的两类路径
    （`.familiar/` 元数据、根级 ITERATION.md 派生视图）在这里就滤掉，与 `_tree_files` 同一口径。

    `root` 给了就先按 `rel_to_root` 归一（L4 P1：读取侧认出老账本里的本机绝对路径）：
    不归一会被下面「越界路径不搬」那条挡掉，整版清单变成空的（派生直接回 not_implemented）。

    为什么这是「当时那份」而不是「现在这份」：清单来自当时记下的变更集；内容只能取当前工作区里的那份
    （没有版本库就没有旧内容），所以取不到 / 后来被删掉的文件如实进 `missing[]`，绝不拿同名新文件冒充。
    """
    live: dict[str, None] = {}
    for rec in records:
        for item in rec.get("changes") or ():
            if not isinstance(item, Mapping):
                continue
            rel = rel_to_root(item.get("path"), root) if root is not None else posix(item.get("path"))
            if not rel or rel.startswith(SKIP_PREFIXES) or rel in SKIP_FILES:
                continue
            if rel.startswith("/") or rel == ".." or rel.startswith("../"):
                continue  # 账本是可写的：越出工作根的路径不搬（派生目录不能被一条坏行带到别处）
            op = str(item.get("op") or "modify")
            if op in CHANGE_OPS_GONE:
                live.pop(rel, None)
            elif op in CHANGE_OPS_LIVE or not op:  # 认不出的 op 按「在」处理：宁多搬一份，不漏
                live[rel] = None
        if str(rec.get("it_id") or "") == str(target_it or ""):
            break
    return sorted(live)


def _manifest_of_latest(records: Sequence[Mapping[str, Any]],
                        root: str | os.PathLike[str] | None = None) -> tuple[Mapping[str, Any] | None, list[str]]:  # default-ok: 项目根：不传=按记录原样折清单
    """这条线「最新一版**有文件清单**的迭代」及其清单（git 不在时给 compare 当一侧的文件来源）。"""
    for rec in reversed(list(records)):
        manifest = _manifest_at(records, str(rec.get("it_id") or ""), root)
        if manifest:
            return rec, manifest
    return None, []


def _materialize_from_ledger(root: Path, manifest: Sequence[str], dest: Path) -> tuple[list[str], list[str]]:
    """按账本清单把「当前工作区里还在的那份」写到 dest：返回 (写过去的相对路径, 现在没有的相对路径)。"""
    written: list[str] = []
    missing: list[str] = []
    for rel in manifest:
        try:
            data = (root / rel).read_bytes()
        except OSError:  # 后来删了 / 无权限 / 是目录：如实记进 missing，不跳过去装成功
            missing.append(rel)
            continue
        target = dest / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError:
            missing.append(rel)
            continue
        written.append(rel)
    return written, missing


def _file_fact(root: Path, rel: str) -> tuple[str, int | None, bool]:
    """磁盘上这个文件现在的事实：(sha256, 字节数, 在不在)。取不到就当不在，不抛。"""
    target = root / rel
    try:
        if not target.is_file():
            return "", None, False
        data = target.read_bytes()
    except OSError:
        return "", None, False
    return _digest(data), len(data), True


# ---------------------------------------------------------------- 预填


def _checkpoint_of(root: Path, rec: Mapping[str, Any]) -> dict[str, Any]:
    """这一版当时的检查点：落盘的那份优先（不可变证据），账本行里的当兜底。"""
    it_id = str(rec.get("it_id") or "")
    try:
        saved = checkpoint_mod.load_checkpoint(str(root), it_id)
    except (OSError, ValueError):
        saved = None
    if isinstance(saved, Mapping):
        return dict(saved)
    inline = rec.get("checkpoint")
    return dict(inline) if isinstance(inline, Mapping) else {}


def _input_path(root: Path, raw: str) -> str:
    """旧检查点可能存绝对路径。只把项目内的文件映射到新线，保留原来的相对位置。

    绝对路径先过 `rel_to_root`（L4 P1：读取侧认出老账本）：它认得「本项目内」的绝对路径，项目搬过家
    （旧前缀在盘上已经不存在）时按能对上盘的最长尾巴还原；**项目外**的绝对路径仍然不搬。
    """
    path = Path(posix(rel_to_root(raw, root)))
    try:
        if path.is_absolute():
            raise ValueError
        if not path.parts or path.anchor or ".." in path.parts or any(
            part.casefold() in {".familiar", ".git"} for part in path.parts
        ) or path.as_posix().casefold() == "iteration.md":
            raise ValueError
        (root / path).resolve().relative_to(root.resolve())
    except (ValueError, OSError, RuntimeError):
        raise ForkRefused("not_found", "无法在当前项目中定位输入文件，请检查原始文件的位置") from None
    return path.as_posix()


def _build_prefill(root: Path, rec: Mapping[str, Any], project_id: str, input_mode: str) -> ForkPrefillDTO:
    ck = _checkpoint_of(root, rec)
    inputs: list[dict[str, Any]] = []
    for item in ck.get("inputs") or ():
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise ForkRefused("not_found", "检查点缺少输入文件路径，无法恢复这份输入")
        rel = _input_path(root, item["path"])
        was_sha = _norm_sha(item.get("sha") or item.get("sha256"))
        was_bytes = item.get("bytes")
        was_present = bool(item.get("present", bool(was_sha)))
        cur_sha, cur_bytes, cur_present = _file_fact(root, rel)
        # 两侧都先归一成裸 hex 再比（B4）：夹具写 `sha256:<hex>`、产品侧写裸 hex，
        # 同一份内容不能因为写法不同被判成「后来改过」。认不出的写法归一成空串 → missing。
        if not cur_sha or not was_sha:
            status = SHA_MISSING  # 当时就没记 sha / 现在不在了 / 写法认不出来：没有可比的「同一份」
        elif cur_sha == was_sha:
            status = SHA_MATCH
        else:
            status = SHA_CHANGED
        # 回给前端的 sha / current_sha 统一是裸小写 hex（RerunDialog 取前 8 位显示）：
        # 带前缀的写法只出现在老数据里，不往端上传，免得「当时 sha256:329b… ↔ 现在 329b…」这种假差异上屏。
        inputs.append({"path": rel, "sha": was_sha, "bytes": was_bytes, "present": was_present,
                       "current_sha": cur_sha, "current_bytes": cur_bytes,
                       "current_present": cur_present, "sha_status": status})
    model = ck.get("model")
    prompt = str(ck.get("prompt") or "")
    return ForkPrefillDTO(
        source_project_id=str(project_id), source_it_id=str(rec.get("it_id") or ""),
        source_version=str(rec.get("version") or ""),
        prompt=prompt[:PREFILL_PROMPT_MAX],
        inputs=inputs,
        model=dict(model) if isinstance(model, Mapping) else None,
        tools_allowed=[str(x) for x in (ck.get("tools_allowed") or [])],
        external_actions=[dict(x) for x in (ck.get("external_actions") or []) if isinstance(x, Mapping)],
        input_mode=input_mode,
    )


def _fork_seed(prefill: ForkPrefillDTO, it_id: str, origin: Mapping[str, Any]) -> str:
    """派生检查点 id 的种子：**这份检查点自己的内容**，而不是「哪一版被 fork」这一个指针。

    缺陷 beta.29-1（P0）：旧种子只有 `origin.project_id / origin.it_id / it_id`，同一版分别用 pinned 与
    latest 派生时两条线拿到同一个 `ck_115e3b783e2f`，而内容不同（`inputs[].sha` 一份是当时那份、一份是现在
    这份）—— 按 id 查检查点、两线对账、审计取证时，两条线的证据会互相冒充。所以种子按内容指纹装齐四样：
      1) 源身份：origin.project_id、origin.it_id、源版本（同一版的不同来源是两个不同的起点）；
      2) `input_mode`：它决定 `chosen()` 取哪一侧的 sha，并且原样写进 `fork.input_mode`；
      3) 每条输入**最终**的 sha / bytes / present（`chosen()` 返回的就是新检查点里那一份），按路径排序；
      4) 首轮指令摘要、模型指纹、工具白名单（同一版换了指令/模型重跑，内容变了，id 就该跟着变）。

    不含新项目 id：id 记的是「这份起点内容」。同一份起点、同一模式派生两次仍得同一个 id（幂等、可复现、
    两条线对账时能一眼认出「起点是同一份」）；而 mode 或任一输入内容只要有一处不同，id 必然不同 ——
    唯一性靠种子内容保证，不靠在撞车时加后缀重试。
    """
    chosen = sorted(prefill.chosen(), key=lambda item: str(item.get("path") or ""))
    payload = {
        "origin": [str(origin.get("project_id") or ""), str(origin.get("it_id") or ""),
                   str(prefill.source_version or "")],
        "it_id": str(it_id),
        "input_mode": str(prefill.input_mode),
        "inputs": [[str(item.get("path") or ""), str(item.get("sha") or ""), item.get("bytes"),
                    bool(item.get("present"))] for item in chosen],
        "prompt_sha": hashlib.sha256(prefill.prompt.encode("utf-8")).hexdigest(),
        "model": dict(prefill.model) if isinstance(prefill.model, Mapping) else prefill.model,
        "tools_allowed": sorted(str(x) for x in prefill.tools_allowed),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _fork_checkpoint(prefill: ForkPrefillDTO, it_id: str, origin: Mapping[str, Any],
                     session_id: str | None) -> dict[str, Any]:
    """新线的首份检查点：原首轮指令 + 原工具白名单/外部动作 + **所选版本**的输入 sha + 模型指纹。

    id 由 `_fork_seed` 算：模式与所选输入的 sha 一起进种子，同源的 pinned / latest 拿到两个不同的 id。
    已经落盘的旧 id 是历史证据：这里只影响之后新写的检查点，旧文件不回写、不迁移（按 id 直读照旧）。
    """
    seed = _fork_seed(prefill, it_id, origin)
    return {
        "id": "ck_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12],
        "prompt": prefill.prompt,
        "inputs": prefill.chosen(),
        "model": dict(prefill.model) if isinstance(prefill.model, Mapping) else prefill.model,
        "tools_allowed": list(prefill.tools_allowed),
        "external_actions": [dict(x) for x in prefill.external_actions],
        "session_id": str(session_id or ""),
        "built_at": _iso(),
        "fork": {"from_project_id": prefill.source_project_id, "from_it_id": prefill.source_it_id,
                 "from_version": prefill.source_version, "input_mode": prefill.input_mode},
    }


# ---------------------------------------------------------------- 目录与快照


def _new_dir(base_parent: Path, base_name: str, version: str) -> Path:
    """`<parent>/<name>#fork-<ver>-<n>`：同一版反复 fork 依次 -1 / -2 / …，绝不覆盖已有目录。"""
    n = 1
    while True:
        candidate = base_parent / f"{base_name}{FORK_MARK}{version}-{n}"
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            n += 1
            if n > 10_000:  # 明显不正常的目录堆：交回参数错，别无声死循环
                raise ForkRefused("bad_request", f"派生目录名已经用到 {n}，先清理 {base_parent} 下的旧目录") from None


def _materialize(vr: Any, commit: str, dest: Path) -> tuple[list[str], int]:
    """把某个提交的文件树物化到 dest：逐字节写回，返回 (写的相对路径, 写了几个文件)。"""
    files = _tree_files(vr, commit)
    written: list[str] = []
    for rel in files:
        data = vr.show(commit, rel)
        if data is None:  # 树里有、内容取不出来：宁可少写也不写半个文件
            log.warning("提交 %s 里的 %s 取不到内容，跳过", commit, rel)
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(rel)
    return written, len(written)


def _materialize_inputs(root: Path, dest: Path, vr: Any, prefill: ForkPrefillDTO,
                        files: list[str], missing: list[str], snapshot: str) -> None:
    """仅替换检查点列明的输入。在提交派生基线和冻结原线之前，让文件、摘要和版本树一致。

    `input_mode=latest` 但检查点没列明输入时**等同 pinned**（缺陷 beta.29-2）：没有输入就没有「最新版」可
    物化，两个模式在这条路径上本来都只是「什么都不做」；而首版迭代（纯写入、`inputs: []`）是常态，
    拒绝它等于让第一次 fork 的用户必然撞一次 `not_found`、再回头改模式重来。
    模式不做二次改写：回包、检查点 `fork.input_mode`、project.json `forked_from.input_mode` 都如实写 latest。
    """
    latest = prefill.input_mode == "latest"

    for item in prefill.inputs:
        rel = item["path"]
        target = dest / rel
        sha = item["current_sha"] if latest else item["sha"]
        if not latest and not item["present"] and not sha:
            # 当时明确缺失的输入不应被账本回退路径从今天的工作区补入。
            if rel in files:
                target.unlink()
                files.remove(rel)
            continue
        if not sha and not latest and snapshot == SNAPSHOT_COMMIT and rel in files:
            # 旧检查点的摘要格式不可识别。仍可沿用指定提交中的原件，漂移状态保留 missing。
            continue
        if not sha:
            raise ForkRefused("not_found", f"无法确认所选版本的输入文件：{rel}。请恢复文件或切换输入版本")
        if rel in files and _file_fact(dest, rel)[0] == sha:
            continue

        # 不在目标提交中的只读输入也要带到新目录。源文件可能在读取预填之后已再次变动。
        data = _read_or_none(root, rel) if item["current_sha"] == sha else None
        if data is not None and _digest(data) != sha:
            data = None
        if data is None and not latest and vr.has_git():
            for version in vr.versions(rel):
                old = vr.show(version["commit"], rel)
                if old is not None and _digest(old) == sha:
                    data = old
                    break
        if data is None:
            raise ForkRefused("not_found", f"找不到所选版本的输入文件：{rel}。请恢复文件或切换输入版本")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if rel not in files:
            files.append(rel)
        if rel in missing:
            missing.remove(rel)


# ---------------------------------------------------------------- project.json 写入


def _write_meta(db: Any, root: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """写 project.json 并刷新 projects 投影。

    复用 project 模块属主的原子写盘与投影 upsert（`service` 里那两个口子），不在这里另造一份 DDL / 写入器：
    冻结位与派生来源都要落进 `projects.meta_json`，重启后 PolicyEngine 才认得出来。
    """
    service._write_json(service.project_json_path(root), meta)  # 属主自己的原子写盘
    if db is not None:
        try:
            service._db_upsert_project(db, meta, root)  # 属主自己的投影刷新
        except Exception:  # 投影是派生视图：刷不动不该让已经写好的 project.json 白写
            log.exception("刷新项目投影失败（project.json 已写）")
    return meta


def _freeze_origin(db: Any, root: Path, origin_pid: str, new_pid: str, when: str) -> dict[str, Any]:
    """把原项目冻成只读，并记住冻给谁了（`forked_to` 记最新一次，`forked_to_all` 记全部）。"""
    meta = service.load_project(root, strict=False) or {}
    forks = [str(x) for x in (meta.get("forked_to_all") or []) if str(x)]
    if new_pid not in forks:
        forks.append(new_pid)
    meta.update({"frozen": True, "frozen_reason": "forked", "forked_to": new_pid,
                 "forked_at": when, "forked_to_all": forks, "updated_at": when})
    _write_meta(db, root, meta)
    return {"project_id": origin_pid, "frozen": True, "frozen_reason": "forked",
            "forked_to": new_pid, "forked_at": when, "forked_to_all": forks}


# ---------------------------------------------------------------- 派生


def fork_from_iteration(
    project_id: str,
    target_it_id: str,
    actor: Principal | str,
    new_name: str | None = None,
    *,
    root: str | os.PathLike[str] | None = None,
    db: Any = None,
    engine: ProjectPolicyEngine | None = None,
    versioned_root: Any = None,
    input_mode: str = DEFAULT_INPUT_MODE,
    now: Callable[[], float] | None = None,
) -> ForkResult:
    """从 `target_it_id` 这一版重跑（§10）：检快照 → 建新项目 → 记派生基线行 → 冻结原项目。

    `root` 原项目目录（不给就从 projects 投影查）；`db` 库（不给就只写文件、不刷新投影）；
    `engine` 鉴权引擎（不给就按库现建一个）；`versioned_root` 版本库实例（测试注入用，默认按根现建）；
    `input_mode` = pinned（沿用当时那份）/ latest（用磁盘上现在这份）。
    事件由调用方（iteration/rpc.py）用字面量事件名发：本模块不接 emit 回调，免得把「用变量当事件名」的
    动态 emit 数抬上去（proto/contract_baseline.json 的 dynamic_emits 只许减）。
    """
    if input_mode not in INPUT_MODES:
        raise ForkRefused("bad_request", f"input_mode 只能是 {' / '.join(INPUT_MODES)}，收到 {input_mode!r}")
    when = _iso(now)
    origin_pid = str(project_id or "")
    target = str(target_it_id or "")
    if not origin_pid or not target:
        raise ForkRefused("bad_request", "project_id 与 target_it_id 都要给")

    origin_root = Path(str(root)) if root is not None else _project_root(db, origin_pid)
    if not origin_root.is_dir():
        raise ForkRefused("not_found", f"项目目录不在：{origin_root}")
    engine = _engine_of(db, engine)
    _authorize(engine, _as_principal(actor), origin_pid)  # §10 第 1 步

    records = _records(origin_root)
    rec = next((r for r in records if str(r.get("it_id") or "") == target), None)
    if rec is None:
        raise ForkRefused("not_found", f"这个项目的账本里没有 {target}（只有 {len(records)} 条迭代）")
    origin_meta = service.load_project(origin_root, strict=False) or {}
    origin_version = str(rec.get("version") or "")
    origin_name = str(origin_meta.get("name") or origin_root.name)

    missing: list[str] = []  # 账本清单里现在工作区已经取不到的路径（只有 ledger 这条路才可能非空）

    # ② 版本快照：先看版本库（原路径），库不在时退回账本清单（WP-07）
    vr = _versioned_root(origin_root, versioned_root)
    # 空串 = 没有可用的提交快照（库不在、或库里没有这一版的提交）；回包里的 target_commit 用同一个口径
    target_commit = (_commit_for_it(vr, target) or "") if vr.has_git() else ""
    manifest: list[str] = []
    if target_commit:
        snapshot = SNAPSHOT_COMMIT
    else:
        # 版本库没建起来 / 这一版没有对应提交：按账本里这一版的清单构造（库在但缺这一版提交时同样适用，
        # 「这一版当时没有文件变更」不再等于「做不了」）。连清单都没有才是真的做不了。
        if not records:
            raise ForkRefused("not_implemented",
                              "这个项目的账本还是空的（一版迭代都没有）：没有可搬的文件清单。"
                              "先跑一次 iterations.rebuild 把账本重建出来，再回来从这一版重跑")
        manifest = _manifest_at(records, target, origin_root)
        if not manifest:
            raise ForkRefused("not_implemented",
                              f"账本里 {target}（{origin_version}）这一版没有文件快照：这一版当时没有文件变更，"
                              "没有可搬的文件树。先跑一次 iterations.rebuild 重建账本后重试；"
                              "或换一版有文件变更的迭代来重跑")
        snapshot = SNAPSHOT_LEDGER

    prefill = _build_prefill(origin_root, rec, origin_pid, input_mode)

    # ③ 新目录 + 物化：目录名 `#fork-<ver>-<n>`，逐字节写回
    dest = _new_dir(origin_root.parent, origin_name, origin_version or "v0")
    name = str(new_name or dest.name).strip() or dest.name
    writer = _versioned_root(dest)  # git 目录按同一约定旁挂（<目录>.git），与 pipeline 一致
    new_pid = ""
    try:
        new_pid = service.create_project(
            db, dest, name=name, kind=str(origin_meta.get("kind") or "mixed"),
            owner_member=str(origin_meta.get("owner") or (_as_principal(actor).member_id or "mem_owner")),
            visibility=str(origin_meta.get("visibility") or "team"),
            members=origin_meta.get("members"),
            defaults=origin_meta.get("defaults"), sensitive_rules=origin_meta.get("sensitive_rules"),
            quota=origin_meta.get("quota"), sync=origin_meta.get("sync"),
            created_by=str(_as_principal(actor).member_id or ""), team_id=origin_meta.get("team_id"),
        )
        # 新线的版本库先建起来，再把搬过来的文件作为「派生基线」提交，
        # 这样这条线自己的 v0.1-r1 也有快照，后续 fork / compare 才接得上。
        if hasattr(writer, "init"):
            writer.init()
            writer.flush()
        if snapshot == SNAPSHOT_COMMIT:
            files, _ = _materialize(vr, target_commit, dest)
        else:
            # 账本清单这条路：工作区里还在的复制过去，已经不在的记进 missing（不报错、不拿别的文件顶替）
            files, missing = _materialize_from_ledger(origin_root, manifest, dest)
        _materialize_inputs(origin_root, dest, vr, prefill, files, missing, snapshot)
        count = len(files)
        if count and hasattr(writer, "commit_files"):
            try:
                writer.commit_files(files, f"从 {origin_name} 的 {origin_version} 派生", it_id="it_0001").result()
                writer.flush()
            except Exception:  # noqa: BLE001  版本历史是派生面：记不上也不该让派生整体失败
                log.warning("派生基线提交失败：%s", getattr(writer, "last_error", "未知原因"))

        # ④ 新项目 project.json 记派生来源；账本首行 parent 指向源迭代、version = "<ver>-r1"
        fresh = service.load_project(dest, strict=False) or {}
        fresh.update({"forked_from": {"project_id": origin_pid, "it_id": target, "version": origin_version,
                                      "commit": target_commit, "snapshot": snapshot,
                                      "missing": list(missing)[:CHANGES_MAX], "input_mode": input_mode},
                      "frozen": False, "updated_at": when})
        _write_meta(db, dest, fresh)

        new_ck = _fork_checkpoint(prefill, "it_0001", {"project_id": origin_pid, "it_id": target},
                                  rec.get("session_id"))
        try:
            checkpoint_mod.save_checkpoint(dest, "it_0001", new_ck)
        except OSError:  # 落盘失败：账本行里还有一份，端上照样能看到预填
            log.exception("派生检查点落盘失败")
        event = {
            "op": "add", "it_id": "it_0001", "project_id": new_pid,
            "version": f"{origin_version or 'v0'}-r1", "parent": target,
            "at": when, "by": str(rec.get("by") or _as_principal(actor).member_id or "mem_owner"),
            "session_id": None, "checkpoint": new_ck,
            "changes": [{"path": rel, "op": "add", "bytes": (dest / rel).stat().st_size if (dest / rel).is_file() else None,
                         "summary": f"随 {origin_version} 派生过来"} for rel in files[:CHANGES_MAX]],
            "summary": f"从 {origin_name} 的 {origin_version} 派生重跑",
            "flags": [FORK_FLAG], "visibility": "team",
        }
        receipt = pipeline.commit_iteration(dest, event, db=db, project_meta=fresh)
        new_version = str(event["version"])

        # ⑤ 冻结原项目（放在最后：前面任何一步失败都不该把原项目冻住）
        frozen = _freeze_origin(db, origin_root, origin_pid, new_pid, when)
        if engine is not None:
            engine.invalidate(project_id=origin_pid)
            engine.mark_frozen(origin_pid, "forked", new_pid)
    except Exception:  # best-effort: fork 的派生落盘失败降级，账本才是真相、可重建
        # 半成品目录留在原地会挡住下一次同名 fork，也会出现在 projects 列表里：清掉再抛
        _rollback(dest, db, new_pid)
        raise

    return ForkResult(project_id=new_pid, origin_project_id=origin_pid, root=str(dest), name=name,
                      it_id=str(receipt.get("it_id") or "it_0001"), version=new_version, parent=target,
                      target_it_id=target, target_version=origin_version, target_commit=target_commit,
                      files=count, snapshot=snapshot, frozen=frozen, prefill=prefill, at=when,
                      missing=list(missing))


def _rollback(dest: Path, db: Any, new_pid: str) -> None:
    """派生中途失败：把刚建的项目目录与投影清掉（不留半个项目）。"""
    try:
        if db is not None and new_pid:
            service._db_mark_deleted(db, new_pid)  # 属主的投影删除口
    except Exception:  # best-effort: fork 的派生落盘失败降级，账本才是真相、可重建
        log.exception("回滚项目投影失败")
    for path in (dest, dest.with_name(dest.name + ".git")):
        try:
            if path.exists():
                oscompat.rmtree(str(path), ignore_errors=True)
        except OSError:
            log.exception("回滚派生目录失败：%s", path)


# ---------------------------------------------------------------- 两线对比


def _base_version(version: Any) -> str:
    """分叉线自己的版本号回到可比对的基线号：`v0.1-r1` → `v0.1`，`v0.2` → `v0.2`。"""
    text = str(version or "").strip()
    head, sep, _tail = text.partition("-r")
    return head if sep and head else text


def _fork_anchor(fork_meta: Mapping[str, Any], fork_recs: Sequence[Mapping[str, Any]],
                 base_recs: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """分叉点：派生线的来源版（项目里记的 `forked_from`）。

    新路径一律由 fork_from_iteration 写进 project.json；老账本没有这个字段时，按派生线首行的
    `parent` 回原线账本里反查那一条迭代（fork 的首行 parent 就是来源迭代）。
    两条都对不上（比如用户拿两个毫无派生关系的项目并排比）返回 None：不编一个「对齐到某版」。
    """
    raw = fork_meta.get("forked_from")
    if isinstance(raw, Mapping) and str(raw.get("it_id") or ""):
        it_id = str(raw["it_id"])
        src = next((r for r in base_recs if str(r.get("it_id") or "") == it_id), None)
        version = str(raw.get("version") or (src or {}).get("version") or "")
        return {"it_id": it_id, "version": version, "project_id": str(raw.get("project_id") or "")}
    first = fork_recs[0] if fork_recs else None
    parent = str((first or {}).get("parent") or "")
    if not parent:
        return None
    src = next((r for r in base_recs if str(r.get("it_id") or "") == parent), None)
    if src is None:
        return None
    return {"it_id": parent, "version": str(src.get("version") or ""), "project_id": ""}


def _latest_snapshot(recs: Sequence[Mapping[str, Any]], vr: Any) -> tuple[Mapping[str, Any] | None, str | None]:
    """这一条线「最新的那一版提交」：账本里排在最后、且版本库里真有对应提交的那一条。

    不能直接拿账本最后一行：一次没有文件变更的回合也会记一条迭代（changes 为空、没有提交），
    拿它当「最新」会得出「两条线没有可对比的文件快照」。「最新提交」按提交算，不按账本行算。
    """
    for rec in reversed(recs):
        commit = _commit_for_it(vr, str(rec.get("it_id") or ""))
        if commit:
            return rec, commit
    return None, None


def _read_or_none(root: Path, rel: str) -> bytes | None:
    """工作区里这份文件的内容；不在了 / 读不动就是 None（compare 按「这一侧没有这份」算）。"""
    try:
        return (root / rel).read_bytes() if (root / rel).is_file() else None
    except OSError:
        return None


def _line_view(recs: Sequence[Mapping[str, Any]], vr: Any, root: Path) -> dict[str, Any] | None:
    """一条线「最新一版」的文件来源：优先版本库的提交快照，没有提交时退回账本清单 + 当前工作区。

    为什么要有这条退路（WP-07）：夹具导入 / 老版本建出来的项目一版提交都没有，`_latest_snapshot` 给 None，
    compare 只能回 not_implemented —— 而那条线其实有账本清单（每一行的 changes[]），
    拿「清单里点到的路径 + 工作区里现在的内容」就能比出差异。两条路的分工只有一处口径差别：
    commit 是**当时那份**的逐字节快照，ledger 是**清单按现在工作区取到的那份**，回包里的 `snapshot` 字段如实标出来。
    """
    rec, commit = _latest_snapshot(recs, vr)
    if rec is not None and commit:
        names = _tree_files(vr, commit)
        return {"rec": rec, "commit": commit, "names": names, "snapshot": SNAPSHOT_COMMIT,
                "get": (lambda rel, c=commit: vr.show(c, rel))}
    rec, manifest = _manifest_of_latest(recs, root)
    if rec is not None and manifest:
        return {"rec": rec, "commit": None, "names": manifest, "snapshot": SNAPSHOT_LEDGER,
                "get": (lambda rel, r=root: _read_or_none(r, rel))}
    return None


def _line_ref(rec: Mapping[str, Any] | None, vr: Any) -> dict[str, Any] | None:
    if rec is None:
        return None
    return {"it_id": rec.get("it_id"), "version": rec.get("version"), "at": rec.get("at"),
            "summary": rec.get("summary") or "", "commit": _commit_for_it(vr, str(rec.get("it_id") or ""))}


def _is_text(data: bytes | None) -> bool:
    if data is None:
        return True  # 一侧没有文件（新增/删除）：按文本处理，diff 从空串起算
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _unified(rel: str, before: bytes | None, after: bytes | None) -> tuple[str | None, bool]:
    """两份内容 → unified diff；非文本返回 (None, True)。"""
    if not _is_text(before) or not _is_text(after):
        return None, True
    old = (before or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
    new = (after or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
    lines = list(difflib.unified_diff(old, new, fromfile=f"base/{rel}", tofile=f"fork/{rel}", lineterm="\n"))
    text = "".join(lines)
    if len(text) > DIFF_MAX_CHARS:
        return text[:DIFF_MAX_CHARS], False
    return text, False


def _derived_from(meta: Mapping[str, Any], recs: Sequence[Mapping[str, Any]],
                  parent_pid: str, parent_recs: Sequence[Mapping[str, Any]]) -> bool:
    """这一条线是不是从 `parent` 派生出来的（三角洲判定，用于「参数顺序反了」时摆正方向）。

    两种证据，先认明确的那个：
      1) project.json 里的 `forked_from.project_id`（fork_from_iteration 写的，最可靠）；
      2) 老账本没有这个字段：派生线首行的 `parent` 是不是 `parent` 那一侧账本里的某条迭代。
    都没有 → 不是派生关系（两个互不相干的项目并排比，方向就按调用方给的来）。
    """
    raw = meta.get("forked_from")
    if isinstance(raw, Mapping) and str(raw.get("project_id") or ""):
        return str(raw["project_id"]) == parent_pid
    first = recs[0] if recs else None
    parent_it = str((first or {}).get("parent") or "")
    if not parent_it:
        return False
    return any(str(r.get("it_id") or "") == parent_it for r in parent_recs)


def compare_two_lines(
    base_project_id: str,
    fork_project_id: str,
    *,
    base_root: str | os.PathLike[str] | None = None,
    fork_root: str | os.PathLike[str] | None = None,
    db: Any = None,
    base_versioned_root: Any = None,
    fork_versioned_root: Any = None,
) -> CompareDTO:
    """以派生来源为锚点对齐两条线（§10），给出变更文件清单与文本交付物的 unified diff。

    对齐口径（B1）：锚点 = 派生线项目里记的 `forked_from`（来源项目 / 迭代 / 版本）；差异取
    「基线线**最新**提交 ↔ 派生线**最新**提交」的文件树。分叉点只是「两条线从这里分开」，不是比较的
    截止点 —— 旧口径取「两条线都有的最后一组版本」，而那一组恰好是分叉点（按快照逐字节物化出来的
    副本，同一棵树），于是分叉之后的演进永远看不见、页面永远落「两边这一版一样，没有差别」。

    `pairs` 把两条线的迭代按版本号排开，缺的一侧给 `None`（前端按「这条线没走到这一版」渲染）：
    锚点那一版两侧都有（原线 `v0.4` ↔ 派生线 `v0.4-r1`），锚点之前只有原线走得到（`fork=None`），
    锚点之后只有派生线走得到（`base=None`）。刚 fork 完还没动过时 `changes` 为空是正确结果：
    「这一版没差」，不是空态缺陷。非文本文件跳过 diff 并标 `binary: true`。

    **参数顺序无关（A7-5 复盘）**：`base_project_id` / `fork_project_id` 谁是谁的派生，由两条线自己的
    `forked_from`（老账本按首行 `parent` 反查）判定，反着传也返回同一份结果（同一 `aligned_version`、
    同一组 `pairs`、同一份 `changes`）。两条线没有派生关系时按调用方给的顺序并排比，`aligned_version`
    为 `None` —— 页面那句话是「还没能对上同一版」，不是「没差别」。
    """
    base_pid, fork_pid = str(base_project_id or ""), str(fork_project_id or "")
    if not base_pid or not fork_pid:
        raise ForkRefused("bad_request", "base_project_id 与 fork_project_id 都要给")
    base_dir = Path(str(base_root)) if base_root is not None else _project_root(db, base_pid)
    fork_dir = Path(str(fork_root)) if fork_root is not None else _project_root(db, fork_pid)
    if base_pid == fork_pid:
        raise ForkRefused("bad_request", "两条线是同一个项目：对比要有两个不同的项目")

    base_meta = service.load_project(base_dir, strict=False) or {}
    fork_meta = service.load_project(fork_dir, strict=False) or {}
    base_vr = _versioned_root(base_dir, base_versioned_root)
    fork_vr = _versioned_root(fork_dir, fork_versioned_root)

    base_recs = _records(base_dir)
    fork_recs = _records(fork_dir)
    if not base_recs or not fork_recs:
        raise ForkRefused("not_implemented",
                          "两条线里有一条还没有任何迭代：没有可对比的文件快照")

    # 方向归一：谁是谁的派生，由项目自己的记录说了算，调用方给的参数顺序不算数。
    # 为什么需要（A7-5 的复盘）：端上两种顺序都真会出现 —— 项目列表的对比入口让人自己挑
    # 「原线 / 派生线」两个下拉，挑反了地址就是 `p/<派生>/compare/<原线>`。参数反着进来时后端
    # 不会报错，但锚点 `_fork_anchor` 拿的是「派生线那一侧」的 project.json，反了就成了原线
    # （它没有 forked_from）→ aligned_version 变 null、pairs 两侧错位，页面落「还没能对上同一版」。
    # 差异本身是按两侧最新提交算的，正反顺序条数一样，所以**不是**「反序就看不见差别」；
    # 这里只把方向摆正，让两个顺序给同一份结果。
    if not _derived_from(fork_meta, fork_recs, base_pid, base_recs) and \
            _derived_from(base_meta, base_recs, fork_pid, fork_recs):
        log.debug("compare 的参数顺序反了（base=%s 其实是派生线），按项目记录摆正", base_pid)
        base_pid, fork_pid = fork_pid, base_pid
        base_dir, fork_dir = fork_dir, base_dir
        base_meta, fork_meta = fork_meta, base_meta
        base_vr, fork_vr = fork_vr, base_vr
        base_recs, fork_recs = fork_recs, base_recs

    # 折出来的记录按 `at` 升序：从后往前取各自**最新一条带文件快照的**迭代；
    # 那一条线一版提交都没有时退回账本清单 + 当前工作区（WP-07：没有版本库的项目也要能对比）
    base_view = _line_view(base_recs, base_vr, base_dir)
    fork_view = _line_view(fork_recs, fork_vr, fork_dir)
    if base_view is None or fork_view is None:
        raise ForkRefused("not_implemented",
                          "两条线没有可对比的文件快照（版本库里找不到各自最新一版的迭代提交，"
                          "账本里也没有记过文件变更）；确认这两条线都已经有文件变更记录")
    base_latest = base_view["rec"]
    fork_latest = fork_view["rec"]

    anchor = _fork_anchor(fork_meta, fork_recs, base_recs)
    anchor_it = str(anchor.get("it_id") or "") if anchor else ""
    # 锚点在派生线那一侧是**派生基线行**：它的 parent 指向来源迭代（派生线的首行 it_id 是自己的 it_0001）
    anchor_fork = None
    if anchor_it:
        anchor_fork = next((r for r in fork_recs
                            if str(r.get("parent") or "") == anchor_it
                            and FORK_FLAG in [str(x) for x in (r.get("flags") or [])]), None)
        if anchor_fork is None:  # 老账本可能没打 fork 标记：按 parent 认
            anchor_fork = next((r for r in fork_recs if str(r.get("parent") or "") == anchor_it), None)

    pairs: list[dict[str, Any]] = []
    seen: set[str] = set()
    paired: set[str] = set()  # 已经在原线那一侧配过对的派生线迭代（锚点那一行）
    aligned_label: str | None = None
    for rec in base_recs:  # 原线自己的版本号原样作键（原线本身是派生线时，键里自带 -rN，不会与派生线撞号）
        label = str(rec.get("version") or "")
        if not label or label in seen:
            continue
        seen.add(label)
        fork_ref = None
        if anchor_it and str(rec.get("it_id") or "") == anchor_it:
            fork_ref = _line_ref(anchor_fork, fork_vr)
            if fork_ref is not None:
                paired.add(str(anchor_fork.get("it_id") or ""))
                aligned_label = label
        pairs.append({"version": label, "base": _line_ref(rec, base_vr), "fork": fork_ref})
    for rec in fork_recs:  # 分叉之后派生线自己走的版本：原线那一侧给 None（它没走到这一版）
        it_id = str(rec.get("it_id") or "")
        if it_id in paired:
            continue  # 锚点那一版已经在上面配过
        label = str(rec.get("version") or "")
        if not label or label in seen:
            continue
        seen.add(label)
        pairs.append({"version": label, "base": None, "fork": _line_ref(rec, fork_vr)})

    changes: list[dict[str, Any]] = []
    summary = {"modified": 0, "added": 0, "deleted": 0, "binary": 0, "text": 0}
    paths = sorted(set(base_view["names"]) | set(fork_view["names"]))
    get_base, get_fork = base_view["get"], fork_view["get"]
    for rel in paths:
        before = get_base(rel)
        after = get_fork(rel)
        if before == after:
            continue
        change = "added" if before is None else "deleted" if after is None else "modified"
        diff, binary = _unified(rel, before, after)
        entry = {"path": rel, "change": change, "binary": binary,
                 "base_bytes": len(before) if before is not None else None,
                 "fork_bytes": len(after) if after is not None else None,
                 "diff": diff, "truncated": bool(diff) and len(diff) >= DIFF_MAX_CHARS}
        changes.append(entry)
        summary[change] += 1
        summary["binary" if binary else "text"] += 1

    return CompareDTO(
        base={"project_id": base_pid, "name": base_meta.get("name") or base_dir.name,
              "version": base_latest.get("version"), "it_id": base_latest.get("it_id"),
              "root": str(base_dir), "iterations": len(base_recs),
              "snapshot": base_view["snapshot"], "commit": base_view["commit"]},
        fork={"project_id": fork_pid, "name": fork_meta.get("name") or fork_dir.name,
              "version": fork_latest.get("version"), "it_id": fork_latest.get("it_id"),
              "root": str(fork_dir), "iterations": len(fork_recs),
              "snapshot": fork_view["snapshot"], "commit": fork_view["commit"]},
        aligned_version=(aligned_label or _base_version(anchor.get("version"))) if anchor else None,
        pairs=pairs, changes=changes, summary=summary)


__all__ = [
    "CHANGES_MAX", "CompareDTO", "DEFAULT_INPUT_MODE", "DIFF_MAX_CHARS", "FORK_MARK", "ForkPrefillDTO",
    "ForkRefused", "ForkResult", "INPUT_MODES", "SHA_CHANGED", "SHA_MATCH", "SHA_MISSING", "SKIP_FILES",
    "SNAPSHOT_COMMIT", "SNAPSHOT_LEDGER",
    "compare_two_lines", "fork_from_iteration",
]
