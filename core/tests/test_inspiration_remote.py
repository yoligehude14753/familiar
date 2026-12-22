# 灵感库 remote 来源测试：只拉 index、包和媒体按需下载并校验 sha256、离线用缓存、坏包不进缓存、/inspiration/ 站点鉴权。
# 运行：cd core && uv run pytest -q tests/test_inspiration_remote.py
# 使用 test_inspiration.py 的 inspiration 夹具（临时规范包），在 tmp 里按 docs/design/inspiration-external.md 生成站点，走 file:// 地址。
from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from pam.conf.config import load_config
from pam.feeds.inspiration_remote import RemoteCatalog
from test_inspiration import inspiration  # noqa: F401

MEDIA = ("media/demo.gif", "media/poster.png", "media/demo.mp4")


def tar_package(package: Path, members: list[tuple[str, bytes]] | None = None) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        items = members if members is not None else [
            (f"{package.name}/{p.relative_to(package).as_posix()}", p.read_bytes())
            for p in sorted(package.rglob("*")) if p.is_file() and p.relative_to(package).as_posix() not in MEDIA]
        for name, data in items:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def publish(site: Path, package: Path, document: dict, pkg: bytes | None = None, **row_extra) -> dict:
    """按契约写 site/index.json、packages/、media/；返回 index 条目。"""
    pkg = pkg if pkg is not None else tar_package(package)
    digest = hashlib.sha256(pkg).hexdigest()
    url = f"packages/{package.name}-{digest[:16]}.tar.gz"
    (site / "packages").mkdir(parents=True, exist_ok=True)
    (site / url).write_bytes(pkg)
    files = {}
    for rel in MEDIA:
        data = (package / rel).read_bytes()
        target = site / "media" / package.name / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        files[rel] = {"url": f"media/{package.name}/{rel}", "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    row = {"id": package.name, "version": document["entry"]["version"], "publish_state": document["entry"]["publish_state"],
           "public": True, "package": {"url": url, "sha256": digest, "bytes": len(pkg)}, "files": files,
           "texts": {"intro_zh": "远程卡片介绍", "intro_en": "Remote intro", "description": "远程详情"}, "document": document, **row_extra}
    (site / "index.json").write_text(json.dumps({"schema_version": 1, "variant": "full", "catalog_version": "v-" + digest[:8],
                                                 "generated_at": "2026-11-05T00:00:00Z", "packages": [row]}, ensure_ascii=False))
    return row


@pytest.fixture
def remote(app, inspiration):  # noqa: F811
    service, document, package = inspiration
    site = app.cfg.data_dir / "inspiration-site"
    publish(site, package, document)
    app.cfg.inspiration_source = "remote"
    service.catalog = RemoteCatalog(app.cfg, service._verify_run)
    return service, document, package, site


def test_default_source_is_auto_and_bad_value_is_rejected(tmp_path):
    cfg = load_config(tmp_path / "a")
    assert (cfg.inspiration_source, cfg.inspiration_retry_s) == ("auto", 30)
    (tmp_path / "b").mkdir()
    (tmp_path / "b/config.toml").write_text('[inspiration]\nsource = "cloud"\n')
    with pytest.raises(ValueError, match="auto、local 或 remote"):
        load_config(tmp_path / "b")
    (tmp_path / "c").mkdir()
    (tmp_path / "c/config.toml").write_text('[inspiration]\nsource = "remote"\nindex_url = "https://x.test/inspiration/index.json"\nrefresh_s = 60\n')
    cfg = load_config(tmp_path / "c")
    assert (cfg.inspiration_source, cfg.inspiration_index_url, cfg.inspiration_refresh_s) == ("remote", "https://x.test/inspiration/index.json", 60)


def test_list_and_detail_use_index_without_downloading(remote):
    service, _, _, site = remote
    listed = service.list()["entries"]
    assert [e["id"] for e in listed] == ["sample"]
    assert listed[0]["intro"] == "远程卡片介绍" and listed[0]["description"] == "远程详情"
    assert service.catalog.version().startswith("v-")
    detail = service.get("sample")
    assert detail["media"]["gif"] == "/v1/inspiration/assets/sample/media/demo.gif"
    assert not (service.catalog.cache / "packages").exists(), "列表和详情不下载包"
    assert (service.catalog.cache / "index.json").is_file()


def test_add_downloads_verifies_and_caches_package(remote):
    service, document, _, site = remote
    assert service.add("sample")["enabled"] is True
    cached = list((service.catalog.cache / "packages").glob("*/sample/SKILL.md"))
    assert len(cached) == 1
    assert service.prepare("sample")["readiness"]["ready"] is True
    # 已缓存：站点删掉包也能用
    for p in (site / "packages").iterdir():
        p.unlink()
    assert service.catalog.get_for_run("sample")["entry"]["id"] == "sample"


