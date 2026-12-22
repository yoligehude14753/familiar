"""检视模型轴真接线（D-04）：解析出来的模型必须**真被调用**，跑不了必须**显式降级**。

缺陷原样：配置里的 provider 被 `review.model_resolver` 解析出来，但 `review/rpc.py` 的
``wired = getattr(provider, "runner", None) is not None`` 恒为假（config 里的 Provider 只有描述、没有 runner），
于是一次模型请求都没发生，结论静默降级成 ``rules_only``——夹具模型 /hits 恒为 0，端上照样显示「已检视」。

本文件锁住四件事：
  ① 假 provider 被打到（hits ≥ 1）且 ``review.json`` 里有模型轴（axes.model.ran=true + 模型带来的结论）；
  ② 没有可用模型 → ``degraded=true`` / ``reason=no_model``（并写进 report.md 抬头，不许静默）；
  ③ provider 回来 500 → ``degraded=true`` / ``reason=provider_error:500``，**不**把 500 抛给客户端；
  ④ 超时 → 任务流里真留一条 ``timeout`` 迁移（``mark_timeout``），结论 degraded / reason=timeout；
另外锁住：检视档自己写了 ``rules_only=true`` 时不调用模型，但这不叫降级（reason=rules_only_profile）。

跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_review_model_axis.py -q
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import bg_tasks

from pam.conf.config import Provider
from pam.entry.rpc import Rpc
from pam.iteration import ledger
from pam.model.llm import LLMError
from pam.project import service as project_service
from pam.project.rpc import project_row
from pam.review import job_store
from pam.team import store as team_store

MODEL = "m_stub"
PROVIDER = "local-stub"

MODEL_REPLY = json.dumps({"findings": [{
    "axis": "data_provenance", "severity": "major",
    "claim": "交付物里的单价没有出处",
    "evidence": [{"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行", "quote": "1.28 万元/吨"}],
    "fix_suggestion": "把底稿里的报价单补进上下文后重跑这一节",
}]}, ensure_ascii=False)


# ---------------------------------------------------------------- 夹具


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def _project(app, where: Path) -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    (where / "交付物").mkdir(exist_ok=True)
    (where / "交付物" / "回复.md").write_text("单价 1.28 万元/吨\n", encoding="utf-8")
    pid = project_service.create_project(app.db, where, name="检视模型轴", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(where)), [
        {"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v1", "parent": None,
         "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
         "checkpoint": {}, "changes": [{"path": "交付物/回复.md", "op": "add", "bytes": 18}],
         "summary": "第一版", "flags": [], "visibility": "team"}])
    return where, pid


def _config_provider(app, *, models=(MODEL,), base_url="http://127.0.0.1:18999/v1") -> None:
    """往 cfg 里加一条普通 ``[[providers]]``（与用户在 config.toml 里写的那条同形：**没有 runner**）。"""
    app.cfg.providers.append(Provider(name=PROVIDER, base_url=base_url, models=list(models)))
    if hasattr(app, "review_providers"):
        delattr(app, "review_providers")  # 注册表按 app 缓存：改了 cfg 就让它重装配一次


def _no_providers(app) -> None:
    """把出口清空（新装 / 全被关掉的样子）：注册表按 cfg 装配，清了就让下一次调用重装配。"""
    app.cfg.providers.clear()
    if hasattr(app, "review_providers"):
        delattr(app, "review_providers")


def _record_chat(app, fake_llm) -> dict:
    """把 FakeLLM.chat 包一层，记下模型轴真正传了什么（FakeLLM 自己不记 model / fallback）。"""
    seen: dict = {}

    async def chat(messages, *, role="chat", model=None, **kw):
        seen.update({"messages": messages, "role": role, "model": model, "fallback": kw.get("fallback"),
                     "timeout_s": kw.get("timeout_s")})
        return await fake_llm.chat(messages, role=role, model=model, **kw)

    app.llm = type("Recorder", (), {"chat": staticmethod(chat), "sources": getattr(app.llm, "sources", None)})()
    return seen


async def _set_model(app, pid: str, model: str = MODEL) -> None:
    """用产品自己的接口选检视模型（项目检视设置）：解析这一层必须真被用上，不然模型轴无从谈起。"""
    await _rpc(app).call("reviews.settings.set", {"project_id": pid, "review_model_id": model})


async def _start(app, pid: str, **extra) -> dict:
    """发起检视并等它跑到底（reviews.start 只把任务交出去，不阻塞等结论），回执里补上从磁盘读回的结论。"""
    out = await _rpc(app).call("reviews.start", {"project_id": pid, **extra})
    await asyncio.gather(*bg_tasks(f"review.job:{out['review_id']}:"), return_exceptions=True)
    review = job_store.read_review(str(project_row(app, pid)["root"]), str(out["review_id"]))
    return {**out, "review": review}


def _jobs(root: Path) -> list[dict]:
    rows, _bad = job_store.read_jobs(str(root))
    return rows


# ---------------------------------------------------------------- ① 真被打到


async def test_model_axis_really_calls_the_provider(app, fake_llm, tmp_path: Path) -> None:
    """配了检视模型 → 假 provider 的 hit 数 ≥ 1，结论里带模型轴（不再静默 rules_only）。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "真调用")
    _config_provider(app)
    await _set_model(app, pid)
    fake_llm.push(MODEL_REPLY)
    seen = _record_chat(app, fake_llm)

    out = await _start(app, pid)
    review = out["review"]

    assert len(fake_llm.calls) == 1, f"模型轴没真发请求（hits={len(fake_llm.calls)}）—— 这就是 D-04"
    # 点名解析出来的模型、不换来源（换来源 = 可能绕过云端门禁）
    assert seen["model"] == MODEL and seen["fallback"] is False and seen["role"] == "tasks"
    assert seen["timeout_s"] == 120.0, "超时预算要交给客户端（缺省 120s，与检视档缺省一致）"
    system = next(m for m in seen["messages"] if m.get("role") == "system")
    assert "只读检视" in system["content"], system["content"][:80]
    user = next(m for m in seen["messages"] if m.get("role") == "user")
    assert "交付物/回复.md" in user["content"], "证据（交付物清单 / 正文）要进 user 消息，不进系统提示"

    assert review["axes"]["model"]["ran"] is True
    assert review["axes"]["model"]["degraded"] is False
    assert review["axes"]["model"]["findings"] == 1
    assert review["degraded"] is False and review["degraded_reason"] == ""
    assert review["model"]["id"] == MODEL and review["model"]["provider"] == PROVIDER
    # 模型的结论进了 review.json（模型独断的 blocker/major 会被降级，见 CitationSchemaGate）
    assert any("单价没有出处" in str(f.get("claim")) for f in review["findings"])
    # 落盘的那份与回执同源，报告抬头写清「规则轴 + 模型轴」
    on_disk = json.loads((root / ".familiar" / "reviews" / out["review_id"] / "review.json").read_text(encoding="utf-8"))
    assert on_disk["axes"] == review["axes"] and on_disk["degraded"] is False
    md = (root / ".familiar" / "reviews" / out["review_id"] / "report.md").read_text(encoding="utf-8")
    assert "规则轴 + 模型轴" in md and "只有规则轴" not in md
    # 投影表的 rules_only 跟着真实调用走
    row = app.db.one("SELECT rules_only FROM reviews WHERE review_id=?", (out["review_id"],))
    assert int(row["rules_only"]) == 0


