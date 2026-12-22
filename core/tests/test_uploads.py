# 用户附件（chat-composer §3）：续传会话上传与 413、GET /v1/files 取回与 Range、chat.stream items 校验、
# history 带 attachments、用户消息的 message_start、模型输入的说明行与图片块、uploads/ 不登记成产物、斜杠命令文案不露 id。
import io
import json

import aiohttp

import pam.ingest.uploads as up
from conftest import chat_rows
from pam.ingest import recognition
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000") + b"\x00" * 20


class _Resp:
    """续传会话的结果包成 {files:[…]}，调用方和旧整传的返回同形（status / json()）。"""

    def __init__(self, status, body):
        self.status, self._body = status, body

    async def json(self):
        return self._body


async def upload(client, tok, *files, sid=None):  # noqa: F811
    """每个文件一个续传会话（POST /v1/uploads → PUT …?offset=）；任何一步不是 200 就原样返回那一步的状态。"""
    h, out = {"Authorization": f"Bearer {tok}"}, []
    for name, data, _ctype in files:
        r = await client.post("/v1/uploads", json={"name": name, "size": len(data), "session_id": sid}, headers=h)
        if r.status != 200:
            return _Resp(r.status, await r.json())
        begin = await r.json()
        r = await client.put(f"/v1/uploads/{begin['upload_id']}?offset=0", data=data, headers=h)
        if r.status != 200:
            return _Resp(r.status, await r.json())
        out.append((await r.json())["file"])
    return _Resp(200, {"files": out})


