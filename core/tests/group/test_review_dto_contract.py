"""检视 DTO 契约（FIX-06）：review.json ↔ 检视报告页（web/src/lib/group.ts 的 Review / Finding / Evidence）

测什么（「谁是权威」落成断言）：

1. ``review.json`` 是权威——字段来自 ``review.report.build_review()`` 的**真实产物**，不是手写清单；
   页面接口里声明的每个键，这份产物里都得有（后端删了键 / 前端读了不存在的键，两个方向都红）；
2. 成本是 ``{tokens, wall_ms}``（毫秒），没有 ``ms`` 这个键——页面读 ``cost.ms`` 就是读一个不存在的字段；
3. 每条 finding 的 ``evidence[]`` 带原文片段，落到磁盘再读回来一字不差（页面的「证据引用片段」靠它）；
4. ``root_cause`` 是结构化对象（``checkpoint`` / ``detail`` / ``gate``），不是一句话字符串——
   页面以前把它当字符串拼上屏，会直接把整页渲染炸掉；
5. ``reviews.get`` 的回执实测：``{review, iteration, state, report_md}``，``review`` 与磁盘上的 review.json 逐键相同；
   没检视过 = ``review=null + state="not_reviewed"``（合法回执，页面出空态）；在跑 = ``queued`` / ``running``（页面出「在跑」）；
6. 申诉走 ``reviews.appeal``，理由必填（空理由后端回 bad_request）——所以页面必须收一句理由，不能静默提交空串。

跑：cd core && PYTHONPATH=src ../.venv/bin/python -m pytest tests/group/test_review_dto_contract.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
# 契约扫描器（ops/ci/contract_scan.py）是私有工具，开源仓导出时不带 ops/。整份文件的对账都得先有它，
# 所以在 import 阶段就整模块跳过：文件留着（私有树里照样真跑），导出树里只留一条 skip 说明。
if not (ROOT / "ops" / "ci" / "contract_scan.py").is_file():
    pytest.skip("ops/ci 私有契约扫描器不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops" / "ci"))

import contract_scan as cs  # noqa: E402

from pam.base.rpc_base import RpcError  # noqa: E402
from pam.entry.rpc import Rpc  # noqa: E402
from pam.group_core import response_fields as rf  # noqa: E402
from pam.group_core.schemas.review import FINDING_FIELDS, REVIEW_FIELDS  # noqa: E402
from pam.iteration import ledger  # noqa: E402
from pam.project import service as project_service  # noqa: E402
from pam.review import build_review, write_review_files  # noqa: E402
from pam.team import store as team_store  # noqa: E402

WEB = "web/src/lib/group.ts"


def props(interface: str) -> set[str]:
    """web 接口声明的顶层属性名（与 F1/F2 字段对账同一个解析器）。"""
    return cs.ts_props(ROOT, WEB, interface)


def _finding(fid: str, severity: str, claim: str, **extra) -> dict:
    row = {"id": fid, "axis": "data_provenance", "severity": severity, "claim": claim,
           "evidence": [{"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行",
                         "quote": "1.28 万元/吨", "detail": "底稿里查不到这个单价"}],
           "root_cause": {"checkpoint": "ck_0001", "detail": "首轮未挂载底稿"},
           "fix_suggestion": "把底稿补进上下文后重跑"}
    row.update(extra)
    return row


def _review() -> dict:
    """三档各一条 + 成本 + 创建时间：页面要画的东西都在里面。"""
    return build_review("prj_demo", "it_0001", "default_reviewer", {"id": "m_default", "role": "reviewer"},
                        rule_findings=[_finding("F1", "blocker", "交付物里的单价没有出处"),
                                       _finding("F2", "major", "毛利变动率改过一次口径"),
                                       _finding("F3", "minor", "摘要比上一版长了一倍")],
                        scope={"mounts": ["<project>"], "sessions": ["sess_demo"], "ledger_rows": 3},
                        cost={"tokens": 1200, "wall_ms": 3000},
                        created_at="2026-12-11T22:05:00+08:00")


# ---------------------------------------------------------------- 1 review.json ↔ 页面接口


def test_page_reads_only_keys_review_json_really_has():
    """页面接口的键 ⊆ review.json 真实产物（多读一个就是整页错误态的源头之一）。"""
    review = _review()
    page = props("Review")
    invented = sorted(page - set(review))
    assert not invented, f"页面读了 review.json 没有的键：{invented}（产品没存就按缺失降级，不许兜底猜）"
    assert {"verdict", "findings", "cost", "score", "review_id"} <= page, "结论 / 阻断项 / 成本 / 申诉入口要用的键不能从接口里消失"


def test_review_json_is_a_subset_of_the_frozen_schema_row():
    """冻结行 REVIEW_FIELDS 是上限：build_review 多产的键要先登记（否则前端/文档都跟不上）。"""
    extra = sorted(set(_review()) - set(REVIEW_FIELDS))
    assert not extra, f"review.json 多出冻结行没登记的键：{extra}（见 group_core/schemas/review.py:REVIEW_FIELDS）"


def test_finding_and_evidence_keys_match_the_page():
    review = _review()
    finding = review["findings"][0]
    assert set(finding) == set(FINDING_FIELDS), f"findings[] 的键和冻结行对不上：{sorted(set(finding) ^ set(FINDING_FIELDS))}"
    assert set(finding) <= props("Finding") | set(), "页面 Finding 接口要能接住 findings[] 的每个键"
    missing = sorted(set(finding) - props("Finding"))
    assert not missing, f"页面 Finding 接口少了 findings[] 里真有的键：{missing}"
    for item in finding["evidence"]:
        assert not (set(item) - props("Evidence")), f"页面 Evidence 接口少了 evidence[] 里真有的键：{sorted(set(item) - props('Evidence'))}"


def test_cost_is_tokens_and_wall_ms_never_ms():
    """成本字段名：wall_ms（毫秒）。页面以前读 cost.ms——读不到就永远不显示耗时，这是键级错误。"""
    cost = _review()["cost"]
    assert set(cost) == {"tokens", "wall_ms"}, f"cost 的键变了：{sorted(cost)}"
    assert "ms" not in cost, "cost 里没有 ms 这个键（是 wall_ms）"
    assert props("ReviewCost") == {"tokens", "wall_ms"}, f"页面 ReviewCost 接口声明了 {sorted(props('ReviewCost'))}"


def test_root_cause_is_structured_not_a_string():
    """root_cause 是对象：页面把它当字符串拼上屏会直接炸渲染（整页错误态）。"""
    root = _review()["findings"][0]["root_cause"]
    assert isinstance(root, dict), f"root_cause 应是结构化对象，实际 {type(root).__name__}"
    missing = sorted(set(root) - props("RootCause"))
    assert not missing, f"页面 RootCause 接口少了 root_cause 里真有的键：{missing}"


def test_evidence_quote_survives_the_file_round_trip(tmp_path):
    """证据原文片段落盘再读回：页面显示的就是当时核对的原文。"""
    review = _review()
    json_path, md_path = write_review_files(review, tmp_path / "reviews" / "it_0001")
    on_disk = json.loads(Path(json_path).read_text(encoding="utf-8"))
    quote = on_disk["findings"][0]["evidence"][0]["quote"]
    assert quote == "1.28 万元/吨"
    assert quote in Path(md_path).read_text(encoding="utf-8"), "report.md 与 review.json 必须同源（原文片段也要一致）"
    assert on_disk["verdict"] == "fail" and [f["severity"] for f in on_disk["findings"]] == ["blocker", "major", "minor"]


# ---------------------------------------------------------------- 2 reviews.get 回执实测


class Conn:
    def __init__(self, **who):
        self.who = who or None
        self.public = False


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def _project(app, where: Path) -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name="检视项目", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(where)), [
        {"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v1", "parent": None,
         "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
         "checkpoint": {}, "changes": [], "summary": "第一版", "flags": [], "visibility": "team"}])
    return where, pid


def _project_review_row(app, pid: str, review: dict, it_id: str = "it_0001", state: str = "done") -> None:
    """reviews 投影行（reviews.start 落的那张表）：申诉只认它，不认文件。"""
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO reviews(review_id, project_id, it_id, profile, model, scope_json, verdict,"
                  " score, cost_json, limits_json, state, rules_only, created_at, updated_at, finished_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (review["review_id"], pid, it_id, str(review.get("profile") or "default_reviewer"),
                   json.dumps(review.get("model") or {}, ensure_ascii=False),
                   json.dumps(review.get("scope") or {}, ensure_ascii=False),
                   str(review.get("verdict") or "suspect"), float(review.get("score") or 0),
                   json.dumps(review.get("cost") or {}, ensure_ascii=False), "{}", state, 1, 1.0, 1.0,
                   1.0 if state == "done" else None))


async def test_reviews_get_returns_review_json_as_the_authority(app, tmp_path):
    """回执实测：键 = 契约表；review 与磁盘 review.json 逐键相同；页面接口要的键都在里面。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "项目检视")
    r = _rpc(app)
    review = _review()
    write_review_files(review, root / ".familiar" / "reviews" / "it_0001")
    _project_review_row(app, pid, review)

    got = await r.call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert set(got) == set(rf.READ_RESPONSE_FIELDS["reviews.get"]), (
        f"reviews.get 的回执键变了：{sorted(got)}（契约表 {sorted(rf.READ_RESPONSE_FIELDS['reviews.get'])}）")
    assert got["state"] == "done" and got["iteration"] == "it_0001" and got["report_md"]
    disk = json.loads((root / ".familiar" / "reviews" / "it_0001" / "review.json").read_text(encoding="utf-8"))
    assert got["review"] == disk, "回执里的 review 必须就是 review.json 原文（后端不许改写成另一份形状）"

    missing = sorted(props("Review") - set(got["review"]))
    assert not missing, f"页面 Review 接口要的键，reviews.get 没给：{missing}"
    assert not sorted(props("ReviewEnvelope") - set(got)), (
        f"页面 ReviewEnvelope 接口要的键，reviews.get 没给：{sorted(props('ReviewEnvelope') - set(got))}")
    blocker = next(f for f in got["review"]["findings"] if f["severity"] == "blocker")
    assert blocker["evidence"][0]["quote"], "阻断项必须带证据原文片段"


