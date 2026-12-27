# v3.3 入口层自检（D-rpc-v3）：新增 reangle、接真模型、去 safe 双轨、5 屏产出。
# 兄弟模块（census / semantics / themes / angles / narrative / render / privacy / llm / badges）在这里全用替身：
# 本文件只验编排（谁按什么顺序、拿到什么参数、换视角重不重扫盘、meta 里记成 live 还是 offline），
# 各模块自己的算法在各自的测试里验。替身挂在 pam.annual_report 包上，产品代码里的 `_module("…")` 拿到的就是它
# （子模块真身到位之前 / 之后都照样能跑）。
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import rpc
from pam.base.rpc_base import RpcError
from pam.tools.annual_report import annual_report_tool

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
    "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
                 "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1), "top": []},
}


def has_cjk(text: object) -> bool:
    """测试里的语言探针：可见文案出现汉字就算没本地化（英文产物要求全英文）。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


# familiar_context.collect(app) 的替身回包：哨兵对象，断言「上下文真的注进去了」用身份比对。
CTX = SimpleNamespace(kind="familiar_context", empty=False)

# 契约 §0 的禁用词（含 v1 的那些说法）：工具描述里一个都不许出现。
BANNED = ("AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源", "含代理价",
          "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour", "6 屏")


# ───────────────────────── App / 产物替身 ─────────────────────────
class FakeDB:
    def __init__(self):
        self.rows = {}

    def one(self, sql, params=()):
        assert "FROM artifacts" in sql
        return self.rows.get(params[0])

    def all(self, sql, params=()):
        assert "FROM presentations" in sql
        return []


class FakeWS:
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
    db = FakeDB()
    ws = FakeWS(tmp_path / "ws")
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"), db=db, ws=ws,
                           artifacts=FakeArtifacts(ws, db), presentations=FakePresentations())


# ───────────────────────── 兄弟模块替身 ─────────────────────────
class Seen:
    """记下每个替身被调了几次、拿到什么参数（scan 被调 = 扫了盘）。"""

    def __init__(self):
        self.order = []
        self.scan = []
        self.semantics = []
        self.themes = []
        self.angles_build = []
        self.angles_match = []
        self.narrative = []
        self.render = []
        self.audit = []
        self.labels = []
        self.llm_calls = []
        self.clean = []
        self.collect = []
        self.persona = []
        self.hardware = []


def install(monkeypatch, *, llm_on=True, llm_reply='{"ok": 1}', leaks=0, census=None,
            endpoint_overridden=True) -> Seen:
    """把九个兄弟模块换成替身。llm_on=False 模拟「没 key」；llm_reply=None 模拟「有 key 但每次调用都失败」。

    `endpoint_overridden=False` 模拟 v4.2 的**默认**路：用户没显式配端点 → 宿主内走原生 kind_call
    （rpc._KindCaller）；默认的 True 表示「显式覆盖过这一段」，rpc 落回 annual_report/llm.py 那条独立通道，
    也就是替身里的 `llm.call` —— 这层选择写在注释里，是因为它决定了三段拿到的是哪种调用器。
    """
    seen = Seen()
    data = census if census is not None else CENSUS
    now = datetime.fromisoformat(CENSUS["generated_at"])
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now))

    def scan(**kw):
        """记录生成报告时传入的年份、语言、上下文与强制重扫标志。"""
        seen.scan.append({"language": kw.get("language", "zh"), "ctx": kw.get("ctx"),
                          "cache": kw.get("cache", True), "year": kw.get("year"),
                          "bypass_cache": kw.get("bypass_cache", False)})
        return data

    def collect(app):
        """familiar_context.collect(app)：回哨兵，好断言它原样传到了扫盘与两段吃上下文的生成。"""
        seen.collect.append(app)
        return CTX

    def sem_build(c, call=None, context=None):
        seen.order.append("semantics")
        seen.semantics.append({"census": c, "call": call, "context": context})
        if call is not None:  # 真模块拿到 call 就会发一次模型（回包不合用时自己退回兜底）
            call("语义：给我这几个目录的人话名")
        return {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar 开源发版与文档筹备", "sessions": 120}],
                "busiest_day": {"date": "2026-12-14", "name": "发版前的最后一把", "quote": "把文档补齐"},
                "latest_night": {"date": "2026-12-16", "local_time": "04:25", "name": "调间距", "quote": "再调一版"}}

    def themes_build(c, call=None, semantic=None):
        # v4.2：主题那一段要吃语义归纳出的项目名（`semantic`），不再是只有 census + call
        seen.order.append("themes")
        seen.themes.append({"census": c, "call": call, "semantic": semantic})
        if call is not None:
            call("主题：给我这一年的 4-6 个主题")
        return {"themes": [{"title": "Familiar 发版与开源", "summary": "一年都在把它推上线", "share": 0.32}],
                "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42}]}

    def angles_match(c):
        seen.angles_match.append(c)
        return "magazine"

    def angles_build(c, angle, *, call=None, semantic=None, context=None, themes=None, narrative=None,
                     assistant_name="mili"):
        seen.order.append("angles")
        seen.angles_build.append({"census": c, "angle": angle, "call": call, "semantic": semantic,
                                  "context": context, "themes": themes, "narrative": narrative,
                                  "assistant_name": assistant_name})
        if call is not None:
            call(f"视角：{angle} 的三句洞察")
        return {"angle": angle, "angle_title": f"{angle} 的那一版",
                "verdict_title": "这一年你把工具当成了同事",
                "insights": [{"text": "凌晨四点还在调间距", "evidence": ["activity.latest_night.local_time"]}],
                "golden_quote": "写完这一版，天才刚亮"}

    def persona_build(c, semantics=None, themes=None, *, call=None, lang="zh"):
        seen.persona.append({"census": c, "semantics": semantics, "themes": themes,
                             "call": call, "lang": lang})
        return {"id": "observed", "matched": False, "name": "", "art": "", "line": "",
                "copy": "", "facts": [], "evidence": {}, "engine": "llm" if call is not None else "deterministic"}

    def hardware_build(c, semantics=None, themes=None, *, call=None, lang="zh"):
        seen.hardware.append({"census": c, "semantics": semantics, "themes": themes,
                              "call": call, "lang": lang})
        return {"mode": "ideal", "title": "", "lead": "", "panel_title": "", "facts": [],
                "body": "", "footer_note": "", "evidence": {},
                "engine": "llm" if call is not None else "deterministic"}

    def narrative_build(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        seen.order.append("narrative")
        seen.narrative.append({"census": c, "angle": angle, "semantic": semantic, "themes": themes,
                               "call": call, "lang": lang})
        return {"engine": "llm" if call is not None else "offline", "headline": "2026 这一年",
                "subtag": "+ 凌晨四点调间距", "lang": lang, "angle": angle}

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        seen.order.append("render")
        seen.render.append({"census": c, "narrative": narrative, "semantic": semantic, "themes": themes,
                            "angles": angles, "lang": lang, "theme": theme})
        return (f"<!doctype html><html data-angle=\"{angles.get('angle') if isinstance(angles, dict) else ''}\" "
                f"data-lang=\"{lang}\" data-theme=\"{theme}\" data-year=\"{c['year']}\"></html>")

    def audit(payload):
        seen.order.append("audit")
        seen.audit.append({"keys": sorted(payload), "html": payload.get("html") or ""})
        return {"leaks": [{"track": "html", "path": "html", "kind": "secret", "preview": "***"}] * leaks,
                "checked": 7}

    def clean(text):
        seen.clean.append(text)
        return text

    def labels(c):
        seen.labels.append(c)
        return [{"id": "grinder", "label": "真·肝帝", "desc": "连肝 22 天不带喘", "tier": "high", "metric": 22.0}]

    def llm_call(prompt, **kw):
        seen.llm_calls.append({"prompt": prompt, "kw": kw})
        return llm_reply

    def forbidden(track):
        """v3.3 起这两条路不该再被 rpc 碰：真被调到就是回归。"""
        def boom(*_a, **_kw):
            raise AssertionError(f"v3.3 已无双轨，rpc 不该再调 privacy.{track}")
        return boom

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
                        SimpleNamespace(audit=audit, clean=clean, scrub_text=lambda text: text,
                                        display_census=forbidden("display_census"),
                                        safe_census=forbidden("safe_census")), raising=False)
    monkeypatch.setattr(annual_report_pkg, "persona_v3",
                        SimpleNamespace(build_persona=persona_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "hardware_v3",
                        SimpleNamespace(build_hardware=hardware_build), raising=False)
    llm_stub = SimpleNamespace(available=lambda: llm_on, call=llm_call)
    if endpoint_overridden:
        # v4.2 架构 2：宿主内默认走原生 kind_call，只有「用户显式配过这一段的端点」才落回 llm.py。
        # 这个分支显式置真 —— 三段仍是 llm.call，替身数得到「发了几次 / 成几次」，live/offline 口径不变；
        # 也不必给假 app 造 llm + model.llm_kinds + 事件循环（_KindCaller 要 run_coroutine_threadsafe）。
        llm_stub.overridden = lambda module=None: True
    monkeypatch.setattr(annual_report_pkg, "llm", llm_stub, raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(collect=collect), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges", SimpleNamespace(labels=labels), raising=False)
    return seen


# ───────────────────────── generate：编排顺序 + 真模型 ─────────────────────────
def test_generate_wires_the_llm_into_every_segment_in_order(tmp_path, monkeypatch):
    """有 key 时：semantics → themes → narrative(P1–P4) → angles(P5) → render → audit 依次走一遍；
    narrative 先拿轻量 skin 档位写前四页，最后 angles 拿到 themes 与前四页 narrative 直传写 P5 来信。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    r = rpc.generate(app)

    assert seen.order == ["semantics", "themes", "narrative", "angles", "render", "audit"]
    assert [x["call"] is not None for x in seen.semantics + seen.themes + seen.angles_build] == [True] * 3
    # narrative 先跑：只拿轻量 skin/angle 档位名，不触发 angles.build。
    assert seen.narrative[0]["angle"] == {"skin": "magazine", "angle": "magazine"}
    assert seen.narrative[0]["lang"] == "zh"
    assert seen.narrative[0]["semantic"]["projects"][0]["sessions"] == 120
    assert seen.narrative[0]["themes"]["prompts"][0]["count"] == 42
    # 最后 angles.build 拿到同一份 themes 与前四页 narrative，以及当前小助手默认称呼 mili。
    assert seen.angles_build[0]["themes"]["themes"][0]["title"] == "Familiar 发版与开源"
    assert seen.angles_build[0]["narrative"]["headline"] == "2026 这一年"
    assert seen.angles_build[0]["assistant_name"] == "mili"
    assert seen.render[0]["semantic"] is not None and seen.render[0]["angles"]["angle"] == "magazine"
    assert seen.render[0]["theme"] == "auto" and seen.render[0]["lang"] == "zh"
    # v4.2 §6.2：Familiar 上下文注进去了（扫盘一份、语义与视角各一份）
    assert seen.scan[0]["year"] == CENSUS["year"]
    assert seen.scan[0]["ctx"] is CTX, "扫盘要带上 familiar_context.collect(app) 的结果"
    assert [x["context"] for x in seen.semantics + seen.angles_build] == [CTX, CTX]
    # 三段都真发过模型（语义 / 主题 / 视角），llm 记 live，三段耗时都在
    assert len(seen.llm_calls) == 3 and r["llm"] == "live" and r["meta"]["llm"] == "live"
    assert all(isinstance(r[k], int) and r[k] >= 0 for k in ("semantics_ms", "themes_ms", "angles_ms"))


