# 图片卡（chat-messages E21）：widget.create_image 把工作区图片登记成产物、建 image 卡（带宽高）、挂到这条回复并进 chat.history；非图片报错
import asyncio
import struct
import zlib

from conftest import tool_call
from pam.base.imgmeta import image_size
from pam.entry.rpc import Rpc


def png(path, w, h):
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


async def test_create_image_card_attaches_with_size(app, fake_llm):
    out = app.ws.path("outputs")
    out.mkdir(parents=True, exist_ok=True)
    png(out / "a.png", 40, 30)
    png(out / "b.png", 10, 20)
    (out / "notes.txt").write_text("x")
    (out / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    fake_llm.push(tool_call("widget.image", paths=["outputs/notes.txt"]),
                  tool_call("widget.image", paths=["outputs/logo.svg"]),
                  tool_call("widget.image", paths=["outputs/a.png", "outputs/b.png"], caption="两张图"),
                  "画好了。")
    res = await app.agent.run_turn("画两张图", session_id="main")
    imgs = [p for p in res["presentations"] if p["kind"] == "image"]
    assert len(imgs) == 1
    d = imgs[0]["data"]
    assert d["caption"] == "两张图" and [(i["width"], i["height"]) for i in d["images"]] == [(40, 30), (10, 20)]
    assert all(i["url"] == f"/v1/artifacts/{i['artifact_id']}/file" for i in d["images"])
    host = res["message_ids"][-1]
    assert [p["kind"] for p in app.presentations.for_message(host)].count("image") == 1
    # 同一轮自动扫描不再给这两张图另建文件卡
    files = [p["data"].get("path") for p in res["presentations"] if p["kind"] == "file"]
    assert "outputs/a.png" not in files and "outputs/b.png" not in files
    hist = await Rpc(app, lambda coro: asyncio.ensure_future(coro)).call("chat.history", {"session_id": "main"})
    assert [p["data"]["caption"] for m in hist["messages"] for p in m["presentations"] if p["kind"] == "image"] == ["两张图"]


def test_image_size_headers(tmp_path):
    assert image_size(png(tmp_path / "x.png", 7, 9)) == (7, 9)
    (tmp_path / "g.gif").write_bytes(b"GIF89a" + struct.pack("<HH", 5, 6) + b"\x00" * 10)
    assert image_size(tmp_path / "g.gif") == (5, 6)
    (tmp_path / "j.jpg").write_bytes(b"\xff\xd8\xff\xe0" + struct.pack(">H", 4) + b"\x00\x00" + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 12, 34) + b"\x00" * 8)
    assert image_size(tmp_path / "j.jpg") == (34, 12)
    (tmp_path / "n.bin").write_bytes(b"nope")
    assert image_size(tmp_path / "n.bin") is None


def jpeg_exif(path, w, h, orientation, endian=">"):
    """最小 JPEG：APP1 Exif（IFD0 只有 Orientation）+ SOF0。"""
    bo = b"MM" if endian == ">" else b"II"
    ifd = struct.pack(endian + "H", 1) + struct.pack(endian + "HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(endian + "I", 0)
    tiff = bo + struct.pack(endian + "HI", 42, 8) + ifd
    app1 = b"Exif\x00\x00" + tiff
    sof = struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    path.write_bytes(b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xc0" + sof + b"\x00" * 8)
    return path


def test_image_size_exif_orientation(tmp_path):
    # media-images M3：方向 5–8（相机竖拍）按显示方向交换宽高；1–4 不变；大小端都认
    assert image_size(jpeg_exif(tmp_path / "a.jpg", 4000, 3000, 6)) == (3000, 4000)
    assert image_size(jpeg_exif(tmp_path / "b.jpg", 4000, 3000, 8, "<")) == (3000, 4000)
    assert image_size(jpeg_exif(tmp_path / "c.jpg", 4000, 3000, 1)) == (4000, 3000)
    assert image_size(jpeg_exif(tmp_path / "d.jpg", 4000, 3000, 3, "<")) == (4000, 3000)


async def test_create_image_rejects_svg(app, fake_llm):
    out = app.ws.path("outputs")
    out.mkdir(parents=True, exist_ok=True)
    (out / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    from pam.tools.widget import widget_image as _widget_image

    class Ctx:
        session_id = "main"
        turn: dict = {}
    r = await _widget_image(app, Ctx(), {"paths": ["outputs/logo.svg"]})
    assert "不是聊天里能直接显示的图片" in r["error"] and "artifact.publish" in r["error"]
