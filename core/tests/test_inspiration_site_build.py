# 官方站点上的灵感目录（core/scripts/build_inspiration_seed.py --site，ops/inspiration_site.sh）：用真的内置目录生成一份完整站点，放在 /v1/app/inspiration/ 路径下起一个本机 http，
# 让 Core 的 RemoteCatalog 像新装用户那样同步它，验证：index 契约能被 Core 接受、全部公开条目都在、大包（自带目录里没有的）能下载安装、媒体按内容寻址地址能取到且 sha 对，
# 包和媒体的地址都带内容哈希；站点和自带目录对外内容都脱敏过且扫描零命中（工作机路径、内部主机名 / 内网地址、账户名、个人邮箱换成通用占位，记着的文件哈希同步改），
# 脱敏后的包能像新装用户那样同步并安装、包内脚本仍可解析；自带目录的生成方式没被改动（默认模式逐字节同提交的那份）。
# 运行：cd core && uv run pytest -q tests/test_inspiration_site_build.py（约 30 秒，建站点 10 秒左右）
from __future__ import annotations

import functools
import hashlib
import http.server
import importlib.util
import json
import re
import shutil
import sys
import threading
from pathlib import Path

import pytest

from conftest import mk
from inspiration_state import states
from pam.feeds import inspiration as inspiration_module
from pam.conf import familiar_env
from pam.feeds.inspiration import Inspiration
from pam.feeds.inspiration_catalog import PUBLIC_STATES
from pam.feeds.inspiration_remote import RemoteCatalog
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

CORE = Path(__file__).resolve().parents[1]
CATALOG = CORE / "catalog" / "inspiration"
SEED = CORE / "src" / "pam" / "data" / "inspiration-seed"
SCRIPT = CORE / "scripts" / "build_inspiration_seed.py"
OPS = CORE.parent / "ops"

pytestmark = pytest.mark.skipif(not CATALOG.is_dir(), reason="没有内置灵感目录（安装包里的源码）")

spec = importlib.util.spec_from_file_location("build_inspiration_seed", SCRIPT)
build_seed = importlib.util.module_from_spec(spec)
sys.modules["build_inspiration_seed"] = build_seed
spec.loader.exec_module(build_seed)
rules = build_seed.rules


@pytest.fixture(scope="module")
def public_ids():
    # 直接读源条目的发布状态，导出时校验失败导致的漏包也必须被发现。
    source = states(CATALOG, (p.parent.name for p in CATALOG.glob("*/catalog.json")))
    return {key for key, state in source.items() if state in PUBLIC_STATES}


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("insp-site")
    out = root / "v1" / "app" / "inspiration"
    result = build_seed.build(CATALOG, out, 100, "2026-11-16T07:00:00Z", site=True)
    result["scan"] = rules.scan_dir(out)
    return root, out, result


@pytest.fixture(scope="module")
def server(site):
    root = site[0]
    handler = functools.partial(QuietHandler, directory=str(root))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1/app/inspiration"
    httpd.shutdown()


