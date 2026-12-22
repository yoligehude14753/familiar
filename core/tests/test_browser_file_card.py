# 云浏览器选文件卡（N11）：Familiar 操作期间网页弹出文件选择框 -> 专家下一步收到 file_chooser=pending（这一步没执行、还没有卡）
# -> 专家调 ask_files（卡上的字全部来自入参）-> 出卡 + 事件 browser.file_chooser -> 用户点卡（browser.set_upload_files）= 一条点击来源的用户输入交主模型
# -> 主模型（桩）调 browser give_files -> 文件以原名填进网页、专家恢复。真实 headless Chromium；模型只用桩，不调真模型。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
from pathlib import Path

import pytest

from pam.chat import user_input
from pam.browser import get_manager
from pam.browser.agent import BrowserWorker
from pam.browser.file_card import accepts, build_card, label_of, norm_files, page
from pam.browser.lease import LeaseError
from pam.browser.rpc import routes as browser_routes
from pam.browser.runtime import BrowserRuntime
from pam.browser.tools import _give_files
from pam.store.db import now
from pam.base.rpc_base import RpcError
from browser_env import skip_unless_live_display
from pam.base.tool_api import ToolContext
from rpc_util import fns

PAGE = """<!doctype html><html><body>
<input id="one" type="file" accept=".txt,image/*">
<input id="many" type="file" multiple>
<input id="pdf" type="file" accept=".pdf">
</body></html>"""
CARD_IN = {"text": "网页要一份报告文件", "options": [{"source": "artifact", "label": "从产物里选"}, {"source": "upload", "label": "从传过的文件里选"},
                                                  {"source": "device", "label": "从这台设备选"}], "cancel_label": "不传"}


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = BrowserRuntime.start
    m.interactive = True
    yield m
    for tid in list(m.entries):
        await m.end_and_release(tid)
    await m.shutdown()


@pytest.fixture
def events(app):
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev))
    return seen


@pytest.fixture
def taken(monkeypatch):
    """收话口桩：记下点卡产生的用户输入（不真开主模型一轮）。"""
    import inspect

    got: list[dict] = []
    real = inspect.signature(user_input.take)

    def fake_take(app, sid, text, **kw):
        real.bind(app, sid, text, **kw)  # 参数得是真 take() 认的：桩吞掉未知参数，steer=False 这种过期参数就在测试里漏过去、线上 bad_request
        got.append({"sid": sid, "text": text, **kw})
        return {"session_id": sid, "message_id": "msg_stub"}

    monkeypatch.setattr(user_input, "take", fake_take)
    return got


def upload(app, fid: str, name: str, body: bytes, session_id: str | None = None) -> str:
    rel = f"uploads/2026-11-06/{fid}-{name}"
    p = app.ws.path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (fid, session_id, name, "text/plain" if name.endswith(".txt") else "application/pdf", len(body), rel, now()))
    return fid


async def agent_page(mgr):
    """Familiar 在操作（用户没接管）的一个窗口：lease_new 开出来，再改成 Familiar 的任务。"""
    skip_unless_live_display()  # lease_new 要真起浏览器：虚拟显示栈不全的机器（Linux 缺 x11vnc）在这里按环境跳过
    rec = await mgr.lease_new()
    tid = rec["browser_task_id"]
    e = mgr.entries[tid]
    e.task.owner_kind = "agent"
    e.task.set_status("running")
    await e.runtime.page(None).set_content(PAGE)
    return tid, e


async def _wait_for(pred, what: str, timeout: float = 60.0) -> None:
    """等一个条件成立：到点没成立就在这里报，不放过去（headless Chromium 在负载高的机器上，弹出选择框可以慢到好几秒）。"""
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, f"{what}（等了 {timeout:.0f} 秒）"
        await asyncio.sleep(0.02)


async def click_and_wait(e, sel, mgr):
    await e.runtime.page(None).click(sel)
    await _wait_for(lambda: e._agent_fc_event is not None, "选择框没被记下")


