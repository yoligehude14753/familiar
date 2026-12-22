# 产物「重复打开」这条路的验收。病根已实测（headless Slow3G + 4x CPU）：产物 HTML 每次**全量重下**
# （`Cache-Control: private, no-cache` + 没有内容校验值），第二次打开 1,208–1,332 ms；同一份 HTML 可缓存
# （304）时 204–300 ms。慢在「45 KB 重新下载」，不在渲染。
#
# 修法：强 ETag（内容 sha256 前 32 位）+ `private, max-age=0, must-revalidate` + 每次协商 304。
# 这里验八类：
#   1) 首次 GET（/raw 与 /file）→ 200 + 强 ETag（正好等于内容哈希）+ 新的 Cache-Control；
#   2) `If-None-Match`（含 `W/` 弱形态）→ 304、无正文、带 ETag 与 Cache-Control；
#   3) 同长度改一个字节 → ETag 变、旧 `If-None-Match` → 200 且是新内容（「同大小不同内容」的关键回归）；
#   4) `If-Modified-Since`：没改 → 304；改过 → 200；
#   5) `Range` 请求不参与协商 → 206 + Content-Range（不是 304）；
#   6) 带 gzip：200 照旧压、304 不带 Content-Encoding 也没有正文（不会被压成空体的 200）；
#   7) /raw 与 /file（小文本路径 + FileResponse 路径）对同一文件给出**同一个** ETag，跨路径也能 304；
#   8) 大文件（> 2 MiB 的 FileResponse 路径）与 HEAD 行为不变。
# 全部 aiohttp TestClient 进程内（不起真端口），auto_decompress=False：断言落在线上真实字节上。
import gzip
import hashlib
import os
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http
from pam.entry.http_compress import http_compress as compress_mw

RAW = "/v1/artifacts/art_1/raw"
FILE = "/v1/artifacts/art_1/file"
CACHE = "private, max-age=0, must-revalidate"
LINE = "年度报告第 {i} 屏：手机端第二次打开很慢，最后 1 秒全花在一条 45 KB 正文的重新下载上。\n"
HTML = "".join(LINE.format(i=i) for i in range(1800)).encode()  # ≈150 KB 的真文本（中文 3 字节/字）
BIG = b"<html><body>" + b"A" * (2 * 1024 * 1024 + 1) + b"</body></html>"  # 越过压缩上限：该走 FileResponse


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


@pytest.fixture(autouse=True)
def _fresh_etag_cache():
    """每条用例从空的内容哈希缓存开始：不让上一条的 (路径, mtime, size) 记录漏进来。"""
    files_http._etag_cache.clear()
    yield
    files_http._etag_cache.clear()


def artifact(tmp_path, name: str = "年度报告.html", content: bytes = HTML):
    """造一份真在盘上的产物文件 + 只带 /raw 与 /file 需要的那几个属性的 App，返回 (handler, 文件路径)。"""
    d = tmp_path / "artifacts"
    d.mkdir(exist_ok=True)
    stored = f"art_0123456789ab-{name}"  # 与 artifact.create 存盘名同形状：download_name 会去掉 art_<id>- 前缀
    p = d / stored
    p.write_bytes(content)
    row = {"artifact_id": "art_1", "path": f"artifacts/{stored}", "deleted": 0}
    app = SimpleNamespace(db=_DB(row), ws=_WS(tmp_path), artifacts=_Artifacts(name), cfg=SimpleNamespace())
    return files_http.FilesHttp(app), p


@asynccontextmanager
async def serve(h, monkeypatch):
    """最小装配：`http_compress` 中间件 + 真路由（顺序同 gateway_edge.make_app）；Bearer 放行（鉴权不在这里测）。"""
    monkeypatch.setattr(files_http.trust, "bearer", lambda *a, **k: None)
    wa = web.Application(middlewares=[compress_mw])
    wa.router.add_get("/v1/artifacts/{id}/raw", h.h_artifact_raw)
    wa.router.add_get("/v1/artifacts/{id}/file", h.h_artifact_file)
    client = TestClient(TestServer(wa), auto_decompress=False)
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