def test_site_has_every_public_entry_with_full_packages_and_all_media(site, public_ids):
    _, out, result = site
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert index["schema_version"] == 1 and index["variant"] == "full"
    seed = json.loads((SEED / "index.json").read_text(encoding="utf-8"))
    assert sorted(r["id"] for r in index["packages"]) == sorted(public_ids) == sorted(r["id"] for r in seed["packages"]), "源目录、站点和自带目录是同一批公开条目"
    assert index["catalog_version"] == seed["catalog_version"], "内容相同 → 目录版本相同（端上不会误判有更新）"
    assert result["packages_bundled"] == len(index["packages"]) and result["packages_remote_only"] == 0, "站点上没有因体积被省掉的包"
    for row in index["packages"]:
        data = (out / row["package"]["url"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["package"]["sha256"] and len(data) == row["package"]["bytes"]
        assert re.fullmatch(rf"packages/{re.escape(row['id'])}-{row['package']['sha256'][:16]}\.tar\.gz", row["package"]["url"]), "包地址带内容哈希"
        for rel, item in row["files"].items():
            blob = (out / item["url"]).read_bytes()
            assert hashlib.sha256(blob).hexdigest() == item["sha256"] and len(blob) == item["bytes"], f"{row['id']}/{rel}"
            assert re.fullmatch(rf"media/{re.escape(row['id'])}/{item['sha256'][:16]}-[^/]+", item["url"]), "媒体地址带内容哈希"
    on_disk = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()} - {"index.json"}
    referenced = {r["package"]["url"] for r in index["packages"]} | {i["url"] for r in index["packages"] for i in r["files"].values()}
    assert on_disk == referenced, "没有多余文件，也没有悬空地址"


def test_site_and_shipped_seed_scan_with_zero_hits(site, public_ids):
    """脱敏后：站点目录和安装包自带的目录，对外内容（index、包里每个文件、媒体字节）零命中：密钥 / 绝对路径 / 内部主机名和 IP / 个人信息。"""
    scan = site[2]["scan"]
    assert scan["ok"] and scan["hits"] == {}, scan["found"][:5]
    assert scan["scanned"]["text"] > 1000 and scan["scanned"]["binary"] > 100 and scan["scanned"]["entries"] == len(public_ids)
    shipped = rules.scan_dir(SEED)
    assert shipped["ok"], shipped["found"][:5]
    assert site[2]["sanitized"]["files_changed"] > 0, "这份目录确实有东西被脱敏过（不是扫描什么都没扫到）"


@pytest.mark.parametrize("text,category", [
    ("看 /Users/someone/work/x.py", "path"), ("在 /home/alice/proj", "path"), (r"C:\Users\bob\Desktop\a", "path"), ('"C:\\\\Users\\\\bob\\\\a"', "path"),
    ("~/Documents/notes/a.md", "path"), ("/private/var/folders/x/T", "path"),
    ("跑在 heyi 上", "host"), ("ssh daheng", "host"), ("Sunny 机器", "host"), ("http://10.1.2.3:8080", "host"), ("192.168.0.9", "host"), ("100.100.1.1", "host"),
    ("172.20.1.1", "host"), ("1-2-3-4.sslip.io", "host"),
    ("sk-" + "a" * 30, "secret"), ("ghp_" + "b" * 36, "secret"), ("-----BEGIN RSA PRIVATE KEY-----", "secret"), ("Bearer " + "c" * 30, "secret"),
    ("mail me@corp.cn", "personal"), ("yoligehude", "personal"),
])
def test_rules_flag_and_replace_each_kind_of_private_text(text, category):
    assert category in rules.scan_text(text), text
    if category != "secret":  # 密钥不替换，直接让生成失败
        replaced = rules.sanitize_text(text)
        assert not rules.scan_text(replaced), (text, replaced)


@pytest.mark.parametrize("text", [
    "https://example.com/home/page", "see /usr/home/x.txt", "standard/home/shop", "react@18.2.0", "name@example.com", "100.1.1.101", "172.32.0.1", "10.1.2",
    "sunnyside heyiyi", "13800138000 是一笔金额 12345678901",
])
def test_rules_leave_public_looking_text_alone(text):
    assert rules.scan_text(text) == {} and rules.sanitize_text(text) == text


def test_sanitize_files_keeps_recorded_hashes_consistent_and_does_not_touch_binaries():
    import json as _json

    script = b"# run from ~/Documents/proj on heyi\nprint('ok')\n"
    binary = b"\x89PNG\x00/Users/someone/x\x00"
    files = {"scripts/run.py": script, "media.bin": binary,
             "evidence/r.json": _json.dumps({"path": "/Users/someone/p", "files": [{"path": "scripts/run.py", "sha256": hashlib.sha256(script).hexdigest()}]}).encode()}
    new, stats = rules.sanitize_files(files)
    assert new["media.bin"] == binary, "二进制不改"
    assert b"heyi" not in new["scripts/run.py"] and b"~/Documents" not in new["scripts/run.py"] and b"/Users/" not in new["evidence/r.json"]
    recorded = _json.loads(new["evidence/r.json"])["files"][0]["sha256"]
    assert recorded == hashlib.sha256(new["scripts/run.py"]).hexdigest() != hashlib.sha256(script).hexdigest(), "记着的哈希跟着改成脱敏后文件的哈希"
    assert stats["changed"] and stats["hash_map"] >= 1
    compile(new["scripts/run.py"], "run.py", "exec")


def test_every_sanitized_package_is_self_consistent(site):
    """全站点各包：index 里的 document 和包里的 catalog.json 完全相同；包内 .py 能解析；脱敏前文件的哈希没有残留在任何文本里（记着的哈希都对得上脱敏后的文件）。"""
    import ast
    import io
    import tarfile

    _, out, _ = site
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    for row in index["packages"]:
        raw, _ = build_seed.package_files(CATALOG / row["id"], {m for m in row["files"]})
        old_hashes = {hashlib.sha256(v).hexdigest() for v in raw.values()}
        with tarfile.open(out / row["package"]["url"]) as tar:
            members = {m.name.split("/", 1)[1]: tar.extractfile(m).read() for m in tar if m.isfile()}
        assert json.loads(members["catalog.json"]) == row["document"], row["id"]
        assert set(members) == set(raw), "文件集合不变（只改内容，不增删文件）"
        new_hashes = {hashlib.sha256(v).hexdigest() for v in members.values()}
        for rel, data in members.items():
            if rel.endswith(".py"):
                ast.parse(data.decode("utf-8"), rel)
            text = rules.as_text(data)
            if text is not None:
                stale = {h for h in re.findall(r"\b[0-9a-f]{64}\b", text) if h in old_hashes and h not in new_hashes}
                assert not stale, f"{row['id']}/{rel} 里残留着脱敏前文件的哈希 {sorted(stale)[:2]}"
        for rel, item in row["files"].items():
            assert (out / item["url"]).read_bytes() == (CATALOG / row["id"] / rel).read_bytes(), "媒体字节不变"


def test_scan_dir_flags_a_dirty_directory(tmp_path):
    import io
    import tarfile

    out = tmp_path / "o"
    (out / "packages").mkdir(parents=True)
    (out / "index.json").write_text('{"packages": []}', encoding="utf-8")
    with tarfile.open(out / "packages" / "p.tar.gz", "w:gz") as tar:
        for name, body in (("p/a.md", "看 ~/Documents/x 和 /Users/someone/y，跑在 heyi 上"), ("p/b.env", "KEY=sk-" + "a" * 30)):
            info = tarfile.TarInfo(name)
            info.size = len(body.encode())
            tar.addfile(info, io.BytesIO(body.encode()))
    (out / "media.bin").write_bytes(b"\x00\x01 /home/someone/x \x00")
    res = rules.scan_dir(out)
    assert not res["ok"] and set(res["hits"]) == {"path", "host", "secret"}
    assert {f["where"] for f in res["found"]} >= {"packages/p.tar.gz:p/a.md", "packages/p.tar.gz:p/b.env", "media.bin（二进制）"}
    assert all(f["match"] == "(不显示)" for f in res["found"] if f["category"] == "secret"), "密钥只报位置，不回显"


def test_new_install_syncs_the_site_and_adds_sanitized_entries(app, site, server, monkeypatch, tmp_path):
    """像新装用户那样：没有内置目录、站点是脱敏后的站点，同步后添加 ≥3 个条目（含脱敏时改过哈希的、带脚本的），包 sha256 与 index 一致，装好的包里没有私有路径。"""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(inspiration_module, "BUNDLED", tmp_path / "not-there")
    familiar_env.update(app.cfg.data_dir, {"PAM_INSPIRATION_URL": f"{server}/index.json"})
    _, out, _ = site
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    rows = {r["id"]: r for r in index["packages"]}

    def touched(row):
        raw, _ = build_seed.package_files(CATALOG / row["id"], set(row["files"]))
        return any(rules.sanitize_text(v.decode("utf-8")) != v.decode("utf-8") for v in raw.values() if rules.as_text(v) is not None)

    pick = [r for r in rows.values() if touched(r) and any(k.startswith("scripts/") for k in
            build_seed.package_files(CATALOG / r["id"], set(r["files"]))[0])][:4]
    assert len(pick) >= 3
    service = mk(app, Inspiration)
    service.sync_start()
    for row in pick:
        assert hashlib.sha256((out / row["package"]["url"]).read_bytes()).hexdigest() == row["package"]["sha256"]
        assert service.add(row["id"])["enabled"] is True, row["id"]
        package = service.catalog.package_dir(row["id"])
        assert json.loads((package / "catalog.json").read_text(encoding="utf-8")) == row["document"]
        for path in package.rglob("*"):
            if path.is_file() and path.suffix in {".py", ".md", ".json", ".yaml", ".csv", ".txt"}:
                assert rules.scan_text(path.read_text(encoding="utf-8", errors="replace")) == {}, path
    shutil.rmtree(service.catalog.cache, ignore_errors=True)


def test_new_install_syncs_the_site_and_installs_a_big_package(app, site, server, monkeypatch):
    """新装用户：没有缓存、没有自带目录，只配了站点地址，联网同步后列得出全部条目；自带目录里没有的大包（>100 KB）能下载、校验、安装；媒体按地址取到。"""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")  # conftest 把环境代理指到死端口，本机 http 要绕过
    _, out, _ = site
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    app.cfg.inspiration_index_url = f"{server}/index.json"
    catalog = RemoteCatalog(app.cfg, None, seed=None)
    assert sorted(d["entry"]["id"] for d in catalog.documents()) == sorted(r["id"] for r in index["packages"])
    seed_ids = {r["id"] for r in json.loads((SEED / "index.json").read_text(encoding="utf-8"))["packages"] if (SEED / r["package"]["url"]).is_file()}
    big = max((r for r in index["packages"] if r["id"] not in seed_ids), key=lambda r: r["package"]["bytes"])
    assert big["package"]["bytes"] > 100 * 1024
    package = catalog.package_dir(big["id"])
    assert (package / "catalog.json").is_file() and (package / "SKILL.md").is_file()
    shown = [rel for rel in big["files"] if rel in catalog.public_assets(catalog.get(big["id"]))[1]]
    assert shown, "这个条目有公开媒体"
    path = catalog.asset(big["id"], shown[0])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == big["files"][shown[0]]["sha256"]
    shutil.rmtree(catalog.cache, ignore_errors=True)


def test_seed_mode_output_is_unchanged(tmp_path):
    """默认模式（自带目录）没被 --site 改动：同一份输入逐字节同已提交的那份。"""
    generated_at = json.loads((SEED / "index.json").read_text(encoding="utf-8"))["generated_at"]
    out = tmp_path / "seed"
    build_seed.build(CATALOG, out, 100, generated_at)
    mine = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    theirs = {p.relative_to(SEED).as_posix(): p.read_bytes() for p in SEED.rglob("*") if p.is_file()}
    assert mine == theirs


def test_site_check_script_passes_against_a_correctly_served_site_and_flags_bad_cache_headers(site, monkeypatch, public_ids):
    """ops/inspiration_site_check.py：头对（index 短缓存、包和媒体 immutable）时全过；包和媒体没有长期缓存头时报问题。"""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    if not (OPS / "inspiration_site_check.py").is_file():
        pytest.skip("ops/inspiration_site_check.py 私有巡检脚本不在开源仓（私有覆盖层注入）")
    checker_spec = importlib.util.spec_from_file_location("inspiration_site_check", OPS / "inspiration_site_check.py")
    checker = importlib.util.module_from_spec(checker_spec)
    sys.modules["inspiration_site_check"] = checker
    checker_spec.loader.exec_module(checker)
    root = site[0]

    def serve(immutable: bool):
        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=str(root), **k)

            def end_headers(self):
                path = self.path
                if path.endswith("/index.json"):
                    self.send_header("Cache-Control", "public, max-age=60")
                elif immutable and ("/packages/" in path or "/media/" in path):
                    self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                super().end_headers()

            def log_message(self, *a, **k):
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    good = serve(True)
    try:
        res = checker.run(f"http://127.0.0.1:{good.server_address[1]}/v1/app/inspiration", False, 8, 30)
    finally:
        good.shutdown()
    assert res["ok"], [c for c in res["checks"] if not c["ok"]] + [f for f in res["files"] if f["problems"]]
    assert res["totals"]["packages"] == res["index"]["entries"] == len(public_ids) and len(res["files"]) == 8

    bad = serve(False)
    try:
        res = checker.run(f"http://127.0.0.1:{bad.server_address[1]}/v1/app/inspiration", False, 4, 30)
    finally:
        bad.shutdown()
    assert not res["ok"] and any("immutable" in p for f in res["files"] for p in f["problems"])


def test_package_files_skip_pycache_and_pyc(tmp_path):
    # 包内脚本在某台机器上跑过会留下 __pycache__（里面带工作机路径）：不能进包，否则脱敏扫描命中、目录哈希随机器变化
    (tmp_path / "scripts" / "__pycache__").mkdir(parents=True)
    (tmp_path / "scripts" / "run.py").write_text("print(1)\n")
    (tmp_path / "scripts" / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"/home/ai/x")
    (tmp_path / "stray.pyc").write_bytes(b"x")
    files, _ = build_seed.package_files(tmp_path, set())
    assert sorted(files) == ["scripts/run.py"]
