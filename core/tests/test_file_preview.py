# 用户附件的应用内预览（media-file-render MFR-03，接口由 #415 media-file-packages 实现，这里补端上依赖的行为）：上传的 docx 带 preview_url，GET /v1/files/{id}/preview 给静态 HTML + CSP；
# 不是 office 的附件、不存在的附件 404；坏文件 422；未登录 401。/v1/files/{id}?inline=1 支持 Range（音视频要用）。
# 跑：uv run pytest tests/test_file_preview.py
import io

import pytest
from docx import Document

from test_gateway import client, login  # noqa: F401  （client 是夹具）
from test_uploads import upload


async def test_upload_office_preview(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    d = Document()
    d.add_paragraph("季度复盘要点")
    buf = io.BytesIO()
    d.save(buf)
    r = await upload(client, tok, ("复盘.docx", buf.getvalue(), "application/octet-stream"), ("a.txt", b"hello world", "text/plain"),
                     ("坏.pptx", b"not a zip", "application/octet-stream"))
    docx, txt, bad = (await r.json())["files"]
    assert docx["preview_url"] == f"/v1/files/{docx['file_id']}/preview" and "preview_url" not in txt

    r = await client.get(docx["preview_url"], headers=h)
    assert r.status == 200 and "季度复盘要点" in await r.text()
    assert r.headers["Content-Security-Policy"].startswith("default-src 'none'") and r.headers["Content-Type"].startswith("text/html")

    assert (await client.get(docx["preview_url"])).status == 401
    assert (await client.get(f"/v1/files/{txt['file_id']}/preview", headers=h)).status == 404
    assert (await client.get("/v1/files/upl_000000000000/preview", headers=h)).status == 404
    assert (await client.get(f"/v1/files/{bad['file_id']}/preview", headers=h)).status == 422

    # inline + Range：音视频播放器按字节区间取
    r = await client.get(f"/v1/files/{txt['file_id']}?inline=1", headers={**h, "Range": "bytes=0-4"})
    assert r.status == 206 and await r.read() == b"hello" and r.headers["Content-Disposition"].startswith("inline")
