# 接口三方对账（proto/CONTRACT.md × proto/*.json × Core 实际注册表 / 路由 / 事件 × 五端调用）：
#   方法：Core 注册表 = proto/methods.json = 文档方法表第一列；参数 / 返回键：处理函数里静态看得见的键都在表里；
#   事件：events.py 常量 + 静态 emit = proto/events.json；路由：网关实际路由表 = proto/http.json = 文档「HTTP 路由总表」；
#   端上调用点的对账不在这里，见 test_contract_scan.py（ast-grep，唯一一套）；
#   运维 / 日志 / 调试入口（category == "ops"）必须都还在注册表里（谁把它当死代码删了这条就红）。
# 白名单（proto/contract_baseline.json）只许减：静态看不全的方法、变量当事件名的 emit 数、端上非事件的字面量。
# 改了接口后重新生成表：见 ops/ci/contract_export.py 文件头（PAM_CONTRACT_WRITE=1 跑 test_write_tables）。
# 怎么跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_contract_sync.py" bash ops/release/tools/remote_test.sh core
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 契约表导出器 ops/ci/contract_export.py 不进开源仓；本文件的口径全是从它取的，缺席即整模块跳过。
if not (ROOT / "ops" / "ci" / "contract_export.py").is_file():
    pytest.skip("ops/ci 契约导出器不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops" / "ci"))

import contract_export as ce  # noqa: E402
from pam.entry.gateway import Gateway  # noqa: E402
from conftest import gw_tasks  # noqa: E402

WRITE = os.environ.get("PAM_CONTRACT_WRITE") == "1"  # 在 conftest 的环境清理之前读：它会删掉别的 PAM_ 变量
BASELINE = ce.PROTO / "contract_baseline.json"
# 运维 / 日志 / 调试入口：正式的一类，不得当死代码清掉（BRIEF 11-17 15:11 ③；名单见治理包 M26 功能点 B）
OPS_REQUIRED = frozenset({
    "proactive.card.inject", "proactive.enqueue_work", "proactive.replay", "proactive.trace", "proactive.triggers.run_now",
    "proactive.work.feedback", "proactive.work.get", "proactive.work.list", "proactive.work.reopen", "proactive.work.run", "proactive.work.runs",
    "agents.ingest.publish", "agents.ingest.scan",  # enable/set/status 已转成端上可见（数据源页的只读扫描开关），不再算运维入口
    "sources.health", "sources.health.check", "sources.health.set", "sources.observations", "sources.sync",
    "usage.reconcile", "usage.stats",
    "inspiration.demo.verify",
})


@pytest.fixture
async def gw(app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    g = Gateway(app, web)
    g.http_app = g.make_app()
    yield g
    for t in list(gw_tasks()):
        t.cancel()


def _baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}


def _table() -> dict[str, dict]:
    return ce.load_methods()


def _export_all(gw) -> tuple[list[dict], dict, list[dict], list[dict], dict]:
    methods, unseen = ce.build_methods(gw.rpc.export_table())
    events, ev_info = ce.build_events()
    http = ce.build_http(gw.http_app.router.routes())
    return methods, unseen, events, http, ev_info


