# 采集口径版本（census.CENSUS_VERSION）与「落盘 census 还能不能用」的自检（v5）。
#
# 要守的事：隐私修复（模板句不进原话池）只在**重新扫盘**时生效，而老用户的 state.json 里那份 census 是
# 旧口径的产物 —— generate 直接复用它，卡上就照样出现 `[子任务] …你不用、也不能自己写文件`。
# 所以口径版本必须自己失效，不能靠人记得传 force=True：
#   1. 口径一致            → 复用落盘 census（一次盘都不扫）；
#   2. 口径不一致 / 缺字段 → 自动重扫**一次**（等同 force 的扫盘路径），新结果写回 state，meta 里留一句；
#   3. 重扫失败            → `ok:false` + 明确 note，产物与 state 的 artifact 都不许出现（绝不拿旧 census 出卡）；
#   4. 版本常量是"会变的那个"：`CENSUS_VERSION` 存在，且 `_aggregate` 把它写进 census 的 `censused_with`。
# 纪律：tmp_path 造假 state 与最小 census；兄弟模块全用替身；断言都是定值或「调用次数」这类可证事实。
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod
from pam.annual_report import rpc

ANGLES = ("diagnosis", "roast", "hype", "magazine")
YEAR = 2026
TZ = "Asia/Shanghai"


# ---------------------------------------------------------------- 最小 census / state

def _census(*, generated_at: str = "2026-12-01T10:00:00+08:00", project: str = "familiar") -> dict:
    """一份"像落盘里那份"的最小 census：只带 `_payload` / `_remember` 真会读的键。"""
    return {
        "schema": "pam.annual_report.census/1",
        "censused_with": census_mod.CENSUS_VERSION,
        "year": YEAR, "timezone": TZ, "language": "zh",
        "generated_at": generated_at, "empty": False,
        "tokens": {"total": 1000, "input_ratio": 0.9, "output_ratio": 0.1},
        "cost": {"usd": 1.5, "currency": "USD"},
        "sessions": {"human": 2, "spawned": 1, "total": 3},
        "projects": {"count": 1, "excluded": 0, "passersby": 0, "unnamed": 0,
                     "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1),
                     "top": [{"cwd": f"/u/x/{project}", "name": project, "sessions": 3}]},
        "activity": {"busiest_day": None, "latest_night": None},
        "prompt_pool": [],
    }


def _state_file(app: SimpleNamespace) -> Path:
    return rpc.state_path(app)


def _write_state(app: SimpleNamespace, census: dict) -> Path:
    """把一份 census 按 rpc 的落盘形状写进 state.json（老 state 就是缺 `censused_with` 的这一种）。"""
    rpc.save_state(app, {"year": YEAR, "timezone": TZ, "language": "zh", "census": census, "meta": {}})
    return _state_file(app)


def _read_state(app: SimpleNamespace) -> dict:
    return json.loads(_state_file(app).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- App / 产物替身

class FakeDB:
    """只认 rpc._publish 的两条查询：按 artifact_id 取产物行、取挂出去的卡。"""

    def __init__(self):
        self.rows: dict[str, dict] = {}

    def one(self, sql, params=()):
        assert "FROM artifacts" in sql
        return self.rows.get(params[0])

    def all(self, sql, params=()):
        assert "FROM presentations" in sql
        return []


class FakeWS:
    """工作区：write 真落盘（验"产物到底有没有生成"），version 只记账。"""

    def __init__(self, root: Path):
        self.root = root
        self.written: dict[str, str] = {}

    def write(self, rel, text):
        self.written[rel] = text
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def version(self, msg, paths=None):
        return None


class FakeArtifacts:
    """产物入口：形状照 works/artifacts.py 的 create_for_delivery / card / bump。"""

    def __init__(self, ws: FakeWS, db: FakeDB):
        self.ws, self.db = ws, db
        self.creates: list[dict] = []
        self.bumps: list[str] = []

    def create_for_delivery(self, title, content, kind, *, session_id, delivery_owner):
        assert delivery_owner == "annual_report"
        aid = f"art_{len(self.creates) + 1}"
        rel = f"artifacts/{aid}.html"
        self.ws.write(rel, content)
        row = {"artifact_id": aid, "title": title, "path": rel, "kind": kind, "session_id": session_id,
               "deleted": 0}
        self.db.rows[aid] = row
        self.creates.append(row)
        return {"artifact_id": aid, "title": title, "path": rel, "chars": len(content)}

    def card(self, a):
        return {"artifact_id": a["artifact_id"], "title": a["title"], "path": a["path"], "kind": a["kind"]}

    def bump(self, artifact_id):
        self.bumps.append(artifact_id)


class FakePresentations:
    def __init__(self):
        self.cards: list[dict] = []

    def create(self, kind, data, session_id, message_id=None):
        pid = f"wgt_{len(self.cards) + 1}"
        self.cards.append({"presentation_id": pid, "kind": kind, "session_id": session_id, "data": data})
        return {"presentation_id": pid, "kind": kind, "embed_token": f"emb_{len(self.cards)}"}


def _fake_app(tmp_path: Path) -> SimpleNamespace:
    db = FakeDB()
    ws = FakeWS(tmp_path / "ws")
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"), db=db, ws=ws,
                           artifacts=FakeArtifacts(ws, db), presentations=FakePresentations())


