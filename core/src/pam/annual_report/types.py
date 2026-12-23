# 年度报告的数据形状（唯一定义处）：扫描层产出的 Session / 四维 Usage，以及跨模块共用的小工具。
# 口径（数据形状的唯一真相源就是本文件；模块说明见 docs/design/annual-report.md）：
#   - input 一律是**未命中缓存**的输入 token（已扣掉 cached_input），四维相加才是 total；
#   - 时间戳统一 epoch 秒（UTC 语义），要展示本地时分时再按用户时区换算；
#   - Session 只带「够用」的字段：用户原话最多 8 条、每条 ≤ 400 字，避免扫 6500 个文件时把内存吃满。
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any


def census_language(census: dict) -> str:
    """从年度统计读取报告语言，未指定时按中文生成。"""
    return "en" if str(census.get("language") or "").strip().lower() == "en" else "zh"


@dataclass(frozen=True)
class UsageEvidence:
    """一轮用量里哪些维度真的由源上报 / 推得（不参与数值相等性）。

    `reported` / `derived` 只列四维 core 字段；缺哪一维就是源没报，绝不拿 0 冒充。
    `unverified=True` 只给没有证据结构的旧缓存：这份记录只能证明“以前存过数字”，无法判定
    当年源是否真的报了 0，因此账单层必须把它的可用性标成未知。
    """

    parser: str = ""
    reported: tuple[str, ...] = ()
    derived: tuple[str, ...] = ()
    estimated: bool = False
    unverified: bool = False
    # 同一逻辑回合出现不可确认的同维数值冲突：该维度永久留缺失（即使后续分片再给值，也不能覆盖冲突事实）。
    conflicts: tuple[str, ...] = ()
    # 来源原生口径：True 表示 input 字段可能是「含缓存读的总输入」（jsonl_generic 族，按 split_input 换算）；
    # False 表示 input 已不含缓存（Claude 原生独立计量）。同一回合先归并证据，再按该口径统一换算。
    cache_in_input: bool = False
    # 是否由多个分片归并得到：多片重叠的 0→非零不能当流式补全，只有单一累计快照的后续更新才允许覆盖零。
    merged: bool = False
    # jsonl_generic 族在 split_input 前的原生 input 字段（None=该片段未给出原始 input 或不是含缓存口径）。
    # 跨分片要比较原生计量；已由 split_input 判为不含缓存的 input 也不能再加回 cached 重复扣减。
    raw_input: int | None = None
    raw_input_uncached: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"parser": self.parser, "reported": list(self.reported), "derived": list(self.derived),
                "estimated": self.estimated, "unverified": self.unverified, "conflicts": list(self.conflicts),
                "cache_in_input": self.cache_in_input, "merged": self.merged,
                "raw_input": self.raw_input, "raw_input_uncached": self.raw_input_uncached}

    @classmethod
    def from_dict(cls, row: Any) -> "UsageEvidence | None":
        if not isinstance(row, dict):
            return None
        return cls(
            parser=str(row.get("parser") or ""),
            reported=tuple(str(x) for x in (row.get("reported") or [])),
            derived=tuple(str(x) for x in (row.get("derived") or [])),
            estimated=bool(row.get("estimated")),
            unverified=bool(row.get("unverified")),
            conflicts=tuple(str(x) for x in (row.get("conflicts") or [])),
            cache_in_input=bool(row.get("cache_in_input")),
            merged=bool(row.get("merged")),
            raw_input=(max(0, _int(row.get("raw_input"))) if row.get("raw_input") is not None else None),
            raw_input_uncached=bool(row.get("raw_input_uncached")),
        )


