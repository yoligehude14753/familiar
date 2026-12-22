# 灵感目录校验缓存与线程池（bugs-0.3.9.2 K2：inspiration.list 在事件循环里把整个目录 validate 两遍，卡 0.5–1 s）。
# 运行：PYTHONPATH=core/src:diary/src python -m pytest core/tests/test_inspiration_list_cache.py
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time

import pytest

from conftest import mk
from pam.feeds.inspiration import Inspiration
from pam.feeds.inspiration_catalog import Catalog
from test_inspiration_catalog import package

LAT_SCALE = float(os.environ.get("PAM_TEST_LAT_SCALE", "1"))  # 同 test_robustness：负载高的机器上按倍数放大


def many(tmp_path, n=30, extra=60):
    """n 个已发布包，每个多带 extra 个参考文件（照线上：96 包 / 2792 文件）。"""
    root, first, data = package(tmp_path, state="published")
    for i in range(extra):
        (first / "references").mkdir(exist_ok=True)
        (first / "references" / f"r{i:03d}.txt").write_text("x" * i)
    for i in range(1, n):
        cid = f"proposal-{i:02d}"
        shutil.copytree(first, root / cid)
        doc = json.loads((root / cid / "catalog.json").read_text())
        doc["entry"]["id"] = cid
        (root / cid / "catalog.json").write_text(json.dumps(doc, ensure_ascii=False))
    return root, data


def count_validate(monkeypatch):
    calls = []
    real = Catalog.validate

    def spy(package_dir, external=frozenset()):
        calls.append(package_dir.name)
        return real(package_dir, external)

    monkeypatch.setattr(Catalog, "validate", staticmethod(spy))
    return calls


def test_list_validates_each_package_once_and_reuses_until_files_change(tmp_path, monkeypatch):
    root, data = many(tmp_path, n=5, extra=3)
    calls = count_validate(monkeypatch)
    catalog = Catalog(root)

    documents = catalog.documents()
    version = catalog.version(documents)
    assert len(documents) == 5 and sorted(calls) == sorted(d["entry"]["id"] for d in documents)
    calls.clear()
    assert catalog.version() == version and len(catalog.entries()) == 5
    assert calls == []  # 没变化：只比指纹，不再 validate

    # 改 catalog.json（大小不变、同一毫秒内也算）→ 只重校这一个包，内容随之更新
    doc = json.loads((root / "proposal-01" / "catalog.json").read_text())
    doc["entry"]["name"] = doc["entry"]["name"].upper()
    (root / "proposal-01" / "catalog.json").write_text(json.dumps(doc, ensure_ascii=False))
    assert catalog.get("proposal-01")["entry"]["name"] == doc["entry"]["name"]
    assert calls == ["proposal-01"] and catalog.version() != version
    calls.clear()

    # 声明的 fixture 被删 → 重校后不再公开
    (root / "proposal-02" / "fixtures" / "brief.pdf").unlink()
    assert [e["id"] for e in catalog.entries()] == ["proposal-01", "proposal-03", "proposal-04", "proposal-demo"]
    assert calls == ["proposal-02"]
    calls.clear()

    # 包里换进一个逃逸的符号链接 → 也能发现
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (root / "proposal-03" / "references" / "leak.txt").symlink_to(outside)
    assert "proposal-03" not in [e["id"] for e in catalog.entries()]
    assert calls == ["proposal-03"]


def test_cached_documents_are_copies(tmp_path):
    root, data = many(tmp_path, n=1, extra=0)
    catalog = Catalog(root)
    catalog.get("proposal-demo")["entry"]["name"] = "被调用方改掉"
    assert catalog.get("proposal-demo")["entry"]["name"] == data["entry"]["name"]


def test_cached_list_is_much_faster_than_first_validation(tmp_path):
    root, _ = many(tmp_path, n=30, extra=60)
    catalog = Catalog(root)
    t0 = time.perf_counter()
    first = catalog.documents()
    catalog.version(first)
    cold = time.perf_counter() - t0
    t0 = time.perf_counter()
    again = catalog.documents()
    catalog.version(again)
    warm = time.perf_counter() - t0
    assert len(first) == len(again) == 30
    assert warm < cold / 2, (cold, warm)
    assert warm < 0.5 * LAT_SCALE, warm


async def test_inspiration_list_rpc_does_not_block_the_event_loop(app, tmp_path, monkeypatch):
    from pam.entry.rpc import Rpc

    root, _ = many(tmp_path, n=3, extra=0)
    service = mk(app, Inspiration)
    service.catalog = Catalog(root)
    app.inspiration = service
    app.modules.set("inspiration", True)
    real = Catalog.documents
    stall = 0.6 * LAT_SCALE

    def slow(self):
        time.sleep(stall)  # 模拟冷目录的同步校验
        return real(self)

    monkeypatch.setattr(Catalog, "documents", slow)
    r = Rpc(app, background=lambda c: None)
    gaps, stop = [], asyncio.Event()

    async def ticker():
        last = time.perf_counter()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    listed, recs = await asyncio.gather(r.call("inspiration.list", {}), asyncio.to_thread(service.recommendations))
    stop.set()
    await tick
    assert len(listed["entries"]) == 3 and len(recs["entries"]) == 3
    assert max(gaps) < stall / 2, max(gaps)  # 放在事件循环上跑的话这里至少是 stall


async def test_public_catalog_http_matches_list(app, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    from pam.entry.gateway import Gateway

    root, _ = many(tmp_path, n=2, extra=0)
    service = mk(app, Inspiration)
    service.catalog = Catalog(root)
    app.inspiration = service
    app.modules.set("inspiration", True)
    async with TestClient(TestServer(Gateway(app).make_app())) as client:
        body = await (await client.get("/v1/inspiration/catalog", params={"query": "proposal-01"})).json()
    assert [e["id"] for e in body["entries"]] == ["proposal-01"]
    assert body["catalog_version"] == service.list()["catalog_version"]


@pytest.mark.parametrize("missing", ["skill.yaml", "SKILL.md"])
def test_removing_a_validated_text_file_revalidates(tmp_path, missing):
    root, _ = many(tmp_path, n=1, extra=0)
    catalog = Catalog(root)
    assert catalog.entries()
    (root / "proposal-demo" / missing).unlink()
    assert catalog.entries() == []
