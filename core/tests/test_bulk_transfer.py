# 大文件直连（M54）：64 MB 分块上传中途断 3 次，每次从 status 的偏移续，sha256 相等；下载用 Range 断 3 次拼回同样的字节；
# 上传进行中（回环限速）聊天首个增量延迟不超过无上传时的 1.5 倍；POST /v1/files 整传口已删。
import asyncio
import hashlib
import os
import time

import aiohttp

from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

MB = 1 << 20
CHUNK = 8 * MB


async def _status(client, h, uid):
    r = await client.get(f"/v1/uploads/{uid}", headers=h)
    assert r.status == 200
    return (await r.json())["offset"]


async def _broken_body(data: bytes, cut: int):
    yield data[:cut]
    await asyncio.sleep(0.05)
    raise ConnectionResetError("模拟掉线")


async def test_upload_resumes_after_three_drops_and_download_range_resumes(client, app):
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    data = os.urandom(64 * MB)
    want = hashlib.sha256(data).hexdigest()
    begun = await (await client.post("/v1/uploads", json={"name": "big.bin", "size": len(data), "sha256": want}, headers=h)).json()
    uid, off, drops, res = begun["upload_id"], 0, 0, None
    while off < len(data):
        piece = data[off:off + CHUNK]
        if drops < 3 and off >= drops * 16 * MB + 8 * MB:  # 第 2、3、4 块的中途各断一次
            drops += 1
            try:
                await client.put(f"/v1/uploads/{uid}?offset={off}", data=_broken_body(piece, len(piece) // 2), headers=h)
            except (aiohttp.ClientError, ConnectionResetError):
                pass
            await asyncio.sleep(0.2)
            off = await _status(client, h, uid)  # 半块不留：偏移还是这一块之前
            continue
        r = await client.put(f"/v1/uploads/{uid}?offset={off}", data=piece, headers=h, )
        assert r.status == 200
        res = await r.json()
        off += len(piece)
    assert drops == 3 and res["sha256"] == want and res["file"]["size"] == len(data)
    url = res["file"]["url"]

    got, breaks = bytearray(), 0
    while len(got) < len(data):
        r = await client.get(url, headers={**h, "Range": f"bytes={len(got)}-"})
        assert r.status == 206
        assert r.headers.get("Accept-Ranges") == "bytes" and int(r.headers["Content-Length"]) == len(data) - len(got)
        quota = 16 * MB if breaks < 3 else len(data)  # 前 3 轮每轮只收 16 MB 就丢掉连接，下一轮从已收到的位置接着要
        while quota > 0 and (part := await r.content.read(min(MB, quota))):
            got.extend(part)
            quota -= len(part)
        if len(got) < len(data):
            breaks += 1
            r.close()
    assert breaks == 3 and hashlib.sha256(bytes(got)).hexdigest() == want


async def test_whole_file_post_removed(client, app):
    tok = (await login(client, app))["access_token"]
    fd = aiohttp.FormData()
    fd.add_field("file", b"x", filename="a.txt")
    r = await client.post("/v1/files", data=fd, headers={"Authorization": f"Bearer {tok}"})
    assert r.status in (404, 405)


async def _slow(data: bytes, rate: int):
    """回环限速：约 rate 字节/秒。"""
    step = rate // 10
    for i in range(0, len(data), step):
        yield data[i:i + step]
        await asyncio.sleep(0.1)


async def test_chat_first_delta_not_starved_by_upload(client, app, fake_llm):
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    w, _ = await connect(client, tok)
    seen_seq = [0]

    async def first_delta() -> float:
        fake_llm.push("你好，收到。")
        t0 = time.monotonic()
        r = await w.req("chat.stream", {"text": "在吗"})
        assert r["ok"]
        # stream v2：见到助手 message_start 后取快照订阅；首字在快照里或之后的第一帧 stream.frame
        start = await w.until(lambda f: f.get("event") == "delta.message_start" and f["payload"].get("role") == "assistant"
                              and f["seq"] > seen_seq[0])
        seen_seq[0] = start["seq"]
        mid = start["payload"]["message_id"]
        snap = await w.req("chat.stream.snapshot", {"session_id": start["payload"]["session_id"], "message_id": mid, "request_id": mid})
        assert snap["ok"], snap
        if not snap["result"]["channels"].get("text") and snap["result"]["state"] == "streaming":
            await w.until(lambda f: f.get("type") == "stream.frame" and f["message_id"] == mid and f["channel"] == "text")
        dt = time.monotonic() - t0
        await w.until(lambda f: f.get("event") == "delta.turn_done" and f["seq"] > seen_seq[0])
        return dt

    base = min([await first_delta() for _ in range(3)])
    size = 3 * MB  # 1 MB/s 限速下约 3 秒
    begun = await (await client.post("/v1/uploads", json={"name": "slow.bin", "size": size}, headers=h)).json()
    up = asyncio.create_task(client.put(f"/v1/uploads/{begun['upload_id']}?offset=0", data=_slow(os.urandom(size), MB), headers=h))
    await asyncio.sleep(0.5)
    busy = await first_delta()
    assert not up.done()  # 测量时上传确实还在进行
    assert busy <= max(base * 1.5, base + 0.3), (base, busy)  # 地板 0.3 s：基线是毫秒级时，纯调度抖动不算饿
    assert (await up).status == 200
    await w.ws.close()


async def test_empty_file_goes_through_session(client, app):
    """0 字节文件也走续传会话：begin 后 PUT 一个空块就登记成附件。"""
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    begun = await (await client.post("/v1/uploads", json={"name": "空.txt", "size": 0}, headers=h)).json()
    r = await client.put(f"/v1/uploads/{begun['upload_id']}?offset=0", data=b"", headers=h)
    assert r.status == 200 and (await r.json())["file"]["size"] == 0
