# 响应 DTO 与分页契约（Review §2.3 第 1 条 / FIX-05 P1）：`group_core/dto.py` 的键名与 `PageDTO` 的形状。
#
# 这里钉三件事：
#   ① `PageDTO` 的 JSON 键**固定**是 `items / total / next_cursor`（顺序也固定），游标能走下一页、到底了是 None；
#   ② 44 条 group 方法里所有分页接口都走它 —— 六个分页方法逐个真调一遍，回包的那一层都必须带齐三键
#      （实现上由 `team.rpc.translated` 出口统一归一，所以 iteration / review / share_sync 的 handler 不用改）；
#   ③ 每个 DTO 的键名与前端契约逐字相同（这里把键名逐条写死，改名就是红），DTO 不可变（frozen + slots）。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_dto_contract.py -q
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from pam.entry.rpc import Rpc
from pam.group_core import dto
from pam.group_core.dto import (DTOS, DeliverableItemDTO, IterationDetailDTO, IterationItemDTO, MemberSummaryDTO,
                                PageDTO, ProjectDTO, ReviewReportDTO, SessionTranscriptDTO, decode_cursor,
                                encode_cursor, keys_of, normalize_pages, page_dict)
from pam.project import service as project_service
from pam.share_sync import links
from pam.team import store as team_store

REPO = Path(__file__).resolve().parents[3]
GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
RPC_DIR = REPO / "core/src/pam"
RPC_FILES = ("team/rpc.py", "project/rpc.py", "iteration/rpc.py", "review/rpc.py", "share_sync/rpc.py")

# 44 条 group 方法里会回「一批」的**全部七个**（方法名 → 回包里那一层的键）。少一个 / 多一个都要在这里显式改。
# WP-02：projects.acl.list 已下线，从分页清单里删掉。
# 前四个走 `PageDTO`（team / project 的 handler 自己拼），后四个是别的 worker 的 handler 直接写 items+total——
# 它们由 `team.rpc.translated` 出口的 `normalize_pages` 补齐，所以回包形状与 `PageDTO` 一致。
PAGE_METHODS = {
    "projects.page": "projects",
    "projects.members.list": "members",
    "member.list": "members",
    "audit.list": "audit",
    "iterations.list": "iterations",
    "reviews.list": "reviews",
    "shares.list": "shares",
}
# 基线就带 offset/limit 的两个（老端上按它们翻页）：只加不减，这两个键不许消失
LEGACY_KEYS = {"projects.page": {"offset", "limit"}, "iterations.list": {"offset", "limit"}}


class Conn:
    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def modules_on(app) -> None:
    for mid in GROUP_MODULES:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


# ---------------------------------------------------------------- ① PageDTO 的形状


def test_page_dto_shape_is_stable():
    """`PageDTO` 的 JSON 键固定为 items/total/next_cursor；游标能来回、翻到底给 None。"""
    page = PageDTO(items=({"it_id": "it_1"},), total=3, next_cursor="abc")
    assert page.KEYS == ("items", "total", "next_cursor")
    assert list(page.to_dict()) == ["items", "total", "next_cursor"], "键的顺序也钉住（端上按顺序 diff 的那一版）"
    assert page.to_dict() == {"items": [{"it_id": "it_1"}], "total": 3, "next_cursor": "abc"}

    # 切窗口：还有货 → 给游标；到底了 → None；空表也照样三键齐
    first = PageDTO.window(list(range(5)), offset=0, limit=2)
    assert first.to_dict() == {"items": [0, 1], "total": 5, "next_cursor": encode_cursor(2)}
    assert decode_cursor(first.next_cursor) == 2, "游标解回来就是下一页的起始下标"
    last = PageDTO.window(list(range(5)), offset=4, limit=2)
    assert last.to_dict() == {"items": [4], "total": 5, "next_cursor": None}
    assert PageDTO.window([], offset=0, limit=20).to_dict() == {"items": [], "total": 0, "next_cursor": None}

    # 游标不合法 → ValueError（RPC 层转 bad_request，不静默从头开始）：编码对了但前缀不对 / 根本不是 base64
    with pytest.raises(ValueError):
        decode_cursor("Wjo")            # base64 解出 "Z:"，不带 o: 前缀
    with pytest.raises(ValueError):
        decode_cursor("不是游标")

    # page_dict / normalize_pages：只加不改（老的 offset/limit 原样留着）
    raw = {"iterations": {"items": [1, 2], "total": 5, "offset": 0, "limit": 2}}
    normalized = normalize_pages(raw)
    assert normalized["iterations"] == {"items": [1, 2], "total": 5, "offset": 0, "limit": 2,
                                        "next_cursor": encode_cursor(2)}
    assert page_dict({"items": [], "total": 0}) == {"items": [], "total": 0, "next_cursor": None}
    assert dto.is_page({"items": [], "total": 0}) and not dto.is_page({"items": []})
    assert normalize_pages("不是回包") == "不是回包", "非 dict 原样返回（reviews.get 之类）"