# ---------------------------------------------------------------- ② 没有模型


async def test_no_model_degrades_explicitly(app, fake_llm, tmp_path: Path) -> None:
    """一个 provider 都没配 → degraded=true / reason=no_model，报告里明写「本次只有规则轴」。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "没有模型")
    await _set_model(app, pid)  # 模型选了、但一个出口都没有（新装 / 全被关掉的样子）
    _no_providers(app)

    out = await _start(app, pid)
    review = out["review"]
    assert fake_llm.calls == [], "没有可用模型时一次都不许发请求"
    assert review["degraded"] is True and review["degraded_reason"] == "no_model"
    assert review["axes"]["rules"]["ran"] is True
    assert review["axes"]["model"] == {**review["axes"]["model"], "ran": False, "degraded": True, "reason": "no_model"}
    md = (root / ".familiar" / "reviews" / out["review_id"] / "report.md").read_text(encoding="utf-8")
    assert "检视轴：只有规则轴" in md and "没有可用的检视模型" in md
    assert "规则轴 + 模型轴" not in md
    row = app.db.one("SELECT rules_only FROM reviews WHERE review_id=?", (out["review_id"],))
    assert int(row["rules_only"]) == 1, "没调模型时投影表的 rules_only 必须是 1（页面据此能看出来）"


# ---------------------------------------------------------------- ③ provider 500


async def test_provider_error_degrades_and_does_not_fail_the_call(app, fake_llm, tmp_path: Path) -> None:
    """provider 回来 500 → 结论照常落盘（不把 500 抛给客户端），原因写成 provider_error:500。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "模型五百")
    _config_provider(app)
    await _set_model(app, pid)

    async def boom(_messages) -> None:
        raise LLMError("上游 500", 500, "upstream")

    fake_llm.hook = boom
    out = await _start(app, pid)  # 不抛：检视不阻塞交付（D-09），失败只体现在降级里
    review = out["review"]
    assert review["degraded"] is True
    assert review["degraded_reason"] == "provider_error:500", review["degraded_reason"]
    assert review["axes"]["model"]["ran"] is True and review["axes"]["model"]["degraded"] is True
    assert "规则轴 + 模型轴" not in (root / ".familiar" / "reviews" / out["review_id"] / "report.md").read_text(encoding="utf-8")
    # 任务流收在 done（规则轴的结论是有效结论），不是 failed
    assert job_store.state_for_it(str(root), "it_0001")[0] == "done"
    md = (root / ".familiar" / "reviews" / out["review_id"] / "report.md").read_text(encoding="utf-8")
    assert "provider_error:500" in md


# ---------------------------------------------------------------- ④ 超时