async def test_upload_stream_history_and_model_input(client, app, fake_llm, monkeypatch):  # noqa: F811
    real_policy = recognition.pol
    monkeypatch.setattr(recognition, "pol", lambda key, default: 0.2 if key == "wait_s" else real_policy(key, default))  # 测试里的来源没报能看图，图片识别一直排着；回合开头不必等满默认 8 秒，这条用例不测识别
    tok = (await login(client, app))["access_token"]
    body = "第一行\n第二行\n".encode() * 50
    assert (await client.post("/v1/uploads", json={"name": "x", "size": 1})).status == 401
    assert (await client.post("/v1/files", data=aiohttp.FormData([("file", io.BytesIO(b"x"))]), headers={"Authorization": f"Bearer {tok}"})).status in (404, 405)  # 整传口已删
    r = await upload(client, tok, ("报价/单.txt", body, "text/plain"), ("图.png", PNG, "image/png"))
    assert r.status == 200
    files = (await r.json())["files"]
    doc, img = files
    assert doc["name"] == "报价_单.txt" and doc["kind"] == "file" and doc["size"] == len(body) and doc["file_id"].startswith("upl_")
    assert img["kind"] == "image" and img["url"] == f"/v1/files/{img['file_id']}" and "path" not in img
    assert (img["width"], img["height"]) == (1, 1) and "width" not in doc  # media-images M3：图片附件带宽高
    # 取回：鉴权、中文文件名、Range、inline
    assert (await client.get(doc["url"])).status == 401
    g = await client.get(doc["url"] + f"?access_token={tok}", headers={"Range": "bytes=3-8"})
    assert g.status == 206 and await g.read() == body[3:9]
    g = await client.get(img["url"] + "?inline=1", headers={"Authorization": f"Bearer {tok}"})
    assert g.headers["Content-Type"] == "image/png" and g.headers["Content-Disposition"].startswith("inline;") and await g.read() == PNG
    assert (await client.get("/v1/files/upl_nope", headers={"Authorization": f"Bearer {tok}"})).status == 404
    # 413：声明的大小超限，不建会话
    monkeypatch.setattr(up, "MAX_RESUMABLE_BYTES", 1000)
    r = await upload(client, tok, ("大.bin", b"0" * 5000, "application/octet-stream"))
    assert r.status == 413 and (await r.json())["error"]["code"] == "too_large"
    assert not list(app.ws.path("uploads").rglob("*.part"))

    w, _ = await connect(client, tok)
    assert (await w.req("chat.stream", {"items": []}))["error"]["code"] == "bad_request"
    assert (await w.req("chat.stream", {"items": [{"type": "file", "file_id": "upl_nope"}]}))["error"]["code"] == "not_found"
    many = [{"type": "file", "file_id": doc["file_id"]}] * 11
    assert (await w.req("chat.stream", {"items": many}))["error"]["code"] == "bad_request"

    # 只发附件、不写文字；回复进行中模型写了文件，uploads/ 不被当成产物
    fake_llm.push("看到了，报价单两行。")
    r = await w.req("chat.stream", {"items": [{"type": "file", "file_id": doc["file_id"]}, {"type": "file", "file_id": img["file_id"]}]})
    assert r["ok"] and r["result"]["message_id"]
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    # CC-39：用户消息也推一条 message_start（其他端不刷新就能看到），id 同 ack，附件同 chat.history
    us = [x["payload"] for x in w.frames if x.get("event") == "delta.message_start" and x["payload"].get("role") == "user"]
    assert len(us) == 1 and us[0]["message_id"] == r["result"]["message_id"] and us[0]["text"] == ""
    assert [a["name"] for a in us[0]["attachments"]] == ["报价_单.txt", "图.png"] and "path" not in us[0]["attachments"][0]
    assert us[0]["attachments"][1]["width"] == 1
    msgs = [m for m in fake_llm.calls if m["role"] == "chat"][-1]["messages"]
    user = msgs[-1]
    assert isinstance(user["content"], list) and user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    text = user["content"][0]["text"]
    assert "[附件] 报价_单.txt（TXT，" in text and "路径 uploads/" in text and "[附件] 图.png（PNG，" in text
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0

    # 文字 + 附件；更早那条带图消息只留说明行
    fake_llm.push("好的。")
    r = await w.req("chat.stream", {"items": [{"type": "text", "text": "再看看这个"}, {"type": "file", "file_id": doc["file_id"]}]})
    await w.until(lambda f: len([x for x in w.frames if x.get("event") == "delta.turn_done"]) >= 2)
    msgs = [m for m in fake_llm.calls if m["role"] == "chat"][-1]["messages"]
    users = [m for m in chat_rows(msgs) if m["role"] == "user"]
    assert isinstance(users[-2]["content"], list)  # 最近一条带图的仍是上一条
    assert users[-1]["content"].split("\n", 1)[1].startswith("再看看这个\n[附件] 报价_单.txt")  # 第一行是给模型看的 [u……] 标签（B:react-core RC-QUOTE-5）
    # 图片文件没了：如实标注，不送图
    app.ws.path(app.uploads.get(img["file_id"])["path"]).unlink()
    blocks = app.agent.prompt.to_openai(app.session_store.history("main"), app.uploads, "zh")
    assert [m for m in blocks if m["role"] == "user"][-2]["content"].endswith("（图片没能给你看，只有路径）")

    h = (await w.req("chat.history", {}))["result"]["messages"]
    u = [m for m in h if m["role"] == "user"]
    assert u[0]["text"] == "" and [a["name"] for a in u[0]["attachments"]] == ["报价_单.txt", "图.png"]
    assert "width" not in u[0]["attachments"][1]  # 文件没了读不出宽高就不带
    assert "path" not in u[0]["attachments"][0] and u[1]["text"] == "再看看这个"
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (u[0]["message_id"],))
    assert json.loads(row["meta"])["attachments"][0]["path"].startswith("uploads/")

    # 旁聊只发附件：标题取第一个附件名
    fake_llm.push("收到。")
    r = await w.req("chat.stream", {"side": True, "items": [{"type": "file", "file_id": doc["file_id"]}]})
    assert app.session_store.session(r["result"]["session_id"])["title"] == "报价_单.txt"


async def test_slash_texts_hide_internals(app, fake_llm):
    fake_llm.push("hi")
    await app.agent.run_turn("hello", session_id="main")
    for cmd in ("/status", "/usage", "/subagents", "/latest", "/history", "/activity", "/stop", "/compact"):
        t = (await app.agent.run_turn(cmd, session_id="main"))["text"]
        assert t and "main" not in t and "fake-model" not in t and "{" not in t and "delta." not in t, (cmd, t)
    assert (await app.agent.run_turn("/history", session_id="main"))["text"] in ("hi", "还没有回复")
    assert (await app.agent.run_turn("/stop", session_id="main"))["text"] == "现在没有在回复"
