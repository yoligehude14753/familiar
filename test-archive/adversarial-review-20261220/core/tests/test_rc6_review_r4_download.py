"""R4-19/R5-12：/file?sha256= 的哈希校验与实际字节来自同一快照；Range/If-Range/206/416，换版同步点确实执行。"""
import asyncio
import hashlib
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request
from test_artifact_file_compress import handler_for, HTML, URL
from pam.entry import files_http


@pytest.mark.parametrize("variant", ["same", "already_updated", "updated_during_read"])
async def test_r4_artifact_download_sha_snapshot(tmp_path: Path, monkeypatch, variant: str):
    root = tmp_path
    A = HTML
    B = b"B" * len(A)
    h = handler_for(root, "annual.html", A)
    row = h.db.row
    p = h.ws.path(row["path"])
    new = root / "new.html"
    new.write_bytes(B)
    request = make_mocked_request("GET", URL + "?sha256=" + hashlib.sha256(A).hexdigest(), headers={"Accept-Encoding": "gzip"})
    original = Path.read_bytes
    hits: list[int] = []
    def swap(path):
        if path == p:
            hits.append(1)
            if variant == "already_updated":
                new.replace(p)
            data = original(path)
            if variant == "updated_during_read":
                new.replace(p)
            return data
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", swap)
    result = await asyncio.wait_for(h._artifact_file(row, req=request), 10)
    assert hits == [1], "versioned download must execute the single read_bytes snapshot point"
    if variant == "already_updated":
        assert result.status == 409 and getattr(result, "body", b"") != B
    else:
        assert result.status == 200 and result.body == A and result.body != B


async def test_r5_versioned_range_etag_206_and_416(tmp_path: Path):
    h = handler_for(tmp_path, "annual.html", HTML)
    row = h.db.row
    target = URL + "?sha256=" + hashlib.sha256(HTML).hexdigest()
    req = make_mocked_request("GET", target, headers={"Range": "bytes=100-199", "Accept-Encoding": "identity"})
    res = await h._artifact_file(row, req=req)
    assert res.status == 206 and res.body == HTML[100:200]
    assert res.headers["Content-Range"] == f"bytes 100-199/{len(HTML)}"
    assert res.headers["ETag"] == f'"{hashlib.sha256(HTML).hexdigest()}"' and res.headers["Accept-Ranges"] == "bytes"
    bad = make_mocked_request("GET", target, headers={"Range": f"bytes={len(HTML) + 1000}-", "Accept-Encoding": "identity"})
    res2 = await h._artifact_file(row, req=bad)
    assert res2.status == 416 and res2.headers["Content-Range"] == f"bytes */{len(HTML)}"


async def test_r6_large_versioned_if_range_head_and_temp_cleanup(tmp_path: Path, monkeypatch):
    """R6-07/08：>4MiB 真 HTTP；If-Range 正确日期/ETag 206，错误 200 完整，越界416，HEAD200，全过程无临时残留。"""
    import glob, tempfile
    from test_artifact_file_compress import serve
    data = b"A" * (4 * 1024 * 1024 + 100)
    sha = hashlib.sha256(data).hexdigest()
    target = URL + "?sha256=" + sha
    pattern = tempfile.gettempdir() + "/pam-artifact-sha-*"
    before = set(glob.glob(pattern))
    h = handler_for(tmp_path, "big.bin", data)
    async with serve(h, monkeypatch) as c:
        r = await c.get(target, headers={"Range": "bytes=100-199", "Accept-Encoding": "identity"})
        body = await r.read()
        etag = r.headers["ETag"]; lastmod = r.headers["Last-Modified"]
        assert r.status == 206 and body == data[100:200] and etag == f'"{sha}"'
        assert r.headers["Content-Range"] == f"bytes 100-199/{len(data)}"
        for validator, expect in ((etag, 206), (lastmod, 206), ('"deadbeef"', 200), ("Wed, 01 Jan 2000 00:00:00 GMT", 200)):
            got = await c.get(target, headers={"Range": "bytes=100-199", "If-Range": validator, "Accept-Encoding": "identity"})
            payload = await got.read()
            assert got.status == expect, (validator, got.status)
            assert payload == (data[100:200] if expect == 206 else data)
        bad = await c.get(target, headers={"Range": f"bytes={len(data) + 10}-", "Accept-Encoding": "identity"})
        await bad.read()
        assert bad.status == 416 and bad.headers["Content-Range"] == f"bytes */{len(data)}"
        head = await c.head(target)
        await head.read()
        assert head.status == 200 and head.headers["Content-Length"] == str(len(data))
        # 跨时间重复请求同一版本 Last-Modified 稳定，继续可续传
        again = await c.get(target, headers={"Range": "bytes=100-199", "If-Range": lastmod, "Accept-Encoding": "identity"})
        assert again.status == 206 and await again.read() == data[100:200]
    await asyncio.sleep(0.05)
    assert set(glob.glob(pattern)) - before == set()


@pytest.mark.parametrize("size", [123_456, 4 * 1024 * 1024 + 100])
async def test_r7_invalid_sha_is_409_for_small_and_large(tmp_path: Path, size: int):
    data = b"x" * size
    h = handler_for(tmp_path, "v.bin", data)
    row = h.db.row
    good = hashlib.sha256(data).hexdigest()
    for query, expected in (("?sha256=" + good, 200), ("?sha256=" + "0" * 64, 409), ("?sha256=not-a-sha", 409)):
        req = make_mocked_request("GET", URL + query, headers={"Accept-Encoding": "identity"})
        res = await h._artifact_file(row, req=req)
        assert res.status == expected, (size, query, res.status)
