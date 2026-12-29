"""Familiar 2026 年报 v3：RPC 接线（persona_v3 / hardware_v3）与分享 HTML 隐藏完整长信。

只跑这个文件与 relay/share 回归：
    cd core && pytest tests/annual_report/test_v3_rpc_export.py tests/test_annual_report_relay_share.py
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import render, rpc
from pam.works.artifacts import SHARE_OF

ANGLES = ("diagnosis", "roast", "hype", "magazine")
CENSUS = {
    "schema": "pam.annual_report.census/1",
    "censused_with": census_mod.CENSUS_VERSION,
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2450000000, "input_ratio": 0.9973, "output_ratio": 0.0027},
    "cost": {"usd": 1234.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
                 "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1), "top": []},
}


class _FakeDB:
    def __init__(self):
        self.rows = {}

    def one(self, sql, params=()):
        return self.rows.get(params[0])

    def all(self, sql, params=()):
        return []


class _FakeWS:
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


class _FakeArtifacts:
    def __init__(self, ws, db):
        self.ws, self.db = ws, db
        self.creates = []
        self.bumps = []

    def create_for_delivery(self, title, content, kind, *, session_id, delivery_owner):
        assert delivery_owner == "annual_report"
        aid = f"art_{len(self.creates) + 1}"
        rel = f"artifacts/{aid}.html"
        self.ws.write(rel, content)
        row = {"artifact_id": aid, "title": title, "path": rel, "kind": kind,
               "session_id": session_id, "deleted": 0}
        self.db.rows[aid] = row
        self.creates.append(row)
        return {"artifact_id": aid, "title": title, "path": rel, "chars": len(content)}

    def card(self, a):
        return a

    def bump(self, artifact_id):
        self.bumps.append(artifact_id)


class _FakePresentations:
    def __init__(self):
        self.cards = []

    def create(self, kind, data, session_id, message_id=None):
        pid = f"wgt_{len(self.cards) + 1}"
        self.cards.append({"presentation_id": pid, "kind": kind, "data": data})
        return {"presentation_id": pid, "kind": kind, "embed_token": f"emb_{len(self.cards)}"}


def _fake_app(tmp_path: Path) -> SimpleNamespace:
    db = _FakeDB()
    ws = _FakeWS(tmp_path / "ws")
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        db=db, ws=ws, artifacts=_FakeArtifacts(ws, db), presentations=_FakePresentations(),
    )


def _install(monkeypatch, *, fail_persona_llm: bool = False):
    seen = {"persona": [], "hardware": [], "render": [], "llm": []}
    now = datetime.fromisoformat(CENSUS["generated_at"])
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now))
    ctx = SimpleNamespace(kind="familiar_context", empty=False, scrub=lambda text: text, forgotten=())

    def scan(**kw):
        return CENSUS

    def sem_build(c, call=None, context=None):
        if call is not None:
            call("语义")
        return {"projects": [{"cwd": "/u/x/familiar", "name": "Familiar", "sessions": 120}],
                "busiest_day": {}, "latest_night": {}}

    def themes_build(c, call=None, semantic=None):
        if call is not None:
            call("主题")
        return {"themes": [{"title": "Familiar 发版", "summary": "发版", "share": 0.3}],
                "prompts": [{"text": "先读 README", "count": 42}]}

    def angles_match(c):
        return "magazine"

    def angles_build(c, angle, *, call=None, semantic=None, context=None,
                     themes=None, narrative=None, assistant_name=None):
        if call is not None:
            call("视角")
        return {"angle": angle, "angle_title": "那一版", "verdict_title": "这一年",
                "insights": [{"text": "凌晨还在调间距", "evidence": []}], "golden_quote": "天亮了"}

    def narrative_build(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        return {"engine": "llm" if call is not None else "offline", "headline": "2026 这一年",
                "subtag": "+ 调间距", "lang": lang, "angle": angle}

    def persona_build(c, semantic=None, themes=None, *, call=None, lang="zh"):
        seen["persona"].append({"census": c, "semantic": semantic, "themes": themes,
                                "call": call, "lang": lang})
        if fail_persona_llm and call is not None:
            raise RuntimeError("persona llm down")
        if call is not None:
            call("人格文案")
        return {"id": "MULTI_WINDOW", "matched": True, "name": "多窗指挥官", "art": "dispatch",
                "line": "一个人在电脑前，三个项目在开工。", "copy": "确定性人格文案",
                "facts": [["并行 Agent 峰值", "4 款"]],
                "evidence": {"scores": {}, "signals": {}, "reason": ""},
                "engine": "llm" if call is not None else "deterministic"}

    def hardware_build(c, semantic=None, themes=None, *, call=None, lang="zh",
                       local_hardware=None, detected_machine=None):
        seen["hardware"].append({"census": c, "semantic": semantic, "themes": themes,
                                 "call": call, "lang": lang})
        if call is not None:
            call("硬件文案")
        return {"mode": "ideal", "title": "最适合你的 Agent Computer", "lead": "给多线并行的你",
                "panel_title": "多路并行 · Qwen4 35B-A3B",
                "facts": [["显存", "96 GB"], ["显存带宽", "600 GB/s"], ["流畅并发", "5 路"]], "body": "推荐理由", "footer_note": "",
                "evidence": {"has_local_history": False, "detected_machine": None,
                             "workload_tags": ["multi_agent"]},
                "engine": "llm" if call is not None else "deterministic"}

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh",
                    theme="auto", include_full_letter=True):
        seen["render"].append({"angles": angles, "include_full_letter": include_full_letter})
        return "<!doctype html><html><body>report</body></html>"

    def audit(payload):
        return {"leaks": [], "checked": 7}

    def llm_call(prompt, **kw):
        seen["llm"].append(prompt)
        return "ok"

    llm_stub = SimpleNamespace(available=lambda: True, call=llm_call,
                               overridden=lambda module=None: True)
    monkeypatch.setattr(annual_report_pkg, "census",
                        SimpleNamespace(scan=scan, CENSUS_VERSION=census_mod.CENSUS_VERSION,
                                        census_is_current=census_mod.census_is_current), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(build=sem_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(build=themes_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=angles_match, build=angles_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative", SimpleNamespace(build=narrative_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "persona_v3", SimpleNamespace(build_persona=persona_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "hardware_v3", SimpleNamespace(build_hardware=hardware_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(render_html=render_html), raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy",
                        SimpleNamespace(audit=audit, clean=lambda t: t), raising=False)
    monkeypatch.setattr(annual_report_pkg, "llm", llm_stub, raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(collect=lambda app: ctx), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges", SimpleNamespace(labels=lambda c: []), raising=False)
    return seen


def test_generate_writes_persona_v3_and_hardware_v3_into_angles(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    seen = _install(monkeypatch)
    result = rpc.generate(app)
    assert result["ok"] is True

    state = rpc.load_state(app)
    angles = state["angles"]
    assert angles["persona_v3"]["id"] == "MULTI_WINDOW"
    assert angles["hardware_v3"]["mode"] == "ideal"
    assert angles["hardware_v3"]["title"] == "最适合你的 Agent Computer"
    assert angles["hardware_v3"]["panel_title"] == "多路并行 · Qwen4 35B-A3B"
    assert angles["hardware_v3"]["footer_note"] == ""
    assert angles["hardware_v3"]["facts"] == [["显存", "96 GB"], ["显存带宽", "600 GB/s"], ["流畅并发", "5 路"]]
    # 两段都拿到了与 angles.build 相同的调用器与语言，并且 render 拿到的 angles 已包含两块。
    assert seen["persona"][0]["call"] is not None and seen["persona"][0]["lang"] == "zh"
    assert seen["hardware"][0]["call"] is not None and seen["hardware"][0]["lang"] == "zh"
    assert "persona_v3" in seen["render"][0]["angles"]
    assert "hardware_v3" in seen["render"][0]["angles"]


def test_generate_falls_back_to_deterministic_when_persona_llm_raises(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    seen = _install(monkeypatch, fail_persona_llm=True)
    result = rpc.generate(app)
    assert result["ok"] is True
    state = rpc.load_state(app)
    assert state["angles"]["persona_v3"]["engine"] == "deterministic"
    assert state["angles"]["hardware_v3"]["engine"] == "llm"
    # 第一次带 call 抛异常，随后自动用 call=None 重试离线兜底。
    assert len(seen["persona"]) == 2 and seen["persona"][0]["call"] is not None
    assert seen["persona"][1]["call"] is None


def test_reangle_refreshes_persona_v3_and_hardware_v3_in_angles(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    seen = _install(monkeypatch)
    rpc.generate(app)
    before = (len(seen["persona"]), len(seen["hardware"]))
    result = rpc.reangle(app, angle="hype")
    assert result["ok"] is True
    state = rpc.load_state(app)
    assert state["angles"]["persona_v3"]["name"] == "多窗指挥官"
    assert state["angles"]["hardware_v3"]["title"] == "最适合你的 Agent Computer"
    assert (len(seen["persona"]), len(seen["hardware"])) == (before[0] + 1, before[1] + 1)
    assert seen["persona"][-1]["call"] is not None and seen["hardware"][-1]["call"] is not None


def test_shared_annual_html_passes_include_full_letter_false(app, monkeypatch):
    app.cfg.internet_url = "https://core.example.org"
    payload = {
        "census": {"year": 2026, "sessions": {"total": 3}, "tokens": {"total": 100}},
        "narrative": {"headline": "2026 这一年"},
        "semantics": {}, "themes": {},
        "angles": {"angle": "magazine", "letter": "这是只该留在私人完整长信里的秘密正文"},
        "lang": "zh", "theme": "auto",
    }
    html = ('<!doctype html><html><body><script id="pam-wrapped-data" type="application/json">'
            + json.dumps(payload, ensure_ascii=False)
            + "</script></body></html>")
    aid = app.artifacts.create_for_delivery("AI 年报", html, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    app.artifacts.share(aid, link=True)
    token = app.db.kv_get(SHARE_OF + aid)

    calls = []

    def fake_render_html(census, narrative, *, semantic=None, themes=None, angles=None,
                         lang="zh", theme="auto", include_full_letter=True):
        calls.append({"census": census, "narrative": narrative, "angles": angles,
                      "include_full_letter": include_full_letter})
        return "<!doctype html><html><body>shared without full letter</body></html>"

    monkeypatch.setattr(render, "render_html", fake_render_html)
    body = app.artifacts.shared_annual_html(token)
    assert body is not None
    text = body.decode("utf-8")
    assert "shared without full letter" in text
    assert "这是只该留在私人完整长信里的秘密正文" not in text
    assert len(calls) == 1
    assert calls[0]["include_full_letter"] is False
    assert calls[0]["angles"]["letter"] == "这是只该留在私人完整长信里的秘密正文"


def test_shared_annual_html_falls_back_to_raw_for_non_report_html(app, monkeypatch):
    app.cfg.internet_url = "https://core.example.org"
    raw = "<html><body>普通年报产物（无注入 payload）</body></html>"
    aid = app.artifacts.create_for_delivery("AI 年报", raw, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    app.artifacts.share(aid, link=True)
    token = app.db.kv_get(SHARE_OF + aid)

    def boom(*args, **kwargs):
        raise AssertionError("没有标准 payload 时不应重渲染")

    monkeypatch.setattr(render, "render_html", boom)
    assert app.artifacts.shared_annual_html(token) == raw.encode("utf-8")


def test_shared_annual_html_refuses_to_leak_when_render_fails(app, monkeypatch):
    app.cfg.internet_url = "https://core.example.org"
    payload = {"census": {"year": 2026}, "narrative": {}, "semantics": {}, "themes": {},
               "angles": {"letter": "秘密正文"}, "lang": "zh", "theme": "auto"}
    html = ('<html><body><script id="pam-wrapped-data" type="application/json">'
            + json.dumps(payload, ensure_ascii=False) + "</script></body></html>")
    aid = app.artifacts.create_for_delivery("AI 年报", html, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    app.artifacts.share(aid, link=True)
    token = app.db.kv_get(SHARE_OF + aid)

    def broken(*args, **kwargs):
        raise RuntimeError("render failed")

    monkeypatch.setattr(render, "render_html", broken)
    assert app.artifacts.shared_annual_html(token) is None