# ───────────── 重新生成（只在 PAM_CONTRACT_WRITE=1 时跑）─────────────
@pytest.mark.skipif(not WRITE, reason="只在重新生成 proto/*.json 时跑（PAM_CONTRACT_WRITE=1）")
async def test_write_tables(gw):
    methods, unseen, events, http, ev_info = _export_all(gw)
    (ce.PROTO / "methods.json").write_text(ce.dump_methods(methods), encoding="utf-8")
    (ce.PROTO / "events.json").write_text(ce.dump_rows("events", events), encoding="utf-8")
    (ce.PROTO / "http.json").write_text(ce.dump_rows("routes", http), encoding="utf-8")
    old = _baseline()
    new = {
        # 只许减：已有基线时只保留还在的项，新出现的静态看不全的方法不自动进白名单（要进白名单是人在 diff 里明确加的）
        "params_unseen": sorted(set(unseen["params_unseen"]) & set(old["params_unseen"])) if old else sorted(unseen["params_unseen"]),
        "returns_unseen": sorted(set(unseen["returns_unseen"]) & set(old["returns_unseen"])) if old else sorted(unseen["returns_unseen"]),
        "dynamic_emits": min(ev_info["dynamic_emits"], old.get("dynamic_emits", 10**9)),
        "client_events_ignored": old.get("client_events_ignored", []),
        "doc_missing_methods": old.get("doc_missing_methods", []),
    }
    BASELINE.write_text(json.dumps(new, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ───────────── 1 方法：注册表 = methods.json = 文档表第一列 ─────────────
async def test_methods_three_way(gw):
    registry = set(gw.rpc.route_names())
    table = _table()
    doc = ce.doc_method_names()
    assert registry - set(table) == set(), "Core 注册了、proto/methods.json 没有（重新生成：见 ops/ci/contract_export.py 文件头）"
    assert set(table) - registry == set(), "proto/methods.json 有、Core 没注册（删接口要连表条目一起删）"
    missing_in_doc = registry - doc - set(_baseline().get("doc_missing_methods", []))
    assert missing_in_doc == set(), f"Core 注册了、CONTRACT.md 方法表没有一行（补进文档）：{sorted(missing_in_doc)}"
    assert doc - registry == set(), f"CONTRACT.md 方法表有、Core 没注册：{sorted(doc - registry)}"
    for name, e in table.items():
        assert e["owner"], f"{name} 没有 owner（治理单元号）"
        assert e["kind"] in ce.KINDS, f"{name} kind 不对：{e['kind']}"
        assert e["audience"] in ce.AUDIENCES, f"{name} audience 不对：{e['audience']}"
        assert e.get("category", "ops") in ce.CATEGORIES, f"{name} category 不对：{e.get('category')}"
        assert set(e) <= {"name", "owner", "kind", "audience", "params", "returns", "category", "sandbox_only"}, f"{name} 有多余字段"
        # sandbox_only 只给评测沙箱装置里的方法（test.*）：产品进程根本不登记它们，契约表里留条目是为了让读的人知道这行不是产品接口。
        assert not e.get("sandbox_only") or name.split(".", 1)[0] == "test", f"{name} 标了 sandbox_only 却不是 test.* 方法"


# ───────────── 2 参数：处理函数里静态可见的键 ⊆ 表里的 params ─────────────
async def test_params_visible_keys_in_table(gw):
    table = _table()
    methods, unseen = ce.build_methods(gw.rpc.export_table())
    bl = _baseline()
    bad = {}
    for name, direct in unseen["direct"].items():
        e = table.get(name)
        if e is None or e["params"] is None:
            continue
        extra = set(direct) - set(e["params"])
        if extra:
            bad[name] = sorted(extra)
    assert bad == {}, f"处理函数读了、methods.json 的 params 没写：{bad}"
    # 静态看不全的方法只许在白名单里（白名单只许减）
    assert set(unseen["params_unseen"]) <= set(bl.get("params_unseen", [])), \
        f"新增了静态看不全参数的方法（把 p 整个传给看不见的函数 / 用 **p）：{sorted(set(unseen['params_unseen']) - set(bl.get('params_unseen', [])))}"
    assert set(unseen["returns_unseen"]) <= set(bl.get("returns_unseen", [])), \
        f"新增了静态看不出返回键的方法：{sorted(set(unseen['returns_unseen']) - set(bl.get('returns_unseen', [])))}"
    fresh = {m["name"]: m for m in methods}
    stale = {n for n, e in table.items() if (e["params"], e["returns"]) != (fresh[n]["params"], fresh[n]["returns"])}
    assert stale == set(), f"params / returns 和处理函数现在读写的不一致（重新生成 methods.json）：{sorted(stale)}"


# ───────────── 3 事件：events.py 常量 + 静态 emit = events.json ─────────────
def test_events_table_matches_source():
    events, info = ce.build_events()
    assert events == ce.load("events.json")["events"], "Core 里的事件名 / 发送文件 / 是否推端和 proto/events.json 不一致（重新生成：见 ops/ci/contract_export.py 文件头）"
    cap = _baseline().get("dynamic_emits")
    assert cap is not None and info["dynamic_emits"] <= cap, f"用变量当事件名的 emit 从 {cap} 处变成 {info['dynamic_emits']} 处（只许减）"


# ───────────── 4 路由：实际路由表 = http.json = 文档 ─────────────
async def test_routes_three_way(gw):
    http = ce.build_http(gw.http_app.router.routes())
    assert http == ce.load("http.json")["routes"], "网关路由表和 proto/http.json 不一致（重新生成：见 ops/ci/contract_export.py 文件头）"
    table = {(r["method"], r["path"]) for r in http}
    doc = ce.doc_http_routes()
    assert table - doc == set(), f"路由表有、CONTRACT.md「HTTP 路由总表」没有：{sorted(table - doc)}"
    assert doc - table == set(), f"CONTRACT.md「HTTP 路由总表」有、路由表没有：{sorted(doc - table)}"


# 5 端：五端调用的方法名 / 事件名 ⊆ 表、方法 audience == client，只由 ast-grep 扫描（ops/ci/contract_scan.py 的 M1/M2/E1，
#   测试 test_contract_scan.py）守。原先这里另有一份写死函数名的正则扫描，act / run / queueCall 这类包装函数看不见，已删。


# ───────────── 重新导出的结果 = 仓库里的三个文件（逐字）─────────────
async def test_reexport_equals_files(gw):
    methods, _, events, http, _ = _export_all(gw)
    assert ce.dump_methods(methods) == (ce.PROTO / "methods.json").read_text(encoding="utf-8"), "重新导出的 methods.json 和仓库里的不一样"
    assert ce.dump_rows("events", events) == (ce.PROTO / "events.json").read_text(encoding="utf-8"), "重新导出的 events.json 和仓库里的不一样"
    assert ce.dump_rows("routes", http) == (ce.PROTO / "http.json").read_text(encoding="utf-8"), "重新导出的 http.json 和仓库里的不一样"


# ───────────── 6 运维 / 日志 / 调试入口不得被清掉 ─────────────
async def test_ops_methods_kept(gw):
    table = _table()
    registry = set(gw.rpc.route_names())
    ops = {n for n, e in table.items() if e.get("category") == "ops"}
    assert OPS_REQUIRED <= ops, f"这些运维入口在 methods.json 里丢了 category=ops：{sorted(OPS_REQUIRED - ops)}"
    assert ops <= registry, f"category=ops 的运维入口在 Core 注册表里没有了（它们不是死代码，不许删）：{sorted(ops - registry)}"
    assert all(table[n]["audience"] == "internal" for n in ops), "运维入口 audience 必须是 internal"


# ───────────── 静态读返回键：放线程里跑的处理函数要穿过 to_thread ─────────────
def test_returns_seen_through_to_thread():
    import asyncio

    class Svc:
        def query(self, q):
            return {"groups": [], "query": q}

    svc = Svc()

    async def via_thread(p, conn):
        return await asyncio.to_thread(svc.query, p["q"])

    async def via_executor(p, conn):
        return await asyncio.get_running_loop().run_in_executor(None, svc.query, p["q"])

    for fn in (via_thread, via_executor):
        info = ce.handler_info(fn)
        assert info["returns"] == ["groups", "query"] and not info["returns_opaque"], fn.__name__