def test_generate_defaults_to_the_native_kind_path_inside_the_host(tmp_path, monkeypatch):
    """v4.2 的默认路：用户没显式配端点（llm 上没有 overridden）→ 三段走 _KindCaller → 宿主原生 kind_call，
    annual_report/llm.py 那条独立通道一次都不碰。假 app 没有在跑的事件循环（app.bus 缺席），_run_in_loop
    拿不到 loop 就让这一段回 None：同步代码里绝不自己 asyncio.run 去抢宿主的事件循环。

    真宿主 _KindCaller 模式且盘面非空时，模型全失败绝不能拿离线兜底模板出卡：硬门禁直接拦下，不落盘、不发卡。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, endpoint_overridden=False)
    r = rpc.generate(app)

    assert seen.llm_calls == [], "宿主内默认不该落到 llm.py 的独立通道"
    assert [x["call"] is not None for x in seen.semantics + seen.themes + seen.angles_build] == [True] * 3, (
        "三段照样各拿到一个调用器（原生 kind 的那个，不是 llm.py 的）")
    assert r["ok"] is False and r["reason"] == "provider_error"
    assert r["note"] == rpc.LLM_FAILED_NOTE
    assert r["llm"] == "" and r["artifact_id"] is None and r["presentation_id"] is None
    assert not app.artifacts.creates and not app.presentations.cards
    assert not rpc.state_path(app).exists(), "真宿主模型全失败时不许写 state.json"


def test_generate_returns_old_and_new_card_fields(tmp_path, monkeypatch):
    """返回体：v1 的老键一个不少，另加 angle / verdict_title / labels / themes（卡片要用）。"""
    app = fake_app(tmp_path)
    install(monkeypatch)
    r = rpc.generate(app)

    for key in ("artifact_id", "embed_token", "title", "headline", "tokens_total", "cost_usd", "sessions",
                "empty", "ok", "note", "presentation_id", "year", "timezone", "language", "generated_at",
                "audit_checked", "redacted", "reason", "engine", "subtag"):
        assert key in r, f"老键 {key} 不该丢"
    assert (r["artifact_id"], r["embed_token"]) == ("art_1", "emb_1")
    assert (r["title"], r["year"], r["language"]) == ("2026 年终总结", 2026, "zh")
    assert (r["sessions"], r["tokens_total"], r["cost_usd"]) == (420, 2450000000, 1234.5)
    assert (r["ok"], r["reason"], r["redacted"]) == (True, "", False)
    assert r["angle"] == "magazine" and r["verdict_title"] == "这一年你把工具当成了同事"
    assert r["golden_quote"] == "写完这一版，天才刚亮"
    assert r["labels"][0]["label"] == "真·肝帝" and r["themes"][0]["title"] == "Familiar 发版与开源"
    assert app.ws.written["artifacts/art_1.html"].startswith("<!doctype html>")
    assert app.presentations.cards[0]["kind"] == "file"


def test_generate_marks_offline_when_llm_has_no_key(tmp_path, monkeypatch):
    """没 key：三段都收到 call=None（各自走确定性兜底），meta 里如实记 llm=offline，产物照交。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    r = rpc.generate(app)

    assert [x["call"] for x in seen.semantics + seen.themes + seen.angles_build] == [None, None, None]
    assert seen.narrative[0]["call"] is None
    assert seen.llm_calls == [], "没 key 时一次模型都不该发"
    assert r["llm"] == "offline" and r["meta"]["llm"] == "offline"
    assert r["ok"] is True and r["artifact_id"] == "art_1"


