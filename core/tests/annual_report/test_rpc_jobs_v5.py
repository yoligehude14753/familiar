# v5 收口自检（P0-1 / P1-1）：年报各动作都跑在登记工作线程上，generate() 的调用器与 llm 口径按 v4.2 收口。
#
# 与 test_rpc.py / test_rpc_v33.py 的分工：那两个文件验编排（谁按什么顺序、拿到什么参数、落盘成什么样），
# 直接调同步实现、把 await 交给 asyncio.run。这一份**一个被测对象都不换**：
#   · 真造一个 `jobs.bg.Bg`（不是替身）当「当前登记」，`jobs_bg.current().thread` 就是它自己的实现；
#   · 真 `await route.fn(payload, None)`，让它走 Bg.thread → policy.spec("annual_report")
#     → resources.shared() → anyio.to_thread 那条真路；
#   · 兄弟模块（census / semantics / themes / angles / narrative / render / privacy / llm / badges /
#     familiar_context）照 `_module()` 的既有查法换成替身：挂在 pam.annual_report 包上，产品代码里
#     `_module("…")` 先看包属性、再走真 import，所以替身优先——这是既有两个测试文件同一套机制。
# 于是 `thread(generate, app, force=…)` 这种「把方法的关键字塞进 Bg.thread」的写法会在这里炸成 TypeError（P0-1），
# 不需要替身也拦得住。
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import rpc
from pam.jobs import bg as jobs_bg
from pam.jobs import policy
from pam.tools.annual_report import annual_report_tool

ANGLES = ("diagnosis", "roast", "hype", "magazine")
KIND = "annual_report"

CENSUS = {
    "schema": "pam.annual_report.census/1",
    # v5：落盘 census 必须带采集口径版本，rpc 复用前比它（不一致 → 自动重扫）。替身照真身 `_aggregate` 的形状写。
    "censused_with": census_mod.CENSUS_VERSION,
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2450000000, "input_ratio": 0.9973, "output_ratio": 0.0027},
    "cost": {"usd": 1234.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
                 "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1), "top": []},
}

# familiar_context.collect(app) 的替身回包：哨兵对象，断言「上下文真的注进去了」用身份比对。
CTX = SimpleNamespace(kind="familiar_context", empty=False)


# ───────────────────────── 假 App 与它身后的东西 ─────────────────────────
class FakeDB:
    """只认两条查询：按 artifact_id 取产物行、取挂出去的卡（`_publish` 与 refresh_cards 用到）。"""

    def __init__(self):
        self.rows = {}

    def one(self, sql, params=()):
        assert "FROM artifacts" in sql
        row = self.rows.get(params[0])
        if "deleted=0" in sql and row and row.get("deleted", 0) != 0:
            return None
        return row

    def all(self, sql, params=()):
        assert "FROM presentations" in sql
        return []


class FakeWS:
    """工作区：write 真落盘（验「落成 HTML 产物」），version 只记账。"""

    def __init__(self, root: Path):
        self.root = root
        self.written = {}
        self.versions = []

    def write(self, rel, text):
        self.written[rel] = text
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def version(self, msg, paths=None):
        self.versions.append((msg, tuple(paths or ())))
        return None


class FakeArtifacts:
    def __init__(self, ws: FakeWS, db: FakeDB):
        self.ws, self.db = ws, db
        self.creates = []
        self.bumps = []

    def create_for_delivery(self, title, content, kind, *, session_id, delivery_owner):
        assert delivery_owner == "annual_report"
        aid = f"art_{len(self.creates) + 1}"
        rel = f"artifacts/{aid}.html"
        self.ws.write(rel, content)
        row = {"artifact_id": aid, "title": title, "path": rel, "kind": kind, "session_id": session_id, "deleted": 0}
        self.db.rows[aid] = row
        self.creates.append(row)
        return {"artifact_id": aid, "title": title, "path": rel, "chars": len(content)}

    def card(self, a):
        return {"artifact_id": a["artifact_id"], "title": a["title"], "path": a["path"], "kind": a["kind"]}

    def bump(self, artifact_id):
        self.bumps.append(artifact_id)


class FakePresentations:
    def __init__(self):
        self.cards = []

    def create(self, kind, data, session_id, message_id=None):
        pid = f"wgt_{len(self.cards) + 1}"
        self.cards.append({"presentation_id": pid, "kind": kind, "session_id": session_id, "data": data})
        return {"presentation_id": pid, "kind": kind, "embed_token": f"emb_{len(self.cards)}"}


