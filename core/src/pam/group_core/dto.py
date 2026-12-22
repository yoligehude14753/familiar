# 响应 DTO（Review §2.3 / FIX-05 P1）：Group 五个域面回给端上的对象在这里定型。
#
# 为什么要有这一层：同一份数据（项目头、时间线一条、检视报告、访客会话）在 shared_http（访客读）、
# project.rpc / team.rpc / review.rpc（成员读）里各拼一遍，少一个键就是端上一块空白，键名打错一次就是
# 「接口看着有、页面不显示」。所以这里把它们收成**不可变**的窄对象：字段名 = 前端契约键名，逐字相同，
# 加键只能加在末尾（`to_dict()` 按 `KEYS` 的固定顺序输出，`tests/group/test_dto_contract.py` 钉住）。
#
# 选 `@dataclass(frozen=True, slots=True)` 而不是 `NamedTuple`：
#   ① 可选字段多（score / cost / limits / finished_at 都可能没有），dataclass 能用默认值，NamedTuple 得靠
#      `field: X | None = None` 的位置顺序，稍微调顺序就静默改语义；
#   ② 与项目既有风格一致（team.store.Membership、project.policy.AuthzDecision 都是 frozen dataclass），
#      评审读一份代码只需要认一种写法；
#   ③ 序列化键名要能**跟 Python 字段名脱钩**（`bytes` 是内建名、`by` 是关键字气味的短名），
#      `to_dict()` 显式按 `KEYS` 拼，NamedTuple 只能 `_asdict()` 直接拿字段名当键；
#   ④ slots 挡住「顺手挂个临时属性」的写法，frozen 挡住「拼完再改一个键」的写法——回包形状因此是静态的。
#
# 分页统一 `PageDTO(items=..., total=..., next_cursor=...)`：三个键固定、顺序固定；`next_cursor` 是不透明串
# （`encode_cursor` / `decode_cursor`），当前一页之后还有货才给，到底了就是 None。老的 `offset/limit/
# next_offset` 一律保留（只加不减，端上老代码不用改）。
#
# 用法：
#   page = PageDTO.window(rows, offset=0, limit=20)
#   return {"projects": {**page.to_dict(), "offset": 0, "limit": 20}}
#   dto = IterationItemDTO.from_record(rec, by_display_name=directory.display_name(rec.get("by")))
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, ClassVar, Generic, Iterable, Mapping, Sequence, TypeVar

T = TypeVar("T")

CURSOR_TAG = "o:"  # 游标内容就是下一页起始下标；带前缀是为了不透明（端上别解析，照着回传就行）


# ---------------------------------------------------------------- 游标