def test_generate_marks_offline_when_every_llm_call_fails(tmp_path, monkeypatch):
    """有 key 但每次都失败（llm.call 契约上不抛、回 None）：整体仍记 offline，不假装 live。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=True, llm_reply=None)
    r = rpc.generate(app)

    assert len(seen.llm_calls) == 3, "三段都发过（各失败一次），不该自动放弃"
    assert r["llm"] == "offline" and r["meta"]["llm"] == "offline"
    assert r["ok"] is True


# ───────────────────────── 去双轨：审计只记账 ─────────────────────────
def test_generate_records_privacy_audit_but_never_blocks_the_artifact(tmp_path, monkeypatch):
    """audit 只留计数：扫出泄漏也不改渲染、不拦产物（v3.3 已无双轨），display_census / safe_census 一次都不许调。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, leaks=2)
    r = rpc.generate(app)

    assert (r["ok"], r["artifact_id"]) == (True, "art_1"), "记账归记账，产物照交"
    assert (r["audit_checked"], r["audit_leaks"]) == (7, 2)
    assert len(seen.render) == 1, "发现泄漏不该再渲染第二次（那条退路已删）"
    assert len(seen.audit) == 1 and sorted(seen.audit[0]["keys"]) == ["angles", "census", "html", "narrative",
                                                                    "semantics", "themes"]
    assert seen.clean == [], "静默清洗在 census / render 两侧，rpc 里不该再造一遍"
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["meta"]["audit"] == {"checked": 7, "leaks": 2}
    assert state["artifact"]["artifact_id"] == "art_1"