def fake_app(tmp_path: Path) -> SimpleNamespace:
    """够 rpc 编排用的假 App：数据目录 / 工作区 / 产物 / 卡片 / 库，外加 bus 与 proactive_exits 的最小 stub
    （`_publish` 给已存在的产物换内容时会经 refresh_cards 发 delta，这里不验事件，给个不吃东西的 emit 就够）。"""
    db = FakeDB()
    ws = FakeWS(tmp_path / "ws")
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        db=db, ws=ws, artifacts=FakeArtifacts(ws, db), presentations=FakePresentations(),
        bus=SimpleNamespace(emit=lambda *a, **k: None, observe=lambda *a, **k: None),
        proactive_exits=SimpleNamespace(post=lambda *a, **k: None),
    )


@pytest.fixture
def bg(monkeypatch) -> "jobs_bg.Bg":
    """真的 Bg（**不是替身**）：只把「当前登记」这份模块级指针指到它——App 装配时（`jobs.bg.adopt`）也是这么做的。
    Bg.thread / _add / 账本 / 名额池一行都不换：换掉它，这一份门禁就退回到「测替身」了。"""
    real = jobs_bg.Bg(None)  # 门面 jm 只给 status() 汇总用，thread 这条路不碰它
    monkeypatch.setattr(jobs_bg, "_current", real, raising=False)
    return real


async def call(routes: dict, name: str, payload: dict | None = None, *, wait_s: float = 30.0):
    """按真实入口调一次：`await route.fn(payload, conn)`。conn 在测试里用不到，照真签名给 None。"""
    return await asyncio.wait_for(routes[name].fn(payload if payload is not None else {}, None), wait_s)


async def drained(bg: "jobs_bg.Bg") -> bool:
    """等这一条线程真的跑完出账（线程结束时 Bg 会把它从账上摘掉）。"""
    for _ in range(30):
        if bg.count(kind="thread") == 0:
            return True
        await asyncio.sleep(0.01)
    return False


# ───────────────────────── 兄弟模块替身 + 工作线程收据 ─────────────────────────
class Seen:
    """替身与收据共用的记事本：谁被调了、拿到什么。"""

    def __init__(self):
        self.calls = []      # [(worker 函数名, 拿到的关键字)]：partial 要送到的就是这几个
        self.on_thread = []  # [(worker 函数名, Bg 账上那条线程的名字)]
        self.scan = []
        self.semantics = []
        self.themes = []
        self.angles = []
        self.narrative = []
        self.render = []
        self.llm_calls = []

    def enter(self, name: str, kw: dict) -> None:
        """进到工作线程里的那一刻，回头看一眼**真 Bg 的账**：这一条是不是以 kind=annual_report 登记着。"""
        self.calls.append((name, dict(kw)))
        rows = [r for r in jobs_bg.current().status()["threads"] if r.get("thread_kind") == KIND]
        self.on_thread.append((name, rows[-1]["name"] if rows else ""))


class FakeLLM:
    """`annual_report/llm.py` 的替身。overridden() 为真 = 用户显式配过这一段的端点，三段落回这条独立通道
    （省掉给假 app 造 app.llm + model.llm_kinds + 一个在跑的事件循环）。call 按 module 记一笔，回包由 reply 定。"""

    def __init__(self, seen: Seen, reply):
        self.seen, self.reply = seen, reply

    def available(self):
        return True

    def overridden(self, module=None):
        return True

    def call(self, prompt, **kw):
        module = kw.get("module")
        self.seen.llm_calls.append({"prompt": prompt, "module": module})
        return self.reply(module, prompt) if callable(self.reply) else self.reply


def wrap_workers(monkeypatch, seen: Seen) -> None:
    """在各同步实现入口记录线程名和收到的参数，保留真实的 Bg.thread 调用。"""
    for name in ("usage", "generate", "reangle", "restyle", "latest"):
        real = getattr(rpc, name)

        def wrapper(app, _real=real, _name=name, **kw):
            seen.enter(_name, kw)
            return _real(app, **kw)

        monkeypatch.setattr(rpc, name, wrapper)


