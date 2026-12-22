# 产物 `/v1/artifacts/<id>/file` 的压缩验收。病根：这条一直走 `web.FileResponse`，而 `http_compress` 中间件按设计
# 跳过 `FileResponse`（它没有「已算好的正文」），于是手机端拿到的是**原样未压**的一份（实测 143,175 B），
# `/raw` 那条压了却没人用。修法：小文本产物由处理器读成 bytes 换成 `web.Response`（`files_http._text_cast`），
# 压缩仍旧只归中间件一份策略。这里验七类：
#   1) 150 KB html + `Accept-Encoding: gzip` → 线上是 gzip、解压逐字节等于原文件、类型 / 缓存头 / 下载名不变；
#   2) 同一文件不带 AE → 原样 200、无 CE、长度等于文件大小（并且仍在 FileResponse 上，`Accept-Ranges` 还在）；
#   3) `Range: bytes=0-99` → 206 + Content-Range、**无** CE、字节就是前 100 个（视频 / 续传靠这条）；
#   4) 2 MiB 以上的 html → 退回 FileResponse 原路径（不压、正文不进内存）；
#   5) `HEAD` 带 AE → 200、头与 GET 一致（同一个 CE、CL 是**压缩后**的长度），不发正文；
#   6) png / zip 等二进制 → 不压；
#   7) 压缩器抛异常 → 仍 200 且原文完整。
# 全部 aiohttp TestClient 进程内（不起真端口），auto_decompress=False：断言落在**线上真实字节**上，
# 不让客户端先把 gzip 解开再夸自己压得对。
import gzip
from contextlib import asynccontextmanager
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http, http_compress
from pam.entry.http_compress import http_compress as compress_mw

URL = "/v1/artifacts/art_1/file"
LINE = "年度报告第 {i} 屏：手机端打开很慢，最后几秒全花在一条没压缩的 143 KB 正文上。\n"
HTML = "".join(LINE.format(i=i) for i in range(1800)).encode()  # ≈150 KB 的真文本（中文 3 字节/字）
BIG_HTML = b"<html><body>" + b"A" * (http_compress.FILE_MAX + 1) + b"</body></html>"  # 越上限：该退回 FileResponse
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40  # ≥ 1 KB 的二元正文：类型不在白名单
ZIP = b"PK\x03\x04" + bytes(4096)


class _DB:
    """只实现 `one(sql, params)`：handler 查产物那一行，鉴权在别的用例里测。"""

    def __init__(self, row: dict):
        self.row = row

    def one(self, sql: str, params=()):
        return self.row


class _WS:
    def __init__(self, root):
        self._root = root

    def path(self, rel: str):
        return self._root / rel


class _Artifacts:
    def __init__(self, download_name: str):
        self._name = download_name

    def file_info(self, a: dict):
        return {"download_name": self._name}


def handler_for(tmp_path, name: str, content: bytes):
    """造一个真在盘上的产物文件 + 只带 `_artifact_file` 需要的那几个属性的 App，返回 FilesHttp 实例。"""
    d = tmp_path / "artifacts"
    d.mkdir(exist_ok=True)
    stored = f"art_0123456789ab-{name}"  # 与 artifact.create 存盘名同形状：download_name 会去掉 art_<id>- 前缀
    (d / stored).write_bytes(content)
    row = {"artifact_id": "art_1", "path": f"artifacts/{stored}", "deleted": 0}
    app = SimpleNamespace(db=_DB(row), ws=_WS(tmp_path), artifacts=_Artifacts(name), cfg=SimpleNamespace())
    return files_http.FilesHttp(app)


@asynccontextmanager
async def serve(h, monkeypatch):
    """最小装配：`http_compress` 中间件 + 真路由（顺序同 gateway_edge.make_app）；Bearer 放行。"""
    monkeypatch.setattr(files_http.trust, "bearer", lambda *a, **k: None)
    wa = web.Application(middlewares=[compress_mw])
    wa.router.add_get("/v1/artifacts/{id}/file", h.h_artifact_file)
    client = TestClient(TestServer(wa), auto_decompress=False)
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


