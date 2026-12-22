# 各种文件包（media-file-packages）：zip 条目（UTF-8 标志 / gbk 无标志中文名、.. 条目 unsafe、加密、截断）、member 下载头部与错误、
# 附件 public 字段（ext/type/pages/preview/thumb/files）、附件 preview 路由、FileCard type/files、超过 12 个文件的清单卡、GB 档。
import struct
import zipfile

import pytest

import pam.base.archive as ar
from conftest import tool_call
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from test_uploads import upload


def make_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("报告/说明.md", "# 说明\n第一行")
        z.writestr("报告/页面.html", "<script>alert(1)</script>")
        z.writestr("../逃出去.txt", "x")
        z.writestr("dir/", "")
    return path


def add_gbk_entry(path, name: str, data: bytes):
    """写一个不带 UTF-8 标志、名字是 gbk 字节的条目（Windows 资源管理器压出来的那种）。"""
    class GbkInfo(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return name.encode("gbk"), self.flag_bits & ~0x800

    with zipfile.ZipFile(path, "a") as z:
        z.writestr(GbkInfo(name), data)


def test_entries_names_unsafe_truncated(tmp_path, monkeypatch):
    p = make_zip(tmp_path / "a.zip")
    add_gbk_entry(p, "中文名.txt", b"gbk")
    got = ar.entries(p)
    by = {e["path"]: e for e in got["entries"]}
    assert set(by) == {"报告/说明.md", "报告/页面.html", "../逃出去.txt", "dir", "中文名.txt"}
    assert by["../逃出去.txt"]["unsafe"] and not by["报告/说明.md"]["unsafe"] and by["dir"]["dir"] and by["报告/说明.md"]["ext"] == "md"
    assert got["total"] == 5 and not got["truncated"]
    monkeypatch.setattr(ar, "MAX_ENTRIES", 2)
    got = ar.entries(p)
    assert len(got["entries"]) == 2 and got["truncated"] and got["total"] == 5
    assert ar.count(p) == 4 and ar.count(tmp_path / "nope.zip") is None
    with pytest.raises(ar.MemberError) as e:
        ar.open_member(p, "../逃出去.txt")
    assert e.value.code == "unsafe"
    (tmp_path / "bad.zip").write_bytes(b"not a zip")
    with pytest.raises(ar.BadArchive):
        ar.entries(tmp_path / "bad.zip")


def test_member_limits(tmp_path, monkeypatch):
    p = tmp_path / "bomb.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("zeros.bin", b"\0" * (3 << 20))  # 3 MiB 零：压缩比远超 100
        z.writestr("small.txt", "a" * 5000)  # 小文件压缩比高不算
    with pytest.raises(ar.MemberError) as e:
        ar.open_member(p, "zeros.bin")
    assert e.value.code == "too_large"
    z, info = ar.open_member(p, "small.txt")
    z.close()
    flags = {x["path"]: x["too_large"] for x in ar.entries(p)["entries"]}
    assert flags == {"zeros.bin": True, "small.txt": False}  # 列表里的灰显标志和 open_member 的拒绝同一口径
    with pytest.raises(ar.MemberError) as e:
        ar.open_member(p, "missing.txt")
    assert e.value.code == "not_found"
    raw = bytearray(p.read_bytes())  # 置加密位
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = 0
        while (i := raw.find(sig, i)) >= 0:
            struct.pack_into("<H", raw, i + off, struct.unpack_from("<H", raw, i + off)[0] | 1)
            i += 4
    p.write_bytes(bytes(raw))
    assert all(x["encrypted"] for x in ar.entries(p)["entries"])
    with pytest.raises(ar.MemberError) as e:
        ar.open_member(p, "small.txt")
    assert e.value.code == "encrypted"


async def test_archive_rpc_member_http_and_attachment_fields(client, app, tmp_path):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    H = {"Authorization": f"Bearer {tok}"}
    zp = make_zip(tmp_path / "包.zip")
    from pptx import Presentation

    deck = tmp_path / "deck.pptx"
    prs = Presentation()
    for t in ("一", "二", "三"):
        prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = t
    prs.save(deck)
    r = await upload(client, tok, ("包.zip", zp.read_bytes(), "application/zip"), ("deck.pptx", deck.read_bytes(), "application/octet-stream"),
                     ("a.py", "print(1)\n".encode() * 10, "text/x-python"))
    z, d, py = (await r.json())["files"]
    assert z["type"] == "archive" and z["ext"] == "zip" and z["files"] == 3 and "preview_url" not in z
    assert d["type"] == "slides" and d["pages"] == 3 and d["page_unit"] == "slides"
    assert d["preview_url"] == f"/v1/files/{d['file_id']}/preview" and d["thumb_url"] == f"/v1/files/{d['file_id']}/thumb"
    assert py["type"] == "code" and py["mtime"] > 0
    # 附件的 office 预览
    g = await client.get(d["preview_url"], headers=H)
    assert g.status == 200 and g.headers["Content-Type"].startswith("text/html") and "default-src" in g.headers["Content-Security-Policy"]
    assert (await client.get(d["preview_url"])).status == 401
    import pam.base.disk as disk

    assert disk.human_size(5 * 1024 ** 3) == "5.0 GB"
    # files.archive：附件与产物两种来源
    lst = (await w.req("files.archive", {"file_id": z["file_id"]}))["result"]
    assert {e["path"] for e in lst["entries"]} >= {"报告/说明.md", "../逃出去.txt"}
    assert (await w.req("files.archive", {"file_id": d["file_id"]}))["error"]["code"] == "bad_request"
    assert (await w.req("files.archive", {}))["error"]["code"] == "bad_request"
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path("outputs/包.zip").write_bytes(zp.read_bytes())
    a = app.artifacts.register("outputs/包.zip", "main")
    card = app.artifacts.card(a)
    assert card["type"] == "archive" and card["files"] == 3
    assert (await w.req("files.archive", {"artifact_id": a["artifact_id"]}))["result"]["total"] == 4
    # member：头部、中文名、HTML sandbox、unsafe / 不存在 / 非 zip
    m = await client.get(f"/v1/artifacts/{a['artifact_id']}/member", params={"path": "报告/说明.md"}, headers=H)
    assert m.status == 200 and (await m.text()).startswith("# 说明") and m.headers["Content-Type"] == "text/markdown; charset=utf-8"
    assert m.headers["Content-Disposition"].startswith("attachment;") and "%E8%AF%B4%E6%98%8E.md" in m.headers["Content-Disposition"]
    m = await client.get(f"/v1/files/{z['file_id']}/member", params={"path": "报告/页面.html", "inline": "1"}, headers=H)
    assert m.status == 200 and m.headers["Content-Security-Policy"].startswith("sandbox") and m.headers["Content-Disposition"].startswith("inline;")
    assert (await client.get(f"/v1/files/{z['file_id']}/member", params={"path": "../逃出去.txt"}, headers=H)).status == 403
    assert (await client.get(f"/v1/files/{z['file_id']}/member", params={"path": "无.txt"}, headers=H)).status == 404
    assert (await client.get(f"/v1/files/{d['file_id']}/member", params={"path": "x"}, headers=H)).status == 400
    assert (await client.get(f"/v1/files/{z['file_id']}/member", params={"path": "报告/说明.md"})).status == 401


async def test_overflow_bundle_card(app, fake_llm):
    import pam.works.artifacts as arts

    n = arts.MAX_PER_TURN + 3
    fake_llm.push(tool_call("exec.run", command="mkdir -p outputs && for i in $(seq -w 1 %d); do echo $i > outputs/f$i.txt; done" % n), "都在下面。")
    res = await app.agent.run_turn("做一堆文件", session_id="main")
    cards = [p["data"] for p in res["presentations"]]
    assert len(cards) == arts.MAX_PER_TURN + 1
    b = cards[-1]
    assert b["viewer"] == "bundle" and b["count"] == 3 and len(b["artifact_ids"]) == 3 and b["names"][0].startswith("f")
    assert len(app.artifacts.list()) == n  # 清单里的文件也登记了，产物页能看到
    assert all(c["type"] == "doc" for c in cards[:-1])
    fake_llm.push("好。")
    assert (await app.agent.run_turn("谢谢", session_id="main"))["presentations"] == []
