# Wave 3 T4：统一 PrivacyScope（递归清洗、单一模型输入边界、comm 单一投递边界）+ ForgetReport.error 否定 verified_clean。
from __future__ import annotations

import asyncio
import json
import types

import pytest

from pam import comm as cm
from pam.mem import privacy_scope
from pam.mem.privacy_scope import PrivacyScope, PrivacyScopeUnavailable

TERM = "秘密档案"
CLEAN = "今天天气很好。"


# ---------------------------------------------------------------- PrivacyScope 单元
def test_privacy_scope_scrubs_all_nested_entity_strings_without_mutating():
    scope = PrivacyScope((), (TERM,), ())
    raw = {
        "text": f"{CLEAN}{TERM}在这里。",
        "entities": [
            {"type": "note", "value": "干净的值", "detail": {"nested": [TERM, CLEAN]}, "meta": f"前缀 {TERM} 后缀"},
            {"type": "file", "path": f"/tmp/{TERM}/a.py", "label": "干净"},
        ],
        "raw_ref": "policy://x",
    }
    out = scope.sanitize_observation(raw)
    assert out is not None and out is not raw
    assert out["text"] == CLEAN  # 命中句整句剔除
    assert TERM not in json.dumps(out, ensure_ascii=False)
    # 嵌套 dict/list 里的每个字符串都清过；原对象不变
    assert out["entities"][0]["detail"]["nested"] == ["", CLEAN]
    assert TERM in raw["text"] and TERM in raw["entities"][1]["path"]  # 不改原对象


def test_privacy_scope_helpers_share_one_implementation_and_fail_closed(app):
    scope = PrivacyScope((), (TERM,), ())
    assert scope.sanitize_text(f"{CLEAN}{TERM}。") == CLEAN
    assert scope.scrub_value({"a": [f"{TERM}。", "ok"], "n": 3}) == {"a": ["", "ok"], "n": 3}
    msgs = [{"role": "user", "content": f"{CLEAN}\n{TERM}行。"},
            {"role": "user", "content": [{"type": "text", "text": f"图{TERM}说明"}, {"type": "image_url", "alt": TERM}]}]
    scrubbed = scope.scrub_messages(msgs)
    assert scrubbed[0]["content"] == CLEAN
    assert TERM not in json.dumps(scrubbed, ensure_ascii=False)
    assert TERM in json.dumps(msgs, ensure_ascii=False)  # 原消息不改
    # 策略读坏 fail closed
    (app.cfg.data_dir / "blocked_folders.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(PrivacyScopeUnavailable):
        privacy_scope.load(app)


# ---------------------------------------------------------------- comm 单一投递边界
def _comm_on(app):
    app.modules.set("session_comm", True)


def test_comm_deliver_rejects_fully_scrubbed_and_stores_scrubbed(app, monkeypatch):
    _comm_on(app)
    app.forget.block([TERM])
    side = app.session_store.new_session("side", title="查资料")
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)  # 不真开轮，留在队列里看落库正文
    with pytest.raises(cm.CommError) as e:
        app.comm.deliver("main", side, f"{TERM}的全部内容。")
    assert e.value.code == "bad_request" and str(e.value) == "内容命中已遗忘或屏蔽规则"
    assert app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries")["n"] == 0  # 没入队
    r = app.comm.deliver("main", side, f"{CLEAN}{TERM}那一句。")
    assert r["status"] == "queued"
    row = app.db.one("SELECT text FROM comm_deliveries WHERE delivery_id=?", (r["delivery_id"],))
    assert row["text"] == CLEAN and TERM not in row["text"]


async def test_comm_pump_rescrubs_and_marks_forgotten(app, monkeypatch):
    _comm_on(app)
    side = app.session_store.new_session("side", title="查资料")
    app.forget.block([TERM])
    # 绕过 deliver 直接塞一条旧排队行（模拟规则后改 / 升级前的行）
    info = {"delivery_id": "dlv_old", "from_session": "main", "from_title": "主聊", "from_address": "main", "hop": 1}
    app.comm._enqueue("dlv_old", "c_old", "main", side, f"{CLEAN}{TERM}。", info, 1, "comm", False)
    submitted = []

    async def fake_submit(text, **kw):
        submitted.append(text)
        return "msg_ok"

    monkeypatch.setattr(app.agent, "busy", lambda sid: False)
    monkeypatch.setattr(app.agent.queue, "submit", fake_submit)
    did = app.comm.pump(side)
    assert did == "dlv_old"
    await asyncio.sleep(0)  # 让 ensure_future 的任务跑到 fake_submit
    row = app.db.one("SELECT status, text FROM comm_deliveries WHERE delivery_id='dlv_old'")
    assert row["status"] == "delivered" and row["text"] == CLEAN and submitted == [CLEAN]

    # 全被清掉的排队行：标 failed(forgotten)，不入回合
    app.comm._enqueue("dlv_bad", "c_bad", "main", side, f"{TERM}。", info, 1, "comm", False)
    assert app.comm.pump(side) is None
    row = app.db.one("SELECT status, error, text FROM comm_deliveries WHERE delivery_id='dlv_bad'")
    assert row["status"] == "failed" and row["error"] == "forgotten" and row["text"] == ""
    with pytest.raises(cm.CommError) as e:
        app.comm.result(dict(row | {"delivery_id": "dlv_bad", "message_id": None}))
    assert e.value.code == "forgotten"