def content_hash(data: bytes) -> str:
    return f'"{hashlib.sha256(data).hexdigest()[:files_http.CONTENT_ETAG_LEN]}"'


# ---------- 1. 首次 GET：强 ETag + 可存但每次协商 ----------
async def test_first_get_has_content_etag_and_revalidate(tmp_path, monkeypatch):
    """/raw 与 /file 首次 GET：200、ETag 就是内容哈希（sha256 前 32 位）、Cache-Control 是「可存 + 每次协商」。"""
    assert len(HTML) > 140_000  # 与线上那份 143 KB 同量级（真中文正文，gzip 后约 1/3）
    h, _ = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        for url in (RAW, FILE):
            r = await c.get(url, headers={"Accept-Encoding": "gzip"})
            assert r.status == 200
            etag = r.headers["ETag"]
            assert re.fullmatch(r'"[0-9a-f]{32}"', etag), etag  # 强校验值：带引号、无 W/
            assert etag == content_hash(HTML)  # 不是 (mtime, size) 拼的
            assert r.headers["Cache-Control"] == CACHE
            assert r.headers["Last-Modified"]
            assert await r.read()


# ---------- 2. If-None-Match：304、无正文、头齐全 ----------
async def test_if_none_match_returns_304_without_body(tmp_path, monkeypatch):
    """二次打开：同一个 ETag 再问一次 → 304、空正文、ETag 与 Cache-Control 都在（/raw 与 /file 两条都验）。"""
    h, _ = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        for url in (RAW, FILE):
            first = await c.get(url, headers={"Accept-Encoding": "gzip"})
            etag = first.headers["ETag"]
            await first.read()
            for sent in (etag, f"W/{etag}", f'"nope", {etag}'):  # 弱形态与多值列表都得命中（弱比较）
                again = await c.get(url, headers={"Accept-Encoding": "gzip", "If-None-Match": sent})
                assert again.status == 304
                assert again.headers["ETag"] == etag
                assert again.headers["Cache-Control"] == CACHE
                assert "Content-Encoding" not in again.headers
                assert await again.read() == b""
                assert not again.content_length


# ---------- 3. 同大小不同内容：ETag 必变、旧值必失效 ----------
async def test_same_size_edit_invalidates_etag(tmp_path, monkeypatch):
    """改一个字节（长度一点不差）：ETag 换成新内容哈希，带旧 `If-None-Match` 来必须 200 + 新正文。
    这一条正是 `(mtime, size)` 拼 ETag 会漏判的场景（等长改写）。"""
    h, p = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        first = await c.get(FILE, headers={"Accept-Encoding": "gzip"})
        old_etag = first.headers["ETag"]
        await first.read()
        edited = HTML.replace("年度报告第 0 屏".encode(), "年度报告第 9 屏".encode())
        assert edited != HTML and len(edited) == len(HTML)  # 等长改写
        before = p.stat()
        p.write_bytes(edited)
        if p.stat().st_mtime_ns == before.st_mtime_ns:  # pragma: no cover - 兜底：粗粒度时间戳也强制刷新
            os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
        again = await c.get(FILE, headers={"Accept-Encoding": "gzip", "If-None-Match": old_etag})
        assert again.status == 200
        new_etag = again.headers["ETag"]
        assert new_etag != old_etag
        assert new_etag == content_hash(edited)
        assert gzip.decompress(await again.read()) == edited


# ---------- 4. If-Modified-Since ----------
async def test_if_modified_since(tmp_path, monkeypatch):
    """`If-Modified-Since` 也支持：没改 → 304；改过（mtime 往后走）→ 200。"""
    h, p = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        first = await c.get(FILE, headers={"Accept-Encoding": "identity"})
        await first.read()
        lm = first.headers["Last-Modified"]
        same = await c.get(FILE, headers={"Accept-Encoding": "identity", "If-Modified-Since": lm})
        assert same.status == 304 and await same.read() == b""
        edited = HTML.replace("年度报告第 1 屏".encode(), "年度报告第 7 屏".encode())
        p.write_bytes(edited)
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))  # 往后一秒以上：日期精度是秒
        moved = await c.get(FILE, headers={"Accept-Encoding": "identity", "If-Modified-Since": lm})
        assert moved.status == 200 and await moved.read() == edited