def test_generate_reuses_cached_census_unless_forced(tmp_path, monkeypatch):
    """没 force 的第二次不再扫盘（复用落盘 census），产物原地换内容；force=true 才重扫。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    first = rpc.generate(app)
    again = rpc.generate(app)
    assert len(seen.scan) == 1, "没 force 的第二次不该再扫盘"
    assert again["artifact_id"] == first["artifact_id"] and len(app.artifacts.creates) == 1
    assert app.artifacts.bumps == ["art_1"]

    rpc.generate(app, force=True)
    assert len(seen.scan) == 2, "force=true 必须重扫一遍盘"


# ───────────────────────── reangle ─────────────────────────
def test_reangle_switches_to_next_angle_without_rescanning(tmp_path, monkeypatch):
    """reangle 不传 angle：按四视角顺序取「下一个」（magazine → diagnosis），复用落盘 census / 语义 / 主题，
    只重算视角 → 新叙事 → 新 HTML，原地换产物内容。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    base = rpc.generate(app)
    assert base["angle"] == "magazine"
    scans, sems, themes_built, angles_built = len(seen.scan), len(seen.semantics), len(seen.themes), len(seen.angles_build)

    r = rpc.reangle(app)

    assert len(seen.scan) == scans == 1, "reangle 绝不重扫盘"
    assert (len(seen.semantics), len(seen.themes)) == (sems, themes_built), "语义 / 主题复用落盘，不重算"
    assert len(seen.angles_build) == angles_built + 1 and seen.angles_build[-1]["angle"] == "diagnosis"
    assert r["angle"] == "diagnosis" and r["artifact_id"] == base["artifact_id"] == "art_1"
    assert len(seen.render) == 2 and seen.render[-1]["angles"]["angle"] == "diagnosis"
    assert r["ok"] is True and r["note"] == rpc.OK_NOTE
    assert app.ws.written["artifacts/art_1.html"].count("data-angle=\"diagnosis\"") == 1
    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["angles"]["angle"] == "diagnosis"
    # v3 起叙事先跑（拿轻量 skin），angles 算完再同步进 narrative.p5：字段内容不在这里钉死
    stored = state["narrative"]["p5"]
    assert isinstance(stored, dict) and stored.get("angle") == "diagnosis"
    assert stored.get("insights") and stored.get("golden_quote")


def test_reangle_wraps_around_and_accepts_an_explicit_angle(tmp_path, monkeypatch):
    """再换一次从 diagnosis 轮到 roast；显式传 angle 就用传的那个；认不出的值回 bad_request 且不落产物。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    rpc.generate(app)  # magazine
    assert rpc.reangle(app)["angle"] == "diagnosis"
    assert rpc.reangle(app)["angle"] == "roast"
    assert rpc.reangle(app, angle="hype")["angle"] == "hype"
    assert len(seen.scan) == 1 and [x["angle"] for x in seen.angles_build] == ["magazine", "diagnosis", "roast", "hype"]

    before = len(seen.render)
    with pytest.raises(RpcError) as e:
        rpc.reangle(app, angle="oracle")
    assert e.value.code == "bad_request" and "diagnosis" in str(e.value)
    assert len(seen.render) == before, "认不出的视角不该渲染一次"


def test_reangle_before_any_report_does_not_scan(tmp_path, monkeypatch):
    """还没出过这一年的报告：reangle 回 not_found，绝不替用户悄悄扫一遍盘。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    with pytest.raises(RpcError) as e:
        rpc.reangle(app)
    assert e.value.code == "not_found" and "先出一份" in str(e.value)
    assert seen.scan == [] and app.artifacts.creates == []


def test_restyle_still_works_as_a_compatibility_alias(tmp_path, monkeypatch):
    """restyle 只剩一层参数翻译：旧的风格 id 折成视角后走同一条 reangle（语义 / 主题复用，不重扫盘）。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    rpc.generate(app)
    r = rpc.restyle(app, style="roast")
    assert r["angle"] == "roast" and len(seen.scan) == 1
    assert rpc.restyle(app, style="savage")["angle"] == "roast", "旧风格 id 也折成视角"
    with pytest.raises(RpcError) as e:
        rpc.restyle(app, style="drama")
    assert e.value.code == "bad_request"


# ───────────────────────── latest ─────────────────────────
def test_latest_reports_angle_labels_and_themes(tmp_path, monkeypatch):
    """latest 读落盘：给出视角 / 判词 / 标签 / 主题 / llm 与三段耗时，仍然不扫盘、不重渲染。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    made = rpc.generate(app)
    r = rpc.latest(app)

    assert (r["artifact_id"], r["embed_token"]) == (made["artifact_id"], made["embed_token"])
    assert (r["empty"], r["sessions"], r["tokens_total"]) == (False, 420, 2450000000)
    assert (r["angle"], r["verdict_title"]) == ("magazine", "这一年你把工具当成了同事")
    assert r["labels"][0]["id"] == "grinder" and r["themes"][0]["title"] == "Familiar 发版与开源"
    assert (r["llm"], r["ok"]) == ("live", True) and isinstance(r["angles_ms"], int)
    assert len(seen.scan) == 1 and len(seen.render) == 1, "latest 既不该扫盘也不该重渲染"