@dataclass(frozen=True)
class Usage:
    """四维用量。input = 未命中缓存的输入；cached_input = 缓存读；cache_write = 缓存写；output 已含 reasoning。"""

    input: int = 0
    cached_input: int = 0
    cache_write: int = 0
    output: int = 0
    reasoning: int = 0
    # 源字段是否上报的证据；不参与 as_dict / 数值相等性（cache 另走 slices 的 usage_evidence）。
    evidence: UsageEvidence | None = field(default=None, compare=False, repr=False)

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.input + other.input, self.cached_input + other.cached_input, self.cache_write + other.cache_write,
                     self.output + other.output, self.reasoning + other.reasoning)

    @property
    def total(self) -> int:
        return self.input + self.cached_input + self.cache_write + self.output

    def unsplit_input(self) -> int:
        ev = self.evidence
        if (ev and ev.parser == "familiar" and not ev.estimated and not ev.unverified
                and "input" not in ev.reported + ev.derived + ev.conflicts and ev.raw_input == self.input):
            return self.input
        return 0

    def measured(self) -> Usage:
        evidence = self.evidence
        if evidence is None:
            return self
        if evidence.estimated or evidence.unverified:
            return ZERO
        known = set(evidence.reported + evidence.derived).difference(evidence.conflicts)
        if self.unsplit_input():
            known.add("input")
        if all(not getattr(self, dim) or dim in known for dim in _BILL_DIMS):
            return self
        return Usage(**{dim: getattr(self, dim) for dim in _BILL_DIMS if dim in known})

    def as_dict(self) -> dict[str, int]:
        return {"input": self.input, "cached_input": self.cached_input, "cache_write": self.cache_write,
                "output": self.output, "reasoning": self.reasoning, "total": self.total}


ZERO = Usage()

_BILL_DIMS = ("input", "cached_input", "cache_write", "output")


def _usage_with_conflicts(base: Usage, conflicts: set[str]) -> Usage:
    """清除冲突维度的数值与证据，保留共同、无争议的维度和小计。"""
    ev = base.evidence
    if ev is None:
        return base
    vals = {d: (0 if d in conflicts else int(getattr(base, d) or 0)) for d in _BILL_DIMS}
    reported = tuple(d for d in ev.reported if d not in conflicts)
    derived = tuple(d for d in ev.derived if d not in conflicts and d not in reported)
    return Usage(**vals, evidence=UsageEvidence(parser=ev.parser, reported=reported, derived=derived,
                                               estimated=ev.estimated, unverified=ev.unverified,
                                               conflicts=tuple(d for d in _BILL_DIMS if d in conflicts),
                                               cache_in_input=ev.cache_in_input, merged=ev.merged,
                                               raw_input=ev.raw_input if "input" not in conflicts else None,
                                               raw_input_uncached=ev.raw_input_uncached and "input" not in conflicts))


