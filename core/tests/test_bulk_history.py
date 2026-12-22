# T-416：大文件不再每次修改都进版本库（Workspace.skip_bulk），artifacts.versions 对这类文件回 no_history；
# 旧版文件（/versions/{n}/file）和压缩包成员（/member）按 Range 分段读，视频能拖动。
# 跑：uv run pytest tests/test_bulk_history.py
import asyncio
import io
import zipfile

import pytest
from aiohttp.test_utils import TestClient, TestServer

import pam.store.workspace as wsmod
from pam.entry.gateway import Gateway
from pam.entry.http_common import byte_range
from pam.entry.rpc import Rpc
from conftest import gw_tasks


@pytest.fixture
async def client(app, monkeypatch):
    monkeypatch.setattr("pam.identity.trust.bearer", lambda req, app, cookie=None: {"platform": "web"})
    gw = Gateway(app)
    async with TestClient(TestServer(gw.make_app())) as c:
        yield c
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)


def tracked(app, rel):
    return app.ws._git("ls-files", "--", rel, check=False).stdout.strip()


def test_byte_range():
    assert byte_range(None, 10) is None and byte_range("items=0-1", 10) is None and byte_range("bytes=0-1,4-5", 10) is None
    assert byte_range("bytes=2-5", 10) == (2, 5) and byte_range("bytes=7-", 10) == (7, 9) and byte_range("bytes=4-99", 10) == (4, 9)
    assert byte_range("bytes=-3", 10) == (7, 9) and byte_range("bytes=-30", 10) == (0, 9)
    assert byte_range("bytes=10-", 10) is False and byte_range("bytes=-0", 10) is False and byte_range("bytes=0-", 0) is False
    assert byte_range("bytes=5-2", 10) is None


async def test_large_file_leaves_history_and_reports_no_history(app, monkeypatch):
    monkeypatch.setattr(wsmod, "BULK_BYTES", 1000)
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    small = app.ws.path("outputs/录音 [1].wav")
    small.write_bytes(b"a" * 10)
    assert app.ws.version("小") is None and tracked(app, "outputs/录音 [1].wav")
    a = app.artifacts.register("outputs/录音 [1].wav")
    first = app.ws.history("outputs/录音 [1].wav")[-1]["commit"]

    small.write_bytes(b"b" * 2000)  # 长过上限：从索引里拿掉，之前那版还在历史里
    app.ws.path("outputs/新*.bin").write_bytes(b"c" * 2000)  # 新的大文件：从一开始就不进库
    app.ws.path("outputs/记.md").write_text("小文件照常记")
    assert app.ws.version("大") is None
    assert not tracked(app, "outputs/录音 [1].wav") and not tracked(app, "outputs/新*.bin") and tracked(app, "outputs/记.md")
    assert app.ws.show(first, "outputs/录音 [1].wav") == b"a" * 10
    exclude = (app.ws.git_dir / "info" / "exclude").read_text().splitlines()
    assert "/outputs/录音 \\[1].wav" in exclude and "/outputs/新\\*.bin" in exclude

    small.write_bytes(b"d" * 3000)  # 再改：不再出现在提交里
    app.ws.path("outputs/记.md").write_text("又改了")
    assert app.ws.version("再改") is None
    assert all("outputs/录音 [1].wav" not in h["files"] for h in app.ws.history("outputs", 5)[:1])

    r = await Rpc(app, background=lambda c: None).call("artifacts.versions", {"artifact_id": a["artifact_id"]})
    assert r["versions"] == [] and r["total"] == 0 and r["no_history"] == "too_large"
    md = app.artifacts.register("outputs/记.md")
    r = await Rpc(app, background=lambda c: None).call("artifacts.versions", {"artifact_id": md["artifact_id"]})
    assert r["total"] >= 2 and "no_history" not in r


async def test_video_is_bulk_even_when_small(app):
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path("outputs/片.mp4").write_bytes(b"\0" * 10)
    app.ws.version("视频")
    a = app.artifacts.register("outputs/片.mp4")
    assert app.ws.bulk("outputs/片.mp4") and not tracked(app, "outputs/片.mp4")
    r = await Rpc(app, background=lambda c: None).call("artifacts.versions", {"artifact_id": a["artifact_id"]})
    assert r["no_history"] == "too_large"


async def test_old_version_file_ranged(app, client):
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    p = app.ws.path("outputs/声.mp3")
    p.write_bytes(bytes(range(100)))
    app.ws.version("一")
    a = app.artifacts.register("outputs/声.mp3")
    p.write_bytes(b"x" * 50)
    app.ws.version("二")
    url = f"/v1/artifacts/{a['artifact_id']}/versions/1/file"

    full = await client.get(url)
    assert full.status == 200 and await full.read() == bytes(range(100)) and full.headers["Accept-Ranges"] == "bytes"
    part = await client.get(url, headers={"Range": "bytes=10-19"})
    assert part.status == 206 and await part.read() == bytes(range(10, 20)) and part.headers["Content-Range"] == "bytes 10-19/100"
    tail = await client.get(url, headers={"Range": "bytes=-5"})
    assert tail.status == 206 and await tail.read() == bytes(range(95, 100))
    bad = await client.get(url, headers={"Range": "bytes=100-"})
    assert bad.status == 416 and bad.headers["Content-Range"] == "bytes */100"
    head = await client.head(url, headers={"Range": "bytes=0-9"})
    assert head.status == 206 and head.headers["Content-Length"] == "10"
    now = await client.get(f"/v1/artifacts/{a['artifact_id']}/versions/2/file", headers={"Range": "bytes=0-"})
    assert now.status == 206 and await now.read() == b"x" * 50


async def test_archive_member_ranged(app, client):
    data = bytes(i % 251 for i in range(300_000))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("片/原样.mp4", data, compress_type=zipfile.ZIP_STORED)
        z.writestr("片/压缩.mp4", data, compress_type=zipfile.ZIP_DEFLATED)
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path("outputs/包.zip").write_bytes(buf.getvalue())
    a = app.artifacts.register("outputs/包.zip")
    for member in ("片/原样.mp4", "片/压缩.mp4"):
        url = f"/v1/artifacts/{a['artifact_id']}/member"
        r = await client.get(url, params={"path": member, "inline": "1"}, headers={"Range": "bytes=200000-200099"})
        assert r.status == 206 and await r.read() == data[200000:200100], member
        assert r.headers["Content-Range"] == "bytes 200000-200099/300000" and r.headers["Content-Type"] == "video/mp4"
        r = await client.get(url, params={"path": member})
        assert r.status == 200 and await r.read() == data and r.headers["Accept-Ranges"] == "bytes"
        assert (await client.get(url, params={"path": member}, headers={"Range": "bytes=300000-"})).status == 416
