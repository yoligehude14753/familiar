# T-153 用户上传的文件不能被模型登记成产物：artifact.publish / widget.image / widget.html / widget.image_picker 指向 uploads/ 都拒，产物库里不多一行。
# 用法：cd core && uv run pytest tests/test_upload_not_artifact.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time

import pytest

from pam.works.artifacts import UploadNotArtifact
from pam.base.tool_api import ToolContext

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def _call(app, name, **a):
    t = app.tools.get(name, a)
    return t.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


def _upload(app, rel: str, data: bytes) -> None:
    p = app.ws.path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("upl_t153", "main", p.name, "image/png", len(data), rel, time.time()))


def _count(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"]


async def test_tools_refuse_uploads(app):
    _upload(app, "uploads/2026-11-12/upl_t153-photo.png", PNG)
    p = app.ws.path("uploads/2026-11-12/page.html")
    p.write_text("<html><body>hi</body></html>")
    before = _count(app)
    for name, a in (("artifact.publish", {"path": "uploads/2026-11-12/upl_t153-photo.png"}),
                    ("widget.image", {"paths": ["uploads/2026-11-12/upl_t153-photo.png"]}),
                    ("widget.html", {"path": "uploads/2026-11-12/page.html"})):
        r = await _call(app, name, **a)
        assert "用户发来的附件" in r["error"], (name, r)
    assert _count(app) == before


def test_register_refuses_upload_rows_outside_uploads_dir(app):
    _upload(app, "inbox/upl_t153-photo.png", PNG)  # 路径不在 uploads/ 下，但登记在 uploads 表里
    with pytest.raises(UploadNotArtifact):
        app.artifacts.register("inbox/upl_t153-photo.png", session_id="main")
    app.ws.path("outputs").mkdir(exist_ok=True)
    app.ws.path("outputs/edited.png").write_bytes(PNG)
    assert app.artifacts.register("outputs/edited.png", session_id="main")["artifact_id"]  # 另存的新文件照常登记


class _Phone:
    def __init__(self):
        self.calls = []

    def list(self):
        return [{"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": "photos.save"}]}]

    async def invoke(self, node_id, command, params):
        self.calls.append((command, params))
        return {"save_id": "ps_1", "status": "running"}


async def test_save_own_upload_to_phone_is_allowed_without_registering(app, monkeypatch):
    from pam.tools import phone as mt

    phone = _Phone()
    monkeypatch.setattr(app, "nodes", phone)
    _upload(app, "uploads/2026-11-12/upl_t153-photo.png", PNG)
    before = _count(app)
    r = await mt._photos(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "save", "path": "uploads/2026-11-12/upl_t153-photo.png"})
    assert r["save_id"] == "ps_1" and r["file_id"] == "upl_t153" and "artifact_id" not in r
    assert phone.calls == [("photos.save", {"url": "/v1/files/upl_t153", "name": "upl_t153-photo.png", "mime": "image/png", "size": len(PNG), "target": "album"})]
    assert _count(app) == before  # 存回手机不登记成产物
    r = await _call(app, "artifact.publish", path="uploads/2026-11-12/upl_t153-photo.png")
    assert "用户发来的附件" in r["error"]  # 登记成产物、发文件卡照旧拦