def merge_usage_snapshots(prev: Usage, fresh: Usage) -> Usage:
    """同一逻辑回合的流式/增量快照：完整同覆盖快照按总量取最终态；只带部分维度的后补/互补片段逐维度合并。
    同覆盖同总量但某维数值不同（含 0 与非零）→ 该维永久记为 conflict 并留缺失；共同维度仍保留其已知值。"""
    if prev.evidence is None or fresh.evidence is None or prev.evidence.estimated or fresh.evidence.estimated:
        return fresh if fresh.total >= prev.total else prev
    pe, fe = prev.evidence, fresh.evidence
    prior_conf = set(pe.conflicts) | set(fe.conflicts)
    fresh_reported = set(fe.reported) - prior_conf
    fresh_derived = set(fe.derived) - prior_conf
    prev_reported = set(pe.reported) - prior_conf
    prev_derived = set(pe.derived) - prior_conf
    fresh_known, prev_known = fresh_reported | fresh_derived, prev_reported | prev_derived
    cache_in_input = bool(pe.cache_in_input or fe.cache_in_input)
    if fresh_known == prev_known:
        if fresh.total != prev.total:
            chosen = fresh if fresh.total > prev.total else prev
            other = prev if chosen is fresh else fresh
            # 总量更大的新快照也必须在所有重叠维度单调不降；交叉/下降的维度不可信，标冲突留缺失。
            decreased = {d for d in fresh_known & prev_known
                         if int(getattr(chosen, d) or 0) < int(getattr(other, d) or 0)}
            conflicts = prior_conf | decreased
            if cache_in_input and "cached_input" in conflicts and "input" in fresh_known:
                conflicts.add("input")
            return _usage_with_conflicts(chosen, conflicts) if conflicts else chosen
        # 同总量、同覆盖：任何维度值不同（含显式 0）都不可确认最终值；只清冲突维，保留共同维度。
        diff = {d for d in _BILL_DIMS if d in fresh_known and d in prev_known
                and int(getattr(prev, d) or 0) != int(getattr(fresh, d) or 0)}
        conflicts = prior_conf | diff
        if cache_in_input and "cached_input" in diff and "input" in fresh_known:
            conflicts.add("input")
        if conflicts:
            vals = {d: (0 if d in conflicts else int(getattr(fresh, d) or 0)) for d in _BILL_DIMS}
            reported = tuple(d for d in _BILL_DIMS if d not in conflicts and d in fresh_reported)
            derived = tuple(d for d in _BILL_DIMS if d not in conflicts and d not in reported and d in fresh_derived)
            return Usage(**vals, evidence=UsageEvidence(parser=fe.parser or pe.parser, reported=reported, derived=derived,
                                                        estimated=False, unverified=fe.unverified or pe.unverified,
                                                        conflicts=tuple(d for d in _BILL_DIMS if d in conflicts),
                                                        cache_in_input=cache_in_input, merged=True,
                                                        raw_input=(fe.raw_input if "input" not in conflicts else None),
                                                        raw_input_uncached=(fe.raw_input_uncached
                                                                            and "input" not in conflicts)))
        return fresh
    # 部分/互补片段：不比较 total 大小（分片 total 不具累计语义），任一重叠维给出不同已知值都留冲突缺失；
    # 只有真正不相交的字段才逐维互补继承，不能借「后片更新」静默覆盖或拼出未确认的完整金额。
    conflicts = set(prior_conf)
    # 累计流（含缓存）里 cached_input 决定 input 的扣减口径：两边都明确给出且值不同（含 0 与正数）时，
    # 两个数都不能确认，必须把 cache_read 和依赖它的 input 一起留缺失，绝不能静默取大后完整计价。
    if cache_in_input and "cached_input" in conflicts and ("input" in prev_known or "input" in fresh_known):
        conflicts.add("input")
    if "cached_input" in prev_known and "cached_input" in fresh_known:
        if max(0, int(prev.cached_input or 0)) != max(0, int(fresh.cached_input or 0)):
            conflicts.update(("cached_input", "input"))

    def _raw_input(usage: Usage, reported: set[str], derived: set[str], ev: UsageEvidence,
                   known: set[str]) -> tuple[int | None, bool]:
        if "input" not in known:
            return None, False
        if not cache_in_input:
            return max(0, int(usage.input or 0)), False
        if ev.raw_input is not None:
            return max(0, int(ev.raw_input)), bool(ev.raw_input_uncached)
        raw = max(0, int(usage.input or 0))
        if cache_in_input and "cached_input" in known:
            cached = max(0, int(usage.cached_input or 0))
            if cached > raw and "input" in reported and "input" not in derived:
                return raw, True
            raw += cached
        return raw, False

    prev_raw_input, prev_input_uncached = _raw_input(prev, prev_reported, prev_derived, pe, prev_known)
    fresh_raw_input, fresh_input_uncached = _raw_input(fresh, fresh_reported, fresh_derived, fe, fresh_known)
    if "input" in prev_known and "input" in fresh_known and "input" not in conflicts:
        if prev_raw_input != fresh_raw_input:
            conflicts.add("input")
    for d in ("cache_write", "output"):
        if d in prev_known and d in fresh_known and int(getattr(prev, d) or 0) != int(getattr(fresh, d) or 0):
            conflicts.add(d)

    prev_cached = max(0, int(prev.cached_input or 0)) if "cached_input" in prev_known and "cached_input" not in conflicts else None
    fresh_cached = max(0, int(fresh.cached_input or 0)) if "cached_input" in fresh_known and "cached_input" not in conflicts else None
    cached_total = max(prev_cached or 0, fresh_cached or 0)
    raw_total: int | None = None
    input_uncached = False
    if "input" not in conflicts:
        raw_options = [value for value in (prev_raw_input, fresh_raw_input) if value is not None]
        raw_total = max(raw_options) if raw_options else None
        input_uncached = bool(cache_in_input and raw_total is not None and (
            (prev_raw_input is not None and prev_input_uncached)
            or (fresh_raw_input is not None and fresh_input_uncached)
            or cached_total > raw_total
        ))

    vals = {d: 0 for d in _BILL_DIMS}
    if "cached_input" not in conflicts:
        vals["cached_input"] = cached_total
    if "input" not in conflicts:
        if cache_in_input:
            if raw_total is not None:
                # 若缓存读比原始 input 还大，沿用 split_input 的判据：该 input 已是未命中缓存的数，不再扣减。
                vals["input"] = raw_total if input_uncached else raw_total - cached_total
        elif "input" in fresh_known:
            vals["input"] = max(0, int(fresh.input or 0))
        elif "input" in prev_known:
            vals["input"] = max(0, int(prev.input or 0))
    for d in ("cache_write", "output"):
        if d in conflicts:
            continue
        if d in fresh_known:
            vals[d] = max(0, int(getattr(fresh, d) or 0))
        elif d in prev_known:
            vals[d] = max(0, int(getattr(prev, d) or 0))

    reported_list: list[str] = []
    derived_list: list[str] = []
    for d in _BILL_DIMS:
        if d in conflicts or d not in (prev_known | fresh_known):
            continue
        if (d == "input" and cache_in_input and raw_total is not None and not input_uncached
                and cached_total > 0 and raw_total >= cached_total):
            # 原生 input 可能含缓存；由原始总量扣掉缓存读后得到的 input 属于 derived（先后片来源一致）。
            derived_list.append(d)
        elif d in prev_reported or d in fresh_reported:
            reported_list.append(d)
        elif d in prev_derived or d in fresh_derived:
            derived_list.append(d)
    reported, derived = tuple(reported_list), tuple(derived_list)
    ev = UsageEvidence(parser=fe.parser or pe.parser, reported=reported, derived=derived,
                       estimated=fe.estimated or pe.estimated, unverified=fe.unverified or pe.unverified,
                       conflicts=tuple(d for d in _BILL_DIMS if d in conflicts),
                       cache_in_input=cache_in_input, merged=True,
                       raw_input=((raw_total if cache_in_input else vals["input"]) if "input" in reported + derived else None),
                       raw_input_uncached=bool("input" in reported + derived and (input_uncached if cache_in_input
                                               else pe.raw_input_uncached or fe.raw_input_uncached)))
    return Usage(**vals, evidence=ev)