def test_latest_empty_state_before_any_report(tmp_path, monkeypatch):
    """没生成过：回空态（empty=true、id 与 token 为 null、数字全 0、新键是空容器），不报错。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    r = rpc.latest(app)
    assert r["empty"] is True and r["artifact_id"] is None and r["embed_token"] is None
    assert (r["year"], r["sessions"], r["tokens_total"], r["cost_usd"], r["generated_at"]) == (0, 0, 0, 0.0, "")
    assert (r["angle"], r["labels"], r["themes"], r["ok"]) == ("", [], [], False)
    assert seen.scan == []


# ───────────────────────── 语言：可见回执 + 目标语言 census ─────────────────────────
def test_english_generate_localizes_receipts_and_uses_target_language_census(tmp_path, monkeypatch):
    """英文实例：note / preview.note / 核对提示都用英文；在构建叙事与标签前，census 已是 en。"""
    app = fake_app(tmp_path)
    app.cfg.language = "en"
    seen = install(monkeypatch, llm_on=False)

    r = rpc.generate(app)

    assert (r["language"], r["title"]) == ("en", "2026 Year in Review")
    assert r["note"] == rpc.OK_NOTE_EN and not has_cjk(r["note"])
    assert r["preview"] and r["preview"]["note"] == rpc.PREVIEW_NOTE_EN
    assert not has_cjk(r["preview"]["note"])
    # 单卡契约（2026-12-18）：交互年报卡自动挂载，不再让模型另附文件卡、也不再把它写进回复
    note = r["preview"]["note"].lower()
    assert "interactive report" in note and "file card" in note
    assert "no separate" in note or "do not" in note
    assert not has_cjk(r["verify"]["hint"])
    assert not has_cjk(r["writing_rules"]["derived_documents"]["note"])

    # 扫盘就用目标语言；叙事 / 视角 / 标签拿到的 census 也必须是 en（缓存与首扫同一把尺）
    assert seen.scan[0]["language"] == "en"
    assert [x["census"]["language"] for x in seen.semantics] == ["en"]
    assert [x["census"]["language"] for x in seen.themes] == ["en"]
    assert [x["census"]["language"] for x in seen.angles_build] == ["en"]
    assert [x["language"] for x in seen.labels] == ["en"]
    assert seen.narrative[-1]["lang"] == "en" and seen.render[-1]["lang"] == "en"
    state = json.loads(rpc.state_path(app).read_text(encoding="utf-8"))
    assert (state["language"], state["census"]["language"]) == ("en", "en")


def test_language_switch_reuses_the_same_statistics_and_relabels_without_rescanning(tmp_path, monkeypatch):
    """先 zh 生成、切 en 再生成：不重扫、数字原样复用；标签 / 视角 / 叙事按 en 重算。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    zh = rpc.generate(app)
    assert zh["language"] == "zh" and seen.scan[0]["language"] == "zh"

    app.cfg.language = "en"
    en = rpc.generate(app)

    assert len(seen.scan) == 1, "切语言不许重扫盘（同一份统计不重新计数）"
    assert (en["language"], en["title"]) == ("en", "2026 Year in Review")
    assert (en["tokens_total"], en["sessions"], en["cost_usd"]) == (
        zh["tokens_total"], zh["sessions"], zh["cost_usd"])
    # 第一次 zh、第二次 en：标签确实重算了，而不是沿用落盘的旧标签
    assert [x["language"] for x in seen.labels] == ["zh", "en"]
    assert [x["census"]["language"] for x in seen.angles_build] == ["zh", "en"]
    assert seen.narrative[-1]["lang"] == "en" and seen.render[-1]["lang"] == "en"
    assert en["note"] == rpc.OK_NOTE_EN and not has_cjk(en["note"])
    state = json.loads(rpc.state_path(app).read_text(encoding="utf-8"))
    assert state["language"] == "en" and state["census"]["language"] == "en"
    assert state["meta"]["census"]["reused"] is True and state["meta"]["census"]["rescanned"] is False