async def test_reviews_get_says_not_reviewed_and_running_honestly(app, tmp_path):
    """没检视过 = review null + not_reviewed；在跑 = queued / running（不许把「在跑」说成「没检视过」）。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "项目状态")
    r = _rpc(app)
    fresh = await r.call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert fresh["review"] is None and fresh["state"] == "not_reviewed" and fresh["report_md"] == ""

    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO reviews(review_id, project_id, it_id, profile, model, scope_json, verdict,"
                  " score, cost_json, limits_json, state, rules_only, created_at, updated_at, finished_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("rv_running", pid, "it_0002", "default_reviewer", "{}", "{}", "suspect", 0.5, "{}", "{}",
                   "running", 1, 1.0, 1.0, None))
    pending = await r.call("reviews.get", {"project_id": pid, "iteration": "it_0002"})
    assert pending["review"] is None and pending["state"] == "running", "在跑就该说在跑（页面显示「正在检视这一版…」）"


async def test_appeal_needs_a_reason_so_the_page_must_ask_for_one(app, tmp_path):
    """申诉走现有 RPC（reviews.appeal → review_feedback）；空理由后端回 bad_request，页面必须收一句理由。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "项目申诉")
    review = _review()
    write_review_files(review, root / ".familiar" / "reviews" / "it_0001")
    _project_review_row(app, pid, review)
    r = _rpc(app)
    with pytest.raises(RpcError) as bad:
        await r.call("reviews.appeal", {"project_id": pid, "review_id": review["review_id"], "reason": "  "})
    assert bad.value.code == "bad_request"
    ok = await r.call("reviews.appeal", {"project_id": pid, "review_id": review["review_id"],
                                        "finding_id": "F1", "reason": "这条数字在底稿第 3 页有出处"})
    assert set(ok) == set(rf.WRITE_RESPONSE_FIELDS["reviews.appeal"]) and ok["finding_id"] == "F1"
    row = app.db.one("SELECT note, verdict FROM review_feedback WHERE feedback_id=?", (ok["appeal_id"],))
    assert row["verdict"] == "appeal" and "F1" in row["note"]