# ---------------------------------------------------------------- ② 所有分页接口都走 PageDTO


async def test_every_group_page_method_returns_page_keys(app, tmp_path):
    """44 条 group 方法里六个分页接口逐个真调：回包那一层必须 items/total/next_cursor 齐全。"""
    modules_on(app)
    root = tmp_path / "项目"
    root.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, root, name="分页项目", kind="finance",
                                         owner_member="mem_owner", team_id="tm_local")
    r = rpc(app)
    owner = Conn(host_id="h1")  # 平面 A（本机主人）：管理动作只认它（WP-02）
    q = {"project_id": pid}
    calls = {"projects.page": {}, "projects.members.list": q,
             "member.list": {}, "audit.list": {},
             "iterations.list": q, "reviews.list": q, "shares.list": q}
    assert set(calls) == set(PAGE_METHODS), "分页方法清单变了就同步改这里（别悄悄漏掉一个）"
    for method, params in calls.items():
        out = await r.call(method, params, owner)
        page = out[PAGE_METHODS[method]]
        assert {"items", "total", "next_cursor"} <= set(page), f"{method} 的回包没走 PageDTO：{sorted(page)}"
        assert isinstance(page["items"], list) and isinstance(page["total"], int)
        assert page["next_cursor"] is None or isinstance(page["next_cursor"], str)
        assert LEGACY_KEYS.get(method, set()) <= set(page), f"{method} 的老键不许删（只加不减）：{sorted(page)}"


def test_group_methods_are_all_one_and_forty_five_and_all_page_aware():
    """分母钉住 46（45 + B5 的 iterations.compare + v2 的 member.join）；五个 rpc 模块的每条 Route 都套了 translated（分页归一就在那一层，谁都不能绕过）。"""
    group = {m["name"] for m in json.loads((REPO / "proto/methods.json").read_text(encoding="utf-8"))["methods"]
             if str(m.get("owner") or "").startswith("U26-group-")}
    # 44 → 45：`member.join`（邀请兑换口）；45 → 47：`project.worker_nodes.get` / `project.worker_nodes.set`（0.6.4 本地 Agent Worker 授权）。
    assert len(group) == 47, "group 方法表的条数变了：先确认接口矩阵，再改这里（WP-02 下线三条 + member.join + project.worker_nodes.*）"
    for rel in RPC_FILES:
        src = (RPC_DIR / rel).read_text(encoding="utf-8")
        routes = [line.strip() for line in src.splitlines() if line.strip().startswith("Route(")]
        assert routes, f"{rel} 里没找到 Route 注册"
        bare = [line for line in routes if "translated(" not in line]
        assert bare == [], f"{rel} 有没套 translated 的路由（分页归一 / 错误翻译都会漏）：{bare}"


# ---------------------------------------------------------------- ③ 键名与不可变


CONTRACT = {
    PageDTO: ["items", "total", "next_cursor"],
    MemberSummaryDTO: ["member_id", "display_name", "role", "status", "granted_at"],
    ProjectDTO: ["project_id", "name", "kind", "visibility", "status", "created_at", "updated_at",
                 "members", "deliverables"],
    DeliverableItemDTO: ["path", "it_id", "version", "bytes", "updated_at", "summary"],
    # by_display_name（Review §2.3）+ display_name（访客页已按这个读记录人）：两个并列键，都不许改名
    IterationItemDTO: ["it_id", "version", "parent", "at", "summary", "visibility", "flags", "by",
                       "session_id", "external_actions", "changes", "by_display_name", "display_name"],
    IterationDetailDTO: ["iteration", "checkpoint", "lines"],
    ReviewReportDTO: ["review_id", "project_id", "iteration", "verdict", "score", "profile", "model",
                      "findings", "cost", "limits", "created_at", "finished_at"],
    SessionTranscriptDTO: ["session", "messages"],
}


def test_dto_key_names_are_the_frontend_contract():
    """八个 DTO 一个不少；每个的序列化键名与前端逐字相同（改名 = 红）。"""
    assert set(DTOS) == set(CONTRACT), "Review §2.3 的八个 DTO 都要在"
    for cls, keys in CONTRACT.items():
        assert list(keys_of(cls)) == keys, f"{cls.__name__} 的 KEYS 变了"
        assert list(cls.KEYS) == keys  # KEYS 是 ClassVar，keys_of 与类属性同一份
    # 真实例化一遍：to_dict() 的键序必须与 KEYS 一致（端上按顺序读的那一版）
    built = {
        PageDTO: PageDTO(),
        MemberSummaryDTO: MemberSummaryDTO(member_id="mem_1"),
        ProjectDTO: ProjectDTO(project_id="prj_1"),
        DeliverableItemDTO: DeliverableItemDTO(path="交付物/回复.md"),
        IterationItemDTO: IterationItemDTO(it_id="it_1"),
        IterationDetailDTO: IterationDetailDTO(iteration={}),
        ReviewReportDTO: ReviewReportDTO(review_id="rv_1"),
        SessionTranscriptDTO: SessionTranscriptDTO(session_id="sess_a"),
    }
    for cls, keys in CONTRACT.items():
        got = built[cls].to_dict()
        assert list(got) == keys, f"{cls.__name__}.to_dict() 的键序变了：{list(got)}"
        json.dumps(got, ensure_ascii=False, default=str)  # 一定能序列化（shared_http 的 dumps 同口径）