# ---------------------------------------------------------------- 兄弟模块替身

def _install(monkeypatch, *, scan=None, fresh: dict | None = None) -> dict:
    """把 census / 三段生成 / 叙事 / 渲染 / 隐私 / 模型换成替身，并记下谁被调了几次。

    `seen["scan"]` 每 append 一次就是"扫了一遍盘"（重扫一次 = 恰好 1 条）；`scan` 传桩就换成桩（用来演"盘读不到"）。
    census 替身照真身带 `CENSUS_VERSION` 与 `census_is_current`：口径判据只有一份，替身不另写一套比较。
    """
    seen = {"scan": [], "semantics": [], "themes": [], "angles": [], "narrative": [], "render": [], "audit": []}
    fresh_census = fresh if fresh is not None else _census(generated_at="2026-12-17T09:00:00+08:00",
                                                           project="fresh-scan")

    def default_scan(**_kw):
        seen["scan"].append(dict(_kw))
        return fresh_census

    def counting_scan(**_kw):
        seen["scan"].append(dict(_kw))
        return scan(**_kw)

    def sem_build(c, call=None, context=None):
        seen["semantics"].append({"census": c})
        return {"projects": [], "busiest_day": {}, "latest_night": {}}

    def themes_build(c, call=None, semantic=None):
        seen["themes"].append({"census": c})
        return {"themes": [], "prompts": []}

    def angles_build(c, angle, *, call=None, semantic=None, context=None):
        seen["angles"].append({"angle": angle})
        return {"angle": angle, "angle_title": "", "verdict_title": "", "insights": [], "golden_quote": ""}

    def narrative_build(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        seen["narrative"].append({"lang": lang})
        return {"engine": "offline", "headline": f"{c['year']} 这一年", "subtag": "", "lang": lang, "angle": angle}

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        seen["render"].append({"year": c.get("year")})
        return f"<!doctype html><html data-year=\"{c.get('year')}\"></html>"

    def audit(payload):
        seen["audit"].append({"keys": sorted(payload)})
        return {"leaks": [], "checked": 7}

    monkeypatch.setattr(annual_report_pkg, "census",
                        SimpleNamespace(scan=counting_scan if scan is not None else default_scan,
                                        CENSUS_VERSION=census_mod.CENSUS_VERSION,
                                        census_is_current=census_mod.census_is_current), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(build=sem_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(build=themes_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=lambda c: "magazine", build=angles_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative", SimpleNamespace(build=narrative_build), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(render_html=render_html), raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy",
                        SimpleNamespace(audit=audit, clean=lambda t: t), raising=False)
    # 走 llm.py 的独立通道（overridden=True），替身 available=False：三段各走确定性兜底，不碰模型层
    monkeypatch.setattr(annual_report_pkg, "llm",
                        SimpleNamespace(available=lambda: False, overridden=lambda module=None: True,
                                        call=lambda *a, **k: None), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context",
                        SimpleNamespace(collect=lambda app: None), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges", SimpleNamespace(labels=lambda c: []), raising=False)
    return seen


# ---------------------------------------------------------------- 1) 口径一致 → 复用

def test_same_version_reuses_the_saved_census_without_scanning(tmp_path, monkeypatch):
    """口径一致：落盘 census 直接复用，一次盘都不扫（`seen["scan"]` 必须是空的），产物照出。"""
    app = _fake_app(tmp_path)
    _write_state(app, _census())
    seen = _install(monkeypatch)

    r = rpc.generate(app)

    assert seen["scan"] == [], "口径一致时不该扫盘"
    assert (r["ok"], r["artifact_id"]) == (True, "art_1")
    assert r["tokens_total"] == 1000 and r["year"] == YEAR
    state = _read_state(app)
    assert state["meta"]["census"] == {"reused": True, "rescanned": False, "reason": "", "note": "",
                                       "censused_with": census_mod.CENSUS_VERSION}
    assert state["census"]["generated_at"] == "2026-12-01T10:00:00+08:00", "复用就是原样那份，没有重扫"


# ---------------------------------------------------------------- 2) 口径不一致 / 缺字段 → 自动重扫一次

@pytest.mark.parametrize("shape", ["old-version", "missing-field"])
def test_version_mismatch_or_missing_field_rescans_once_and_writes_back(tmp_path, monkeypatch, shape):
    """口径不一致或老 state 缺 `censused_with`：自动重扫**一次**、新结果写回 state，meta 里留「统计方式已更新，正在重新扫描」。

    `missing-field` 是 v5 之前落盘的那种 state（老用户），缺字段一律当不一致处理 —— 把"不知道按哪套口径筛的"
    当可用，正是这次隐私残留的成因。
    """
    app = _fake_app(tmp_path)
    stale = _census()
    if shape == "old-version":
        stale["censused_with"] = census_mod.CENSUS_VERSION - 1
    else:
        stale.pop("censused_with")  # 老 state：这个键根本没有
    _write_state(app, stale)
    seen = _install(monkeypatch)

    r = rpc.generate(app)

    assert len(seen["scan"]) == 1, "命中不一致要重扫，且只重扫一次（没有重试循环）"
    assert r["ok"] is True
    state = _read_state(app)
    assert state["census"]["censused_with"] == census_mod.CENSUS_VERSION, "重扫结果要写回 state"
    assert state["census"]["generated_at"] == "2026-12-17T09:00:00+08:00", "写回的是新扫出来的那份，不是旧缓存"
    assert state["meta"]["census"]["rescanned"] is True
    assert state["meta"]["census"]["reason"] == "version"
    assert state["meta"]["census"]["note"] == rpc.CENSUS_RESCAN_NOTE == "统计方式已更新，正在重新扫描"


# ---------------------------------------------------------------- 3) 重扫失败 → 这轮不出

def test_failed_rescan_returns_ok_false_and_never_uses_the_old_census(tmp_path, monkeypatch):
    """盘读不到：`ok:false` + 明确 note，没有产物、没有预览卡、state 一个字节都不动。

    旧 census 的 `prompt_pool` 里那句 `[子任务] …你不用、也不能自己写文件` 就是旧口径的残留：
    只要它还参与出卡，这次隐私修复就等于没做 —— 所以宁可这轮不出。
    """
    app = _fake_app(tmp_path)
    stale = _census()
    stale["censused_with"] = census_mod.CENSUS_VERSION - 1
    stale["prompt_pool"] = ["[子任务] 你只许改这一个文件，你不用、也不能自己写文件"]
    before = _write_state(app, stale).read_text(encoding="utf-8")

    def boom(**_kw):
        raise OSError("盘读不到（外接盘掉了 / 没权限）")

    seen = _install(monkeypatch, scan=boom)

    r = rpc.generate(app)

    assert len(seen["scan"]) == 1, "只尝试扫一次，扫不出来就停"
    assert (r["ok"], r["reason"]) == (False, "scan")
    assert r["note"] == rpc.CENSUS_RESCAN_FAILED_NOTE
    assert "重扫" in r["note"] and "先不出" in r["note"], "note 要说清这轮为什么不出"
    assert (r["artifact_id"], r["presentation_id"], r["embed_token"], r["preview"]) == (None, None, None, None)
    assert (r["tokens_total"], r["sessions"], r["cost_usd"]) == (0, 0, 0.0), "失败体不从旧 census 取任何数字"
    assert app.artifacts.creates == [] and app.presentations.cards == [] and app.ws.written == {}
    assert seen["render"] == [] and seen["semantics"] == [], "连渲染 / 三段生成都不该跑（没数据可用）"
    assert _state_file(app).read_text(encoding="utf-8") == before, "state 不许被改写（没有新 census、没有新产物）"
    assert "artifact" not in _read_state(app)


# ---------------------------------------------------------------- 4) 版本常量真的在产出里

def test_version_constant_is_stamped_by_aggregate(tmp_path, monkeypatch):
    """`CENSUS_VERSION` 存在且 `_aggregate` 的产出带它；把常量改掉，产出跟着变（证明只有一份常量、真的会变）。"""
    assert isinstance(census_mod.CENSUS_VERSION, int)
    assert census_mod.CENSUS_VERSION >= 1

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(empty))   # 别把宿主真库混进夹具
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))

    data = census_mod.scan(home=empty, year=YEAR, tz=TZ, workers=1, cache=False)
    assert data["censused_with"] == census_mod.CENSUS_VERSION
    assert census_mod.census_is_current(data) is True

    # 口径会变：常量 +1 之后，上一份 census 立刻判成"不能复用"（rpc 就是靠这个判据自动重扫的）
    monkeypatch.setattr(census_mod, "CENSUS_VERSION", census_mod.CENSUS_VERSION + 1)
    assert census_mod.census_is_current(data) is False, "口径变了，旧 census 必须自己失效"
    bumped = census_mod.scan(home=empty, year=YEAR, tz=TZ, workers=1, cache=False)
    assert bumped["censused_with"] == data["censused_with"] + 1, "产出跟着常量走，不是另抄的一份字面量"
    assert census_mod.census_is_current(bumped) is True
    # 缺字段 / 形状不对：一律判成不可复用（重扫），不把"不知道"当放宽
    assert census_mod.census_is_current({"schema": "pam.annual_report.census/1"}) is False
    assert census_mod.census_is_current(None) is False
