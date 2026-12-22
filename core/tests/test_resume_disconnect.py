# 回复进行中客户端断开再回来（bugs-0.3.9.2 K5 / 核心集乙 B9）：回合不绑在连接上，断开后照常跑到 turn_done，
# 重连带 last_seq 补推断开期间的全部持久事件（不缺不重）；正文只走 stream v2：断开期间的临时帧不补，
# 端上以补推到的 delta.message_done（channel_ends）和历史校准；回合还在跑时按 hello_ok.active_streams 取快照、接着收实时帧，拼起来 = 全文。
import asyncio

import pytest

from pam.store.events import SOUL_STATE
from pam.model.llm import LLMResult
from test_gateway import client, connect, login  # noqa: F401  client 是夹具

FULL = "".join(f"{n}² = {n * n}\n" for n in range(1, 81))  # 同 B9：1 到 80 的平方，约 830 字
CHUNK = 8


def gated_llm(fake_llm, first_chunks: int):
    """流出 first_chunks 块后停在 gate 上，放开后流完剩下的。first_chunks=0：首字之前就停。"""
    gate, waiting = asyncio.Event(), asyncio.Event()

    async def chat(messages, *, role="chat", tools=None, on_text=None, **kw):
        fake_llm.calls.append({"messages": messages, "role": role, "tools": tools})
        parts = [FULL[i:i + CHUNK] for i in range(0, len(FULL), CHUNK)]
        for i, t in enumerate(parts):
            if i == first_chunks:
                waiting.set()
                await gate.wait()
            await on_text(t)
            await asyncio.sleep(0)
        return LLMResult(text=FULL, tool_calls=[], model="fake-model", usage={"prompt_tokens": 10, "completion_tokens": 5})

    fake_llm.chat = chat
    return gate, waiting


def texts(frames, sid):
    """这条连接收到的正文：快照里的前缀 + 之后按偏移接上的 stream.frame。"""
    out = ""
    for f in frames:
        if f.get("session_id") != sid:
            continue
        if f.get("type") == "stream.snapshot" and "text" in f.get("channels", {}):
            out = f["channels"]["text"]["text"]
        elif f.get("type") == "stream.frame" and f["channel"] == "text" and f["start"] == len(out.encode("utf-8")):
            out += f["text"]
    return out


async def subscribe(w, sid):
    """见到助手 message_start 后取快照订阅这条消息（契约：客户端见到开始事件才建立 v2 状态）。"""
    start = await w.until(lambda f: f.get("event") == "delta.message_start" and f["payload"].get("session_id") == sid
                          and f["payload"].get("role") == "assistant")
    mid = start["payload"]["message_id"]
    snap = await w.req("chat.stream.snapshot", {"session_id": sid, "message_id": mid, "request_id": f"r-{mid}"})
    assert snap["ok"], snap
    w.frames.append(snap["result"])
    return mid


def last_seq(frames, hello):
    seqs = [f["seq"] for f in frames if f.get("type") == "event" and isinstance(f.get("seq"), int)]
    return max(seqs) if seqs else hello["seq"]


async def gone(client, n_before: int) -> None:
    """等 Core 这边把断开的连接收完尾（gateway.session 的 finally 跑完）。"""
    for _ in range(200):
        if len(client.gw.conns) < n_before:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Core 没收掉断开的连接")


async def idle(app, sid: str) -> None:
    for _ in range(500):
        if not app.agent.busy(sid):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("回合没跑完")