def install_siblings(monkeypatch, seen: Seen, *, reply='{"ok": 1}') -> Seen:
    """把九个兄弟模块换成替身（挂在 pam.annual_report 包上，`_module()` 先看包属性）。"""
    now = datetime.fromisoformat(CENSUS["generated_at"])
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now))

    def scan(**kw):
        seen.scan.append({"language": kw.get("language", "zh"), "ctx": kw.get("ctx")})
        return CENSUS

    def collect(app):
        return CTX

    def sem_build(c, call=None, context=None):
        seen.semantics.append({"call": call, "context": context})
        if call is not None:
            call("语义：给我这几个目录的人话名")
        return {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar 开源发版与文档筹备", "sessions": 120}],
                "busiest_day": {}, "latest_night": {}}

    def themes_build(c, call=None, semantic=None):
        seen.themes.append({"call": call, "semantic": semantic})
        if call is not None:
            call("主题：给我这一年的 4-6 个主题")
        return {"themes": [{"title": "Familiar 发版与开源", "summary": "一年都在把它推上线", "share": 0.32}],
                "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}

    def angles_match(c):
        return "magazine"

    def angles_build(c, angle, *, call=None, semantic=None, context=None, themes=None, narrative=None,
                     assistant_name="mili"):
        seen.angles.append({"angle": angle, "call": call, "context": context})
        if call is not None:
            call(f"视角：{angle} 的三句洞察")
        return {"angle": angle, "angle_title": f"{angle} 的那一版",
                "verdict_title": "这一年你把工具当成了同事",
                "insights": [{"text": "凌晨四点还在调间距", "evidence": ["activity.latest_night.local_time"]}],
                "golden_quote": "写完这一版，天才刚亮"}

    def persona_build(c, semantics=None, themes=None, *, call=None, lang="zh"):
        return {"id": "observed", "matched": False, "name": "", "art": "", "line": "",
                "copy": "", "facts": [], "evidence": {}, "engine": "llm" if call is not None else "deterministic"}

    def hardware_build(c, semantics=None, themes=None, *, call=None, lang="zh"):
        return {"mode": "ideal", "title": "", "lead": "", "panel_title": "", "facts": [],
                "body": "", "footer_note": "", "evidence": {},
                "engine": "llm" if call is not None else "deterministic"}

    def narrative_build(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        seen.narrative.append({"angle": angle, "call": call, "lang": lang})
        return {"engine": "llm" if call is not None else "offline", "headline": f"{c['year']} 这一年",
                "subtag": "+ 凌晨四点调间距", "lang": lang}

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        seen.render.append({"angle": (angles or {}).get("angle"), "lang": lang, "theme": theme})
        return (f"<!doctype html><html data-angle=\"{(angles or {}).get('angle')}\" data-lang=\"{lang}\" "
                f"data-year=\"{c['year']}\"></html>")

    def audit(payload):
        return {"leaks": [], "checked": 7}

    monkeypatch.setattr(annual_report_pkg, "census",
                        SimpleNamespace(scan=scan, CENSUS_VERSION=census_mod.CENSUS_VERSION,
                                        census_is_current=census_mod.census_is_current), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(build=sem_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(build=themes_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=angles_match, build=angles_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative", SimpleNamespace(build=narrative_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(render_html=render_html), raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy",
                        SimpleNamespace(audit=audit, scrub_text=lambda text: text), raising=False)
    monkeypatch.setattr(annual_report_pkg, "persona_v3",
                        SimpleNamespace(build_persona=persona_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "hardware_v3",
                        SimpleNamespace(build_hardware=hardware_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "llm", FakeLLM(seen, reply), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context", SimpleNamespace(collect=collect), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges",
                        SimpleNamespace(labels=lambda c: [{"id": "grinder", "label": "真·肝帝",
                                                          "desc": "连肝 22 天", "tier": "high", "metric": 22.0}]),
                        raising=False)
    return seen


# ───────────────────────── P0-1：真线程 + 参数真的送到了 ─────────────────────────
@pytest.mark.parametrize("entry", ["rpc", "tool"])
async def test_usage_reads_current_scope_in_a_worker_without_generating_a_report(tmp_path, monkeypatch, bg, entry):
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen())
    wrap_workers(monkeypatch, seen)
    counts = {"sessions": 3, "tokens_total": 120, "measured_tokens": 100, "estimated_tokens": 20,
              "unmetered_sessions": 1, "unpriced_tokens": 0, "long_context_sessions": 0, "cost_usd": None}
    usage = {"ok": True, "empty": False, "year": 2026, "timezone": "Asia/Shanghai",
             "scanned_at": CENSUS["generated_at"], "note": "仅统计本机可读记录", **counts,
             "agents": [{"id": "codex", "name": "Codex", **counts}],
             "coverage": {"included": ["codex"], "no_records": [], "disabled": ["cursor"]}}
    scope = Mock(return_value=object())
    scan_usage = Mock(return_value=usage)
    monkeypatch.setattr(annual_report_pkg.familiar_context, "scan_scope", scope, raising=False)
    monkeypatch.setattr(annual_report_pkg.census, "scan_usage", scan_usage, raising=False)

    if entry == "rpc":
        result = await call({x.name: x for x in rpc.routes(app)}, "annual_report.usage")
    else:
        ctx = SimpleNamespace(turn={})
        result = await annual_report_tool().actions["usage"].handler(app, ctx, {})
        assert ctx.turn == {}

    assert result == usage
    assert seen.calls == [("usage", {})]
    assert seen.on_thread == [("usage", "annual_report.usage")]
    scope.assert_called_once_with(app)
    scan_usage.assert_called_once_with(scope.return_value)
    assert not seen.scan and not seen.llm_calls and not seen.render
    assert not app.artifacts.creates and not app.presentations.cards
    assert not (app.cfg.data_dir / "annual_report" / "state.json").exists()
    assert await drained(bg)


async def test_generate_route_forwards_force_through_a_real_bg_thread(tmp_path, monkeypatch, bg):
    """`annual_report.generate` 经真 Bg.thread 跑：force=true 原样送到 generate()，不带就是 False；
    账上那条线程的名字是 annual_report.generate；没 force 的第二次复用落盘 census、不再扫盘。"""
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen())
    wrap_workers(monkeypatch, seen)
    routes = {x.name: x for x in rpc.routes(app)}

    r = await call(routes, "annual_report.generate", {"force": True})

    assert seen.calls == [("generate", {"force": True})], "force 必须原样送进 generate()"
    assert seen.on_thread == [("generate", "annual_report.generate")], "这一条要真登在 Bg 的账上"
    assert (r["ok"], r["artifact_id"], r["embed_token"]) == (True, "art_1", "emb_1")
    assert len(seen.scan) == 1 and seen.scan[0]["ctx"] is CTX

    await call(routes, "annual_report.generate", {})
    assert seen.calls[-1] == ("generate", {"force": False}), "不带 force 就是 False，不是「有参数就重扫」"
    assert len(seen.scan) == 1, "没 force 的第二次要复用落盘 census"

    await call(routes, "annual_report.generate", {"force": True})
    assert len(seen.scan) == 2, "force=true 必须重扫一遍盘"
    assert await drained(bg), "线程跑完要自己出账（账上不留残条）"


async def test_reangle_and_restyle_routes_forward_the_angle_through_the_worker(tmp_path, monkeypatch, bg):
    """reangle(angle="roast") 送到 reangle()；restyle(style="savage") 先折成视角再走同一条 reangle 路；都不重扫盘。"""
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen())
    wrap_workers(monkeypatch, seen)
    routes = {x.name: x for x in rpc.routes(app)}
    await call(routes, "annual_report.generate", {"force": True})

    r = await call(routes, "annual_report.reangle", {"angle": "roast"})
    assert seen.calls[-1] == ("reangle", {"angle": "roast"})
    assert seen.on_thread[-1] == ("reangle", "annual_report.reangle")
    assert (r["angle"], seen.angles[-1]["angle"]) == ("roast", "roast")

    folded = await call(routes, "annual_report.restyle", {"style": "savage"})
    assert seen.calls[-2:] == [("restyle", {"style": "savage"}), ("reangle", {"angle": "roast"})], (
        "style 折成视角之后才进工作线程，翻译这一层留在 RPC 上")
    # 折出来的 reangle 是在 restyle 那条工作线程里跑的：账上是 restyle 那一条，不套第二个线程
    assert seen.on_thread[-1] == ("reangle", "annual_report.restyle")
    assert {name for _, name in seen.on_thread} == {"annual_report.generate", "annual_report.reangle",
                                                    "annual_report.restyle"}, "四次调用只起三条线程（restyle 里不另起）"
    assert folded["angle"] == "roast" and seen.angles[-1]["angle"] == "roast"
    assert [x["angle"] for x in seen.angles] == ["magazine", "roast", "roast"]
    assert len(seen.scan) == 1, "换视角绝不重扫盘"
    assert await drained(bg)


async def test_latest_route_reads_through_the_worker(tmp_path, monkeypatch, bg):
    """latest 也走登记线程：没生成过回空态，生成过给出那份的 id / token，全程不扫盘、不重渲染。"""
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen())
    wrap_workers(monkeypatch, seen)
    routes = {x.name: x for x in rpc.routes(app)}

    empty = await call(routes, "annual_report.latest", {})
    assert (empty["empty"], empty["artifact_id"]) == (True, None)
    assert seen.on_thread[-1] == ("latest", "annual_report.latest")

    made = await call(routes, "annual_report.generate", {"force": True})
    r = await call(routes, "annual_report.latest", {})

    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == (
        made["artifact_id"], made["presentation_id"], made["embed_token"])
    assert (r["ok"], r["empty"], r["angle"]) == (True, False, "magazine")
    assert len(seen.scan) == 1 and len(seen.render) == 1, "latest 既不该扫盘也不该重渲染"
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["artifact"]["artifact_id"] == "art_1"
    assert await drained(bg)


async def test_latest_hides_removed_or_trashed_artifact_without_mutating_state(tmp_path, monkeypatch, bg):
    """deleted=1 或进回收站 deleted=2 时回空态，不泄露旧卡/token，也不改只读 state.json；恢复后可重新读取。"""
    seen = install_siblings(monkeypatch, Seen())
    wrap_workers(monkeypatch, seen)

    for deleted in (1, 2):
        app = fake_app(tmp_path / str(deleted))
        routes = {x.name: x for x in rpc.routes(app)}
        await call(routes, "annual_report.generate", {"force": True})
        state_path = Path(app.cfg.data_dir) / "annual_report" / "state.json"
        before = state_path.read_text(encoding="utf-8")

        app.db.rows["art_1"]["deleted"] = deleted
        hidden = await call(routes, "annual_report.latest", {})
        assert hidden["empty"] is True
        assert (hidden["artifact_id"], hidden["presentation_id"], hidden["embed_token"], hidden["preview"]) == (
            None, None, None, None)
        assert state_path.read_text(encoding="utf-8") == before

        if deleted == 2:
            app.db.rows["art_1"]["deleted"] = 0
            restored = await call(routes, "annual_report.latest", {})
            assert restored["empty"] is False and restored["artifact_id"] == "art_1"

    assert await drained(bg)


def test_annual_report_kind_is_registered_as_a_thread_work_kind():
    """runs.toml 登记：扫盘 / 渲染跑在工作线程、占 thread 资源、一次生成给 15 分钟、重启后不重做。"""
    spec = policy.spec(KIND)
    assert policy.known(KIND) is True, "没登记的类型会静默落到 where=process / 资源 heavy 上"
    assert (spec.where, spec.resource, spec.timeout_s) == ("thread", "thread", 900)
    assert spec.replay == "never"
    assert policy.resource_capacity("thread") >= 1, "引用的执行资源要在 [work.resources] 里真有池"


# ───────────────────────── P1-1：调用器与 llm 口径 ─────────────────────────
async def test_generate_feeds_the_angles_caller_to_narrative_and_counts_all_three_segments(tmp_path, monkeypatch, bg):
    """叙事与视角共用一个调用器（与 reangle 同源）；llm 字段并集看三段：语义 / 主题真回了正文、只有视角那一段
    空手而归时整体仍是 live —— 旧口径只看 angles，会把这种真调过模型的运行如实报成 offline。"""
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen(),
                            reply=lambda module, prompt: None if module == "angles" else '{"ok": 1}')
    wrap_workers(monkeypatch, seen)
    routes = {x.name: x for x in rpc.routes(app)}

    r = await call(routes, "annual_report.generate", {"force": True})

    assert [x["module"] for x in seen.llm_calls] == ["semantics", "themes", "angles"], "三段各发一次模型"
    assert seen.narrative[0]["call"] is seen.angles[0]["call"], "叙事必须拿到视角那个调用器"
    assert seen.narrative[0]["call"] is not None
    assert (r["llm"], r["meta"]["llm"]) == ("live", "live"), "语义 / 主题真回了正文就该记 live"

    await call(routes, "annual_report.reangle", {"angle": "hype"})
    assert seen.narrative[-1]["call"] is seen.angles[-1]["call"], "reangle 里两者同源这条不变量也得守着"


async def test_generate_reports_offline_when_all_three_segments_come_back_empty(tmp_path, monkeypatch, bg):
    """三段全空手而归（有端点但每次都没正文）：整体 offline，产物照交（不假装 live、也不拦产物）。"""
    app = fake_app(tmp_path)
    seen = install_siblings(monkeypatch, Seen(), reply=None)
    wrap_workers(monkeypatch, seen)
    routes = {x.name: x for x in rpc.routes(app)}

    r = await call(routes, "annual_report.generate", {"force": True})

    assert len(seen.llm_calls) == 3, "三段都该发（各失败一次），不该提前放弃"
    assert (r["llm"], r["meta"]["llm"]) == ("offline", "offline")
    assert (r["ok"], r["artifact_id"]) == (True, "art_1")

# ───────────────────────── 真宿主 _KindCaller 的硬门禁（严禁离线兜底模板出卡） ─────────────────────────
class _HostKindCaller(rpc._KindCaller):
    """不依赖宿主事件循环的 _KindCaller 替身：仍是真 _KindCaller 实例（isinstance 命中原生宿主模式），
    按 reply 返回正文或 None，并像真实现一样累计 hits / live。"""

    def __init__(self, reply='{"ok": 1}'):
        super().__init__(SimpleNamespace(), "annual_report.angles")
        self._reply = reply

    def __call__(self, prompt: str, **kw: Any) -> str | None:
        self.calls += 1
        self.last_error_kind = None
        self.finish_reason = "stop"
        self.completion_tokens = 1
        self.chars = 1
        value = self._reply(prompt, **kw) if callable(self._reply) else self._reply
        if value is None:
            self.last_error_kind = "service_error"
            return None
        text = str(value)
        if not text.strip():
            return None
        self.hits += 1
        return text


def _install_host_caller(monkeypatch, reply='{"ok": 1}') -> _HostKindCaller:
    caller = _HostKindCaller(reply)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: caller)
    return caller