# ---------- 5. Range 不参与协商 ----------
async def test_range_request_never_304(tmp_path, monkeypatch):
    """带 `Range` 且 `If-None-Match` 命中：仍旧 206 + Content-Range + 前 100 字节（RFC 9110 §14.2）。"""
    h, _ = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        first = await c.get(FILE, headers={"Accept-Encoding": "gzip"})
        etag = first.headers["ETag"]
        await first.read()
        r = await c.get(FILE, headers={"Accept-Encoding": "gzip", "Range": "bytes=0-99", "If-None-Match": etag})
        assert r.status == 206
        assert r.headers["Content-Range"] == f"bytes 0-99/{len(HTML)}"
        assert "Content-Encoding" not in r.headers
        assert await r.read() == HTML[:100]


# ---------- 6. gzip 的 200 与 304 ----------
async def test_gzip_200_and_304(tmp_path, monkeypatch):
    """带 gzip：200 照旧真压（长度自洽）；304 不带 Content-Encoding、也没有正文（不许被压成空体 200）。"""
    h, _ = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        r = await c.get(FILE, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200 and r.headers["Content-Encoding"] == "gzip"
        packed = await r.read()
        assert int(r.headers["Content-Length"]) == len(packed)
        assert gzip.decompress(packed) == HTML
        not_modified = await c.get(FILE, headers={"Accept-Encoding": "gzip", "If-None-Match": r.headers["ETag"]})
        assert not_modified.status == 304
        assert "Content-Encoding" not in not_modified.headers
        assert await not_modified.read() == b""


# ---------- 7. /raw 与 /file 同一个 ETag ----------
async def test_raw_and_file_share_etag(tmp_path, monkeypatch):
    """/raw、/file（小文本 Response 路径）、/file（FileResponse 路径）对同一文件给出同一个 ETag；
    拿 /raw 的 ETag 去问 /file 也必须 304（端上两条路混着走也不会白下）。"""
    h, _ = artifact(tmp_path)
    async with serve(h, monkeypatch) as c:
        raw = await c.get(RAW, headers={"Accept-Encoding": "gzip"})
        raw_etag = raw.headers["ETag"]
        await raw.read()
        cast = await c.get(FILE, headers={"Accept-Encoding": "gzip"})  # 小文本 → web.Response
        await cast.read()
        plain = await c.get(FILE, headers={"Accept-Encoding": "identity"})  # 不压缩 → FileResponse
        await plain.read()
        assert plain.headers["Accept-Ranges"] == "bytes"  # 仍是 FileResponse 原路径
        assert raw_etag == cast.headers["ETag"] == plain.headers["ETag"] == content_hash(HTML)
        for ae in ("gzip", "identity"):
            r = await c.get(FILE, headers={"Accept-Encoding": ae, "If-None-Match": raw_etag})
            assert r.status == 304 and await r.read() == b""


# ---------- 8. 大文件与 HEAD 行为不变 ----------
async def test_big_file_path_and_head(tmp_path, monkeypatch):
    """> 2 MiB（越过压缩上限，走 FileResponse 原路径）：200 / Range 206 都不变，ETag 仍是内容哈希；
    HEAD 带 `If-None-Match` → 304、无正文。"""
    h, _ = artifact(tmp_path, "big.html", BIG)
    async with serve(h, monkeypatch) as c:
        r = await c.get(FILE, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert "Content-Encoding" not in r.headers  # 大文件不压（正文不进内存）
        assert int(r.headers["Content-Length"]) == len(BIG)
        assert r.headers["ETag"] == content_hash(BIG)
        await r.read()
        part = await c.get(FILE, headers={"Range": "bytes=0-9"})
        assert part.status == 206 and await part.read() == BIG[:10]
        head = await c.head(FILE, headers={"If-None-Match": content_hash(BIG)})
        assert head.status == 304 and await head.read() == b""