async def check_resumed(client, app, tok, sid, mid, hello, frames_before):
    """重连带 last_seq：补推到 turn_done(done)，seq 接得上、不重复；终态 channel_ends 与历史都是全文，过期快照按持久终态回 complete。"""
    last = last_seq(frames_before, hello)
    w2, ok2 = await connect(client, tok["access_token"], last_seq=last)
    assert ok2["type"] == "hello_ok" and not ok2.get("reset")
    done = await w2.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid)
    assert done["payload"]["status"] == "done"
    replay = [f["seq"] for f in w2.frames if f.get("type") == "event"]
    assert replay and replay[0] > last and len(replay) == len(set(replay)) and replay == sorted(replay)
    rows = app.db.all("SELECT seq, type FROM events WHERE seq>? AND seq<=? ORDER BY seq", (last, done["seq"]))
    want = [r["seq"] for r in rows if not (r["type"] == SOUL_STATE and r["seq"] <= ok2["soul"]["seq"])]  # hello_ok.soul 已带当前状态，不补推
    assert want == [s for s in replay if s <= done["seq"]]  # 断开期间写的持久事件一条不落
    assert not [f for f in w2.frames if f.get("type") in ("stream.frame", "stream.snapshot")]  # 临时帧不补推
    end = next(f["payload"] for f in w2.frames if f.get("event") == "delta.message_done" and f["payload"]["message_id"] == mid)
    assert end["status"] == "complete" and end["channel_ends"]["text"] == len(FULL.encode("utf-8"))
    snap = (await w2.req("chat.stream.snapshot", {"session_id": sid, "message_id": mid, "request_id": "after"}))["result"]
    assert snap["state"] == "complete" and snap["channels"] == {} and snap["channel_ends"] == end["channel_ends"]
    hist = (await w2.req("chat.history", {"session_id": sid}))["result"]["messages"]
    assert hist[-1]["role"] == "assistant" and hist[-1]["text"].strip() == FULL.strip()
    assert (await w2.req("sessions.get", {"session_id": sid}))["result"].get("status") in (None, "idle")
    await w2.ws.close()


@pytest.mark.parametrize("first_chunks", [1, 0], ids=["after_first_text", "before_first_token"])
async def test_disconnect_early_turn_runs_to_done_and_replays(client, app, fake_llm, first_chunks):
    gate, waiting = gated_llm(fake_llm, first_chunks)
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    sid = (await w.req("chat.stream", {"text": "依次写出 1 到 80 每个整数的平方", "side": True}))["result"]["session_id"]
    await asyncio.wait_for(waiting.wait(), 5)
    mid = await subscribe(w, sid)
    if first_chunks:
        await w.until(lambda f: texts(w.frames, sid) != "")
    before = texts(w.frames, sid)
    assert len(before) < len(FULL) and FULL.startswith(before) and bool(before) == bool(first_chunks)
    n = len(client.gw.conns)
    await w.ws.close()  # 首段正文一到（或首字之前）就断开
    await gone(client, n)
    assert app.agent.busy(sid)  # 断开没有停掉回合
    gate.set()
    await idle(app, sid)
    await check_resumed(client, app, tok, sid, mid, ok, w.frames)


async def test_reconnect_while_turn_still_running_gets_rest_live(client, app, fake_llm):
    gate, waiting = gated_llm(fake_llm, 1)
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    sid = (await w.req("chat.stream", {"text": "依次写出 1 到 80 每个整数的平方", "side": True}))["result"]["session_id"]
    await asyncio.wait_for(waiting.wait(), 5)
    mid = await subscribe(w, sid)
    await w.until(lambda f: texts(w.frames, sid) != "")
    n = len(client.gw.conns)
    await w.ws.close()
    await gone(client, n)
    w2, ok2 = await connect(client, tok["access_token"], last_seq=last_seq(w.frames, ok))
    assert next(s for s in ok2["status"] if s["session_id"] == sid)["activity"] == "working"  # hello_ok 就告诉端这一轮还在跑
    assert [x["message_id"] for x in ok2["active_streams"] if x["session_id"] == sid] == [mid]  # 也告诉端哪条消息还在写
    snap = await w2.req("chat.stream.snapshot", {"session_id": sid, "message_id": mid, "request_id": "back"})
    assert snap["ok"] and snap["result"]["state"] == "streaming"
    w2.frames.append(snap["result"])
    assert FULL.startswith(texts(w2.frames, sid)) and texts(w2.frames, sid)  # 快照给出完整前缀
    gate.set()  # 回来时回合还在跑：剩下的实时推到这条新连接上
    done = await w2.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid)
    assert done["payload"]["status"] == "done"
    seqs = [f["seq"] for f in w2.frames if f.get("type") == "event"]
    assert len(seqs) == len(set(seqs)) and seqs == sorted(seqs)
    assert texts(w2.frames, sid) == FULL
    await w2.ws.close()