def test_media_asset_is_downloaded_by_sha_and_fixture_comes_from_package(remote):
    service, _, package, _ = remote
    gif = service.catalog.asset("sample", "media/demo.gif")
    assert gif.read_bytes() == (package / "media/demo.gif").read_bytes() and gif.suffix == ".gif"
    assert gif.parent == service.catalog.cache / "files"
    assert service.catalog.asset("sample", "fixtures/input.txt").read_text() == "真实示例材料"
    with pytest.raises(KeyError):
        service.catalog.asset("sample", "scripts/do_not_run.py")


def test_sha_mismatch_is_rejected_and_not_cached(remote):
    service, _, _, site = remote
    target = next((site / "packages").iterdir())
    target.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="sha256"):
        service.add("sample")
    assert not list((service.catalog.cache / "packages").glob("*/sample"))
    (site / "media/sample/media/demo.gif").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="sha256"):
        service.catalog.asset("sample", "media/demo.gif")


def test_package_must_match_index_document(remote):
    service, document, package, site = remote
    changed = json.loads((package / "catalog.json").read_text())
    changed["entry"]["summary"] = "包里改了但 index 没改"
    pkg = tar_package(package, [(f"sample/{p.relative_to(package).as_posix()}",
                                 json.dumps(changed, ensure_ascii=False).encode() if p.name == "catalog.json" else p.read_bytes())
                                for p in sorted(package.rglob("*")) if p.is_file() and p.relative_to(package).as_posix() not in MEDIA])
    publish(site, package, document, pkg=pkg)
    service.catalog = RemoteCatalog(service.app.cfg, service._verify_run)
    with pytest.raises(ValueError, match="与 index 不一致"):
        service.add("sample")


def test_unsafe_tar_members_are_rejected(remote):
    service, document, package, site = remote
    for name in ("../escape.txt", "other/catalog.json", "/abs.txt"):
        publish(site, package, document, pkg=tar_package(package, [("sample/SKILL.md", b"# x"), (name, b"x")]))
        service.catalog = RemoteCatalog(service.app.cfg, service._verify_run)
        with pytest.raises(ValueError, match="不安全"):
            service.add("sample")
    assert not (site.parent / "escape.txt").exists()


def test_offline_uses_cached_index_and_bad_index_keeps_cache(remote):
    service, _, _, site = remote
    assert len(service.list()["entries"]) == 1
    (site / "index.json").unlink()
    fresh = RemoteCatalog(service.app.cfg, service._verify_run)
    service.catalog = fresh
    assert [e["id"] for e in service.list()["entries"]] == ["sample"], "站点不可用时用缓存"
    (site / "index.json").write_text(json.dumps({"schema_version": 2, "variant": "full", "catalog_version": "x", "packages": []}))
    fresh._checked = -1e9
    assert len(service.list()["entries"]) == 1, "格式不对的 index 不替换缓存"
    (site / "index.json").write_text(json.dumps({"schema_version": 1, "variant": "public", "catalog_version": "x", "packages": []}))
    fresh._checked = -1e9
    assert len(service.list()["entries"]) == 1, "公开版 index 不能当完整版用"


def test_nothing_cached_and_offline_is_empty(app, tmp_path):
    app.cfg.inspiration_index_url = str(tmp_path / "missing/index.json")
    catalog = RemoteCatalog(app.cfg)
    assert catalog.entries() == [] and catalog.version() == ""


def test_invalid_rows_and_non_public_states_are_dropped(remote):
    service, document, package, site = remote
    row = publish(site, package, document)
    bad = {**row, "id": "../x"}
    blocked = json.loads(json.dumps(row))
    blocked["id"] = blocked["document"]["entry"]["id"] = "blocked-one"
    blocked["document"]["entry"]["publish_state"] = "blocked"
    index = json.loads((site / "index.json").read_text())
    index["packages"] += [bad, blocked, row]
    (site / "index.json").write_text(json.dumps(index, ensure_ascii=False))
    service.catalog = RemoteCatalog(service.app.cfg, service._verify_run)
    assert sorted(service.catalog._load()) == ["blocked-one", "sample"]
    assert [e["id"] for e in service.list()["entries"]] == ["sample"]
    with pytest.raises(KeyError):
        service.get("blocked-one")


def test_urls_must_stay_under_site(remote):
    service, *_ = remote
    for url in ("../outside.json", "file:///etc/passwd", "https://evil.test/x", "media/a?x=1"):
        with pytest.raises(ValueError, match="越界"):
            service.catalog._url(url)
    assert service.catalog._url("media/sample/media/demo.gif").endswith("/inspiration-site/media/sample/media/demo.gif")


