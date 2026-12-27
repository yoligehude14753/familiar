# 端上调用点 ↔ Core 契约表的结构化对账（ops/ci/contract_scan.py，ast-grep 语法树匹配）：
#   1 真实代码树：没有基线以外的新违规（棘轮：只减不增，基线 ops/ci/contract_scan_baseline.json）；
#   2 合成小树：每一类违规（M1~M4、E1、R1、V1）在 TS / Kotlin / Swift 三种语法里都真能扫出来，干净的写法不误报（扫描器自己的回归）；
#   3 契约表导出的静态分析：透传外壳 `fn(p or {})`、执行外壳 `run(app, fn, p)`、常量元组循环里读的键，都要看得见（表里 params 不能再漏键）。
# 怎么跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_contract_scan.py" bash ops/release/tools/remote_test.sh core
import asyncio
import functools
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 扫描器与导出器都是 ops/ci 下的私有工具，开源仓不带 ops/：整份文件在核对它们的行为，缺席即整模块跳过。
if not (ROOT / "ops" / "ci" / "contract_scan.py").is_file():
    pytest.skip("ops/ci 契约扫描器不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops" / "ci"))

import contract_export as ce  # noqa: E402
import contract_scan as cs  # noqa: E402

from pam.group_core import response_fields as rf  # noqa: E402
from pam.group_core.schemas.review import FINDING_FIELDS, REVIEW_FIELDS  # noqa: E402
from pam.review import build_review  # noqa: E402


@pytest.fixture(autouse=True)
def _need_ast_grep():
    # 缺工具直接失败，不跳过（同 test_governance_ratchets.py）
    assert shutil.which("ast-grep") or shutil.which("ast-grep", path=str(Path(sys.executable).parent)), "缺少 ast-grep（dev 依赖 ast-grep-cli）"