def test_comm_model_rows_scrubs_comm_and_workflow_done(app):
    _comm_on(app)
    app.forget.block([TERM])
    row = {"role": "user", "content": f"{CLEAN}{TERM}那一句。",
           "meta": json.dumps({"origin": "comm", "comm": {"from_title": "来自甲", "from_address": "甲", "from_session": "side"}})}
    wf_row = {"role": "user", "content": f"{TERM}。",
              "meta": json.dumps({"origin": "workflow_done", "comm": {"from_title": "工作流", "from_address": "wf", "from_session": "wf1"}})}
    out = app.comm.model_rows([row, wf_row])
    assert TERM not in json.dumps(out, ensure_ascii=False)
    assert out[0]["content"] == "来自 来自甲（甲）：\n" + CLEAN
    assert row["content"].startswith(CLEAN) and TERM in row["content"]  # 输入行没有被原地改


def test_comm_fail_closed_when_policy_unreadable(app, monkeypatch):
    _comm_on(app)
    side = app.session_store.new_session("side", title="查资料")
    monkeypatch.setattr(privacy_scope, "load", lambda app: (_ for _ in ()).throw(PrivacyScopeUnavailable("bad")))
    with pytest.raises(PrivacyScopeUnavailable):
        app.comm.deliver("main", side, CLEAN)
    assert app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries")["n"] == 0
    with pytest.raises(PrivacyScopeUnavailable):
        app.comm.model_rows([{"role": "user", "content": CLEAN,
                              "meta": json.dumps({"origin": "comm", "comm": {"from_title": "x"}})}])


# ---------------------------------------------------------------- Workflow.model / diary / last_step 输入边界
async def test_workflow_model_scrubs_task_and_fails_closed(app, monkeypatch):
    from pam.jobs.pipeline import Workflow

    app.forget.block([TERM])
    seen = {}

    async def fake_attempt(step, role, task, *a, **k):
        seen["task"] = task
        return {"ok": True}, [], "fake-model"

    monkeypatch.setattr(Workflow, "_attempt", staticmethod(fake_attempt))
    wf = Workflow(app, "test_privacy", trigger="manual")
    out = await wf._model("step", role="chat", task=f"{CLEAN}{TERM}这一句。", schema={"type": "object"})
    assert out == {"ok": True}
    assert seen["task"] == CLEAN and TERM not in seen["task"]
    monkeypatch.setattr(privacy_scope, "load", lambda app: (_ for _ in ()).throw(PrivacyScopeUnavailable("bad")))
    with pytest.raises(PrivacyScopeUnavailable):
        await wf._model("step", role="chat", task=CLEAN, schema={"type": "object"})


async def test_diary_scrubs_transcript_before_model(app, monkeypatch):
    from pam.mem import diary as diary_mod

    app.forget.block([TERM])
    app.diary.gen.refresh_names()
    seen = {}

    async def fake_chat(llm, cfg, messages, role=None):
        seen["messages"] = messages
        class R:
            text = "今天的日记。"
            from_reasoning = False
        return R()

    monkeypatch.setattr("pam.model.kind_call.chat", fake_chat)
    res = await app.diary.gen.complete([{"role": "user", "content": f"{CLEAN}\n{TERM}那一行。"}])
    assert res == "今天的日记。"
    assert CLEAN in json.dumps(seen["messages"], ensure_ascii=False)
    assert TERM not in json.dumps(seen["messages"], ensure_ascii=False)