@dataclass(frozen=True)
class UsageSlice:
    """**一轮 API 回包**的计费切片（契约 v4.2 §1）：token 与它当时跑的模型 / 服务档 / 长上下文判定绑死。

    为什么要有它：`Session` 只有一份扁平 `Usage` 时，「这 2,144 场里到底哪一轮真的超了 200K」无从判断，
    下游只能拿整场累计 token 猜，于是普通多轮会话被整体乘 2 倍长上下文价。切片把判定前移到解析层——
    解析器**逐轮**就知道那一轮自己的输入上下文有多大、跑的是哪个模型，账单按片算，不再回头猜。

    规矩：
      - `usage` 是那一轮的增量，不是累计；
      - `model` 空串 = 沿用 `Session.model`；`service_tier` 空串 = 沿用 `Session.service_tier`；
      - `long_context` 表示**这一轮**是否按长上下文计价（由该轮 input + cached_input 与该模型阈值比出来）。
    """

    model: str = ""  # default-ok: 空=沿用 Session.model（源里这一轮没写模型名），不是安全默认值
    service_tier: str = ""  # default-ok: 空=沿用 Session.service_tier（标准档），不是安全默认值
    long_context: bool = False
    usage: Usage = ZERO
    replay_key: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"model": self.model, "service_tier": self.service_tier,
                               "long_context": self.long_context, "usage": self.usage.as_dict()}
        if self.replay_key:
            out["replay_key"] = self.replay_key
        if self.usage.evidence is not None:
            out["usage_evidence"] = self.usage.evidence.as_dict()
        return out


def slices_to_dicts(slices: tuple[UsageSlice, ...] | list[UsageSlice]) -> list[dict[str, Any]]:
    """切片 → 可 JSON / SQLite 落盘的普通字面量（scan_cache 与调试输出共用这一份序列化）。"""
    return [item.as_dict() for item in slices]


def slices_from_dicts(rows: Any) -> tuple[UsageSlice, ...]:
    """普通字面量 → 切片；坏行整条跳过（缓存损坏 / 老版本数据不许把扫描打断）。"""
    if not isinstance(rows, (list, tuple)):
        return ()
    out: list[UsageSlice] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_usage = row.get("usage")
        if not isinstance(raw_usage, dict):
            continue
        if "usage_evidence" in row:
            evidence = UsageEvidence.from_dict(row.get("usage_evidence"))
        else:
            # 旧缓存 / 无证据切片：与现行口径不可判定，标成 unverified 而不是补一组“已上报”。
            evidence = UsageEvidence(parser="unverified-cache", unverified=True)
        out.append(UsageSlice(
            replay_key=str(row.get("replay_key") or ""),
            model=str(row.get("model") or ""),
            service_tier=str(row.get("service_tier") or ""),
            long_context=bool(row.get("long_context")),
            usage=Usage(input=_int(raw_usage.get("input")), cached_input=_int(raw_usage.get("cached_input")),
                        cache_write=_int(raw_usage.get("cache_write")), output=_int(raw_usage.get("output")),
                        reasoning=_int(raw_usage.get("reasoning")), evidence=evidence),
        ))
    return tuple(out)