def test_dtos_are_immutable_and_slotted():
    """frozen + slots：拼完之后谁也不许再改一个键、也不许顺手挂临时属性（回包形状因此是静态的）。"""
    for cls in DTOS:
        assert cls.__dataclass_params__.frozen, f"{cls.__name__} 必须是 frozen"
        assert hasattr(cls, "__slots__"), f"{cls.__name__} 必须是 slots"
    dto_obj = MemberSummaryDTO(member_id="mem_1", display_name="张三")
    with pytest.raises(dataclasses.FrozenInstanceError):
        dto_obj.display_name = "李四"  # type: ignore[misc]
    with pytest.raises((AttributeError, TypeError, dataclasses.FrozenInstanceError)):
        dto_obj.tmp = 1  # type: ignore[attr-defined]   # slots：挂不上临时属性
    assert not hasattr(dto_obj, "__dict__"), "slots：实例上没有 __dict__"


def test_review_report_dto_covers_the_page_and_records_the_gaps():
    """`ReviewReportDTO` 覆盖 `ReviewReport.tsx` 现在读的字段；页面读了但 DTO 没有的，只允许是「另一条线在改」的那些。

    ReviewReport.tsx 由 FIX-06 改，这一版按**它现在的字段需求**定型：
      · 读 `cost.ms`、`status`、`updated_at`、`rules_only`、`appeals`、`scope` 的地方先不放进 DTO；
      · `finished_at` 按 Review §2.3 收进来（reviews 投影表里有这一列，review.json 里没有 → 由调用方补）。
    """
    page = (REPO / "web/src/pages/ReviewReport.tsx").read_text(encoding="utf-8")
    ts = (REPO / "web/src/lib/group.ts").read_text(encoding="utf-8")
    for key in ("review_id", "verdict", "score", "profile", "model", "findings", "cost", "limits", "created_at"):
        assert key in page or key in ts, f"页面上读的 {key} 不在 ReviewReport.tsx / group.ts 里了，先确认契约"
        assert key in ReviewReportDTO.KEYS, f"页面要读 {key}，DTO 里没有"
    report = ReviewReportDTO.from_review(
        {"review_id": "rv_p_it_0001", "project_id": "prj_p", "iteration": "it_0001", "verdict": "suspect",
         "score": 55, "profile": "default_reviewer", "model": {"id": "m_default"},
         "findings": [{"id": "F1", "severity": "major", "claim": "口径没落到文件"}],
         "cost": {"tokens": 1200, "wall_ms": 8000}, "limits": {"timeout": False}, "created_at": "2026-12-11"})
    out = report.to_dict()
    assert out["review_id"] == "rv_p_it_0001" and out["findings"][0]["id"] == "F1"
    assert out["finished_at"] is None, "review.json 里没有 finished_at：调用方不补就是 None，不编时间"
    assert ReviewReportDTO.from_review({"review_id": "rv_1"}, finished_at=99).to_dict()["finished_at"] == 99


async def test_projects_page_cursor_walks_every_project(app, tmp_path):
    """游标是真能翻页的：3 个项目、每页 2 条 → 第一页给游标（解回来就是下一页的 offset）、第二页给 None。

    入参仍是 `limit` / `offset`（`proto/methods.json` 冻着的两个键）：`next_cursor` 是 offset 的不透明写法，
    端上照着回传也行，直接拿 offset 也行——加参数就是改接口契约，那要先改表。
    """
    modules_on(app)
    for i in range(3):
        where = tmp_path / f"项目{i}"
        where.mkdir(parents=True, exist_ok=True)
        project_service.create_project(app.db, where, name=f"项目{i}", kind="mixed",
                                      owner_member="mem_owner", team_id="tm_local")
    r = rpc(app)
    owner = Conn(host_id="h1")  # 平面 A（本机主人）：管理动作只认它（WP-02）
    first = (await r.call("projects.page", {"limit": 2}, owner))["projects"]
    assert first["total"] == 3 and len(first["items"]) == 2
    assert first["next_cursor"] and decode_cursor(first["next_cursor"]) == 2
    second = (await r.call("projects.page", {"limit": 2, "offset": decode_cursor(first["next_cursor"])},
                           owner))["projects"]
    assert len(second["items"]) == 1 and second["next_cursor"] is None
    seen = [p["project_id"] for p in first["items"] + second["items"]]
    assert len(set(seen)) == 3, "两页合起来正好三个项目，不重不漏"