async def test_comm_deliver_and_pump_scrub_sender_meta_fields(app, monkeypatch):
    _comm_on(app)
    app.forget.block([TERM])
    side = app.session_store.new_session("side", title=f"关于{TERM}的会话")
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)
    r = app.comm.deliver(side, "main", CLEAN)
    row = app.db.one("SELECT text, meta FROM comm_deliveries WHERE delivery_id=?", (r["delivery_id"],))
    assert row["text"] == CLEAN
    assert TERM not in json.dumps(json.loads(row["meta"]), ensure_ascii=False)
    assert TERM not in json.loads(row["meta"])["comm"]["from_address"]
    with app.db.write() as c:
        c.execute("UPDATE comm_deliveries SET status='delivered' WHERE delivery_id=?", (r["delivery_id"],))

    # 排队之后规则变了：pump 转成回合输入前把正文和 meta 都再洗一遍
    info = {"delivery_id": "dlv_meta", "from_session": "side", "from_title": f"关于{TERM}",
            "from_address": f"about-{TERM}", "hop": 1, "summary": f"{CLEAN}{TERM}。"}
    app.comm._enqueue("dlv_meta", "c_meta", "side", "main", CLEAN, info, 1, "comm", False)
    submitted = []

    async def fake_submit(text, **kw):
        submitted.append((text, kw.get("input_meta")))
        return "msg_meta"

    monkeypatch.setattr(app.agent, "busy", lambda sid: False)
    monkeypatch.setattr(app.agent.queue, "submit", fake_submit)
    assert app.comm.pump("main") == "dlv_meta"
    await asyncio.sleep(0)
    assert submitted and submitted[0][0] == CLEAN
    assert TERM not in json.dumps(submitted[0][1], ensure_ascii=False)
    stored = app.db.one("SELECT meta FROM comm_deliveries WHERE delivery_id='dlv_meta'")
    assert TERM not in stored["meta"]


def test_comm_model_rows_scrubs_any_comm_origin_and_address(app):
    _comm_on(app)
    app.forget.block([TERM])
    comm_row = {"role": "user", "content": f"{CLEAN}{TERM}那一句。",
                "meta": json.dumps({"origin": "comm",
                                    "comm": {"from_title": f"来自{TERM}", "from_address": f"addr-{TERM}",
                                             "from_session": "side", "summary": f"{CLEAN}{TERM}。"}})}
    other_row = {"role": "user", "content": f"{CLEAN}{TERM}那一句。",
                 "meta": json.dumps({"origin": "custom",
                                     "comm": {"from_title": "干净", "from_address": "clean", "from_session": "s2"}})}
    idle_row = {"role": "user", "content": f"{CLEAN}{TERM}那一句。",
                "meta": json.dumps({"origin": "comm_idle",
                                    "comm": {"from_title": f"关于{TERM}", "from_address": f"addr-{TERM}", "idle_of": "d"}})}
    out = app.comm.model_rows([comm_row, other_row, idle_row])
    blob = json.dumps(out, ensure_ascii=False)
    assert TERM not in blob
    assert out[0]["content"].startswith("来自 ") and out[0]["content"].endswith(CLEAN)
    assert out[1]["content"].startswith("来自 ") and out[1]["content"].endswith(CLEAN)
    assert out[2]["content"] == CLEAN and "来自" not in out[2]["content"]


async def test_workflow_model_scrubs_research_tool_results(app, fake_llm, monkeypatch):
    from conftest import finish, tool_call
    from pam.jobs.pipeline import Workflow, obj

    app.forget.block([TERM])
    fake_llm.push(tool_call("memory__search", queries=["x"]), finish(n=1))

    async def execute(call_id, name, args, ctx, mid):
        return {"status": "ok", "content": f"{CLEAN}{TERM}工具结果"}

    monkeypatch.setattr(app.tools, "execute", execute)
    wf = Workflow(app, "privacy_tools")
    result = await wf.model("find", role="chat", task=f"{CLEAN}查一下",
                            schema=obj({"n": {"type": "integer"}}), tools=["memory.search"], max_tool_rounds=2)
    assert result == {"n": 1}
    blob = json.dumps(fake_llm.calls, ensure_ascii=False)
    assert TERM not in blob
    assert any(m["role"] == "tool" and m["content"] == CLEAN for m in fake_llm.calls[-1]["messages"])
    wf.end("ok")


async def test_diary_call_scrubs_unconditionally_fail_closed(monkeypatch):
    from pam.mem.diary import PamDiaryGenerator
    from pam.model import llm_kinds

    gen = object.__new__(PamDiaryGenerator)
    gen.app = types.SimpleNamespace(llm=None)  # 没有 cfg / db：策略读不出来也必须拒绝发请求，不能跳过清洗
    monkeypatch.setattr(llm_kinds, "kind_cfg", lambda app, kind: None)
    with pytest.raises(PrivacyScopeUnavailable):
        await gen.complete([{"role": "user", "content": CLEAN}])