def encode_cursor(offset: int) -> str:
    """下一页的游标：`offset` 编码 + 去掉 base64 的填充符（URL/query 里直接用，不用再转义）。"""
    raw = f"{CURSOR_TAG}{max(0, int(offset))}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    """游标 → 起始下标。空游标 = 从头；坏游标抛 ValueError（RPC 层转 bad_request）。"""
    if cursor in (None, ""):
        return 0
    text = str(cursor).strip()
    pad = "=" * (-len(text) % 4)
    try:
        raw = base64.urlsafe_b64decode(text + pad).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"游标不合法：{cursor!r}") from exc
    if not raw.startswith(CURSOR_TAG):
        raise ValueError(f"游标不合法：{cursor!r}")
    try:
        return max(0, int(raw[len(CURSOR_TAG):]))
    except ValueError as exc:
        raise ValueError(f"游标不合法：{cursor!r}") from exc


def _int_or_none(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


# ---------------------------------------------------------------- 分页


@dataclass(frozen=True, slots=True)
class PageDTO(Generic[T]):
    """一页数据。**三个键固定**：items / total / next_cursor（端上与 `test_page_dto_shape_is_stable` 都按这个认）。

    total 是「符合条件的一共多少条」，不是本页条数（页面靠它算「共 N 条」，靠 next_cursor 判「还有没有」）。
    """

    items: tuple[T, ...] = ()
    total: int = 0
    next_cursor: str | None = None

    KEYS: ClassVar[tuple[str, ...]] = ("items", "total", "next_cursor")

    def to_dict(self) -> dict[str, Any]:
        return {"items": list(self.items), "total": int(self.total), "next_cursor": self.next_cursor}

    @classmethod
    def of(cls, items: Iterable[T], total: int | None = None, *, offset: int = 0,
           limit: int | None = None) -> "PageDTO[T]":
        """已切好的一页：`total` 缺省 = 本页条数（调用方只给了切好的那一段时用）。"""
        seq = tuple(items)
        tot = len(seq) if total is None else max(0, int(total))
        nxt = None
        if limit is not None:
            end = max(0, int(offset)) + len(seq)
            nxt = encode_cursor(end) if end < tot else None
        return cls(items=seq, total=tot, next_cursor=nxt)

    @classmethod
    def window(cls, rows: Sequence[T], *, offset: int = 0, limit: int = 20,
               total: int | None = None) -> "PageDTO[T]":
        """从整份序列里切一页（分页接口的标准写法：一次查完、切窗口、给游标）。"""
        seq = list(rows)
        off = max(0, int(offset))
        lim = max(1, int(limit))
        tot = len(seq) if total is None else max(len(seq), int(total))
        page = tuple(seq[off:off + lim])
        end = off + len(page)
        return cls(items=page, total=tot, next_cursor=encode_cursor(end) if end < tot else None)


def is_page(value: Any) -> bool:
    """这个值是不是一页数据（`{items: [...], total: int}`）。只认这一种形状，别的键一律不看。"""
    return (isinstance(value, dict) and isinstance(value.get("items"), (list, tuple))
            and isinstance(value.get("total"), int) and not isinstance(value.get("total"), bool))


def page_dict(value: Mapping[str, Any]) -> dict[str, Any]:
    """把一页回包补成 `items / total / next_cursor` 三键齐（**只加不改**：原有键逐个保留）。

    `next_cursor` 的算法与 `PageDTO.window` 同一套：有 offset + limit 且 offset+limit < total 才给游标。
    """
    out = dict(value)
    out["items"] = list(out.get("items") or ())
    out["total"] = int(out.get("total") or 0)
    if "next_cursor" not in out:
        off, lim = _int_or_none(out.get("offset")), _int_or_none(out.get("limit"))
        end = (off + lim) if off is not None and lim is not None else None
        out["next_cursor"] = encode_cursor(end) if end is not None and end < out["total"] else None
    return out


def normalize_pages(payload: Any) -> Any:
    """给一层回包里的每一页补 `next_cursor`（`team.rpc.translated` 的出口处调一次）。

    为什么在网关层做：分页接口分布在五个域模块（team / project / iteration / review / share_sync），
    逐个改 handler 就是同一段补键代码抄五遍，而且新加一个分页接口很容易漏。在 `translated()` 出口统一过一遍，
    「44 条 group 方法」里任何一条哪怕只写了 `{items, total}`，回给端上的也是齐全的三键。
    """
    if not isinstance(payload, dict):
        return payload
    for key, value in list(payload.items()):
        if is_page(value):
            payload[key] = page_dict(value)
    return payload


# ---------------------------------------------------------------- 成员


@dataclass(frozen=True, slots=True)
class MemberSummaryDTO:
    """一个成员的展示行（访客首页 `project.members[]` / 项目成员列表 / team member.list 同一份）。

    键名照端上 `ProjectMember`（member_id / role / display_name）+ 状态与入队时间（老回包就有，不删）。
    `member_id` 永远给（端上要拿它做 key），但**不许**拿它当显示名：显示名只有 `display_name` 一个来源。
    """

    member_id: str
    display_name: str = ""
    role: str = ""  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    status: str = ""
    granted_at: Any = None

    KEYS: ClassVar[tuple[str, ...]] = ("member_id", "display_name", "role", "status", "granted_at")

    def to_dict(self) -> dict[str, Any]:
        return {"member_id": self.member_id, "display_name": self.display_name, "role": self.role,
                "status": self.status, "granted_at": self.granted_at}


# ---------------------------------------------------------------- 项目


@dataclass(frozen=True, slots=True)
class DeliverableItemDTO:
    """一条交付物（访客首页 `project.deliverables[]`）：路径 + 产出它的那一版 + 大小/时间/摘要。"""

    path: str
    it_id: str = ""  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    version: Any = None
    bytes: Any = None
    updated_at: Any = None
    summary: str = ""

    KEYS: ClassVar[tuple[str, ...]] = ("path", "it_id", "version", "bytes", "updated_at", "summary")

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "it_id": self.it_id, "version": self.version, "bytes": self.bytes,
                "updated_at": self.updated_at, "summary": self.summary}


@dataclass(frozen=True, slots=True)
class ProjectDTO:
    """访客首页的 `project` 对象（`/v1/shared/<tok>/`）：名字、类型、可见性、成员名单、交付物清单。"""

    project_id: str
    name: Any = None
    kind: Any = None
    visibility: Any = None
    status: Any = None
    created_at: Any = None
    updated_at: Any = None
    members: tuple[Mapping[str, Any], ...] = ()
    deliverables: tuple[Mapping[str, Any], ...] = ()

    KEYS: ClassVar[tuple[str, ...]] = ("project_id", "name", "kind", "visibility", "status", "created_at",
                                       "updated_at", "members", "deliverables")

    def to_dict(self) -> dict[str, Any]:
        return {"project_id": self.project_id, "name": self.name, "kind": self.kind,
                "visibility": self.visibility, "status": self.status, "created_at": self.created_at,
                "updated_at": self.updated_at, "members": [dict(m) for m in self.members],
                "deliverables": [dict(d) for d in self.deliverables]}


# ---------------------------------------------------------------- 迭代


@dataclass(frozen=True, slots=True)
class IterationItemDTO:
    """时间线上一条（`/v1/shared/<tok>/timeline` 的 `iterations[]`，与 iteration.rpc 的行同构）。

    `by` / `by_display_name` / `display_name`：账本里只有成员编号（`by`），显示名由 `team.directory` 实时水合。
    两个名字键都给：`by_display_name` 是 Review §2.3 定的名字，`display_name` 是访客页已经按这个键读的口径
    （`web/src/pages/SharedProject.tsx`），**并列给出**而不是改名——改名会打断已经上线的读法。
    """

    it_id: str
    version: Any = None
    parent: Any = None  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    at: Any = None
    summary: str = ""
    visibility: Any = None
    flags: tuple[Any, ...] = ()
    by: Any = None
    by_display_name: str = ""
    session_id: Any = None  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    external_actions: tuple[Mapping[str, Any], ...] = ()
    changes: tuple[Any, ...] = ()
    display_name: str = ""

    KEYS: ClassVar[tuple[str, ...]] = ("it_id", "version", "parent", "at", "summary", "visibility", "flags",
                                       "by", "session_id", "external_actions", "changes",
                                       "by_display_name", "display_name")

    def to_dict(self) -> dict[str, Any]:
        return {"it_id": self.it_id, "version": self.version, "parent": self.parent, "at": self.at,
                "summary": self.summary, "visibility": self.visibility, "flags": list(self.flags),
                "by": self.by, "session_id": self.session_id,
                "external_actions": [dict(a) for a in self.external_actions],
                "changes": list(self.changes),
                "by_display_name": self.by_display_name,
                "display_name": self.display_name or self.by_display_name}


@dataclass(frozen=True, slots=True)
class IterationDetailDTO:
    """一条迭代的详情（`/v1/shared/<tok>/i/<it_id>`）：迭代行 + checkpoint + 与 ITERATION.md 同源的渲染块。"""

    iteration: Mapping[str, Any]
    checkpoint: Mapping[str, Any] = field(default_factory=dict)
    lines: Any = ""

    KEYS: ClassVar[tuple[str, ...]] = ("iteration", "checkpoint", "lines")

    def to_dict(self) -> dict[str, Any]:
        return {"iteration": dict(self.iteration), "checkpoint": dict(self.checkpoint), "lines": self.lines}


# ---------------------------------------------------------------- 检视


@dataclass(frozen=True, slots=True)
class ReviewReportDTO:
    """检视报告对象（`reviews.get` 的 `review`），字段与 `web/src/pages/ReviewReport.tsx` 1:1。

    页面读的：review_id / verdict / score / profile / model / findings[].severity+claim+evidence /
    cost.ms+cost.tokens / status（在跑态）/ updated_at??created_at（时间行）。DTO 里给的是**契约字段**，
    `cost` / `limits` / `findings` 内部结构原样透传（那是 review.json 的形状，属主是 review 模块）。
    """

    review_id: str
    project_id: Any = None  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    iteration: Any = None
    verdict: Any = None
    score: Any = None
    profile: Any = None
    model: Any = None  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    findings: tuple[Mapping[str, Any], ...] = ()
    cost: Mapping[str, Any] | None = None
    limits: Mapping[str, Any] | None = None
    created_at: Any = None
    finished_at: Any = None

    KEYS: ClassVar[tuple[str, ...]] = ("review_id", "project_id", "iteration", "verdict", "score", "profile",
                                       "model", "findings", "cost", "limits", "created_at", "finished_at")

    def to_dict(self) -> dict[str, Any]:
        return {"review_id": self.review_id, "project_id": self.project_id, "iteration": self.iteration,
                "verdict": self.verdict, "score": self.score, "profile": self.profile, "model": self.model,
                "findings": [dict(f) for f in self.findings], "cost": dict(self.cost) if self.cost else None,
                "limits": dict(self.limits) if self.limits else None, "created_at": self.created_at,
                "finished_at": self.finished_at}

    @classmethod
    def from_review(cls, review: Mapping[str, Any], *, finished_at: Any = None) -> "ReviewReportDTO":
        """review.json（或 reviews 投影行）→ DTO。缺的字段留 None，不补假值。"""
        return cls(review_id=str(review.get("review_id") or ""), project_id=review.get("project_id"),
                   iteration=review.get("iteration"), verdict=review.get("verdict"), score=review.get("score"),
                   profile=review.get("profile"), model=review.get("model"),
                   findings=tuple(f for f in (review.get("findings") or ()) if isinstance(f, Mapping)),
                   cost=review.get("cost") if isinstance(review.get("cost"), Mapping) else None,
                   limits=review.get("limits") if isinstance(review.get("limits"), Mapping) else None,
                   created_at=review.get("created_at"),
                   finished_at=review.get("finished_at") if finished_at is None else finished_at)


# ---------------------------------------------------------------- 会话


@dataclass(frozen=True, slots=True)
class SessionTranscriptDTO:
    """访客看到的会话原文（`/v1/shared/<tok>/s/<sid>`）：归档元信息 + 折叠后的正文。

    `records` 是归档原文（照旧给），`messages` 是 `archiver.fold_messages` 的折叠结果（role/text/tool）。
    """

    session_id: str
    it_id: Any = None  # default-ok: DTO 投影字段：空=源数据没有这一项；可见性由 response_fields 先按 Principal 筛，DTO 不参与判定
    visibility: str = "team"
    summary: str = ""
    bytes: Any = None
    records: tuple[Mapping[str, Any], ...] = ()
    messages: tuple[Mapping[str, Any], ...] = ()

    KEYS: ClassVar[tuple[str, ...]] = ("session", "messages")

    def to_dict(self) -> dict[str, Any]:
        return {"session": {"session_id": self.session_id, "it_id": self.it_id,
                            "visibility": self.visibility, "summary": self.summary,
                            "bytes": self.bytes, "records": [dict(r) for r in self.records]},
                "messages": [dict(m) for m in self.messages]}


# ---------------------------------------------------------------- 一览（测试与文档用）

DTOS = (ProjectDTO, MemberSummaryDTO, IterationItemDTO, IterationDetailDTO, ReviewReportDTO,
        SessionTranscriptDTO, DeliverableItemDTO, PageDTO)
"""Review §2.3 要求的八个 DTO（顺序同规格原文）。"""


def keys_of(dto: type | Any) -> tuple[str, ...]:
    """这个 DTO 的序列化键名（`test_dto_contract` 用它钉住前端契约）。"""
    cls = dto if isinstance(dto, type) else type(dto)
    return tuple(getattr(cls, "KEYS", ()))


__all__ = [
    "CURSOR_TAG", "DTOS", "DeliverableItemDTO", "IterationDetailDTO", "IterationItemDTO", "MemberSummaryDTO",
    "PageDTO", "ProjectDTO", "ReviewReportDTO", "SessionTranscriptDTO", "decode_cursor", "encode_cursor",
    "is_page", "keys_of", "normalize_pages", "page_dict",
]
