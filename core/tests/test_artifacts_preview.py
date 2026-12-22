# 产物预览页的 Core 接口：artifacts.get 已删除/不存在报 not_found（不带 id）、文本上限 1 MiB + truncated、非 UTF-8 解码兜底；
# artifacts.remove 软删除并发 artifacts.updated{change:"removed"}；/file、/raw 对 SVG 加 CSP sandbox。
# 跑：uv run pytest tests/test_artifacts_preview.py
import pytest

from pam.works import artifacts as arts_mod
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


async def test_get_remove_truncate_decode_and_svg_sandbox(client, app, monkeypatch):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    a = app.artifacts.create("清单", "# 清单\n- a", "markdown")
    got = (await w.req("artifacts.get", {"artifact_id": a["artifact_id"]}))["result"]
    assert got["content"].startswith("# 清单") and got["truncated"] is False

    # 非 UTF-8：gb18030 能解
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path("outputs/表.csv").write_bytes("名字,城市\n张三,北京\n".encode("gb18030"))
    c = app.artifacts.register("outputs/表.csv")
    got = (await w.req("artifacts.get", {"artifact_id": c["artifact_id"]}))["result"]
    assert got["content"].startswith("名字,城市") and got["kind"] == "csv"

    # 大文本：截断到上限，不截在多字节字符中间
    monkeypatch.setattr(arts_mod, "TEXT_LIMIT", 10)
    big = app.artifacts.create("长文", "中文字符很多很多很多", "text")
    got = (await w.req("artifacts.get", {"artifact_id": big["artifact_id"]}))["result"]
    assert got["truncated"] is True and got["content"] == "中文字"

    # 删除：软删除，之后 get / remove / file 都是 not_found，消息不带 id
    r = await w.req("artifacts.remove", {"artifact_id": a["artifact_id"]})
    assert r["result"] == {}
    ev = await w.until(lambda f: f.get("event") == "artifacts.updated" and f["payload"].get("change") == "removed")
    assert ev["payload"]["artifact_id"] == a["artifact_id"]
    assert app.ws.path(a["path"]).exists()
    for m in ("artifacts.get", "artifacts.remove"):
        e = (await w.req(m, {"artifact_id": a["artifact_id"]}))["error"]
        assert e["code"] == "not_found" and "art_" not in e["message"]
    assert a["artifact_id"] not in [x["artifact_id"] for x in (await w.req("artifacts.list"))["result"]["artifacts"]]
    h = {"Authorization": f"Bearer {tok}"}
    assert (await client.get(f"/v1/artifacts/{a['artifact_id']}/file", headers=h)).status == 404

    # SVG：同源打开也关进 sandbox
    app.ws.path("outputs/图.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>')
    s = app.artifacts.register("outputs/图.svg")
    for path in (f"/v1/artifacts/{s['artifact_id']}/file?inline=1", f"/v1/artifacts/{s['artifact_id']}/raw"):
        r = await client.get(path, headers=h)
        assert r.status == 200 and r.headers["Content-Security-Policy"].startswith("sandbox allow-scripts"), path


async def test_pdf_first_page_thumbnail(app):
    """AP-50：PDF 卡首页缩略图（pypdfium2 渲染第一页），FileCard 带 thumb_url；坏文件抛异常（端上不显示）。"""
    from pypdf import PdfWriter

    from pam.works.office_preview import thumbnail

    w = PdfWriter()
    w.add_blank_page(width=200, height=300)
    p = app.ws.path("outputs/a.pdf")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        w.write(f)
    out = await thumbnail(p, app.cfg.data_dir / "cache" / "thumbs" / "p.png")
    from PIL import Image

    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and Image.open(out).size[0] == 640
    a = app.artifacts.register("outputs/a.pdf", title="a")
    assert app.artifacts.file_info(a)["thumb_url"].endswith("/thumb")
    bad = app.ws.path("outputs/bad.pdf")
    bad.write_bytes(b"not a pdf")
    with pytest.raises(Exception):
        await thumbnail(bad, app.cfg.data_dir / "cache" / "thumbs" / "b.png")


async def test_thumb_falls_back_to_placeholder(client, app, monkeypatch):  # noqa: F811
    """B2-3：画不出缩略图（heyi 上 Chromium 缺失、文件坏了）时 /thumb 回 200 + 类型占位 PNG，不再 422；docx / pptx / xlsx / pdf 同一路径。"""
    from docx import Document

    from pam.works import office_preview

    async def no_chromium(*a, **k):
        raise RuntimeError("Executable doesn't exist")

    monkeypatch.setattr(office_preview, "render_png", no_chromium)
    h = {"Authorization": f"Bearer {(await login(client, app))['access_token']}"}
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    Document().save(app.ws.path("outputs/w.docx"))
    for name, blob in (("w.docx", None), ("s.pptx", b"not a pptx"), ("t.xlsx", b"not a xlsx"), ("p.pdf", b"not a pdf")):
        if blob is not None:
            app.ws.path(f"outputs/{name}").write_bytes(blob)
        a = app.artifacts.register(f"outputs/{name}")
        r = await client.get(f"/v1/artifacts/{a['artifact_id']}/thumb", headers=h)
        body = await r.read()
        assert r.status == 200 and r.headers["Content-Type"] == "image/png" and r.headers.get("X-Thumb-Placeholder") == "1", name
        assert body[:8] == b"\x89PNG\r\n\x1a\n", name