def _themes_engine(monkeypatch, engine: str, *, corpus: list[str] | None = None,
                   include_engine: bool = True, share: float = 0.32) -> None:
    def themes_build(c, call=None, semantic=None):
        if call is not None:
            call("主题：给我这一年的主题")
        doc = {"themes": [{"title": "Familiar 发版与开源", "summary": "一年都在把它推上线", "share": share}],
               "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}
        if include_engine:
            doc["engine"] = engine
        return doc

    mod = SimpleNamespace(build=themes_build, CORPUS_MIN=2)
    if corpus is not None:
        mod._corpus = lambda _c: list(corpus)
    monkeypatch.setattr(annual_report_pkg, "themes", mod, raising=False)


def _angles_engine(monkeypatch, engine: str, *, include_engine: bool = True) -> None:
    def angles_build(c, angle, *, call=None, semantic=None, context=None, themes=None, narrative=None,
                     assistant_name="mili"):
        if call is not None:
            call(f"视角：{angle} 的三句洞察")
        doc = {"angle": angle, "angle_title": f"{angle} 的那一版",
               "verdict_title": "这一年你把工具当成了同事",
               "insights": [{"text": "凌晨四点还在调间距", "evidence": ["activity.latest_night.local_time"]}],
               "golden_quote": "写完这一版，天才刚亮"}
        if include_engine:
            doc["engine"] = engine
        return doc

    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=lambda c: "magazine", build=angles_build),
                        raising=False)