async def test_http_catalog_assets_and_site_route(app, remote):
    from aiohttp.test_utils import TestClient, TestServer
    from pam.entry.gateway import Gateway

    service, _, package, site = remote
    (site / "index.html").write_text("<!doctype html><title>insp</title>")
    (site.parent / "secret.txt").write_text("outside")
    login = app.auth.login("node-a", "web", "Web", allow_auto=True)
    client = TestClient(TestServer(Gateway(app).make_app()))
    await client.start_server()
    try:
        catalog = await (await client.get("/v1/inspiration/catalog")).json()
        assert [e["id"] for e in catalog["entries"]] == ["sample"] and catalog["catalog_version"].startswith("v-")
        asset = await client.get("/v1/inspiration/assets/sample/media/demo.gif")
        assert asset.status == 200 and await asset.read() == (package / "media/demo.gif").read_bytes()
        # 本机（回环 + core.json 口令）+ auto_login：免令牌；对端是回环这件事本身不再算本机
        assert (await client.get("/inspiration/")).status == 401
        page = await client.get("/inspiration/", headers={"X-Pam-Local": app.local_token})
        assert page.status == 200 and "insp" in await page.text() and page.headers["Cache-Control"] == "no-cache"
        assert (await client.get("/inspiration", allow_redirects=False)).headers["Location"] == "/inspiration/"
        from yarl import URL

        for escape in ("/inspiration/../secret.txt", "/inspiration/%2e%2e/secret.txt", "/inspiration/%2E%2E%2Fsecret.txt"):
            resp = await client.session.get(URL(str(client.make_url("")).rstrip("/") + escape, encoded=True),
                                            headers={"X-Pam-Local": app.local_token})
            assert "outside" not in await resp.text(), escape
            if resp.url.path.startswith("/inspiration/"):
                assert resp.status == 404, escape
        # 公网入口：要令牌；?access_token= 换成同路径 cookie，后续请求靠 cookie
        public = {"CF-Connecting-IP": "203.0.113.9"}
        assert (await client.get("/inspiration/index.json", headers=public)).status == 401
        first = await client.get(f"/inspiration/?access_token={login['access_token']}", headers=public)
        assert first.status == 200
        cookie = first.cookies["pam_insp"]
        assert cookie["path"] == "/inspiration/" and cookie["httponly"] and cookie["samesite"] == "Strict"
        again = await client.get("/inspiration/index.json", headers=public)
        assert again.status == 200 and (await again.json())["variant"] == "full"
        client.session.cookie_jar.clear()
        assert (await client.get("/inspiration/index.json", headers={**public, "Authorization": "Bearer " + login["access_token"]})).status == 200
        assert (await client.get("/inspiration/index.json", headers={**public, "Authorization": "Bearer nope"})).status == 401
        # 模块关掉：站点和接口都 404
        app.modules.set("inspiration", False)
        assert (await client.get("/inspiration/")).status == 404
        assert (await client.get("/v1/inspiration/catalog")).status == 404
    finally:
        await client.close()


def test_stale_index_refreshes_in_background(remote, monkeypatch):
    """T-413：已经拉过一次之后，过期了也先用手上的、在后台线程里重拉，调用方不等网络。"""
    import threading
    import time

    service, *_ = remote
    catalog = service.catalog
    assert "sample" in catalog._load()
    gate, calls = threading.Event(), []

    def slow(url, limit):
        calls.append(threading.current_thread().name)
        gate.wait(5)
        raise OSError("offline")

    monkeypatch.setattr(catalog, "_fetch", slow)
    catalog._checked = -1e9
    t0 = time.monotonic()
    assert "sample" in catalog._load() and "sample" in catalog._load()
    assert time.monotonic() - t0 < 1, "过期的 index 不在调用方线程里拉"
    gate.set()
    for t in threading.enumerate():
        if t.name == "inspiration.index":
            t.join(10)
    assert not catalog._refreshing
    assert calls == ["inspiration.index"], "只起一个后台拉取"


async def test_rpc_runs_catalog_work_off_the_event_loop(app, remote, monkeypatch):
    """T-413：取详情、添加、停用、预备示例都在线程池里做（远端目录可能要下载包），事件循环不卡。"""
    import threading

    from pam.entry.rpc import Rpc

    service, *_ = remote
    seen = []
    for name in ("get", "add", "set_enabled", "prepare"):
        real = getattr(service, name)
        monkeypatch.setattr(service, name, lambda *a, _r=real, _n=name, **k: (seen.append((_n, threading.current_thread() is threading.main_thread())), _r(*a, **k))[1])
    r = Rpc(app, background=lambda c: None)
    await r.call("inspiration.get", {"catalog_id": "sample"})
    await r.call("inspiration.add", {"catalog_id": "sample"})
    await r.call("inspiration.set_enabled", {"catalog_id": "sample", "enabled": False})
    await r.call("inspiration.demo.prepare", {"catalog_id": "sample"})
    assert seen and all(not main for _, main in seen), seen


# ---------- 站点令牌不跟着跳转去别的主机 ----------
def test_token_is_dropped_on_cross_origin_redirect_but_kept_same_origin():
    import urllib.request

    from pam.feeds.inspiration_remote import _SameOriginAuth

    def redirect(to: str):
        req = urllib.request.Request("https://site.example/inspiration/index.json", headers={"Authorization": "Bearer t0k"})
        return _SameOriginAuth().redirect_request(req, None, 302, "Found", {}, to)

    assert redirect("https://cdn.evil.example/index.json").get_header("Authorization") is None
    assert redirect("http://site.example/index.json").get_header("Authorization") is None  # 降到 http 也不带
    assert redirect("https://site.example/inspiration/v2/index.json").get_header("Authorization") == "Bearer t0k"