def test_latest_keeps_the_artifact_language_and_reangle_uses_the_core_language(tmp_path, monkeypatch):
    """latest 只读：切语言后仍如实返回旧产物的 zh，且不改写旧报告；reangle 才按当前 Core 语言重出 en。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    made = rpc.generate(app)  # zh
    artifact = app.ws.root / "artifacts" / "art_1.html"
    state_before = rpc.state_path(app).read_text(encoding="utf-8")
    html_before = artifact.read_text(encoding="utf-8")

    app.cfg.language = "en"
    old = rpc.latest(app)

    assert (old["language"], old["title"], old["note"]) == ("zh", "2026 年终总结", rpc.OK_NOTE)
    assert rpc.state_path(app).read_text(encoding="utf-8") == state_before, "latest 不许改写状态"
    assert artifact.read_text(encoding="utf-8") == html_before, "latest 不许改写旧报告"
    assert (old["artifact_id"], old["embed_token"]) == (made["artifact_id"], made["embed_token"])

    out = rpc.reangle(app, angle="roast")

    assert (out["language"], out["title"]) == ("en", "2026 Year in Review")
    assert out["note"] == rpc.OK_NOTE_EN and out["preview"]["note"] == rpc.PREVIEW_NOTE_EN
    assert len(seen.scan) == 1, "reangle 复用落盘 census，绝不重扫"
    assert (len(seen.semantics), len(seen.themes)) == (2, 2), "切语言后语义 / 主题按目标语言重算"
    assert seen.semantics[-1]["call"] is None and seen.themes[-1]["call"] is None, "重算不追加外部请求"
    assert [x["census"]["language"] for x in seen.semantics + seen.themes][-1] == "en"
    assert seen.labels[-1]["language"] == "en" and len(seen.labels) == 2, "切语言后标签重算"
    assert seen.angles_build[-1]["census"]["language"] == "en"
    assert seen.narrative[-1]["lang"] == "en" and seen.render[-1]["lang"] == "en"
    latest = rpc.latest(app)
    assert (latest["language"], latest["title"]) == ("en", "2026 Year in Review")
    assert not has_cjk(latest["note"])


def test_reangle_after_language_switch_rebuilds_derived_copy_without_scan_or_model(tmp_path, monkeypatch):
    """切语言再 reangle：用同一份 census 按目标语言重算语义 / 主题，不重扫、不重数、不发模型。

    旧中文 semantics / themes 不许整段复用；重算只换描述语言，census 数字、用户原话 / 频次原样保留。
    """
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=True)
    zh = rpc.generate(app)
    calls_after_generate = len(seen.llm_calls)
    assert calls_after_generate == 3, "首出三段各发一次模型"
    previous_prompts = [row["text"] for row in rpc.load_state(app)["themes"]["prompts"]]

    app.cfg.language = "en"
    out = rpc.reangle(app, angle="roast")

    assert len(seen.scan) == 1, "切语言不许重扫盘"
    assert (out["tokens_total"], out["sessions"], out["cost_usd"]) == (
        zh["tokens_total"], zh["sessions"], zh["cost_usd"]), "同一份统计不许重数"
    derived_calls = [x for x in seen.llm_calls if x["kw"].get("module") in ("semantics", "themes")]
    assert len(derived_calls) == 2, "语义 / 主题重算不追加外部请求（只有首出那两次）"
    assert [x["kw"].get("module") for x in seen.llm_calls[-1:]] == ["angles"], "reangle 只该打视角那一段模型"
    assert (len(seen.semantics), len(seen.themes)) == (2, 2), "切语言后两段都重算"
    assert seen.semantics[-1]["call"] is None and seen.themes[-1]["call"] is None
    assert seen.semantics[-1]["census"]["language"] == "en"
    assert seen.themes[-1]["census"]["language"] == "en"
    assert seen.themes[-1]["semantic"] and seen.themes[-1]["semantic"]["projects"], (
        "主题重算吃的是同一次语义结果，不是空的旧文档")
    assert (out["language"], out["title"]) == ("en", "2026 Year in Review")
    assert seen.labels[-1]["language"] == "en", "标签也按目标语言重算"

    state = json.loads(rpc.state_path(app).read_text(encoding="utf-8"))
    assert state["language"] == "en" and state["census"]["language"] == "en"
    assert [row["text"] for row in state["themes"]["prompts"]] == previous_prompts, "用户原话与频次原样保留"
    assert state["themes"]["themes"], "重算后主题不能整块消失"
    assert state["meta"]["census"]["reused"] is True and state["meta"]["census"]["rescanned"] is False
    assert state["meta"]["census"]["reason"] == "language"

    # 再换回中文：同样重算，数字仍不变。
    app.cfg.language = "zh"
    back = rpc.reangle(app, angle="hype")
    assert (back["language"], back["tokens_total"], back["sessions"]) == ("zh", zh["tokens_total"], zh["sessions"])
    assert len(seen.scan) == 1
    assert len([x for x in seen.llm_calls if x["kw"].get("module") in ("semantics", "themes")]) == 2
    assert [row["text"] for row in rpc.load_state(app)["themes"]["prompts"]] == previous_prompts


def test_reangle_same_language_reuses_derived_copy_without_rebuilding(tmp_path, monkeypatch):
    """同语言 reangle 只换视角：语义 / 主题复用落盘，标签从现有明细重算且不发模型。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    rpc.generate(app)
    calls = len(seen.llm_calls)

    out = rpc.reangle(app, angle="roast")

    assert out["language"] == "zh"
    assert len(seen.scan) == 1
    assert (len(seen.semantics), len(seen.themes), len(seen.labels)) == (1, 1, 2), (
        "同语言语义 / 主题复用落盘，标签按现有报告明细重算")
    assert len(seen.llm_calls) == calls == 0


def test_reangle_language_switch_does_not_fall_back_to_old_language_labels(tmp_path, monkeypatch):
    """badges 在切语言后给不出目标语言标签时，不许拿旧语言标签兜底（无依据的旧值一律不用）。"""
    app = fake_app(tmp_path)
    seen = install(monkeypatch, llm_on=False)
    rpc.generate(app)
    assert rpc.load_state(app)["labels"][0]["label"] == "真·肝帝"

    app.cfg.language = "en"

    def empty_labels(c):
        seen.labels.append(c)
        return []

    monkeypatch.setattr(annual_report_pkg.badges, "labels", empty_labels)
    out = rpc.reangle(app, angle="roast")

    assert out["labels"] == [], "切语言后 badges 空就是空，不能回退到旧中文标签"
    assert rpc.load_state(app)["labels"] == []
    assert seen.labels[-1]["language"] == "en"


