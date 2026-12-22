# 续传游标的「0」（r2 S04-F2/F3）：hello 带了当前 epoch 时 last_seq=0 是「连上过、还没收到过事件」，要从 0 之后补推；
# 没带 epoch 的 0 才是新客户端，从现在开始（旧客户端行为不变）。proto/CONTRACT.md「续推」。
import pytest

from test_gateway import WS, client, login  # noqa: F401  client 是夹具


async def hello(client, token, last_seq, epoch=None):
    w = WS(await client.ws_connect("/v1/ws"))
    frame = {"type": "hello", "stream_modes": ["v2"], "access_token": token, "node_id": "mac1", "platform": "macos", "last_seq": last_seq}
    if epoch is not None:
        frame["epoch"] = epoch
    await w.send(frame)
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    return w, ok


def pushed(w):
    return [f["seq"] for f in w.frames if f.get("type") == "event" and isinstance(f.get("seq"), int)]


@pytest.mark.cfg(replay_max=1000)
async def test_resume_from_zero_with_epoch(client, app):
    tok = await login(client, app)
    base = app.bus.last_seq()
    for n in range(3):
        app.bus.emit("feed.updated", {"change": f"x{n}"})
    cur = app.bus.last_seq()
    assert cur - base == 3
    w, ok = await hello(client, tok["access_token"], 0, epoch=app.epoch)
    assert ok["type"] == "hello_ok" and not ok.get("reset")
    await w.until(lambda f: f.get("seq") == cur)
    seqs = pushed(w)
    assert seqs == sorted(set(seqs)) and seqs[0] == 1 and seqs[-1] == cur
    await w.ws.close()


async def test_resume_zero_without_epoch_is_fresh(client, app):
    tok = await login(client, app)
    app.bus.emit("feed.updated", {"change": "old"})
    w, ok = await hello(client, tok["access_token"], 0)
    assert ok["type"] == "hello_ok" and not ok.get("reset")
    app.bus.emit("feed.updated", {"change": "new"})
    f = await w.until(lambda f: f.get("type") == "event")
    assert f["payload"]["change"] == "new"  # 旧事件不补
    await w.ws.close()


@pytest.mark.cfg(replay_max=2)
async def test_resume_zero_with_epoch_too_far_resets(client, app):
    """补推量超过 replay_max 照旧整页重拉（reset=gap），不悄悄只补最后一段。"""
    tok = await login(client, app)
    for n in range(5):
        app.bus.emit("feed.updated", {"change": f"x{n}"})
    w, ok = await hello(client, tok["access_token"], 0, epoch=app.epoch)
    assert ok.get("reset") and ok.get("reset_reason") == "gap"
    await w.ws.close()
