# 入口层（D-rpc-v3）自检：v3.3 的编排（单轨、四方法）、落盘状态、产物原地换内容、兼容入口、grepo 表登记。
# 编排的细节（三段生成的调用顺序、live/offline 判定、reangle 的视角轮转）在 test_rpc_v33.py 里验；
# 本文件守的是「落盘 / 产物 / 方法表 / proto」这些入口层自己的事。兄弟模块（census / semantics / themes / angles /
# narrative / render / privacy / llm / badges）在这里全用替身：替身挂在 pam.annual_report 包上，产品代码里的
# `_module("…")` 拿到的就是它。
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import rpc
from pam.base.rpc_base import RpcError

ROOT = Path(__file__).resolve().parents[3]
PROTO = ROOT / "proto"
ANGLES = ("diagnosis", "roast", "hype", "magazine")

CENSUS = {
    "schema": "pam.annual_report.census/1",
    # v5：落盘 census 必须带采集口径版本，rpc 复用前比它（不一致 → 自动重扫）。替身照真身 `_aggregate` 的形状写。
    "censused_with": census_mod.CENSUS_VERSION,
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2450000000, "input_ratio": 0.9973, "output_ratio": 0.0027},
    "cost": {"usd": 1234.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    # v4.2 §6.4 的「只喂语义、不许上屏」素材：真采的用户原话只在语义那一段被看到，
    # 落盘 / 返回体 / 产物里一律不留（rpc._strip_material 剥的就是这两处）。
    "projects": {"identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1),
                 "top": [{"cwd": "/u/x/familiar", "name": "familiar", "sessions": 120,
                          "quotes": [{"text": "把文档补齐", "session_id": "s_1"}]}]},
    "activity": {"busiest_day": {"date": "2026-12-14", "sessions": 22,
                                 "quotes": [{"text": "发版前的最后一把", "session_id": "s_2"}]}},
}

# familiar_context.collect(app) 的替身回包：哨兵对象，用来断言「上下文真的注进去了」（身份比对）。
CTX = SimpleNamespace(kind="familiar_context", empty=False)


# ───────────────────────── 替身 ─────────────────────────
class FakeDB:
    """只认两条查询：按 artifact_id 取产物行、取挂出去的卡（rpc._publish 与 refresh_cards 用到）。"""

    def __init__(self):
        self.rows = {}

    def one(self, sql, params=()):
        assert "FROM artifacts" in sql
        return self.rows.get(params[0])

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
    """产物入口：形状照 works/artifacts.py 的 create_for_delivery / card / bump（只保留 rpc._publish 用到的那几样）。"""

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
    """卡片：一张一份，embed_token 按顺序编号。"""

    def __init__(self):
        self.cards = []

    def create(self, kind, data, session_id, message_id=None):
        pid = f"wgt_{len(self.cards) + 1}"
        self.cards.append({"presentation_id": pid, "kind": kind, "session_id": session_id, "data": data})
        return {"presentation_id": pid, "kind": kind, "embed_token": f"emb_{len(self.cards)}"}


def fake_app(tmp_path: Path) -> SimpleNamespace:
    """一个只够 rpc 编排用的 App：数据目录、工作区、产物、卡片、库。"""
    db = FakeDB()
    ws = FakeWS(tmp_path / "ws")
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"), db=db, ws=ws,
                           artifacts=FakeArtifacts(ws, db), presentations=FakePresentations())