def test_host_generate_blocks_before_scan_when_no_model_is_configured(tmp_path, monkeypatch):
    """真宿主 model_sources.has_model()==False：扫盘 / 模型之前直接拦下，不落盘、不发卡。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: False)
    seen = install_siblings(monkeypatch, Seen())
    host = _install_host_caller(monkeypatch)

    r = rpc.generate(app, force=True)

    assert (r["ok"], r["reason"]) == (False, "model_not_configured")
    assert r["note"] == rpc.LLM_NOT_CONFIGURED_NOTE
    assert (r["artifact_id"], r["presentation_id"], r["embed_token"], r["preview"]) == (None, None, None, None)
    assert seen.scan == [] and seen.semantics == [] and seen.themes == [] and seen.angles == []
    assert seen.llm_calls == [] and host.calls == 0
    state = tmp_path / "data" / "annual_report" / "state.json"
    assert not state.exists()
    assert not app.artifacts.creates and not app.presentations.cards

    r_en = rpc.generate(app, force=True, language="en")
    assert (r_en["ok"], r_en["reason"]) == (False, "model_not_configured")
    assert r_en["note"] == rpc.LLM_NOT_CONFIGURED_NOTE_EN
    assert seen.scan == []


def test_host_generate_allows_offline_unittest_path_when_caller_is_forced_none(tmp_path, monkeypatch):
    """测试把 _caller_for monkeypatch 成 None：不当作真宿主 _KindCaller 模式，离线路径照常出卡。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: False)
    seen = install_siblings(monkeypatch, Seen())
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)

    r = rpc.generate(app, force=True)

    assert r["ok"] is True and r["artifact_id"] == "art_1"
    assert r["llm"] == "offline" and len(seen.scan) == 1
    assert len(app.artifacts.creates) == 1 and app.presentations.cards