def ctx_of(app, tid, taken_call, *, via=None) -> ToolContext:
    """主模型这一轮的上下文：来源字段取自点卡那条用户输入。"""
    e = get_manager(app).entry(tid)
    prep = user_input.prepare(taken_call["text"], via=taken_call["via"], ref=taken_call["ref"])
    return ToolContext(session_id=e.parent_session_id, turn={"input_source": prep.meta[user_input.META_KEY]}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


async def ask(w, a=None):
    return await w.t_browser_ask_files(a or CARD_IN)


# ───────────── 纯函数 ─────────────
def test_build_card_only_model_words():
    assert build_card(CARD_IN) == {"text": "网页要一份报告文件", "options": CARD_IN["options"], "cancel": {"label": "不传"}}
    assert build_card({**CARD_IN, "text": "  "}) is None
    one = build_card({**CARD_IN, "options": [{"source": "artifact", "label": ""}, {"source": "upload", "label": "传过的"}, {"source": "upload", "label": "重复"},
                                             {"source": "weird", "label": "x"}, {"source": "device"}]})
    assert one["options"] == [{"source": "upload", "label": "传过的"}]
    assert build_card({**CARD_IN, "options": [{"source": "device"}]}) is None
    assert "cancel" not in build_card({**CARD_IN, "cancel_label": ""})
    assert label_of(build_card(CARD_IN), "device") == "从这台设备选" and label_of(build_card(CARD_IN), None) == "不传"
    assert label_of(build_card(CARD_IN), "nope") is None


def test_accepts_and_page():
    assert accepts("", "a.bin", "x/y") and accepts(".pdf", "A.PDF", "application/pdf") and not accepts(".pdf", "a.txt", "text/plain")
    assert accepts("image/*", "a.png", "image/png") and not accepts("image/*", "a.pdf", "application/pdf")
    assert accepts(".txt, image/*", "a.txt", "text/plain") and accepts("application/pdf", "a", "application/pdf")
    items = [{"i": i} for i in range(7)]
    seen, cur = [], None
    while True:
        rows, cur = page(items, 3, cur)
        seen += rows
        if cur is None:
            break
    assert seen == items
    with pytest.raises(ValueError):
        page(items, "x", None)
    with pytest.raises(ValueError):
        norm_files([{"kind": "upload"}])
    assert norm_files([{"kind": "artifact", "artifact_id": " a ", "x": 1}]) == [{"kind": "artifact", "artifact_id": "a"}]


def test_no_fixed_words_in_source():
    src = Path(__file__).resolve().parents[1] / "src" / "pam"
    blob = "".join(p.read_text(encoding="utf-8") for p in src.rglob("*.py"))
    assert "网页要你选文件上传" not in blob and "the page wants a file to upload" not in blob


# ───────────── 专家这一侧：pending -> ask_files -> 出卡 ─────────────
async def test_pending_then_ask_files_card(app, mgr, events):
    tid, e = await agent_page(mgr)
    w = BrowserWorker(mgr, e)
    await click_and_wait(e, "#one", mgr)
    assert mgr.record(e)["file_chooser"] is None and not [x for x in events if x["event"] == "browser.file_chooser"]  # 还没出卡
    out = await w.exec("browser.tabs", {"kind": "list"})
    assert out["file_chooser"] == "pending" and out["multiple"] is False and out["accept"] == ".txt,image/*"
    assert e._agent_fc_event is not None and mgr.record(e)["file_chooser"] is None  # 这一步没执行，仍没有卡
    assert e.task.status == "running"

    t = asyncio.ensure_future(ask(w))
    for _ in range(100):
        if e.file_chooser:
            break
        await asyncio.sleep(0.05)
    card = {"text": CARD_IN["text"], "options": CARD_IN["options"], "cancel": {"label": "不传"}}
    assert e.file_chooser == {"agent_initiated": True, "multiple": False, "accept": ".txt,image/*", "card": card}
    assert mgr.record(e)["file_chooser"] == e.file_chooser and e.task.status == "needs_user"
    ev = [x for x in events if x["event"] == "browser.file_chooser"]
    assert len(ev) == 1 and ev[0]["payload"] == {"session_id": e.parent_session_id, "browser_task_id": tid, "multiple": False, "accept": ".txt,image/*", "card": card}
    assert "text" not in ev[0]["payload"]
    assert e.task.steps[-1]["title"] == CARD_IN["text"]
    await mgr.stop(tid)  # 任务被停：卡收起，专家那边的等待放行
    assert (await t)["outcome"] == "cancelled" and e.file_chooser is None and mgr.record(e)["file_chooser"] is None


async def test_ask_files_bad_arguments_no_card(app, mgr, events):
    tid, e = await agent_page(mgr)
    w = BrowserWorker(mgr, e)
    await click_and_wait(e, "#one", mgr)
    await w.exec("browser.tabs", {"kind": "list"})
    for bad in ({**CARD_IN, "text": ""}, {**CARD_IN, "options": [{"source": "artifact", "label": ""}]}, {**CARD_IN, "options": []}):
        out = await ask(w, bad)
        assert out["error"] == "bad_arguments"
    assert e.file_chooser is None and not [x for x in events if x["event"] == "browser.file_chooser"] and mgr.record(e)["file_chooser"] is None


async def test_agent_skips_ask_files_cancels_chooser(app, mgr):
    tid, e = await agent_page(mgr)
    w = BrowserWorker(mgr, e)
    await click_and_wait(e, "#one", mgr)
    assert (await w.exec("browser.tabs", {"kind": "list"}))["file_chooser"] == "pending"
    out = await w.exec("browser.tabs", {"kind": "list"})  # 专家没调 ask_files 去做别的：选择框按取消，这一步照做
    assert "file_chooser" not in out and e._agent_fc_event is None and e.runtime.file_chooser is None


async def test_unattended_chooser_dropped(app, mgr, events):
    tid, e = await agent_page(mgr)
    e.unattended = True  # 定时任务 / 主动消息发起、没人在场
    await e.runtime.page(None).click("#one")
    await asyncio.sleep(0.3)
    assert e._agent_fc_event is None and e.runtime.file_chooser is None and mgr.record(e)["file_chooser"] is None
    assert not [x for x in events if x["event"] == "browser.file_chooser"]


# ───────────── 点卡 -> 主模型 -> 填文件 ─────────────
async def waiting_card(app, mgr, sel="#one"):
    tid, e = await agent_page(mgr)
    w = BrowserWorker(mgr, e)
    await click_and_wait(e, sel, mgr)
    await w.exec("browser.tabs", {"kind": "list"})
    t = asyncio.ensure_future(ask(w))
    await _wait_for(lambda: e.file_chooser, "ask_files 没把卡出出来")  # 以前这里等 5 秒就默默往下走，慢机器上后面的断言才红、看不出是这一步没等到
    return tid, e, w, t


# ───────────── 候选文件 ─────────────
async def test_file_candidates(app, mgr):
    call = fns(browser_routes(app))["browser_task.file_candidates"]
    tid, e = await agent_page(mgr)
    with pytest.raises(RpcError) as ei:  # 还没有出卡的选择框
        await call({"browser_task_id": tid, "source": "upload"}, None)
    assert ei.value.code == "no_file_chooser"
    sid = e.parent_session_id
    for i in range(5):
        upload(app, f"upl_{i:012d}", f"r{i}.txt", b"x" * (i + 1), session_id=sid)
    upload(app, "upl_pdf000000000", "a.pdf", b"%PDF", session_id=sid)
    upload(app, "upl_other0000000", "o.txt", b"o", session_id="sess_other")  # 别的会话的不列
    upload(app, "upl_draft0000000", "d.txt", b"d", session_id=None)  # 还没发出去的草稿附件不列
    aid = app.artifacts.create("报告", "内容", kind="markdown", session_id=sid)["artifact_id"]
    await mgr.stop(tid)

    tid, e, w, t = await waiting_card(app, mgr, "#many")  # accept 为空：不过滤
    got, cur = [], None
    for _ in range(10):
        r = await call({"browser_task_id": tid, "source": "upload", "limit": 2, **({"cursor": cur} if cur else {})}, None)
        got += r["items"]
        cur = r["next_cursor"]
        if not cur:
            break
    ids = [i["id"] for i in got]
    assert len(ids) == 6 == len(set(ids)) and {i["kind"] for i in got} == {"upload"} and "upl_other0000000" not in ids and "upl_draft0000000" not in ids
    assert set(got[0]) == {"kind", "id", "name", "size", "mime", "updated_ms"}
    arts = (await call({"browser_task_id": tid, "source": "artifact"}, None))["items"]
    assert aid in [a["id"] for a in arts] and {a["kind"] for a in arts} == {"artifact"}
    with pytest.raises(RpcError) as ei:
        await call({"browser_task_id": tid, "source": "device"}, None)
    assert ei.value.code == "bad_request"
    await mgr.stop(tid)
    await t

    tid, e, w, t = await waiting_card(app, mgr, "#pdf")  # accept=.pdf：只剩 pdf，产物（.md）被滤掉
    assert [i["id"] for i in (await call({"browser_task_id": tid, "source": "upload"}, None))["items"]] == ["upl_pdf000000000"]
    assert (await call({"browser_task_id": tid, "source": "artifact"}, None))["items"] == []
    await mgr.stop(tid)
    await t


async def test_click_goes_through_main_model_and_fills(app, mgr, taken, monkeypatch):
    tid, e, w, t = await waiting_card(app, mgr)
    fid = upload(app, "upl_aaaaaaaaaaaa", "a.txt", b"hello", session_id=e.parent_session_id)
    filled = []
    real = e.runtime.fill_file_chooser

    async def spy(paths):
        filled.append(paths)
        return await real(paths)

    monkeypatch.setattr(e.runtime, "fill_file_chooser", spy)
    call = fns(browser_routes(app))["browser.set_upload_files"]
    ack = await call({"browser_task_id": tid, "files": [{"kind": "upload", "file_id": fid}], "source": "device"}, None)
    assert ack["task_id"] == tid and ack["message_id"] == "msg_stub"
    # 忙时怎么处理不再硬编码成排队：这一处不传 busy_mode，取同一套设置 reply.busy_send
    assert len(taken) == 1 and taken[0]["via"] == user_input.CLICK and taken[0]["text"] == "从这台设备选" and "busy_mode" not in taken[0]
    assert taken[0]["ref"] == {"browser_task": tid, "files": [{"kind": "upload", "file_id": fid}]} and taken[0]["sid"] == e.parent_session_id
    assert filled == [] and e.file_chooser is not None and not t.done()  # 接口自己不填文件，也不收卡：要等主模型

    # 主模型（桩）这一轮：模型另填的值不算，以点击带的 ref 为准
    ctx = ctx_of(app, tid, taken[0])
    out = await _give_files(app, ctx, {"task_id": "browser-task:other", "files": []})
    assert out == {"task_id": tid, "outcome": "uploaded", "count": 1}
    assert (await t)["outcome"] == "uploaded"
    got = await e.runtime.page(None).evaluate("async () => { const f = document.getElementById('one').files[0]; return [f.name, await f.text()] }")
    assert got == ["a.txt", "hello"]  # 网页收到原文件名，不带 file_id 前缀
    assert e.file_chooser is None and mgr.record(e)["file_chooser"] is None and e.task.status == "running" and e.granted


async def test_typed_path_uses_model_args_and_guards(app, mgr, taken):
    tid, e, w, t = await waiting_card(app, mgr)
    fid = upload(app, "upl_bbbbbbbbbbbb", "b.txt", b"x", session_id=e.parent_session_id)
    typed = ToolContext(session_id=e.parent_session_id, turn={"input_source": user_input.source(user_input.TYPED)}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # 用户说「用那份」：没有 ref
    out = await _give_files(app, typed, {"task_id": tid, "files": [{"kind": "upload", "file_id": fid}]})
    assert out["outcome"] == "uploaded" and (await t)["outcome"] == "uploaded"
    tid, e, w, t = await waiting_card(app, mgr)
    outside = ToolContext(session_id=e.parent_session_id, turn={"input_source": user_input.source(user_input.TYPED, tainted=True)}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # 外部内容借不到用户的章
    assert "error" in await _give_files(app, outside, {"task_id": tid, "files": []})
    other = ToolContext(session_id="sess_other", turn={"input_source": user_input.source(user_input.TYPED)}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # 别的会话开的窗口
    assert "error" in await _give_files(app, other, {"task_id": tid, "files": []})
    assert not t.done()
    await mgr.stop(tid)
    await t


async def test_errors_and_timeout(app, mgr, taken, monkeypatch):
    call = fns(browser_routes(app))["browser.set_upload_files"]
    tid, e, w, t = await waiting_card(app, mgr)  # 单文件框
    a, b = upload(app, "upl_cccccccccccc", "a.txt", b"1"), upload(app, "upl_dddddddddddd", "b.txt", b"2")
    two = [{"kind": "upload", "file_id": a}, {"kind": "upload", "file_id": b}]
    for files, src, code in ((two, "device", "single_file"), ([{"kind": "upload", "file_id": "upl_nope00000000"}], "device", "not_found"),
                             ([{"kind": "artifact", "artifact_id": "art_nope"}], "artifact", "not_found"), ([{"kind": "upload"}], "device", "bad_request"),
                             ([{"kind": "upload", "file_id": a}], "weird", "bad_request")):
        with pytest.raises(RpcError) as ei:
            await call({"browser_task_id": tid, "files": files, "source": src}, None)
        assert ei.value.code == code, (files, src)
    assert taken == []  # 校验不过不打扰主模型
    with pytest.raises(LeaseError) as ei:  # 越出工作区
        up = app.db.one("SELECT path FROM uploads WHERE file_id=?", (a,))
        with app.db.write() as c:
            c.execute("UPDATE uploads SET path=? WHERE file_id=?", ("../../etc/hosts", a))
        mgr._file_pairs(e, [{"kind": "upload", "file_id": a}])
    assert ei.value.code == "not_granted"
    with app.db.write() as c:
        c.execute("UPDATE uploads SET path=? WHERE file_id=?", (up["path"], a))
    with pytest.raises((RpcError, KeyError)):  # 没有这个窗口
        await call({"browser_task_id": "browser-task:nope", "files": []}, None)

    await mgr.stop(tid)
    await t
    monkeypatch.setattr("pam.browser.manager.file_chooser_wait_s", lambda: 0.2)  # 等到点：超时，选择框作废、卡收起
    tid, e, w, t = await waiting_card(app, mgr)
    out = await t
    assert out["outcome"] == "timed_out" and e.file_chooser is None and mgr.record(e)["file_chooser"] is None and e.runtime.file_chooser is None
    with pytest.raises(RpcError) as ei:
        await call({"browser_task_id": tid, "files": []}, None)
    assert ei.value.code == "no_file_chooser"


async def test_windows_tool_lists_waiting_card(app, mgr):
    from pam.browser.tools import _windows

    tid, e, w, t = await waiting_card(app, mgr)
    out = await _windows(app, ToolContext(session_id=e.parent_session_id, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {})
    mine = [x for x in out["windows"] if x["task_id"] == tid][0]
    assert mine["file_chooser"]["card"]["text"] == CARD_IN["text"] and mine["file_chooser"]["multiple"] is False
    await mgr.stop(tid)
    await t