def install_fakes(monkeypatch, *, census=None, leaks=0) -> dict:
    """把九个兄弟模块换成替身，并记下谁被调了几次（scan 被调 = 扫了盘）。

    leaks>0：让替身审计报几处「没干净」，用来验 v3.3 的单轨口径——只记账，不改渲染、不拦产物。

    v4.2 加的那几个参数（census.scan 的 `ctx` / `cache`、semantics.build 与 angles.build 的 `context`）
    在替身里一律按关键字收下并记账：对不上真签名的话，红的是替身而不是编排。
    """
    seen = {"scan": [], "semantics": [], "themes": [], "angles": [], "narrative": [], "render": [], "audit": [],
            "collect": []}
    census = census if census is not None else CENSUS

    def scan(**kw):
        """v4.2 契约：`scan(*, home, year, now, tz, language="zh", workers, progress, ctx=None, cache=True)`。
        rpc 只传 language 与 ctx（cache 走默认），所以这里按关键字收，顺手把 ctx 记下来断言注入。"""
        seen["scan"].append({"language": kw.get("language", "zh"), "ctx": kw.get("ctx"),
                             "cache": kw.get("cache", True), "year": kw.get("year"),
                             "bypass_cache": kw.get("bypass_cache", False)})
        return census

    def collect(app):
        """familiar_context.collect(app)：回哨兵，好断言它原样传到了扫盘与两段吃上下文的生成。"""
        seen["collect"].append(app)
        return CTX

    def sem_build(c, call=None, context=None):
        seen["semantics"].append({"call": call, "context": context, "census": c})
        return {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar 开源发版与文档筹备", "sessions": 120}],
                "busiest_day": {}, "latest_night": {}}

    def themes_build(c, call=None, semantic=None):
        # v4.2：主题那一段要吃语义归纳出的项目名（`semantic`），不再是只有 census + call
        seen["themes"].append({"call": call, "semantic": semantic})
        return {"themes": [{"title": "Familiar 发版与开源", "summary": "一年都在把它推上线", "share": 0.32}],
                "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}

    def angles_build(c, angle, *, call=None, semantic=None, context=None,
                     themes=None, narrative=None, assistant_name=None):
        seen["angles"].append({"angle": angle, "call": call, "context": context,
                               "themes": themes, "narrative": narrative,
                               "assistant_name": assistant_name})
        return {"angle": angle, "angle_title": f"{angle} 的那一版", "verdict_title": "这一年你把工具当成了同事",
                "insights": [{"text": "凌晨四点还在调间距", "evidence": ["activity.latest_night.local_time"]}],
                "golden_quote": "写完这一版，天才刚亮"}

    def narrative_build(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        seen["narrative"].append({"angle": angle, "lang": lang, "themes": themes})
        return {"engine": "llm" if call is not None else "offline", "headline": f"{c['year']} 这一年",
                "subtag": "+ 凌晨四点调间距", "lang": lang, "angle": angle}

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        seen["render"].append({"angle": (angles or {}).get("angle"), "style_year": c.get("year"),
                               "lang": lang, "theme": theme})
        return (f"<!doctype html><html data-angle=\"{(angles or {}).get('angle')}\" data-lang=\"{lang}\" "
                f"data-theme=\"{theme}\" data-year=\"{c['year']}\"></html>")

    def audit(payload):
        seen["audit"].append({"keys": sorted(payload)})
        return {"leaks": [{"track": "html", "path": "html", "kind": "secret", "preview": "***"}] * leaks, "checked": 7}

    def forbidden(track):
        def boom(*_a, **_kw):
            raise AssertionError(f"v3.3 已无双轨，rpc 不该再调 privacy.{track}")
        return boom

    monkeypatch.setattr(annual_report_pkg, "census",
                        SimpleNamespace(scan=scan, CENSUS_VERSION=census_mod.CENSUS_VERSION,
                                        census_is_current=census_mod.census_is_current), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(build=sem_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(build=themes_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=lambda c: "magazine", build=angles_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative", SimpleNamespace(build=narrative_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(render_html=render_html), raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy",
                        SimpleNamespace(audit=audit, clean=lambda t: t,
                                        display_census=forbidden("display_census"),
                                        safe_census=forbidden("safe_census")), raising=False)
    # v4.2 起宿主内默认走原生 kind_call（_KindCaller）。这批测试守的是入口层（落盘 / 产物 / 方法表），
    # 不验模型链路，所以让 overridden() 为真 = 「用户显式配过这一段的端点」，rpc 就落回 llm.py 的独立通道；
    # 替身反正 available=False，三段照样各走确定性兜底。比给假 app 补 llm + model.llm_kinds + 事件循环省事。
    monkeypatch.setattr(annual_report_pkg, "llm",
                        SimpleNamespace(available=lambda: False, overridden=lambda module=None: True,
                                        call=lambda *a, **k: None), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(collect=collect), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges",
                        SimpleNamespace(labels=lambda c: [{"id": "grinder", "label": "真·肝帝",
                                                          "desc": "连肝 22 天", "tier": "high", "metric": 22.0}]),
                        raising=False)
    return seen


# ───────────────────────── generate：落盘 ─────────────────────────
def test_generate_writes_state_artifact_and_returns_card_fields(tmp_path, monkeypatch):
    """generate：扫一次盘 → 三段生成 → 叙事 → 渲染 → 落成 HTML 产物 + 文件卡，
    并把 census / 叙事 / 三段结果 / 标签 / 记账 meta 写进落盘状态。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    r = rpc.generate(app)

    # 形状：聊天卡片要的字段一个不少，值来自 census 与视角文档
    assert r["artifact_id"] == "art_1" and r["embed_token"] == "emb_1" and r["presentation_id"] == "wgt_1"
    assert (r["year"], r["timezone"], r["language"]) == (2026, "Asia/Shanghai", "zh")
    assert (r["engine"], r["headline"]) == ("offline", "2026 这一年")
    assert (r["sessions"], r["tokens_total"], r["cost_usd"]) == (420, 2450000000, 1234.5)
    assert r["empty"] is False and r["title"] == "2026 年终总结" and r["generated_at"]
    assert (r["angle"], r["verdict_title"], r["labels"][0]["label"]) == ("magazine", "这一年你把工具当成了同事", "真·肝帝")
    assert (r["ok"], r["reason"], r["audit_checked"], r["llm"]) == (True, "", 7, "offline")

    # 编排：只扫一次盘、三段各一次、渲染一次、审计一次（单轨，没有第二遍）
    assert len(seen["scan"]) == 1 and seen["scan"][0]["language"] == "zh"
    # v4.2 §6.2：Familiar 上下文注进去了（扫盘一份、语义与视角各一份；四重隐私护栏就挂在这条路上）
    assert seen["scan"][0]["ctx"] is CTX, "扫盘要带上 familiar_context.collect(app) 的结果"
    assert [x["context"] for x in seen["semantics"] + seen["angles"]] == [CTX, CTX]
    assert [len(seen[k]) for k in ("semantics", "themes", "angles", "narrative", "render", "audit")] == [1] * 6
    assert seen["render"][0]["theme"] == "auto" and seen["render"][0]["lang"] == "zh"

    # 落盘：工作区里有 HTML，卡片是 file 卡，状态里有 census / 三段 / 标签 / 产物
    assert app.ws.written["artifacts/art_1.html"].startswith("<!doctype html>")
    assert app.presentations.cards[0]["kind"] == "file"
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["schema"] == rpc.STATE_SCHEMA and state["year"] == 2026
    assert state["census"]["year"] == 2026 and state["angles"]["angle"] == "magazine"
    assert state["narrative"]["engine"] == "offline" and state["labels"][0]["id"] == "grinder"
    assert state["themes"]["prompts"][0]["count"] == 42 and state["meta"]["llm"] == "offline"
    assert state["artifact"]["artifact_id"] == "art_1"
    # v4.2 §6.4：真实用户原话只喂语义，落盘里一处都不许留（隐私：原话池不进产物）
    assert seen["semantics"][0]["census"]["projects"]["top"][0]["quotes"], "语义那一段照旧看得见原话素材"
    assert "quotes" not in state["census"]["projects"]["top"][0], "projects.top[].quotes 不该落盘"
    assert "quotes" not in state["census"]["activity"]["busiest_day"], "busiest_day.quotes 不该落盘"


def test_generate_reuses_cached_census_unless_forced(tmp_path, monkeypatch):
    """generate 第二次不带 force 不再扫盘（复用落盘的 Census），force=true 才重扫；产物原地换内容，不另建一份。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    first = rpc.generate(app)
    again = rpc.generate(app)
    assert len(seen["scan"]) == 1, "没 force 的第二次不该再扫盘"
    assert again["artifact_id"] == first["artifact_id"], "这一年已经有一份，应该原地换内容"
    assert len(app.artifacts.creates) == 1 and app.artifacts.bumps == ["art_1"]
    assert app.ws.versions == [("artifact: 2026 年终总结", ("artifacts/art_1.html",))]

    rpc.generate(app, force=True)
    assert len(seen["scan"]) == 2, "force=true 必须重扫一遍盘"


# ───────────────────────── 单轨：审计只记账 ─────────────────────────
def test_privacy_audit_only_counts_and_never_changes_the_render(tmp_path, monkeypatch):
    """v3.3 已无双轨：审计报了几处也只记账，渲染只做一遍、产物照交、display_census / safe_census 一次都不许调。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch, leaks=3)
    r = rpc.generate(app)

    assert (r["ok"], r["artifact_id"]) == (True, "art_1")
    assert (r["audit_checked"], r["audit_leaks"], r["redacted"]) == (7, 3, False)
    assert len(seen["render"]) == 1 and len(seen["audit"]) == 1
    assert sorted(seen["audit"][0]["keys"]) == ["angles", "census", "html", "narrative", "semantics", "themes"]
    assert app.ws.written["artifacts/art_1.html"].startswith("<!doctype html>")
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["meta"]["audit"] == {"checked": 7, "leaks": 3}


# ───────────────────────── restyle（兼容入口）与 reangle ─────────────────────────
def test_restyle_maps_legacy_style_to_an_angle_without_rescanning(tmp_path, monkeypatch):
    """restyle：旧的风格 id 折成视角后走 reangle 同一条路，不重扫盘、语义与主题不重算。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    base = rpc.generate(app)
    r = rpc.restyle(app, style="roast")

    assert len(seen["scan"]) == 1, "restyle 不许重扫盘"
    assert r["angle"] == "roast" and r["year"] == 2026
    assert r["artifact_id"] == base["artifact_id"], "换视角换的是同一份产物"
    assert [x["angle"] for x in seen["angles"]] == ["magazine", "roast"]
    assert (len(seen["semantics"]), len(seen["themes"])) == (1, 1), "语义 / 主题复用落盘，不重算"
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["angles"]["angle"] == "roast"


def test_reangle_and_restyle_without_any_report_do_not_scan_disk(tmp_path, monkeypatch):
    """还没生成过时 reangle / restyle 回 not_found，绝不替用户悄悄扫一遍盘。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    for call in (lambda: rpc.reangle(app), lambda: rpc.reangle(app, angle="roast"),
                 lambda: rpc.restyle(app, style="roast")):
        with pytest.raises(RpcError) as e:
            call()
        assert e.value.code == "not_found" and "先出一份" in str(e.value)
    assert seen["scan"] == [] and app.artifacts.creates == []


def test_rpc_layer_rejects_unknown_angle_and_style_before_threading(tmp_path, monkeypatch):
    """RPC 那一层先校参数：认不出的视角 / 风格回 bad_request，且不排到工作线程、不落盘。"""
    app = fake_app(tmp_path)
    install_fakes(monkeypatch)
    routes = {x.name: x for x in rpc.routes(app)}
    with pytest.raises(RpcError) as e:
        asyncio_run(routes["annual_report.restyle"].fn({"style": "drama"}, None))
    assert e.value.code == "bad_request" and "diagnosis" in str(e.value)
    with pytest.raises(RpcError) as e:
        asyncio_run(routes["annual_report.reangle"].fn({"angle": "oracle"}, None))
    assert e.value.code == "bad_request" and "roast" in str(e.value)
    assert app.artifacts.creates == []


# ───────────────────────── latest ─────────────────────────
def test_latest_empty_state_before_any_report(tmp_path, monkeypatch):
    """latest 没生成过：回空态（empty=true、id 与 token 为 null、数字全 0），不扫盘、不报错。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    r = rpc.latest(app)
    assert r["empty"] is True and r["artifact_id"] is None and r["embed_token"] is None
    assert (r["year"], r["sessions"], r["tokens_total"], r["cost_usd"], r["generated_at"]) == (0, 0, 0, 0.0, "")
    assert (r["ok"], r["audit_checked"], r["redacted"], r["angle"]) == (False, 0, False, "")
    assert seen["scan"] == []


def test_latest_reads_the_last_report_without_touching_disk(tmp_path, monkeypatch):
    """latest 生成过之后：给出最近那份的 id / 标题 / 视角 / 头条与总量数字，仍然不扫盘、不重新渲染。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    made = rpc.generate(app)
    rpc.restyle(app, style="hype")
    r = rpc.latest(app)

    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == (
        made["artifact_id"], made["presentation_id"], made["embed_token"])
    assert (r["title"], r["year"], r["angle"], r["headline"]) == ("2026 年终总结", 2026, "hype", "2026 这一年")
    assert (r["empty"], r["sessions"], r["tokens_total"]) == (False, 420, 2450000000)
    assert len(seen["scan"]) == 1 and len(seen["render"]) == 2, "latest 既不该扫盘也不该重渲染"


# ───────────────────────── 方法表 / 契约 ─────────────────────────
def test_routes_are_five_client_methods_with_explicit_kind(tmp_path):
    """usage 与 latest 只读，三种生成动作可写，五条均为客户端方法。"""
    routes = rpc.routes(fake_app(tmp_path))
    expected = [("usage", "read"), ("generate", "write"), ("reangle", "write"),
                ("restyle", "write"), ("latest", "read")]
    assert [(r.name, r.kind, r.audience, r.owner) for r in routes] == [
        (f"annual_report.{action}", kind, "client", "U28-annual-report") for action, kind in expected]


def test_proto_registers_the_client_methods():
    """完整版和个人版均登记同一组年报方法。"""
    want = {"annual_report.generate": ("write", "client", ["force"]),
            "annual_report.reangle": ("write", "client", ["angle"]),
            "annual_report.restyle": ("write", "client", ["style"]),
            "annual_report.usage": ("read", "client", []),
            "annual_report.latest": ("read", "client", [])}
    for name in ("methods.json", "methods.nogroup.json"):
        doc = json.loads((PROTO / name).read_text(encoding="utf-8"))
        rows = {e["name"]: e for e in doc["methods"]}
        for method, (kind, audience, params) in want.items():
            assert method in rows, f"{name} 少一条 {method}"
            assert (rows[method]["kind"], rows[method]["audience"], rows[method]["params"]) == (kind, audience, params), (
                f"{name} 的 {method}")
            assert rows[method]["owner"] == "U28-annual-report", f"{name} 的 {method} 缺 owner"
            assert rows[method].get("returns") in (None, []) or len(rows[method]["returns"]) > 0, (
                f"{name} 的 {method} returns 形状异常")
        assert [e["name"] for e in doc["methods"]] == sorted(rows), f"{name} 没按名字排序"


def asyncio_run(coro):
    """跑一个协程（处理函数都是 async 的，这里只验那一层的参数校验）。"""
    import asyncio

    return asyncio.run(coro)