def test_host_generate_blocks_when_angles_falls_back_to_offline(tmp_path, monkeypatch):
    """真宿主 _KindCaller 模式：angles 带回 engine=offline → 硬门禁拦下，不写 state、不出卡。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: True)
    seen = install_siblings(monkeypatch, Seen())
    _install_host_caller(monkeypatch)
    _themes_engine(monkeypatch, "llm", corpus=["先把发版脚本跑通", "把交付物整理成文档"])
    _angles_engine(monkeypatch, "offline")

    r = rpc.generate(app, force=True)

    assert (r["ok"], r["reason"]) == (False, "stage_rejected")
    assert r["note"] == rpc.LLM_STAGE_REJECTED_NOTE
    assert r["gate_reason"] == "angles_offline" and r["stage_failure_kind"] == "stage_rejected"
    assert len(seen.scan) == 1 and seen.render == []
    state = tmp_path / "data" / "annual_report" / "state.json"
    assert not state.exists()
    assert not app.artifacts.creates and not app.presentations.cards
    assert not app.ws.written


def test_host_generate_blocks_when_themes_falls_back_to_offline_with_real_corpus(tmp_path, monkeypatch):
    """真宿主 _KindCaller 模式：本次有真实对话正文而 themes 带回 engine=offline → 硬门禁拦下。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: True)
    seen = install_siblings(monkeypatch, Seen())
    _install_host_caller(monkeypatch)
    _themes_engine(monkeypatch, "offline", corpus=["先把发版脚本跑通", "把交付物整理成文档"])
    _angles_engine(monkeypatch, "llm")

    r = rpc.generate(app, force=True)

    assert (r["ok"], r["reason"]) == (False, "stage_rejected")
    assert r["note"] == rpc.LLM_STAGE_REJECTED_NOTE
    assert r["gate_reason"] == "themes_offline" and r["stage_failure_kind"] == "stage_rejected"
    assert len(seen.scan) == 1 and seen.render == []
    state = tmp_path / "data" / "annual_report" / "state.json"
    assert not state.exists()
    assert not app.artifacts.creates and not app.presentations.cards