# ---------- 1. 带 gzip：真压了、逐字节相等、头不变 ----------
async def test_gzip_html_artifact_roundtrip(tmp_path, monkeypatch):
    """150 KB html + Accept-Encoding: gzip：线上是 gzip 字节，解压后与原文件逐字节相等，类型 / 缓存头 / 下载名不动。"""
    assert 140_000 < len(HTML) < 200_000  # 与线上那份 143,175 B 同量级
    async with serve(handler_for(tmp_path, "年度报告.html", HTML), monkeypatch) as c:
        r = await c.get(URL, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert r.headers["Content-Encoding"] == "gzip"
        assert r.headers["Content-Type"] == "text/html; charset=utf-8"
        assert r.headers["Cache-Control"] == "private, max-age=0, must-revalidate"  # 可存 + 每次协商（见 test_artifact_revalidate.py）
        assert r.headers["Content-Disposition"].startswith("attachment;")
        assert r.headers["ETag"].startswith('"') and r.headers["Last-Modified"]
        assert "accept-encoding" in r.headers["Vary"].lower()
        raw = await r.read()
        assert int(r.headers["Content-Length"]) == len(raw)  # 长度头不能和真实正文打架
    assert len(raw) < len(HTML) * 2 // 3  # 实测中文正文 gzip -9 约 1/3
    assert gzip.decompress(raw) == HTML  # 一个字节都不许差


# ---------- 2. 不带 AE：原样 ----------
async def test_no_accept_encoding_passthrough(tmp_path, monkeypatch):
    """不带压缩：原样 200、无 CE、长度等于文件大小，而且仍走 FileResponse（`Accept-Ranges` 还在）。"""
    async with serve(handler_for(tmp_path, "年度报告.html", HTML), monkeypatch) as c:
        r = await c.get(URL, headers={"Accept-Encoding": "identity"})
        assert r.status == 200
        assert "Content-Encoding" not in r.headers
        assert int(r.headers["Content-Length"]) == len(HTML)
        assert r.headers["Accept-Ranges"] == "bytes"
        assert await r.read() == HTML


async def test_electron_html_full_range_and_browser_negotiation(tmp_path, monkeypatch):
    async with serve(handler_for(tmp_path, 'report.html', HTML), monkeypatch) as client:
        cases = [('gzip', gzip.decompress), ('identity', bytes)]
        if http_compress.BROTLI:
            import brotli
            cases.append(('br', brotli.decompress))
        for coding, decode in cases:
            headers = {'Accept-Encoding': coding}
            normal = await client.get(URL, headers=headers)
            assert normal.headers.get('Content-Encoding', 'identity') == coding
            assert decode(await normal.read()) == HTML
            preview = await client.get(URL, headers={**headers, 'Range': 'bytes=0-'})
            assert preview.status == 206
            assert 'Content-Encoding' not in preview.headers
            assert preview.headers['Content-Security-Policy'] == normal.headers['Content-Security-Policy']
            assert await preview.read() == HTML


# ---------- 3. Range：206、不压 ----------
async def test_range_request_still_206_and_uncompressed(tmp_path, monkeypatch):
    """`Range: bytes=0-99` 带 gzip：仍旧 206 + 正确 Content-Range、无 CE、字节就是前 100 个（WKWebView 拖视频靠这条）。"""
    async with serve(handler_for(tmp_path, "年度报告.html", HTML), monkeypatch) as c:
        r = await c.get(URL, headers={"Accept-Encoding": "gzip", "Range": "bytes=0-99"})
        assert r.status == 206
        assert r.headers["Content-Range"] == f"bytes 0-99/{len(HTML)}"
        assert r.headers["Accept-Ranges"] == "bytes"
        assert "Content-Encoding" not in r.headers
        assert await r.read() == HTML[:100]


# ---------- 4. 超大：退回 FileResponse ----------
async def test_oversize_falls_back_to_fileresponse(tmp_path, monkeypatch):
    """2 MiB 以上的 html 带 gzip：不压、不读进内存，走原 FileResponse（`Accept-Ranges` + 原长都在）。"""
    async with serve(handler_for(tmp_path, "big.html", BIG_HTML), monkeypatch) as c:
        r = await c.get(URL, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert "Content-Encoding" not in r.headers
        assert r.headers["Accept-Ranges"] == "bytes"
        assert int(r.headers["Content-Length"]) == len(BIG_HTML)
        assert (await r.read())[:13] == b"<html><body>A"


# ---------- 5. HEAD：头与 GET 一致 ----------
async def test_head_matches_get_headers(tmp_path, monkeypatch):
    """HEAD 带 AE：200、同一个 Content-Encoding、Content-Length == 压缩后长度（与 GET 一字不差），正文为空。"""
    async with serve(handler_for(tmp_path, "年度报告.html", HTML), monkeypatch) as c:
        get = await c.get(URL, headers={"Accept-Encoding": "gzip"})
        await get.read()
        head = await c.head(URL, headers={"Accept-Encoding": "gzip"})
        assert head.status == 200
        assert head.headers["Content-Encoding"] == get.headers["Content-Encoding"] == "gzip"
        packed = gzip.compress(HTML, compresslevel=http_compress.GZIP_LEVEL, mtime=0)
        assert get.headers["Content-Length"] == str(len(packed))
        assert head.headers["Content-Length"] == get.headers["Content-Length"]
        assert head.headers["ETag"] == get.headers["ETag"]
        assert await head.read() == b""


# ---------- 6. 二进制：不压 ----------
async def test_binary_artifacts_not_compressed(tmp_path, monkeypatch):
    """png / zip 类型不在白名单：即使带 AE 也不压（FileResponse 原路径，字节原样）。"""
    for name, blob in (("shot.png", PNG), ("bundle.zip", ZIP)):
        async with serve(handler_for(tmp_path, name, blob), monkeypatch) as c:
            r = await c.get(URL, headers={"Accept-Encoding": "gzip"})
            assert r.status == 200
            assert "Content-Encoding" not in r.headers
            assert int(r.headers["Content-Length"]) == len(blob)
            assert await r.read() == blob


# ---------- 7. 压缩器炸了：接口照常、原文完整 ----------
async def test_compress_failure_keeps_original(tmp_path, monkeypatch):
    """压缩器抛异常：吞掉，照原样 200 发原文（压缩是优化，不能成为接口挂掉的原因）。"""

    def boom(data: bytes, coding: str) -> bytes:
        raise RuntimeError("gzip down")

    monkeypatch.setattr(http_compress, "encode", boom)
    async with serve(handler_for(tmp_path, "年度报告.html", HTML), monkeypatch) as c:
        r = await c.get(URL, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert "Content-Encoding" not in r.headers
        assert await r.read() == HTML