def test_rebuild_derived_restores_quotes_missing_from_persisted_census(tmp_path):
    """落盘 census 不含 prompt_pool、且 quotes 已被剥掉时，重算仍要保住已有真实引文与主题。

    直接走真实 semantics / themes（不装替身）：从旧派生文档收回原话后，主题不能整块消失，
    Prompt 原文与频次一字不差，日期原话也照旧。
    """
    census = {
        **CENSUS,
        "projects": {"count": 1, "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1), "top": [
            {"name": "Pm Deliverable Assets", "cwd": "", "sessions": 3281,
             "quotes": ["那你直接去读那个对话啊", "把文档补齐"]}]},
        "activity": {"busiest_day": {"date": "2026-12-14", "sessions": 22,
                                     "quotes": ["把文档补齐"]},
                     "latest_night": {"date": "2026-12-16", "local_time": "03:57",
                                      "text": "再调一版"}},
    }
    state = {
        "semantics": {"busiest_day": {"date": "2026-12-14", "quote": "把文档补齐"},
                      "latest_night": {"date": "2026-12-16", "local_time": "03:57", "quote": "再调一版"}},
        "themes": {"prompts": [{"text": "那你直接去读那个对话啊", "count": 7},
                               {"text": "把文档补齐", "count": 3}]},
    }
    stripped = rpc._strip_material(census)  # 落盘形状：quotes 已剥掉、没有 prompt_pool
    assert "prompt_pool" not in stripped and "quotes" not in stripped["projects"]["top"][0]

    source, semantic, themes_doc = rpc._rebuild_derived(
        rpc._census_in_language(stripped, "en"), state, lang="en", ctx=None)

    assert source["language"] == "en" and "prompt_pool" not in source
    assert source["activity"] == stripped["activity"], "重算临时补齐的引文不能写回统计"
    assert themes_doc["themes"], "有原话就应重算出主题，不能整块消失"
    assert [row["text"] for row in themes_doc["prompts"]] == ["那你直接去读那个对话啊", "把文档补齐"]
    assert [row["count"] for row in themes_doc["prompts"]] == [7, 3], "频次是原始数字，重算不许改"
    assert semantic["busiest_day"]["quote"] == "把文档补齐"
    assert semantic["latest_night"]["quote"] == "再调一版"
    assert source["tokens"] == stripped["tokens"] and source["sessions"] == stripped["sessions"]


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("has_pool", [False, True])
def test_reangle_respects_current_forgetting_through_next_generate(tmp_path, monkeypatch, language, has_pool):
    """旧引文和旧词池都受当前遗忘规则约束，下一次生成也不能把它们发给模型。"""
    from pam.annual_report.familiar_context import FamiliarContext

    app = fake_app(tmp_path)
    app.cfg.language = language
    forgotten = "Please document RedApricot deployment using the new release."
    keep = {"text": "Publish the weekly report and review the release notes.", "count": 4}
    census = {
        **CENSUS,
        "projects": {"count": 1, "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1),
                     "top": [{"name": "Atlas", "cwd": "", "sessions": 31}]},
        "activity": {"busiest_day": {"date": "2026-12-14", "sessions": 3},
                     "latest_night": {"date": "2026-12-16", "local_time": "03:17"}},
    }
    if has_pool:
        census["prompt_pool"] = [forgotten, keep["text"]]
    rpc.save_state(app, {
        "year": 2026, "language": "zh", "census": census,
        "semantics": {"busiest_day": {"date": "2026-12-14", "quote": forgotten},
                      "latest_night": {"date": "2026-12-16", "quote": keep["text"]}},
        "themes": {"prompts": [{"text": forgotten, "count": 3}, keep]},
    })
    ctx = FamiliarContext(forgotten=("redapricot",))
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: ctx)
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: datetime.fromisoformat(CENSUS["generated_at"])))
    monkeypatch.setattr(census_mod, "scan", lambda **kw: pytest.fail("复用统计不应重扫"))
    prompts = []
    model = SimpleNamespace(call=lambda prompt, **kw: prompts.append(prompt))
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app: rpc._Caller(model, module))

    result = rpc.reangle(app, angle="roast")
    state = rpc.load_state(app)
    html = app.ws.written["artifacts/art_1.html"]
    reangle_calls = len(prompts)
    following = rpc.generate(app)

    assert result["ok"] and following["ok"] and len(prompts) > reangle_calls
    assert (result["tokens_total"], result["sessions"]) == (CENSUS["tokens"]["total"], CENSUS["sessions"]["total"])
    exposed = {"html": html, "state": state, "reply": result, "model": prompts[:reangle_calls],
               "next_model": prompts[reangle_calls:], "next_reply": following, "next_state": rpc.load_state(app)}
    assert not [key for key, value in exposed.items() if "redapricot" in json.dumps(value).lower()]
    assert result["prompts"] == state["themes"]["prompts"] == [keep]
    assert state["semantics"]["latest_night"]["quote"] == keep["text"]
    assert state["census"]["activity"] == census["activity"]
    if not has_pool:
        assert "prompt_pool" not in state["census"]


@pytest.mark.parametrize("action", ["generate", "reangle"])
def test_failed_publish_keeps_entire_last_report(tmp_path, monkeypatch, action):
    """发布失败时，旧报告的文件、语言、统计和派生文案必须仍属于同一份成功产物。"""
    app = fake_app(tmp_path)
    install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"]
    app.cfg.language = "en"
    before = rpc.state_path(app).read_bytes()
    latest = rpc.latest(app)
    monkeypatch.setattr(rpc, "_publish", lambda *args, **kwargs: {})

    result = getattr(rpc, action)(app)

    assert not result["ok"] and result["reason"] == "artifact"
    assert rpc.latest(app) == latest
    assert rpc.state_path(app).read_bytes() == before