def test_host_generate_live_model_engines_pass_the_gate(tmp_path, monkeypatch):
    """真宿主 _KindCaller 且模型真回包、angles / themes 均 engine=llm：照常发布并记 live。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: True)
    seen = install_siblings(monkeypatch, Seen())
    host = _install_host_caller(monkeypatch)
    _themes_engine(monkeypatch, "llm", corpus=["先把发版脚本跑通", "把交付物整理成文档"])
    _angles_engine(monkeypatch, "llm")

    r = rpc.generate(app, force=True)

    assert r["ok"] is True and r["artifact_id"] == "art_1"
    assert (r["llm"], r["meta"]["llm"]) == ("live", "live")
    assert host.live is True and len(seen.scan) == 1
    assert len(app.artifacts.creates) == 1 and app.presentations.cards
    assert (tmp_path / "data" / "annual_report" / "state.json").exists()


def test_host_generate_accepts_corpus_mode_zero_share_llm_themes(tmp_path, monkeypatch):
    """corpus_mode 下 themes 返回 engine=llm、share=0.0（不造假百分比）：宿主硬门禁照常放行。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: True)
    seen = install_siblings(monkeypatch, Seen())
    host = _install_host_caller(monkeypatch)
    _themes_engine(monkeypatch, "llm", corpus=["先把发版脚本跑通", "把交付物整理成文档"], share=0.0)
    _angles_engine(monkeypatch, "llm")

    r = rpc.generate(app, force=True)

    assert r["ok"] is True and r["artifact_id"] == "art_1"
    assert (r["llm"], r["meta"]["llm"]) == ("live", "live")
    assert host.live is True and len(seen.scan) == 1
    assert r["themes"][0]["share"] == 0.0
    assert len(app.artifacts.creates) == 1 and app.presentations.cards