# ───────────── 1 真实代码树 ─────────────
def test_real_tree_has_no_new_contract_violations():
    p = subprocess.run([sys.executable, str(ROOT / "ops" / "ci" / "contract_scan.py"), "--list"], capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0, "端上调用点和 Core 契约表对不上（逐条见下；修端上调用，或 Core 的表；不要加基线）：\n" + p.stdout + p.stderr


# ───────────── 2 合成小树 ─────────────
METHODS = {
    "a.read": {"name": "a.read", "audience": "client", "params": ["id"], "returns": ["x", "y"]},
    "a.write": {"name": "a.write", "audience": "client", "params": ["id", "text"], "returns": ["state"]},
    "a.internal": {"name": "a.internal", "audience": "internal", "params": [], "returns": ["z"]},
    "a.partial": {"name": "a.partial", "audience": "client", "params": None, "returns": None},
}
EVENTS = {"a.updated", "a.done"}


def _tree(tmp: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _run(tmp: Path, retired: dict | None = None) -> dict[str, list[str]]:
    exe = cs.find_ast_grep()
    F = cs.collect(tmp, exe)
    found = cs.analyze(F, METHODS, EVENTS, {"params_unseen": [], "returns_unseen": []}, {"retired_returns": retired or {}})
    out: dict[str, list[str]] = {}
    for o in found:
        out.setdefault(o["cat"], []).append(f"{o['file']}:{o['name']}")
    return out


def test_scanner_finds_each_class_in_ts(tmp_path):
    _tree(tmp_path, {"web/src/p.ts": """
const c = useCore()
c.request('a.read', { id: 1 })
c.request('a.read', { id: 1, bogus: 2 })
c.request('a.gone', {})
c.request('a.internal')
c.request<{ x: string; nope: number }>('a.read', { id: 2 })
const r = await c.request<{ state: string }>('a.write', { id: 1 })
const n = r.phone
useEvents(['a.updated', 'a.vanished'], () => {})
if (ev.event === 'a.done' || ev.event === 'a.missing') {}
"""})
    got = _run(tmp_path, {"a.write": ["phone"]})
    assert got["M1"] == ["web/src/p.ts:a.gone"]
    assert got["M2"] == ["web/src/p.ts:a.internal"]
    assert got["M3"] == ["web/src/p.ts:a.read:bogus"]
    assert got["M4"] == ["web/src/p.ts:a.read:nope"]
    assert sorted(got["E1"]) == ["web/src/p.ts:a.missing", "web/src/p.ts:a.vanished"]
    assert got["R1"] == ["web/src/p.ts:a.write:phone"]


def test_scanner_finds_each_class_in_kotlin(tmp_path):
    _tree(tmp_path, {"android/app/src/main/K.kt": """
fun f(client: C) {
    client.request("a.read", jsonOf("id" to 1))
    client.request("a.read", jsonOf("id" to 1, "bogus" to 2))
    client.request("a.write", jsonOf("id" to 1, "text" to "t"))
    client.request("a.gone")
    val r = client.request("a.write")
    if (r.containsKey("phone")) { }
    when (e.event) { "a.updated", "a.vanished" -> g() }
    val bad = setOf("x.y", "p.q")
}
"""})
    got = _run(tmp_path, {"a.write": ["phone"]})
    assert got["M1"] == ["android/app/src/main/K.kt:a.gone"]
    assert got["M3"] == ["android/app/src/main/K.kt:a.read:bogus"]
    assert got["E1"] == ["android/app/src/main/K.kt:a.vanished"]
    assert got["R1"] == ["android/app/src/main/K.kt:a.write:phone"]


def test_scanner_finds_each_class_in_swift(tmp_path):
    _tree(tmp_path, {"macos/Sources/S.swift": """
func f() async throws {
    _ = try await c.request("a.read", ["id": 1])
    _ = try await c.request("a.read", ["id": 1, "bogus": 2])
    _ = try await c.request("a.gone", [:])
    let r = try await c.request("a.write", ["id": 1])
    let ph = r["phone"]
    switch event { case "a.updated": break; case "a.vanished": break; default: break }
}
"""})
    got = _run(tmp_path, {"a.write": ["phone"]})
    assert got["M1"] == ["macos/Sources/S.swift:a.gone"]
    assert got["M3"] == ["macos/Sources/S.swift:a.read:bogus"]
    assert got["E1"] == ["macos/Sources/S.swift:a.vanished"]
    assert got["R1"] == ["macos/Sources/S.swift:a.write:phone"]


def test_scanner_learns_wrappers(tmp_path):
    """r2 S26-F1：端上的包装函数（act / queueCall / desktop）不在任何写死名单里，也要被学成接口调用函数，改名失效的调用照样报 M1。
    每个包装函数给两条有效调用：学习规则要求命中数 ≥ 2 × 未命中数。"""
    _tree(tmp_path, {
        "web/src/w.ts": "act('a.read', { id: 1 })\nact('a.write', { id: 1 })\nact('a.gone', {})\n",
        "android/app/src/main/W.kt": 'fun f() {\n    queueCall("a.read")\n    queueCall("a.write")\n    queueCall("a.gone")\n}\n',
        "macos/Sources/W.swift": 'func f() {\n    desktop("a.read")\n    desktop("a.write")\n    desktop("a.gone")\n}\n',
    })
    got = _run(tmp_path)
    assert sorted(got["M1"]) == ["android/app/src/main/W.kt:a.gone", "macos/Sources/W.swift:a.gone", "web/src/w.ts:a.gone"]


def _lines(tmp: Path, retired: dict) -> list[tuple[str, int]]:
    exe = cs.find_ast_grep()
    F = cs.collect(tmp, exe)
    found = cs.analyze(F, METHODS, EVENTS, {"params_unseen": [], "returns_unseen": []}, {"retired_returns": retired})
    return [(f"{o['file']}:{o['name']}", o["line"]) for o in found if o["cat"] == "R1"]


def test_r1_follows_the_variable_the_result_is_bound_to_not_the_field_name(tmp_path):
    """已退役字段：只认「调用结果绑给的变量」上的读取（不是调用点后 30 行里出现过这个字段名就报）；别的对象上同名字段、别的方法的同名字段都不误报。"""
    _tree(tmp_path, {"web/src/p.ts": """
interface WStatus { state: string; phone: string }
const q = useQuery<WStatus>('a.write', {})
const r = await c.request('a.write', { id: 1 })
const keep = r.state
const a = r.phone
const b = q.data?.phone
const d = (await c.request('a.write', { id: 2 })).phone
c.request('a.write', { id: 3 }).then((x) => x['phone'])
const other = { phone: 1 }
const e = other.phone
const f = await c.request('a.read', { id: 1 })
const g = f.phone
"""})
    got = _lines(tmp_path, {"a.write": ["phone"]})
    # 接口声明的属性（报在 useQuery<WStatus> 那一行，3）、r.phone（6）、q.data?.phone（7）、(await …).phone（8）、.then((x) => x['phone'])（9）
    assert sorted({ln for _, ln in got}) == [3, 6, 7, 8, 9], got
    assert all(n == "web/src/p.ts:a.write:phone" for n, _ in got)


def test_r1_in_kotlin_and_swift_follows_the_variable(tmp_path):
    _tree(tmp_path, {
        "android/app/src/main/K.kt": """
fun f(client: C) {
    runCatching { client.request("a.write") }.onSuccess { r -> r.objs("phone"); r.str("state") }
    val z = client.request("a.write")
    z.objs("phone")
    val own = JsonObject()
    own.objs("phone")
    val y = client.request("a.read")
    y.objs("phone")
}
""",
        "macos/Sources/S.swift": """
func f() async throws {
    let r = try await c.request("a.write", ["id": 1])
    let a = r["phone"]
    let o = ["phone": 1]
    let b = o["phone"]
}
""",
    })
    got = _lines(tmp_path, {"a.write": ["phone"]})
    assert sorted(got) == [("android/app/src/main/K.kt:a.write:phone", 3), ("android/app/src/main/K.kt:a.write:phone", 5), ("macos/Sources/S.swift:a.write:phone", 4)], got


def test_scanner_has_no_false_positives_on_clean_code(tmp_path):
    _tree(tmp_path, {
        "web/src/ok.ts": "c.request('a.read', { id: 1 }); c.request('a.partial', { anything: 1 }); const x = new Map<string, number>(); x.set('k.v', 1); const s = ['a.updated', 'a.done']",
        "android/app/src/main/Ok.kt": 'fun f() { client.request("a.partial", jsonOf("whatever" to 1)); setOf("plain.name", "other.name"); val r = client.request("a.write"); r.str("state") }',
        "macos/Sources/Ok.swift": 'func f() async throws { _ = try await c.request("a.read", ["id": 1]); let d = ["k.v": 1] }',
    })
    assert _run(tmp_path, {"a.write": ["phone"]}) == {}


def test_vocab_pairs_compare_core_constant_with_ts_union(tmp_path):
    _tree(tmp_path, {
        "core/src/pam/m.py": 'STATES = ("idle", "busy", "gone")\n',
        "web/src/t.ts": "export type S = 'idle' | 'busy' | 'extra'\nexport interface I { status: 'idle' | 'gone' }\n",
    })
    exe = cs.find_ast_grep()
    assert cs.core_const(tmp_path, "core/src/pam/m.py:STATES") == {"idle", "busy", "gone"}
    assert cs.ts_union(exe, tmp_path, {"file": "web/src/t.ts", "alias": "S"}) == {"idle", "busy", "extra"}
    assert cs.ts_union(exe, tmp_path, {"file": "web/src/t.ts", "in": "I", "prop": "status"}) == {"idle", "gone"}


# ───────────── 3 契约表导出：params 静态分析 ─────────────
def _keys(fn) -> tuple[set[str], bool]:
    r = ce._scan_fn(fn, 2)
    return r.keys, r.opaque_params


def test_export_sees_through_p_or_empty_wrapper():
    async def real(p, conn):
        return {"a": p["alpha"], "b": p.get("beta")}

    def gated(fn):
        async def call(p, conn):
            return await fn(p or {}, conn)
        return call

    assert _keys(gated(real)) == ({"alpha", "beta"}, False)


def test_export_sees_through_executor_wrapper():
    def work(p, conn):
        return {"v": p["claim_id"], "k": p.get("kind")}

    async def run(app, fn, *args):
        return fn(*args)

    def off(fn):
        async def call(p, conn):
            return await run(None, fn, p, conn)
        return call

    assert _keys(off(work)) == ({"claim_id", "kind"}, False)


def test_export_reads_keys_looped_over_constant_tuple():
    async def upd(p):
        return {k: p[k] for k in ("name", "avatar") if k in p}

    assert _keys(upd)[0] == {"name", "avatar"}


def test_export_parenthesised_get_on_p_or_empty():
    async def pol(p, conn):
        return {"d": str((p or {}).get("domain") or "")}

    assert _keys(pol)[0] == {"domain"}


def test_export_marks_returns_opaque_when_one_return_spreads_unknown():
    async def h(p, conn):
        r = await asyncio.sleep(0)
        return {"enabled": True, **(r or {})}

    info = ce.handler_info(h)
    assert info["returns"] == ["enabled"] and info["returns_opaque"] is True
    assert functools  # 防 lint 误删


# ───────────── 4 字段级（F1 / F2 / C1）：合成小树 ─────────────
def _field_tree(tmp_path, core_src: str, doc: str, ts: str, spec_extra: dict | None = None):
    (tmp_path / "ops/ci").mkdir(parents=True)
    (tmp_path / "proto").mkdir()
    (tmp_path / "core/src/pam").mkdir(parents=True)
    (tmp_path / "web").mkdir()
    (tmp_path / "core/src/pam/card.py").write_text(core_src, encoding="utf-8")
    (tmp_path / "proto/CONTRACT.md").write_text(doc, encoding="utf-8")
    (tmp_path / "web/t.ts").write_text(ts, encoding="utf-8")
    spec = {"fields": [{"name": "卡", "core": ["core/src/pam/card.py:view"], "doc": [["## 卡", None]], "web": {"file": "web/t.ts", "interface": "Card", **(spec_extra or {})}}]}
    (tmp_path / "ops/ci/contract_fields.json").write_text(json.dumps(spec), encoding="utf-8")
    return tmp_path


CORE = 'def view(x):\n    out = {"id": 1, "held": 2}\n    out["locked"] = True\n    return out\n'


def test_field_core_key_missing_in_doc_is_reported(tmp_path):
    root = _field_tree(tmp_path, CORE, "## 卡\n字段 `id` `held`\n", "export interface Card { id: string; held?: string; locked?: boolean }")
    got = cs.check_fields(root)
    assert [o["cat"] for o in got] == ["F1"] and "locked" in got[0]["msg"]


def test_field_documented_card_is_clean(tmp_path):
    root = _field_tree(tmp_path, CORE, "## 卡\n字段 `id` `held` `locked`\n", "export interface Card { id: string; held?: string; locked?: boolean }")
    assert cs.check_fields(root) == []


def test_field_web_ghost_prop_is_reported_and_extra_allows_it(tmp_path):
    ts = "export interface Card { id: string; held?: string; locked?: boolean\n  ghost?: { a: number }\n  nested?: { id: string } }"
    root = _field_tree(tmp_path, CORE, "## 卡\n`id` `held` `locked`\n", ts)
    got = cs.check_fields(root)
    assert [o["cat"] for o in got] == ["F2"] and "ghost" in got[0]["msg"] and "nested" in got[0]["msg"] and "'a'" not in got[0]["msg"]  # 只看顶层属性
    ok = _field_tree(tmp_path / "b", CORE, "## 卡\n`id` `held` `locked`\n", ts, {"extra": ["ghost", "nested"]})
    assert cs.check_fields(ok) == []


def test_error_code_must_be_documented(tmp_path):
    root = _field_tree(tmp_path, CORE, "## 卡\n`id` `held` `locked`\n", "export interface Card { id: string }", None)
    (root / "core/src/pam/e.py").write_text('raise RpcError("brand_new", "x")\nraise RpcError("known")\n', encoding="utf-8")
    (root / "proto/CONTRACT.md").write_text("## 卡\n`id` `held` `locked`\n错误码 `known`\n", encoding="utf-8")
    got = [o for o in cs.check_fields(root) if o["cat"] == "C1"]
    assert [o["name"] for o in got] == ["brand_new"]


def test_vocab_values_reads_dict_values(tmp_path):
    (tmp_path / "m.py").write_text('TS = {"a": "running", "b": "queued"}\n', encoding="utf-8")
    assert cs.core_dict_values(tmp_path, "m.py:TS") == {"running", "queued"}


# ───────────── 5 响应体字段契约（FIX-06：检视报告页整页错误态）─────────────
# 后端给哪些键（从真实处理函数导出，见 pam.group_core.response_fields）↔ 前端读哪些键（web/src/lib/group.ts 的接口）。
# 两个方向都要抓：后端把前端在用的键删了 / 前端读了一个后端不存在的键。失败信息带方法名 + 缺失键 + 多出键。
def _group_tables():
    """(Route 表, 每方法顶层键, 每方法 kind, 写接口错误码)：全部现场从注册表里的真实处理函数导出。"""
    table = rf.group_table()
    return table, rf.derive(table), rf.kinds(table), rf.error_codes(table)


def _table_diff(expected: dict, actual: dict, what: str) -> list[str]:
    """两个 {方法: 键元组} 的逐条对账（多一个方法 / 少一个方法 / 键增删都算）。"""
    out: list[str] = []
    for method in sorted(set(expected) - set(actual)):
        out.append(f"{method}：{what}里登记了，后端已经没有这个方法了（缺失键 {list(expected[method])}）")
    for method in sorted(set(actual) - set(expected)):
        out.append(f"{method}：后端新方法没进{what}（多出键 {list(actual[method])}）")
    for method in sorted(set(expected) & set(actual)):
        if tuple(expected[method]) != tuple(actual[method]):
            out.append(rf.describe(method, tuple(expected[method]), tuple(actual[method])))
    return out


def test_group_read_response_fields_match_live_handlers():
    """19 个读接口：合法响应的顶层键 = 冻结表（后端改了任何一个键，这条先红）。"""
    _table, derived, kind, _codes = _group_tables()
    reads = {name: keys for name, keys in derived.items() if kind[name] == "read"}
    assert len(reads) == 19, f"group 读接口应有 19 个（47 个 group RPC 里的读那半边；WP-02 下线了 projects.acl.list），现在是 {len(reads)}：{sorted(reads)}"
    # 44 → 45：`member.join`（`familiar://invite#<token>` 的兑换口，D-W12-002）。
    # 45 → 47：项目级 DSH Worker 授权的 get / set 两条方法。
    assert len(derived) == 47, f"group RPC 应从注册表导出 47 个（WP-02 下线三条 + 新增 member.join 与 Worker 授权），现在是 {len(derived)}"
    bad = _table_diff(rf.READ_RESPONSE_FIELDS, reads, "response_fields.READ_RESPONSE_FIELDS")
    assert not bad, (
        "读接口的响应体字段和冻结表对不上（改接口就重新生成 response_fields 的冻结表："
        "`PYTHONPATH=src ../.venv/bin/python -m pam.group_core.response_fields`；不许把这条测试放宽）：\n"
        + "\n".join(bad))


def test_group_write_response_fields_and_error_codes_match_live_handlers():
    """28 个写接口：最小返回体 + handler 内直接抛的错误码，都要和冻结表一致。"""
    _table, derived, kind, codes = _group_tables()
    writes = {name: keys for name, keys in derived.items() if kind[name] == "write"}
    # 26 → 27：`member.join`（邀请兑换口）。27 → 28：项目级 DSH Worker 授权的 set。
    assert len(writes) == 28, f"group 写接口应有 28 个（WP-02 下线两条 + 新增 member.join 与 Worker 授权），现在是 {len(writes)}：{sorted(writes)}"
    bad = _table_diff(rf.WRITE_RESPONSE_FIELDS, writes, "response_fields.WRITE_RESPONSE_FIELDS")
    bad += _table_diff(rf.WRITE_ERROR_CODES, codes, "response_fields.WRITE_ERROR_CODES")
    assert not bad, "写接口的最小返回体 / 错误码和冻结表对不上：\n" + "\n".join(bad)


def _review_json_keys() -> tuple[str, ...]:
    """review.json 的真实键：走属主的 build_review()（报告门禁的唯一出口）现场产一份。"""
    finding = {"id": "F1", "axis": "data_provenance", "severity": "blocker",
               "claim": "交付物里的 1.28 万元/吨没有出处",
               "evidence": [{"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行", "quote": "1.28 万元/吨"}],
               "root_cause": {"checkpoint": "ck_0001", "detail": "首轮未挂载底稿"}, "fix_suggestion": "删掉无源数字后重跑"}
    review = build_review("prj_demo", "it_0001", "default_reviewer", {"id": "m_default"},
                          rule_findings=[finding],
                          scope={"mounts": ["<project>"], "sessions": ["sess_demo"], "ledger_rows": 1},
                          cost={"tokens": 1200, "wall_ms": 3000},
                          created_at="2026-12-11T22:05:00+08:00")
    return tuple(sorted(review))


def test_group_client_reads_only_keys_backend_returns():
    """前端接口里声明的每个键，后端都得真给（两个方向分开报：后端不再产出 / 前端多读）。"""
    _table, derived, _kind, _codes = _group_tables()
    review_json = _review_json_keys()
    problems: list[str] = []
    for binding in rf.CLIENT_BINDINGS:
        keys = tuple(sorted(cs.ts_props(ROOT, binding["file"], binding["interface"])))
        where = f'{binding["file"]}:{binding["interface"]}'
        if binding["shape"] == "handler":
            assert binding["under"] is None, f"{binding['interface']}：handler 形状只能在响应顶层对账"
            live, frozen = derived.get(binding["method"]), rf.READ_RESPONSE_FIELDS.get(binding["method"])
        else:  # review_json：文件/ schema 是权威（REVIEW_FIELDS 冻结行），活的那份是 build_review 的产物
            live, frozen = review_json, tuple(REVIEW_FIELDS)
        problems += rf.client_problems(binding["method"], live, frozen, keys, where)
    assert not problems, (
        "检视报告页读的键和后端给的对不上（review.json 是权威：前端不许为迁就后端编字段，"
        "后端也不许为迁就前端造假数据；产品没存的键前端按缺失降级）：\n" + "\n".join(problems))


def test_review_json_findings_shape_matches_frozen_schema():
    """review.json 的 findings[] / evidence[] 键 = schemas 里冻结的 FINDING_FIELDS 行（页面按这几个键画依据）。"""
    built = build_review("prj_demo", "it_0001", "default_reviewer", {"id": "m_default"},
                         rule_findings=[{"id": "F1", "axis": "data_provenance", "severity": "minor",
                                         "claim": "示例", "root_cause": {}, "fix_suggestion": "",
                                         "evidence": [{"type": "file_quote", "path": "a.md", "loc": "1",
                                                       "quote": "原文"}]}])
    finding = built["findings"][0]
    extra = sorted(set(finding) - set(FINDING_FIELDS))
    assert not extra, f"findings[] 多出冻结行没登记的键：{extra}（冻结行见 group_core/schemas/review.py:FINDING_FIELDS）"
    missing = sorted(set(FINDING_FIELDS) - set(finding))
    assert not missing, f"findings[] 缺了冻结行里的键：{missing}"
    assert set(finding["evidence"][0]) <= set(("type", "path", "loc", "quote", "searched_cols", "detail"))


def test_guest_endpoint_fields_match_live_handlers():
    """5 个访客只读端点：顶层键 = 冻结表（前四个回 JSON，/f/<path> 回字节流没有 JSON 键）。"""
    live = rf.guest_fields()
    assert set(live) == set(rf.GUEST_ENDPOINTS), f"访客端点清单变了：{sorted(live)}"
    bad: list[str] = []
    for endpoint in rf.GUEST_ENDPOINTS:
        expected, got = rf.GUEST_ENDPOINT_FIELDS.get(endpoint), live[endpoint]
        if expected == got:
            continue
        bad.append(rf.describe(endpoint, expected, got) if got is not None else
                   f"{endpoint}：契约登记了 {list(expected or ())}，但处理函数回的不是 JSON（缺失键 {list(expected or ())}）")
    assert not bad, "访客端点的响应体字段和冻结表对不上：\n" + "\n".join(bad)
    assert live["/f/<path>"] is None, "下载端点回字节流，不该有 JSON 键"