def test_english_empty_latest_and_blocked_receipts_are_english(tmp_path, monkeypatch):
    """空 latest 与扫盘失败都是用户可见回执：英文实例下不许夹中文；失败体不落状态。"""
    app = fake_app(tmp_path)
    app.cfg.language = "en"
    seen = install(monkeypatch, llm_on=False)

    empty = rpc.latest(app)
    assert empty["empty"] is True and empty["note"] == rpc.LATEST_EMPTY_NOTE_EN
    assert not has_cjk(empty["note"]) and not has_cjk(empty["verify"]["hint"])

    def boom(**_kw):
        raise OSError("disk gone")

    monkeypatch.setattr(annual_report_pkg.census, "scan", boom)
    blocked = rpc.generate(app)

    assert (blocked["ok"], blocked["reason"]) == (False, "scan")
    assert blocked["note"] == rpc.CENSUS_RESCAN_FAILED_NOTE_EN and not has_cjk(blocked["note"])
    assert blocked["preview"] is None
    assert seen.render == [] and seen.semantics == [], "扫不出来就不该进渲染 / 三段生成"
    assert not rpc.state_path(app).exists(), "失败体不写状态"


def test_chinese_receipts_stay_chinese(tmp_path, monkeypatch):
    """中文实例保持原样：成功 / 预览 / 空态回执仍是原来的中文常量，不被英文分支带跑。"""
    app = fake_app(tmp_path)
    app.cfg.language = "zh"
    install(monkeypatch, llm_on=False)

    r = rpc.generate(app)
    assert (r["note"], r["preview"]["note"]) == (rpc.OK_NOTE, rpc.PREVIEW_NOTE)
    empty = rpc.latest(fake_app(tmp_path / "empty"))
    assert empty["note"] == rpc.LATEST_EMPTY_NOTE


# ───────────────────────── 方法表 / 工具卡 ─────────────────────────
def test_routes_expose_usage_and_latest_as_client_reads(tmp_path, monkeypatch):
    """usage 查用量，latest 读成品，其余三个动作会写报告。"""
    install(monkeypatch)
    routes = {x.name: x for x in rpc.routes(fake_app(tmp_path))}
    assert list(routes) == ["annual_report.usage", "annual_report.generate", "annual_report.reangle",
                            "annual_report.restyle", "annual_report.latest"]
    assert [(x.kind, x.audience, x.owner) for x in routes.values()] == [
        ("read", "client", "U28-annual-report"),
        ("write", "client", "U28-annual-report"), ("write", "client", "U28-annual-report"),
        ("write", "client", "U28-annual-report"), ("read", "client", "U28-annual-report")]


def test_tool_card_has_reangle_and_no_banned_words_in_the_copy():
    """工具卡：action 里有 reangle，参数 angle 可选；描述文案一个禁用词都不许出现（评测会扫）。"""
    tool = annual_report_tool()
    assert list(tool.actions) == ["usage", "generate", "reangle", "restyle", "latest"]
    assert (tool.actions["usage"].params, tool.actions["usage"].required) == ({}, [])
    assert tool.actions["reangle"].params == {"angle": {"type": "string"}}
    assert tool.actions["reangle"].required == [], "angle 可选：不传就换下一个视角"
    texts = [tool.description, tool.summary] + [a.description for a in tool.actions.values()]
    hits = [w for w in BANNED for t in texts if w in t]
    assert hits == [], f"工具文案里有禁用词：{hits}"
    assert "5 屏" in tool.description


# ---------------------------------------------------------------- 小助手称呼 / P5 直传 / force 重扫
def test_generate_uses_renamed_assistant_from_persona(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    app.persona = SimpleNamespace(identity=lambda: {"name": "小满"})
    seen = install(monkeypatch)
    rpc.generate(app)
    assert seen.angles_build[0]["assistant_name"] == "小满"


def test_reangle_keeps_passing_themes_narrative_and_assistant_name(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    app.persona = SimpleNamespace(identity=lambda: {"name": "栗子"})
    seen = install(monkeypatch)
    rpc.generate(app)
    rpc.reangle(app, angle="roast")
    last = seen.angles_build[-1]
    assert last["angle"] == "roast"
    assert last["themes"]["themes"][0]["summary"] == "一年都在把它推上线"
    assert last["narrative"]["headline"] == "2026 这一年"
    assert last["assistant_name"] == "栗子"


def test_force_rescan_passes_bypass_cache_and_wakes_online_remote_device(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    woken = []
    events = []
    app.agent_ingest = SimpleNamespace(trigger_sync=lambda **kw: woken.append(kw))
    app.nodes = SimpleNamespace(list=lambda: [{"node_id": "mac-1", "platform": "macos", "online": True}])
    app.bus = SimpleNamespace(emit=lambda name, payload: events.append((name, payload)))
    rpc.generate(app, force=True)
    assert seen.scan[-1]["bypass_cache"] is True, "force=true 时若 scan 接受 bypass_cache 就必须传 true"
    assert woken and woken[0].get("platforms") == ["macos"]
    assert any(name == "ingest.sync_requested" and payload["platform"] == "macos"
               for name, payload in events)


def test_force_rescan_does_not_wake_without_online_remote_device(tmp_path, monkeypatch):
    app = fake_app(tmp_path)
    seen = install(monkeypatch)
    woken, events = [], []
    app.agent_ingest = SimpleNamespace(trigger_sync=lambda **kw: woken.append(kw))
    app.nodes = SimpleNamespace(list=lambda: [{"node_id": "mac-1", "platform": "macos", "online": False}])
    app.bus = SimpleNamespace(emit=lambda name, payload: events.append((name, payload)))
    rpc.generate(app, force=True)
    assert seen.scan[-1]["bypass_cache"] is True
    assert woken == [] and events == []
