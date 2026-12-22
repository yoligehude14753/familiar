# 新装的灵感库不是空的：安装包不带 core/catalog/inspiration 时，用自带目录（pam/data/inspiration-seed）顶上，启动后马上同步站点，失败隔 retry_s 再试。
# 运行：cd core && uv run pytest -q tests/test_inspiration_first_sync.py（合并闸门里在 daheng 跑）
# 用 test_inspiration_remote 的站点生成器（file:// 与本机 http），再用真的随包目录做一致性与可安装检查。
from __future__ import annotations

import copy
import functools
import hashlib
import http.server
import json
import shutil
import threading
import time
from pathlib import Path

import pytest

from conftest import mk
from pam.feeds import inspiration as inspiration_module
from pam.conf import familiar_env
from pam.conf.config import load_config
from pam.feeds.inspiration import Inspiration
from pam.feeds.inspiration_catalog import PUBLIC_STATES, Catalog
from pam.feeds.inspiration_remote import SEED_DIR, RemoteCatalog
from test_inspiration import inspiration  # noqa: F401
from test_inspiration_remote import publish



# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)
def wait_idle(catalog: RemoteCatalog, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while catalog._refreshing and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not catalog._refreshing, "后台同步没结束"


def names(catalog: RemoteCatalog) -> list[str]:
    return [d["entry"]["name"] for d in catalog.documents()]


@pytest.fixture
def world(app, inspiration, tmp_path):  # noqa: F811
    """seed：自带目录（只有 sample，名字 = 示例报告）；site：站点（sample 改名为「站点上的新名字」）。"""
    _, document, package = inspiration
    seed, site = tmp_path / "seed", tmp_path / "site"
    publish(seed, package, document)
    newer = copy.deepcopy(document)
    newer["entry"]["name"] = "站点上的新名字"
    app.cfg.inspiration_index_url = (site / "index.json").as_uri()
    return app, document, package, newer, seed, site


def test_first_start_uses_bundled_seed_while_site_is_unreachable(world):
    app, document, _, _, seed, site = world
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    assert names(catalog) == ["示例报告"], "站点没有、缓存也没有：先用自带的，不是空"
    wait_idle(catalog)
    assert catalog._failed is True and names(catalog) == ["示例报告"]
    assert not (catalog.cache / "index.json").exists()


def test_first_sync_replaces_seed_and_is_cached_for_the_next_start(world):
    app, document, package, newer, seed, site = world
    publish(site, package, newer)
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    with catalog._lock:
        catalog._start_rows()
    assert [r["document"]["entry"]["name"] for r in catalog._rows.values()] == ["示例报告"], "同步前是自带的"
    catalog.documents()
    wait_idle(catalog)
    assert names(catalog) == ["站点上的新名字"] and catalog._failed is False
    assert (catalog.cache / "index.json").is_file()
    (site / "index.json").unlink()  # 下次启动站点连不上：用上次同步下来的，不退回自带的旧目录
    again = RemoteCatalog(app.cfg, None, seed=seed)
    assert names(again) == ["站点上的新名字"]


def test_newer_seed_beats_older_cache(world):
    """升级安装包后自带的目录比旧缓存新：用自带的。"""
    app, document, package, newer, seed, site = world
    publish(site, package, newer)
    first = RemoteCatalog(app.cfg, None, seed=seed)
    first.documents()
    wait_idle(first)
    assert names(first) == ["站点上的新名字"]
    (site / "index.json").unlink()
    index = json.loads((seed / "index.json").read_text())
    index["generated_at"] = "2027-01-01T00:00:00Z"
    (seed / "index.json").write_text(json.dumps(index, ensure_ascii=False))
    assert names(RemoteCatalog(app.cfg, None, seed=seed)) == ["示例报告"]


def test_failed_sync_is_retried_after_retry_s_not_refresh_s(world):
    app, _, package, newer, seed, site = world
    app.cfg.inspiration_retry_s, app.cfg.inspiration_refresh_s = 0.05, 3600
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    catalog.documents()
    wait_idle(catalog)
    assert catalog._failed is True
    publish(site, package, newer)  # 站点后来好了
    catalog.documents()  # 还没到 retry_s：不重试
    time.sleep(0.1)
    catalog.documents()  # 到点了：后台再拉
    wait_idle(catalog)
    assert names(catalog) == ["站点上的新名字"] and catalog._failed is False
    catalog._checked = time.monotonic()  # 成功后隔 refresh_s（一小时）才再拉
    (site / "index.json").unlink()
    catalog.documents()
    assert not catalog._refreshing


def test_empty_or_broken_site_never_wipes_the_catalog(world):
    app, document, package, newer, seed, site = world
    publish(site, package, newer)
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    catalog.documents()
    wait_idle(catalog)
    empty = json.loads((site / "index.json").read_text())
    empty["packages"] = []
    (site / "index.json").write_text(json.dumps(empty))
    catalog._checked = -1e9
    catalog.documents()
    wait_idle(catalog)
    assert names(catalog) == ["站点上的新名字"] and catalog._failed is True, "站点给了空目录：当作失败，继续用手上的"


def test_big_package_and_media_fall_back_to_site_by_sha(world):
    """自带目录只带图标和小包：大包、视频、gif 不在自带目录里，同步没到之前也能按 sha256 从配置的站点取。"""
    app, document, package, _, seed, site = world
    publish(site, package, document)
    for p in (seed / "packages").iterdir():
        p.unlink()
    for p in (seed / "media").rglob("*"):
        if p.is_file():
            p.unlink()
    good = (site / "index.json").read_text()
    (site / "index.json").write_text(json.dumps({"schema_version": 1, "variant": "public", "catalog_version": "x", "packages": []}))  # 同步这次拿不到
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    assert names(catalog) == ["示例报告"]
    wait_idle(catalog)
    assert catalog._failed is True
    assert catalog.asset("sample", "media/demo.gif").read_bytes() == (package / "media/demo.gif").read_bytes()
    assert catalog._package("sample").is_dir()
    assert good  # 站点的 index.json 一直是坏的，下载没靠它


def test_package_missing_everywhere_is_a_clean_error(world):
    app, document, package, _, seed, site = world
    for p in (seed / "packages").iterdir():
        p.unlink()
    catalog = RemoteCatalog(app.cfg, None, seed=seed)
    with pytest.raises(ValueError, match="package_invalid"):
        catalog._package("sample")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture
def http_site(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    root = tmp_path / "httpsite"
    root.mkdir()
    handler = functools.partial(QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield root, f"http://127.0.0.1:{server.server_address[1]}/index.json"
    server.shutdown()


def test_address_comes_from_familiar_env_and_blank_means_no_sync(world, http_site):
    app, document, package, newer, seed, _ = world
    root, url = http_site
    publish(root, package, newer)
    app.cfg.inspiration_index_url = ""
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": url})
    catalog = RemoteCatalog(app.cfg, None, seed=seed, from_env=True)
    assert catalog.index_url == url
    catalog.documents()
    wait_idle(catalog)
    assert names(catalog) == ["站点上的新名字"], "familiar.env 里的地址同步到了"
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": ""})
    assert catalog.index_url == "" and catalog._bases({"_base": ""}) == [catalog.seed_url]
    shutil.rmtree(catalog.cache)  # 上面同步下来的缓存清掉：只看自带的
    blank = RemoteCatalog(app.cfg, None, seed=seed, from_env=True)
    assert names(blank) == ["示例报告"]
    wait_idle(blank)
    assert blank._failed is False and not (blank.cache / "index.json").exists(), "写成空：不联网"
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": "http://evil.example.com/index.json"})
    assert blank.index_url == "", "不合格的地址（http 且不是本机）不用"


def test_default_address_follows_the_site_url():
    from pam.conf import config_table

    assert config_table.resolve("PAM_INSPIRATION_URL", {"PAM_SITE_URL": "https://pam.example"}) == "https://pam.example/v1/app/inspiration/index.json"
    assert config_table.validate_value("PAM_INSPIRATION_URL", config_table.default("PAM_INSPIRATION_URL")) is None


# ---------- Inspiration 选来源 ----------

def test_auto_uses_bundled_dir_when_present_and_remote_when_not(app, tmp_path, monkeypatch):
    here = tmp_path / "bundled"
    here.mkdir()
    monkeypatch.setattr(inspiration_module, "BUNDLED", here)
    assert type(mk(app, Inspiration).catalog) is Catalog
    monkeypatch.setattr(inspiration_module, "BUNDLED", tmp_path / "not-there")
    assert type(mk(app, Inspiration).catalog) is RemoteCatalog
    app.cfg.inspiration_source = "local"
    assert type(mk(app, Inspiration).catalog) is Catalog


def test_fresh_install_has_a_library_offline_and_can_add_a_bundled_package(app, tmp_path, monkeypatch):
    """新用户安装后（安装包没有 core/catalog，站点又连不上）：列表有内容，自带的小包能直接添加，大包要等站点时给明确的错。"""
    monkeypatch.setattr(inspiration_module, "BUNDLED", tmp_path / "not-there")
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": "http://127.0.0.1:9/index.json"})
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    service = mk(app, Inspiration)
    service.sync_start()
    entries = service.list()["entries"]
    seed_rows = json.loads((SEED_DIR / "index.json").read_text())["packages"]
    assert len(entries) == len(seed_rows) > 0
    assert all(e["name"] and e["intro"] and e["market_category"] for e in entries)
    bundled = next(r for r in seed_rows if (SEED_DIR / r["package"]["url"]).is_file())
    remote_only = next((r for r in seed_rows if not (SEED_DIR / r["package"]["url"]).is_file()), None)
    assert service.add(bundled["id"])["enabled"] is True
    if remote_only:
        with pytest.raises(ValueError, match="package_invalid"):
            service.add(remote_only["id"])
        assert service.get(remote_only["id"])["entry"]["id"] == remote_only["id"], "没装上也能看详情"


# ---------- 随包的自带目录 ----------

def test_shipped_seed_is_consistent_and_every_bundled_package_unpacks(app, tmp_path):
    index = json.loads((SEED_DIR / "index.json").read_bytes())
    rows, _ = RemoteCatalog._parse((SEED_DIR / "index.json").read_bytes(), SEED_DIR.as_uri())
    assert len(rows) == len(index["packages"]) >= 1, "自带目录里每一条都过结构检查"
    assert all(r["document"]["entry"]["publish_state"] in PUBLIC_STATES for r in rows.values())
    app.cfg.inspiration_index_url = ""
    catalog = RemoteCatalog(app.cfg, None, seed=SEED_DIR, from_env=True)
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": ""})
    bundled = 0
    for cid, row in rows.items():
        blob = SEED_DIR / row["package"]["url"]
        if blob.is_file():
            bundled += 1
            assert hashlib.sha256(blob.read_bytes()).hexdigest() == row["package"]["sha256"], cid
            assert catalog._package(cid).is_dir(), f"{cid} 的自带包校验、解压都要过"
        media = row["document"].get("media") or {}
        card = media.get("icon") or media.get("poster")  # 卡片上显示的图：随包带，没有断图
        if card:
            data = (SEED_DIR / row["files"][card]["url"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == row["files"][card]["sha256"], cid
    assert bundled >= 10, "小包随包带，离线也有一批能直接用"
    assert sum(p.stat().st_size for p in SEED_DIR.rglob("*") if p.is_file()) < 12 * 1024 * 1024, "自带目录别长成大包"


def test_shipped_seed_matches_source_catalog_when_it_exists():
    """开发时改了内置目录要重跑 core/scripts/build_inspiration_seed.py；目录只在内容仓库时（内置目录删掉后）这条跳过。"""
    if not inspiration_module.BUNDLED.is_dir():
        pytest.skip("源码里没有内置目录")
    source = {e["id"] for e in Catalog(inspiration_module.BUNDLED).entries()}
    seed = {r["id"] for r in json.loads((SEED_DIR / "index.json").read_text())["packages"]}
    assert seed == source, f"自带目录过期：多 {sorted(seed - source)}，少 {sorted(source - seed)}（重跑 build_inspiration_seed.py）"


def test_config_toml_retry_s_is_read(tmp_path):
    (tmp_path / "config.toml").write_text('[inspiration]\nretry_s = 7\n')
    assert load_config(tmp_path).inspiration_retry_s == 7


def test_startup_syncs_the_site_once_even_with_the_directory_thread(app, tmp_path, monkeypatch):
    """启动时 sync_start 和「常驻提示里的目录」线程同时碰目录：站点 index 只拉一次。"""
    monkeypatch.setattr(inspiration_module, "BUNDLED", tmp_path / "not-there")
    inspiration_module._DIRECTORY.clear()
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": "http://127.0.0.1:9/index.json"})
    calls: list[str] = []

    def fetch(self, url, limit):
        calls.append(url)
        raise OSError("offline")

    monkeypatch.setattr(RemoteCatalog, "_fetch", fetch)
    service = mk(app, Inspiration)
    service.sync_start()
    service.directory()
    deadline = time.monotonic() + 10
    while (inspiration_module._DIRECTORY_BUSY or service.catalog._refreshing) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert calls == ["http://127.0.0.1:9/index.json"]
    assert len(service.directory() or []) > 0, "站点连不上，提示里的目录也是自带的那批"
