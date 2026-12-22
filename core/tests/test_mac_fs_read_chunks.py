# Mac 读文件分段（T-388）：fs.read 带 offset / max_bytes，Core 按 more 接着要，最多拼 NODE_TEXT_MAX；
# 超过时 file.read 只给前面这段并说明、file.edit / 追加写拒绝整份改；取回图片有上限；老 Mac 客户端一次给整份照常用。假 Mac 节点。
from __future__ import annotations

import base64

from pam.tools import file as bt
from pam.tools.file import node as bt_node


def _mac(app, files: dict, chunked: bool = True):
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "fs.read"}, {"name": "fs.write"}])
    calls: list[dict] = []

    async def send(frame):
        p = frame.get("params") or {}
        calls.append({"command": frame["command"], **p})
        data: bytes = files.get(p["path"], b"")
        if frame["command"] == "fs.write":
            files[p["path"]] = p["content"].encode()
            out = {"path": p["path"]}
        elif not chunked:
            out = {"text": data.decode(), "bytes": len(data)}
        else:
            off, n = int(p.get("offset") or 0), int(p.get("max_bytes") or bt_node.NODE_READ_CHUNK)
            part = data[off:off + n]
            try:
                out = {"text": part.decode()}
            except UnicodeDecodeError:
                out = {"base64": base64.b64encode(part).decode()}
            out.update(bytes=len(part), size=len(data), offset=off, more=off + len(part) < len(data))
        app.nodes.resolve(frame["id"], True, out)

    app.nodes.attach("mac1", send)
    return calls


def _reads(calls):
    return [c["offset"] for c in calls if c["command"] == "fs.read"]


async def test_large_text_read_in_chunks(app):
    body = ("第一行\n" + "x" * 1000 + "\n") * 2600  # 约 2.6 MB
    files = {"/Users/me/Documents/big.log": body.encode()}
    calls = _mac(app, files)
    r = await bt.file_read(app, None, {"path": "/Users/me/Documents/big.log", "device_id": "mac1", "limit": 2})
    assert r["content"].startswith("第一行\n") and r["truncated"] is True and r["next_offset"] == 3  # 只是行数到了，不是文件太大没读完
    assert _reads(calls) == [0, 1 << 20, 2 << 20]  # 分三段要，Mac 每次只读 1 MB
    assert r["lines"].endswith(f"/{len(body.splitlines())}")


async def test_too_big_text_only_reads_first_part_and_edit_refuses(app):
    big = ("y" * 1023 + "\n").encode() * (9 << 10)  # 9 MB
    files = {"/Users/me/Documents/huge.txt": big}
    calls = _mac(app, files)
    r = await bt.file_read(app, None, {"path": "/Users/me/Documents/huge.txt", "device_id": "mac1"})
    assert "只读了前 8.0 MB" in r["truncated"] and len(_reads(calls)) == 8
    calls.clear()
    e = await bt.file_edit(app, None, {"path": "/Users/me/Documents/huge.txt", "device_id": "mac1", "old_string": "y", "new_string": "z"})
    assert "太大" in e["error"] and not [c for c in calls if c["command"] == "fs.write"]
    w = await bt.file_write(app, None, {"path": "/Users/me/Documents/huge.txt", "device_id": "mac1", "content": "加一行", "mode": "append"})
    assert "太大" in w["error"] and files["/Users/me/Documents/huge.txt"] == big


async def test_chunk_boundary_and_small_edit_still_work(app):
    files = {"/Users/me/Documents/a.txt": "你好，世界\n".encode()}
    _mac(app, files)
    r = await bt.file_edit(app, None, {"path": "/Users/me/Documents/a.txt", "device_id": "mac1", "old_string": "世界", "new_string": "Familiar"})
    assert r.get("replaced") == 1 and files["/Users/me/Documents/a.txt"].decode() == "你好，Familiar\n"


async def test_binary_file_is_not_text(app):
    files = {"/Users/me/Documents/x.bin": bytes(range(256)) * 10}
    _mac(app, files)
    r = await bt.file_read(app, None, {"path": "/Users/me/Documents/x.bin", "device_id": "mac1"})
    assert "不是文本文件" in r["error"]


async def test_image_over_cap_not_fetched(app, monkeypatch):
    monkeypatch.setattr(bt, "NODE_BIN_MAX", 3 << 20)
    files = {"/Users/me/Documents/p.png": b"\x89PNG" + bytes(5 << 20)}
    calls = _mac(app, files)
    r = await bt.file_read(app, None, {"path": "/Users/me/Documents/p.png", "device_id": "mac1"})
    assert "超过 3.0 MB" in r["error"] and len(_reads(calls)) == 3


async def test_old_mac_client_whole_file_still_works(app):
    files = {"/Users/me/Documents/a.txt": "一\n二\n".encode()}
    calls = _mac(app, files, chunked=False)
    r = await bt.file_read(app, None, {"path": "/Users/me/Documents/a.txt", "device_id": "mac1"})
    assert r["content"] == "一\n二" and len(_reads(calls)) == 1