async def test_timeout_marks_timeout_in_the_job_stream(app, fake_llm, tmp_path: Path) -> None:
    """模型轴超时：任务流里留一条 timeout 迁移（mark_timeout），结论 degraded / reason=timeout。"""
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "模型超时")
    _config_provider(app)
    await _set_model(app, pid)
    # 检视档的 timeout_s 只收正整数：给 1 秒，假模型卡 3 秒
    await _rpc(app).call("reviews.profile.set", {"name": "slow_check", "timeout_s": 1, "rules_only": False})

    async def hang(_messages) -> None:
        await asyncio.sleep(3)

    fake_llm.hook = hang
    out = await _start(app, pid, profile="slow_check")
    review = out["review"]
    assert review["degraded"] is True and review["degraded_reason"] == "timeout", review["degraded_reason"]
    assert review["limits"]["timeout"] is True

    rows = _jobs(root)
    timeouts = [r for r in rows if r.get("status") == "timeout" and r.get("review_id") == out["review_id"]]
    assert timeouts, f"超时没有进任务流（mark_timeout）：{[r.get('status') for r in rows]}"
    assert timeouts[0]["error"]["code"] == "review_timeout"
    # 状态最终收在 done：规则轴已经跑完，报告要能看见（结论里的 degraded 说明只有规则轴）
    assert job_store.state_for_it(str(root), "it_0001")[0] == "done"


# ---------------------------------------------------------------- 检视档点名只要规则轴


async def test_rules_only_profile_skips_the_model_without_pretending_to_degrade(app, fake_llm, tmp_path: Path) -> None:
    """档里 rules_only=true：不调模型（省成本），但不是「降级」——原因写 rules_only_profile。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "只要规则")
    _config_provider(app)
    await _set_model(app, pid)
    await _rpc(app).call("reviews.profile.set", {"name": "cheap", "rules_only": True})

    out = await _start(app, pid, profile="cheap")
    review = out["review"]
    assert fake_llm.calls == []
    assert review["axes"]["model"]["ran"] is False and review["degraded"] is False
    assert review["degraded_reason"] == "rules_only_profile"


# ---------------------------------------------------------------- ⑤ 空结论（L4 beta.29-2）


async def test_empty_model_findings_is_visible_instead_of_silently_clean(app, fake_llm, tmp_path: Path) -> None:
    """模型跑完、token 花掉、返回空 findings 数组：这一轮没有可执行结论，必须显式可见。

    缺陷原样（真机 + 真模型）：``axes.model = {ran: true, findings: 0, degraded: false, tokens: 1702}``，
    规则轴的 blocker 把结论拉到不通过，而模型这边「花了钱、什么也没说」——用户既看不到结论，也看不到
    「模型没给结论」这件事。空数组在提示词口径下是合法的「没有意见」，但一次有效检视不能由它冒充。
    """
    _on(app, "review", "project", "iteration", "team")
    root, pid = _project(app, tmp_path / "模型没结论")
    _config_provider(app)
    await _set_model(app, pid)
    fake_llm.push(json.dumps({"findings": []}, ensure_ascii=False))

    out = await _start(app, pid)
    review = out["review"]
    axis = review["axes"]["model"]
    assert len(fake_llm.calls) == 1, "模型轴要真发请求（这里是为了标出「答了但没结论」，不是为了省调用）"
    assert axis["ran"] is True and axis["findings"] == 0
    assert axis["degraded"] is True and axis["reason"] == "empty_model_findings", axis
    assert review["degraded"] is True and review["degraded_reason"] == "empty_model_findings"
    # 用量照记：token 花掉了这件事不能被「降级」抹掉
    assert review["cost"]["tokens"] == 15 and axis["tokens"] == 15, "这次调用真的花了 token，必须留在成本里"
    md = (root / ".familiar" / "reviews" / out["review_id"] / "report.md").read_text(encoding="utf-8")
    assert "一条可执行结论都没给出" in md and "空数组" in md, md
    assert "规则轴 + 模型轴" not in md, "0 条模型结论不能写成「规则轴 + 模型轴」"
    assert "只有规则轴" not in md, "模型跑过了，不能写成压根没跑"
    assert "检视轴：规则轴（模型轴跑过，但没有给出可执行结论）" in md, md
    # 投影表：这一轮结论只来自规则轴
    row = app.db.one("SELECT rules_only FROM reviews WHERE review_id=?", (out["review_id"],))
    assert int(row["rules_only"]) == 1
    # 落盘的那份与回执同源
    on_disk = json.loads((root / ".familiar" / "reviews" / out["review_id"] / "review.json").read_text(encoding="utf-8"))
    assert on_disk["axes"]["model"]["reason"] == "empty_model_findings", on_disk["axes"]["model"]
    assert on_disk["degraded_reason"] == "empty_model_findings"


def test_empty_findings_reason_word_is_shared_with_the_report_layer() -> None:
    """报告层只做渲染、不反向 import 调用层：两处原因词必须同值（漂了就会有一边认不出来）。"""
    from pam.review import model_axis, report

    assert report.EMPTY_FINDINGS == model_axis.EMPTY_FINDINGS == "empty_model_findings"


__all__: list[str] = []