def test_topic_evidence_private_samples_never_reach_public_census_or_state():
    """topic_evidence 的 samples 是用户原话：只喂主题模型，公开视图与落盘剥离都必须去掉。"""
    census = {**CENSUS, "topic_evidence": {
        "workspaces": [{"label": "Atlas", "sessions": 12, "days": 3, "tokens": 4,
                        "samples": ["这句用户原话只给模型看不能上屏"]}],
        "topic_signals": [{"term": "发版", "sessions": 8, "samples": ["先跑单测再发版"]}],
    }}
    assert "topic_evidence" in rpc._without_private_census(census), "模型归纳阶段必须保留 topic_evidence"

    public = rpc._public_census_view(census)
    assert "topic_evidence" not in public
    assert "这句用户原话只给模型看不能上屏" not in json.dumps(public, ensure_ascii=False)
    assert "先跑单测再发版" not in json.dumps(public, ensure_ascii=False)

    stripped = rpc._strip_material(census)
    assert "topic_evidence" not in stripped
    assert "这句用户原话只给模型看不能上屏" not in json.dumps(stripped, ensure_ascii=False)
    assert "topic_evidence" in census, "剥离不就地改调用方对象"


def test_host_reangle_blocks_when_angles_falls_back_to_offline_and_keeps_state(tmp_path, monkeypatch):
    """真宿主 reangle 同样硬门禁：angles engine=offline 时拦下，不写 state.json、不发新卡。"""
    app = fake_app(tmp_path)
    app.model_sources = SimpleNamespace(has_model=lambda: True)
    install_siblings(monkeypatch, Seen())
    _install_host_caller(monkeypatch)
    _themes_engine(monkeypatch, "llm", corpus=["先把发版脚本跑通", "把交付物整理成文档"])
    _angles_engine(monkeypatch, "llm")
    made = rpc.generate(app, force=True)
    assert made["ok"] is True

    state_path = tmp_path / "data" / "annual_report" / "state.json"
    before = state_path.read_bytes()
    cards_before = len(app.presentations.cards)
    bumps_before = len(app.artifacts.bumps)
    _angles_engine(monkeypatch, "offline")

    r = rpc.reangle(app, angle="roast")

    assert (r["ok"], r["reason"]) == (False, "stage_rejected")
    assert r["note"] == rpc.LLM_STAGE_REJECTED_NOTE
    assert r["gate_reason"] == "angles_offline"
    assert state_path.read_bytes() == before, "门禁失败不许改写 state.json"
    assert len(app.presentations.cards) == cards_before and len(app.artifacts.bumps) == bumps_before


def test_host_reangle_blocks_before_model_when_no_model_is_configured(tmp_path, monkeypatch):
    """真宿主 reangle 的前置模型门禁：has_model()==False 直接拦下，不调模型、不改 state。"""
    app = fake_app(tmp_path)
    install_siblings(monkeypatch, Seen())
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    made = rpc.generate(app, force=True)
    assert made["ok"] is True
    state_path = tmp_path / "data" / "annual_report" / "state.json"
    before = state_path.read_bytes()
    cards_before = len(app.presentations.cards)

    app.model_sources = SimpleNamespace(has_model=lambda: False)
    host = _install_host_caller(monkeypatch)
    r = rpc.reangle(app, angle="roast")

    assert (r["ok"], r["reason"]) == (False, "model_not_configured")
    assert r["note"] == rpc.LLM_NOT_CONFIGURED_NOTE
    assert host.calls == 0
    assert state_path.read_bytes() == before
    assert len(app.presentations.cards) == cards_before