def _int(value: Any) -> int:
    """宽松转 int：None / 坏字符串给 0（只用于读回缓存，不用于核心口径）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def usage_of(slices: tuple[UsageSlice, ...] | list[UsageSlice]) -> Usage:
    """切片累加 = 会话用量（`Session.usage ≡ usage_of(Session.slices)` 的不变量自检入口）。"""
    total = ZERO
    for item in slices:
        total = total + item.usage
    return total


# ---------------------------------------------------------------- 项目身份（冻结语义）
#
# 根因 B 的结构化真相源：`cwd` 是工作目录、`project` 只是保留展示字段；一个会话只有带
# `project_identity`（并同时记录 `project_identity_provenance`）时才算有依据的项目归属。
# 身份必须来自可追溯的显式来源，来源类型固定为下面三种：
#   - product_registry：Familiar 产品项目注册（`.familiar/project.json` 或 `pam.db.projects`）；
#   - user_registered：用户自己登记的项目（work_graph 里 made_by='user' 且绑定目录的节点）；
#   - tool_native：Agent 工具原生的显式项目元数据（同时给出稳定 project id 与 name，逐 parser 核实）。
# 目录 basename、git 根、目录名像不像项目、会话次数 / token 大小，都不构成项目身份。
PROJECT_IDENTITY_SCHEMA = 1
PROJECT_IDENTITY_KINDS = ("product_registry", "user_registered", "tool_native")


@dataclass(frozen=True)
class ProjectIdentityProvenance:
    """项目身份的出处：kind 是闭集，source / field / record_id 用来回查原始登记或元数据。

    `kind` 只认 PROJECT_IDENTITY_KINDS 里的三种。`source` 是权威来源的稳定名字（如
    `familiar.project_json` / `familiar.projects` / `work_graph.user_nodes` / `opencode.project`），
    `field` 是实际读到身份与名字的字段或表列，`record_id` 是来源里的稳定记录号（不藏着猜出来的名字）。
    """

    kind: str
    source: str
    field: str
    record_id: str = ""  # default-ok: 空=来源没有独立于项目 ID 的记录号，不是安全默认值

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "source": self.source, "field": self.field, "record_id": self.record_id}

    @classmethod
    def from_dict(cls, value: Any) -> "ProjectIdentityProvenance | None":
        if not isinstance(value, dict):
            return None
        kind = str(value.get("kind") or "").strip()
        source = str(value.get("source") or "").strip()
        field = str(value.get("field") or "").strip()
        if not kind or not source or not field:
            return None
        return cls(kind=kind, source=source, field=field, record_id=str(value.get("record_id") or "").strip())


@dataclass(frozen=True)
class ProjectIdentity:
    """一个有明确依据的项目身份：稳定规范 ID + 权威显式名称 + provenance。

    - `project_id` 是跨来源归并键（例如 `pam.project:prj_xxx`）：同一个注册项目在不同工具、不同子目录里
      的会话得到同一个 `project_id`，census 才能合并；同名但注册 ID 不同的两个项目会保持两行。
    - `name` 原样保留权威来源里的显式名字，不在这一层做占位词 / 长度 / 黑名单过滤。
    - `provenance` 记录它凭什么被当成项目。
    """

    project_id: str
    name: str
    provenance: ProjectIdentityProvenance

    @property
    def id(self) -> str:
        """`project_id` 的短别名（只读，不另存一份）。"""
        return self.project_id

    def as_dict(self) -> dict[str, Any]:
        return {"project_id": self.project_id, "name": self.name, "provenance": self.provenance.as_dict()}

    def __getitem__(self, key: str) -> Any:
        if key == "id":
            return self.project_id
        return self.as_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    @classmethod
    def from_dict(cls, value: Any) -> "ProjectIdentity | None":
        if not isinstance(value, dict):
            return None
        pid = str(value.get("project_id") or value.get("id") or "").strip()
        name = str(value.get("name") or "").strip()
        prov = ProjectIdentityProvenance.from_dict(value.get("provenance"))
        if not pid or not name or prov is None:
            return None
        return cls(project_id=pid, name=name, provenance=prov)


@dataclass
class Session:
    """一个会话文件的聚合结果（v4.2 起：一个文件可产出多条 Session）。human=False 表示子 Agent / sdk-cli / 自动派生。"""

    source: str
    agent: str
    session_id: str
    path: str
    started_at: float
    ended_at: float
    usage: Usage = ZERO
    cwd: str = ""
    project: str = ""
    model: str = ""  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    human: bool = True
    estimated: bool = False
    turns: int = 0
    user_texts: list[str] = field(default_factory=list)  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    service_tier: str = ""  # default-ok: 空值=未知/未提供（扫描盘面时本来就可能没有），不是安全默认值
    long_context: bool = False
    # 逐轮计费切片（契约 v4.2 §1）：空元组 = 老数据 / 该源拿不到逐轮粒度，pricing 按 session.long_context 保守计费。
    slices: tuple[UsageSlice, ...] = ()
    # 只有显式来源确认过的项目才填这两个字段；普通 cwd / 目录名只留在 cwd 里当工作区，不生成身份。
    project_identity: ProjectIdentity | None = None
    project_identity_provenance: ProjectIdentityProvenance | None = None
    # 明确上报的全零轮不造假切片，但保留下证据；用于区分“来源报了 0”与“没有来源”。
    zero_usage_evidence: tuple[UsageEvidence, ...] = ()
    # 见到 assistant 回包却没有 usage 的行数：本场用量缺失，不可当 0 上报。
    usage_missing: int = 0
    # 目标年内实际活动过的目录来源（如 Claude 同一文件切换 cwd，解析器按目录拆成多段）；
    # 用于隐私权限逐段判定，不能只检查 Session.cwd 这一个展示值。
    activity_cwds: tuple[str, ...] = ()
    # 解析阶段已判定无法可靠归属来源的受限会话：只保留占位用于 blocked_sessions 计数，正文/用量不进入任何聚合。
    privacy_blocked: bool = False
    # 与 user_texts 一一对应的原始活动时间（缺失时由聚合侧回退到会话时间）。
    user_times: tuple[float, ...] = ()  # default-ok: 旧来源无逐条时间，聚合侧对历史解禁墓碑保守处理

    def __post_init__(self) -> None:
        """保持 identity / provenance 成对，并容忍测试 / 调用方传普通 dict（转成冻结值对象）。"""
        raw_identity, raw_provenance = self.project_identity, self.project_identity_provenance
        provenance = raw_provenance
        if isinstance(provenance, dict):
            provenance = ProjectIdentityProvenance.from_dict(provenance)
        elif not isinstance(provenance, ProjectIdentityProvenance):
            provenance = None
        if isinstance(raw_identity, dict):
            identity = ProjectIdentity.from_dict(raw_identity)
            if identity is None and provenance is not None:
                pid = str(raw_identity.get("project_id") or raw_identity.get("id") or "").strip()
                name = str(raw_identity.get("name") or "").strip()
                if pid and name:
                    identity = ProjectIdentity(project_id=pid, name=name, provenance=provenance)
        elif isinstance(raw_identity, ProjectIdentity):
            identity = raw_identity
        else:
            identity = None
        self.project_identity = identity
        if identity is not None:
            self.project_identity_provenance = identity.provenance
            if not self.project:
                self.project = identity.name
        else:
            self.project_identity_provenance = None

    @property
    def human_turns(self) -> int:
        """只计本人发言。自动派生会话里也可能有 user 角色的派单。"""
        return max(0, self.turns) if self.human else 0

    def measured_usage(self) -> Usage:
        if self.estimated:
            return ZERO
        if not self.slices:
            return ZERO if self.usage_missing or self.zero_usage_evidence else self.usage.measured()
        return sum((piece.usage.measured() for piece in self.slices), ZERO)

    def push_slice(self, usage: Usage, *, model: str = "", service_tier: str = "",  # default-ok: 空=沿用会话级模型/档位
                   long_context: bool = False, message_key: str = "", timestamp: float | None = None,
                   replay_key: str = "") -> None:
        """登记一轮回包：切片入账，`usage` 同步累加（`Session.usage ≡ sum(slices)` 的不变量靠这里维持）。"""
        if not usage.total and not usage.reasoning:
            evidence = getattr(usage, "evidence", None)
            if (isinstance(evidence, UsageEvidence) and not evidence.estimated and not evidence.unverified
                    and (evidence.reported or evidence.derived or evidence.conflicts)):
                self.zero_usage_evidence = (*self.zero_usage_evidence, evidence)
            return  # 空轮（纯工具回包 / 全 0）不占一个切片，免得账单里全是 0 元切片
        if self.source == "claude" and message_key.startswith(("mid:", "rid:", "uid:")):
            stable = message_key.startswith(("mid:msg_", "rid:req_", "uid:"))
            identity = (self.source, message_key, None if stable else timestamp, model or self.model)
            replay_key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        elif message_key.startswith(("mid:", "id:")) and timestamp is not None:
            identity = (self.source, message_key, timestamp, model or self.model, usage.as_dict())
            replay_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        self.slices = (*self.slices, UsageSlice(model=model or self.model, replay_key=replay_key,
                                                service_tier=service_tier or self.service_tier,
                                                long_context=bool(long_context), usage=usage))
        self.usage = self.usage + usage

    def as_dict(self) -> dict[str, Any]:
        out = {"source": self.source, "agent": self.agent, "session_id": self.session_id, "path": self.path,
               "started_at": self.started_at, "ended_at": self.ended_at, "usage": self.usage.as_dict(),
               "cwd": self.cwd, "project": self.project, "model": self.model, "human": self.human,
               "estimated": self.estimated, "turns": self.turns, "user_texts": list(self.user_texts),
               "service_tier": self.service_tier, "long_context": self.long_context,
               "slices": slices_to_dicts(self.slices),
               "project_identity": self.project_identity.as_dict() if self.project_identity is not None else None,
               "project_identity_provenance": (self.project_identity_provenance.as_dict()
               if self.project_identity_provenance is not None else None)}
        if self.activity_cwds:
            out["activity_cwds"] = list(self.activity_cwds)
        if self.privacy_blocked:
            out["privacy_blocked"] = True
        if self.user_times:
            out["user_times"] = list(self.user_times)
        if self.zero_usage_evidence:
            out["zero_usage_evidence"] = [item.as_dict() for item in self.zero_usage_evidence]
        if self.usage_missing:
            out["usage_missing"] = int(self.usage_missing)
        return out

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "Session":
        """as_dict 的逆操作（scan_cache 读回用）：坏字段一律退默认值，不抛。"""
        raw_usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
        identity = ProjectIdentity.from_dict(row.get("project_identity"))
        provenance = ProjectIdentityProvenance.from_dict(row.get("project_identity_provenance"))
        if identity is not None and provenance is None:
            provenance = identity.provenance
        slices = slices_from_dicts(row.get("slices"))
        zero_evidence = tuple(
            item for item in (UsageEvidence.from_dict(raw) for raw in (row.get("zero_usage_evidence") or ()))
            if item is not None
        )
        estimated = bool(row.get("estimated"))
        unverified_evidence = None
        if (not slices and not zero_evidence and not estimated
                and any(_int(raw_usage.get(k)) for k in ("input", "cached_input", "cache_write", "output",
                                                          "reasoning"))):
            # 旧缓存没有切片级证据、却有一笔数值用量：无法判定是否曾显式上报，不能当精确账。
            unverified_evidence = UsageEvidence(parser="unverified-cache", unverified=True)
        return cls(
            source=str(row.get("source") or ""), agent=str(row.get("agent") or ""),
            session_id=str(row.get("session_id") or ""), path=str(row.get("path") or ""),
            started_at=float(row.get("started_at") or 0.0), ended_at=float(row.get("ended_at") or 0.0),
            usage=Usage(input=_int(raw_usage.get("input")), cached_input=_int(raw_usage.get("cached_input")),
                        cache_write=_int(raw_usage.get("cache_write")), output=_int(raw_usage.get("output")),
                        reasoning=_int(raw_usage.get("reasoning")), evidence=unverified_evidence),
            cwd=str(row.get("cwd") or ""), project=str(row.get("project") or ""),
            model=str(row.get("model") or ""), human=bool(row.get("human", True)),
            estimated=estimated, turns=_int(row.get("turns")),
            user_texts=[str(t) for t in (row.get("user_texts") or []) if isinstance(t, str)],
            service_tier=str(row.get("service_tier") or ""), long_context=bool(row.get("long_context")),
            slices=slices,
            project_identity=identity, project_identity_provenance=provenance,
            zero_usage_evidence=zero_evidence, usage_missing=_int(row.get("usage_missing")),
            activity_cwds=tuple(str(x) for x in (row.get("activity_cwds") or ()) if isinstance(x, str) and x),
            privacy_blocked=bool(row.get("privacy_blocked")),
            user_times=tuple(float(x) for x in (row.get("user_times") or ())
                             if isinstance(x, (int, float)) and not isinstance(x, bool)),
        )


USER_TEXT_CAP = 400
USER_TEXT_MAX = 8


def to_json(obj: Any) -> str:
    """JSON 序列化：禁止 NaN / Infinity（census 契约要求），中文不转义。"""
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def pct(x: float, digits: int = 1) -> str:
    """0.9963 → '99.6%'（通用百分比展示口径，兼容既有调用）。"""
    return f"{x * 100:.{digits}f}%"


def pct_auto(value: Any) -> str:
    """按现有展示精度（常规 1 位、极小值 2 位）格式化已有比例（旧形状兼容）。"""
    if isinstance(value, bool) or value is None:
        return ""
    try:
        number = float(value) * 100.0
    except (TypeError, ValueError):
        return ""
    if number != number or number in (float("inf"), float("-inf")):
        return ""
    if abs(number) < 0.05:
        return f"{number:.2f}%"
    return f"{number:.1f}%"


def pct_counts(numerator: Any, denominator: Any) -> tuple[str, int]:
    """完整账单的整数分子 / 分母 → （规范展示串, 小数位数），只做一次十进制舍入。

    分母为 0 / 缺失、分子分母不是非负整数或不是有限值时返回 ("", 0)，不把缺项或零分母
    伪装成 0%。真实 0 / 正分母会得到 "0.00%"（2 位，沿用极小值精度）。
    """
    if (isinstance(numerator, bool) or isinstance(denominator, bool)
            or not isinstance(numerator, int) or not isinstance(denominator, int)
            or numerator < 0 or denominator <= 0):
        return "", 0
    try:
        number = Decimal(numerator) * Decimal(100) / Decimal(denominator)
    except (InvalidOperation, ZeroDivisionError):
        return "", 0
    if not number.is_finite():
        return "", 0
    digits = 2 if abs(number) < Decimal("0.05") else 1
    quantum = Decimal(1).scaleb(-digits)
    rounded = number.quantize(quantum, rounding=ROUND_HALF_UP)
    return f"{rounded:.{digits}f}%", digits


def human_tokens(n: int) -> str:
    """token 数转人话：1_420_000 → '1.42M'，2_450_000_000 → '2.45B'，812 → '812'。"""
    n = int(n or 0)
    for scale, suffix in ((10**12, "T"), (10**9, "B"), (10**6, "M"), (10**3, "K")):
        if n >= scale:
            return f"{n / scale:.2f}".rstrip("0").rstrip(".") + suffix
    return str(n)


def human_usd(v: float) -> str:
    """金额：1_234.5 → '$1,235'；0.4 → '$0.40'（小于 1 保留两位）。"""
    v = float(v or 0)
    return f"${v:,.2f}" if abs(v) < 1 else f"${v:,.0f}"


def local_dt(ts: float, tz: tzinfo | None = None) -> datetime:
    """epoch 秒 → 用户时区的 datetime（调用方只拿它取 .date() / .time()，别拿去写库）。"""
    return datetime.fromtimestamp(ts, tz)


def day_key(ts: float, tz: tzinfo | None = None) -> str:
    """epoch 秒 → 本地日键 'YYYY-MM-DD'：热力图、连肝、最忙日都用这一个口径。"""
    return local_dt(ts, tz).strftime("%Y-%m-%d")


def iso(ts: float, tz: tzinfo | None = None) -> str:
    """epoch 秒 → 带偏移的 ISO 串（census.generated_at 用）。"""
    return local_dt(ts, tz).isoformat(timespec="seconds")


def cutoff_metadata() -> dict[str, Any]:
    """年报扫描起点语义（单一真相是 ``census.generated_at``，不另存一份扫描时间）。

    ``scan()`` 在开始发现 / 读取前取 ``now``。采集按整年读取，读取过程中可见的新记录也会计入，
    因此这个时间只表示扫描何时开始，不是严格的用量截止线；结果以本次实际读到的记录为准。
    同一份报告生成 / 读取后，新写入的用量不会追补进来，也不是全年最终实时值。
    """
    return {
        "timestamp_field": "generated_at",
        "semantics": "scan_started_at",
        "final": False,
        "later_records": "not_guaranteed",
    }
