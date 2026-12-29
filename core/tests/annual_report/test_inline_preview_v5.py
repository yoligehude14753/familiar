# 年报产物保留文件引用，聊天只交付一张交互预览，预览不可用时交付文件。
# 在 core 下运行 pytest tests/annual_report/test_inline_preview_v5.py。
# 使用临时目录和离线替身，核对预览、文件归属与沙箱约束。
import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import privacy, rpc

ANGLES = ("diagnosis", "roast", "hype", "magazine")

# 渲染替身回的那份 HTML：形状照真模板（<head> 在前、底部留一条 #actions、第 5 屏带 data-reangle 按钮），
# 这样「CSP 插在页面自己的内容之前」和「预览里动作条被藏掉」两条都能在替身上验，不必跑真模板。
HTML = ('<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>Familiar ’2026</title></head>'
        '<body><main id="stage"><section class="slide" id="p1"></section></main>'
        '<div id="actions"><button data-share="9:16"></button><button data-reangle hidden></button></div></body></html>')

CENSUS = {
    "schema": "pam.annual_report.census/1",
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-17T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2450000000, "input_ratio": 0.9973, "output_ratio": 0.0027},
    "cost": {"usd": 1234.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "projects": {"top": [{"cwd": "/u/x/familiar", "name": "familiar", "sessions": 120, "quotes": []}]},
    "activity": {"busiest_day": {"date": "2026-12-14", "sessions": 22, "quotes": []}},
}

CTX = SimpleNamespace(kind="familiar_context", empty=False)
TITLE = "2026 年终总结"


# ───────────────────────── 替身 ─────────────────────────
class FakeDB:
    """只认 rpc._publish 与 refresh_cards 用到的那两条查询。"""

    def __init__(self):
        self.rows = {}

    def one(self, sql, params=()):
        assert "FROM artifacts" in sql
        return self.rows.get(params[0])

    def all(self, sql, params=()):
        assert "FROM presentations" in sql  # refresh_cards 查已挂出去的文件卡；替身盘上没有，回空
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
    """卡片：一张一份，embed_token 按顺序编号；`refuse` 里的 kind 一律建不出来（验「预览失败不拖累产物」）。

    形状照真实 `chat.presentations.Presentations` 的 create / get / patch / drop（含 c/db 参数），
    这样预览失败后的属主清理、版本登记失败与保存点行为都能在替身上验。
    """

    def __init__(self, refuse=(), *, fail_patch=None, fail_drop=None):
        self.cards = []
        self.refuse = tuple(refuse)
        self.fail_patch = fail_patch
        self.fail_drop = fail_drop
        self.drop_calls = []
        self._seq = 0

    def create(self, kind, data, session_id, message_id=None):
        if kind in self.refuse:
            raise ValueError(f"这次建不出 {kind} 卡（替身）")
        self._seq += 1
        pid = f"wgt_{self._seq}"
        self.cards.append({"presentation_id": pid, "kind": kind, "session_id": session_id, "data": data,
                           "message_id": message_id})
        return {"presentation_id": pid, "kind": kind, "embed_token": f"emb_{self._seq}"}

    def get(self, pid):
        for card in self.cards:
            if card["presentation_id"] == pid:
                return {**card, "data": dict(card.get("data") or {})}
        raise KeyError(pid)

    def patch(self, pid, *, c=None, db=None, **cols):
        if self.fail_patch is not None:
            raise self.fail_patch
        for card in self.cards:
            if card["presentation_id"] == pid:
                updates = dict(cols)
                if "data" in updates and isinstance(updates["data"], str):
                    updates["data"] = json.loads(updates["data"])
                card.update(updates)
                return 1
        return 0

    def drop(self, pids, *, session_id=None, unattached=False, c=None, db=None):
        if self.fail_drop is not None:
            raise self.fail_drop
        self.drop_calls.append({"pids": list(pids), "session_id": session_id, "unattached": unattached, "c": c})
        n = 0
        keep = []
        for card in self.cards:
            match = card["presentation_id"] in pids
            if match and unattached and card.get("message_id") is not None:
                match = False
            if match and session_id is not None and card.get("session_id") != session_id:
                match = False
            if match:
                n += 1
            else:
                keep.append(card)
        self.cards = keep
        return n


def fake_app(tmp_path: Path, *, refuse=(), fail_patch=None, fail_drop=None) -> SimpleNamespace:
    from pam.annual_report.plugin import DeliveryHooks
    from pam.works import artifacts
    artifacts.register_delivery_owner("annual_report", DeliveryHooks())
    db = FakeDB()
    ws = FakeWS(tmp_path / "ws")
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"), db=db, ws=ws,
                           artifacts=FakeArtifacts(ws, db),
                           presentations=FakePresentations(refuse=refuse, fail_patch=fail_patch,
                                                            fail_drop=fail_drop))


def install_fakes(monkeypatch, *, census=None) -> dict:
    """把兄弟模块换成替身；只记账本测试要用到的那几样（扫盘次数 / 渲染次数 / HTML）。"""
    seen = {"scan": 0, "render": []}
    census = census if census is not None else CENSUS

    def scan(**kw):
        seen["scan"] += 1
        return census

    def render_html(c, narrative, *, semantic=None, themes=None, angles=None, lang="zh", theme="auto"):
        seen["render"].append({"angle": (angles or {}).get("angle"), "lang": lang, "theme": theme})
        return HTML

    monkeypatch.setattr(annual_report_pkg, "census", SimpleNamespace(scan=scan), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics",
                        SimpleNamespace(build=lambda c, call=None, context=None: {"projects": [], "busiest_day": {},
                                                                                 "latest_night": {}}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes",
                        SimpleNamespace(build=lambda c, call=None, semantic=None: {"themes": [], "prompts": []}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles",
                        SimpleNamespace(ANGLES=ANGLES, match=lambda c: "magazine",
                                        build=lambda c, angle, call=None, semantic=None, context=None: {
                                            "angle": angle, "angle_title": "hype 的那一版",
                                            "verdict_title": "这一年你把工具当成了同事", "insights": [],
                                            "golden_quote": "写完这一版，天才刚亮"}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "narrative",
                        SimpleNamespace(build=lambda c, *, angle=None, semantic=None, themes=None, call=None, lang="zh": {
                            "engine": "offline", "headline": f"{c['year']} 这一年", "subtag": "", "lang": lang,
                            "angle": angle}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "render", SimpleNamespace(render_html=render_html), raising=False)
    monkeypatch.setattr(annual_report_pkg, "privacy",
                        SimpleNamespace(audit=lambda payload: {"leaks": [], "checked": 7},
                                        scrub_text=privacy.scrub_text), raising=False)
    # llm.overridden() 为真 = 用户显式配过端点，rpc 落回独立通道；替身 available=False，三段各走确定性兜底。
    monkeypatch.setattr(annual_report_pkg, "llm",
                        SimpleNamespace(available=lambda: False, overridden=lambda module=None: True,
                                        call=lambda *a, **k: None), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context", SimpleNamespace(collect=lambda app: CTX), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges", SimpleNamespace(labels=lambda c: []), raising=False)
    return seen


# ───────────────────────── 1. 两种引用同时在 ─────────────────────────
def test_publish_returns_both_full_artifact_and_inline_preview(tmp_path):
    """产物文件仍可由 preview 的 artifact_id 打开，聊天预览是带有年报标识的一张 html_widget 卡。"""
    app = fake_app(tmp_path)
    r = rpc._publish(app, HTML, title=TITLE, state={})

    # 点开才看：老三个键原样（值、语义都不动）
    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == ("art_1", "wgt_1", "emb_1")
    assert app.presentations.cards[0]["kind"] == "file"

    # 直接能看：同一份产物的一张网页卡
    pv = r["preview"]
    assert pv["kind"] == "html_widget"
    assert (pv["presentation_id"], pv["embed_token"]) == ("wgt_2", "emb_2")
    assert pv["artifact_id"] == r["artifact_id"] == "art_1"
    assert 80 <= pv["height"] <= 1200, "高度要和 widget 工具的夹取范围一致"
    assert app.presentations.cards[1]["kind"] == "html_widget"
    assert app.presentations.cards[1]["session_id"] is None, "和文件卡同一个归属（主聊天）"
    assert app.presentations.cards[1]["data"]["annual_report"] is True
    assert pv["embed_token"] != r["embed_token"], "两张卡两个 token：一个点开、一个直接看"
    assert "preview" in pv["note"] and "不再附文件卡" in pv["note"]


def test_report_chat_delivery_attaches_only_the_interactive_preview(tmp_path):
    """文件继续存在于产物库，聊天回复只挂交互年报预览这一张卡。"""
    from pam.tools.annual_report import attach_card

    app = fake_app(tmp_path)
    result = rpc._publish(app, HTML, title=TITLE, state={})
    ctx = SimpleNamespace(turn={}, session_id="main")
    model_result = attach_card(ctx, result)

    assert ctx.turn["attach_ids"] == [result["preview"]["presentation_id"]]
    assert ctx.turn["published"] == [result["preview"]["embed_token"]]
    assert model_result["presentation_id"] == result["preview"]["presentation_id"]
    assert model_result["embed_token"] == result["preview"]["embed_token"]
    assert result["presentation_id"] != result["preview"]["presentation_id"]
    assert result["embed_token"] != result["preview"]["embed_token"]  # RPC keeps its legacy file reference unchanged


def test_generate_payload_carries_preview_beside_legacy_keys(tmp_path, monkeypatch):
    """整条 generate：返回体里的老键仍是文件卡那组，preview 并列多出来；落盘状态里也留着这次挂的预览。"""
    app = fake_app(tmp_path)
    seen = install_fakes(monkeypatch)
    r = rpc.generate(app)

    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == ("art_1", "wgt_1", "emb_1")
    assert r["preview"]["kind"] == "html_widget" and r["preview"]["presentation_id"] == "wgt_2"
    assert "embed_token" not in r["note"]
    assert "文件卡" not in r["note"]
    assert "自动挂载" in r["note"]
    assert r["preview"]["artifact_id"] == r["artifact_id"]
    assert seen["scan"] == 1 and len(seen["render"]) == 1, "预览卡不许让编排多扫一次盘 / 多渲染一次"

    state = json.loads((tmp_path / "data" / "annual_report" / "state.json").read_text(encoding="utf-8"))
    assert state["artifact"]["artifact_id"] == "art_1" and state["artifact"]["embed_token"] == "emb_1"
    assert state["artifact"]["preview"]["presentation_id"] == "wgt_2"
    # 只读那条（latest）形状同上：上次那份的预览引用也在，空态是 None
    assert rpc.latest(app)["preview"]["presentation_id"] == "wgt_2"


# ───────────────────────── 2. 预览那条不带动作按钮 ─────────────────────────
def test_preview_card_has_no_action_fields(tmp_path):
    """预览卡只负责「看得到」：数据里没有 reangle / actions / buttons 这类动作字段，
    与网页卡的契约字段一字不差（多了就是端上不认的键，少了就画不出来）。"""
    app = fake_app(tmp_path)
    rpc._publish(app, HTML, title=TITLE, state={})
    data = app.presentations.cards[1]["data"]

    contract = {"artifact_id", "title", "html", "sandbox", "network", "url", "height", "annual_report",
                "delivery_owner", "delivery"}
    assert contract <= set(data)
    # 真实 Presentations 接口会把版本登记字段一起写进 data；除它之外不许多出别的键
    assert set(data) - contract <= {"artifact_sha256", "artifact_version"}
    assert data["artifact_sha256"], "真实发布路径会把产物摘要登记进预览卡"
    assert not {"actions", "action", "buttons", "reangle", "on_reangle", "data-reangle"} & set(data)
    assert data["sandbox"] == "allow-scripts" and data["network"] is False
    assert data["url"] == "/v1/artifacts/art_1/file" and data["title"] == TITLE


def test_preview_html_hides_the_action_bar_and_keeps_the_card_csp(tmp_path):
    """预览里的 HTML：CSP 插在页面自己的内容之前（只许收紧、不许放宽），底部动作条被藏掉
    ——「换个视角 / 存成图」这些按钮只在点开后的完整版里出现。"""
    app = fake_app(tmp_path)
    rpc._publish(app, HTML, title=TITLE, state={})
    h = app.presentations.cards[1]["data"]["html"]

    assert "Content-Security-Policy" in h and "connect-src 'none'" in h
    assert h.index("Content-Security-Policy") < h.index("<title>"), "CSP 只能出现在页面自带 meta 之前"
    assert rpc.PREVIEW_HIDE_ACTIONS in h and "#actions{display:none" in h
    assert h.endswith("</html>"), "只加一段 style，不改产物结构"


def test_preview_html_wraps_fragments_without_head(tmp_path):
    """产物的 HTML 只有 <html>、甚至只有一段片段时也要能挂：补 head 塞 CSP，别原样丢给卡。"""
    app = fake_app(tmp_path)
    rpc._publish(app, "<html><body><p>hi</p></body></html>", title=TITLE, state={})
    h1 = app.presentations.cards[1]["data"]["html"]
    assert "<head>" in h1 and "Content-Security-Policy" in h1 and h1.count("<head>") == 1

    app2 = fake_app(tmp_path / "b")
    rpc._publish(app2, "<p>裸片段</p>", title=TITLE, state={})
    h2 = app2.presentations.cards[1]["data"]["html"]
    assert h2.startswith("<!doctype html>") and "Content-Security-Policy" in h2 and "<p>裸片段</p>" in h2


# ───────────────────────── 3. 只加不改：老路径照旧 ─────────────────────────
def test_republish_keeps_legacy_keys_and_writes_a_fresh_preview(tmp_path):
    """换视角再出一次：产物原地换内容、文件卡还是原来那张（老键值不变），预览卡另起一张
    ——老回复里那张仍是它当时那一屏，不会被悄悄换掉。"""
    app = fake_app(tmp_path)
    first = rpc._publish(app, HTML, title=TITLE, state={})
    second = rpc._publish(app, HTML.replace("2026", "2027"), title=TITLE, state={"artifact": first})

    assert (second["artifact_id"], second["presentation_id"], second["embed_token"]) == ("art_1", "wgt_1", "emb_1")
    assert len(app.artifacts.creates) == 1 and app.artifacts.bumps == ["art_1"], "产物不另建一份"
    assert app.ws.versions == [("artifact: 2026 年终总结", ("artifacts/art_1.html",))]
    assert second["preview"]["presentation_id"] == "wgt_3" and second["preview"]["embed_token"] == "emb_3"
    assert "2027" in app.presentations.cards[2]["data"]["html"]
    assert app.presentations.cards[2]["data"]["artifact_id"] == "art_1"
    assert [c["kind"] for c in app.presentations.cards] == ["file", "html_widget", "html_widget"]


def test_publish_still_delivers_the_artifact_when_preview_card_fails(tmp_path):
    """预览卡建不出来（建卡抛错）：产物与文件卡照旧交付，preview 空着，返回体的老键一个不少。"""
    app = fake_app(tmp_path, refuse=("html_widget",))
    r = rpc._publish(app, HTML, title=TITLE, state={})

    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == ("art_1", "wgt_1", "emb_1")
    assert r["preview"] == {}
    assert [c["kind"] for c in app.presentations.cards] == ["file"]
    assert app.ws.written["artifacts/art_1.html"] == HTML

    from pam.tools.annual_report import attach_card

    ctx = SimpleNamespace(turn={}, session_id="main")
    attach_card(ctx, r)
    assert ctx.turn["attach_ids"] == [r["presentation_id"]]
    assert ctx.turn["published"] == [r["embed_token"]]


def test_preview_is_skipped_when_html_exceeds_the_widget_cap(tmp_path):
    """HTML 超过网页卡上限（同 tools/widget.HTML_MAX）：不挂预览，只挂文件卡（产物本身照旧完整）。"""
    app = fake_app(tmp_path)
    big = "<!doctype html><html><head></head><body>" + "x" * (rpc.PREVIEW_MAX + 1) + "</body></html>"
    r = rpc._publish(app, big, title=TITLE, state={})

    assert r["preview"] == {} and r["artifact_id"] == "art_1" and r["embed_token"] == "emb_1"
    assert [c["kind"] for c in app.presentations.cards] == ["file"]
    assert len(app.ws.written["artifacts/art_1.html"]) > rpc.PREVIEW_MAX, "产物本身不许被截断"


def test_success_note_never_instructs_model_to_copy_legacy_file_token():
    """兼容字段仍保留，但成功提示不能诱导模型抄顶层文件卡 token，避免双卡。"""
    out = rpc._payload(art={"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_file",
                           "preview": {"kind": "html_widget", "presentation_id": "wgt_2", "embed_token": "emb_preview"}},
                       census=CENSUS, narrative={}, angles={}, themes={}, labels=[], audit={},
                       llm="offline", timings={}, title=TITLE, generated_at="2026-12-17T12:00:00+08:00", lang="zh")
    assert out["embed_token"] == "emb_file"  # legacy compatibility field remains
    assert out["preview"]["embed_token"] == "emb_preview"
    assert "embed_token" not in out["note"]
    assert "文件卡" not in out["note"]
    assert "自动挂载" in out["note"]


def test_success_note_is_english_without_token_instruction():
    out = rpc._payload(art={"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_file",
                           "preview": {"kind": "html_widget", "presentation_id": "wgt_2", "embed_token": "emb_preview"}},
                       census={**CENSUS, "language": "en"}, narrative={}, angles={}, themes={}, labels=[], audit={},
                       llm="offline", timings={}, title="2026 Year in Review", generated_at="2026-12-17T12:00:00+08:00", lang="en")
    assert "embed_token" not in out["note"]
    assert "file card" not in out["note"].lower()
    assert "annual-report card" in out["note"].lower() and "already attached" in out["note"].lower()


def test_payload_preview_is_none_when_nothing_was_published():
    """没产物（空态 / 预览没挂上）：返回体里 preview 就是 None，形状不随情况变形。"""
    out = rpc._payload(art={}, census=CENSUS, narrative={}, angles={}, themes={}, labels=[], audit={},
                       llm="offline", timings={}, title=TITLE, generated_at="2026-12-17T12:00:00+08:00", lang="zh")
    assert out["preview"] is None
    assert (out["artifact_id"], out["presentation_id"], out["embed_token"]) == (None, None, None)


def test_preview_kind_is_a_registered_presentation_kind():
    """预览卡用的 kind 必须是登记表里的一种：端上按 kind 分发组件，presentations.create 也只认登记表里的 kind
    （登记位置那一半由 test_cards_registry.py 统一对账，这里不重复抄一遍）。"""
    from pam.chat import cards

    assert 80 <= rpc.PREVIEW_HEIGHT <= 1200, "高度要和 widget 工具的夹取范围一致"
    assert "html_widget" in cards.PRESENTATION_KINDS


# ───────────────────────── 4. 失败清理走属主接口且不掩盖原始错误 ─────────────────────────
def test_preview_save_failure_cleans_orphan_card_through_owner_drop(tmp_path):
    """建卡成功但版本登记（保存）失败：只撤预览这一步，清掉新卡，产物与文件卡照旧交付。"""
    app = fake_app(tmp_path, fail_patch=OSError("版本登记写不进去"))
    r = rpc._publish(app, HTML, title=TITLE, state={})

    assert (r["artifact_id"], r["presentation_id"], r["embed_token"]) == ("art_1", "wgt_1", "emb_1")
    assert r["preview"] == {}
    assert [c["presentation_id"] for c in app.presentations.cards] == ["wgt_1"]
    assert [c["pids"] for c in app.presentations.drop_calls] == [["wgt_2"]], "孤儿预览卡必须交给属主 drop 清理"


def test_republish_preview_failure_keeps_old_cards_and_cleans_only_new_preview(tmp_path):
    """重出时预览保存失败：旧有效文件卡与旧预览卡都不许被误删，新预览卡清掉。"""
    app = fake_app(tmp_path)
    first = rpc._publish(app, HTML, title=TITLE, state={})
    before = [(c["presentation_id"], c["kind"]) for c in app.presentations.cards]
    assert before == [("wgt_1", "file"), ("wgt_2", "html_widget")]

    app.presentations.fail_patch = OSError("版本登记写不进去")
    second = rpc._publish(app, HTML.replace("2026", "2027"), title=TITLE, state={"artifact": first})

    assert second["preview"] == {}
    assert [(c["presentation_id"], c["kind"]) for c in app.presentations.cards] == before
    assert [c["pids"] for c in app.presentations.drop_calls] == [["wgt_3"]]


def test_preview_cleanup_failure_fails_publish_and_preserves_original_error(tmp_path, caplog):
    """清理失败不能吞掉当发布成功；抛出的仍是原始保存错误，清理错误挂在 cause 并进日志。"""
    app = fake_app(tmp_path, fail_patch=OSError("original-save-failure"),
                   fail_drop=RuntimeError("cleanup-drop-failure"))
    with caplog.at_level(logging.ERROR, logger="pam.annual_report.rpc"):
        with pytest.raises(OSError, match="original-save-failure") as ei:
            rpc._publish(app, HTML, title=TITLE, state={})

    assert isinstance(ei.value.__cause__, RuntimeError)
    assert "cleanup-drop-failure" in str(ei.value.__cause__)
    assert any("清理预览卡失败" in rec.getMessage() and "original-save-failure" in rec.getMessage()
               for rec in caplog.records)
    assert [c["pids"] for c in app.presentations.drop_calls] == []


def test_preview_cleanup_missing_owner_drop_fails_without_masking_original_error(tmp_path):
    """旧替身缺 presentations.drop：明确按清理失败处理，不退回直接 SQL，也不伪装发布成功。"""
    app = fake_app(tmp_path)
    raw = app.presentations
    app.presentations = SimpleNamespace(
        create=raw.create,
        get=raw.get,
        patch=lambda *a, **k: (_ for _ in ()).throw(OSError("original-patch-failure")),
    )
    with pytest.raises(OSError, match="original-patch-failure") as ei:
        rpc._publish(app, HTML, title=TITLE, state={})
    assert isinstance(ei.value.__cause__, RuntimeError)
    assert "presentations.drop" in str(ei.value.__cause__)


def _real_preview_app(tmp_path: Path) -> SimpleNamespace:
    """真 DB + 真 Presentations 属主接口：验证保存点、事务连接传递和旧卡不误删。"""
    from pam.chat.presentations import Presentations
    from pam.store.db import DB

    db = DB(tmp_path / "pam.db")
    app = SimpleNamespace(db=db, presentations=None)
    bus = SimpleNamespace(emit=lambda *a, **k: None, observe=lambda *a, **k: None, drop=lambda *a, **k: None)
    app.presentations = Presentations(app, db, bus)
    return app


def test_preview_on_real_store_can_be_saved_and_read_back(tmp_path):
    """成功路径：版本字段落在真实 presentations 行里，发布后可按 id 读回预览卡。"""
    app = _real_preview_app(tmp_path)
    try:
        pv = rpc._preview(app, HTML, title=TITLE, artifact_id="art_1",
                          artifact_sha256="sha-abc", artifact_version=2)
        assert pv["kind"] == "html_widget" and pv["presentation_id"]
        row = app.presentations.get(pv["presentation_id"])
        assert row["data"]["artifact_sha256"] == "sha-abc"
        assert row["data"]["artifact_version"] == 2
    finally:
        app.db.close()


def test_preview_save_failure_rolls_back_savepoint_and_keeps_old_cards(tmp_path, monkeypatch):
    """保存失败只撤预览保存点：新预览卡不残留，之前已发布的旧有效卡片不动。"""
    app = _real_preview_app(tmp_path)
    try:
        old = app.presentations.create("file", {"artifact_id": "art_old"}, None)
        monkeypatch.setattr(app.presentations, "patch",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("version-save-failed")))
        pv = rpc._preview(app, HTML, title=TITLE, artifact_id="art_1",
                          artifact_sha256="sha-abc", artifact_version=2)
        assert pv == {}
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()


def test_preview_cleanup_receives_current_transaction_and_preserves_original_error(tmp_path, monkeypatch, caplog):
    """外层事务里：清理拿到当前事务连接；清理再失败时回滚不误删旧卡，原始错误不被覆盖。"""
    app = _real_preview_app(tmp_path)
    try:
        old = app.presentations.create("file", {"artifact_id": "art_old"}, None)
        monkeypatch.setattr(app.presentations, "patch",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("original-save-error")))
        seen = {}

        def fail_drop(pids, *, session_id=None, unattached=False, c=None, db=None):
            seen.update(pids=list(pids), c=c, in_tx=bool(c is not None and getattr(c, "in_transaction", False)))
            raise RuntimeError("cleanup-drop-error")

        monkeypatch.setattr(app.presentations, "drop", fail_drop)
        with caplog.at_level(logging.ERROR, logger="pam.annual_report.rpc"):
            with pytest.raises(OSError, match="original-save-error") as ei:
                with app.db.write():
                    rpc._preview(app, HTML, title=TITLE, artifact_id="art_1",
                                 artifact_sha256="sha-abc", artifact_version=2)

        assert seen["in_tx"] is True, "清理必须显式带当前事务连接"
        assert seen["pids"] and seen["pids"][0].startswith("wgt_")
        assert seen["pids"] != [old["presentation_id"]], "清理只能指向本次新建的预览卡"
        assert isinstance(ei.value.__cause__, RuntimeError) and "cleanup-drop-error" in str(ei.value.__cause__)
        assert any("清理预览卡失败" in rec.getMessage() and "original-save-error" in rec.getMessage()
                   for rec in caplog.records)
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()

# ───────────────────────── 5. P1-01：保存点补偿失败必须穿透降级并回滚外层事务 ─────────────────────────
class _FailSavepointConn:
    """包真实 sqlite3 连接，只让指定的保存点补偿/释放命令失败，验证错误穿透与事务回滚。"""

    def __init__(self, real, prefix: str):
        self._real = real
        self._prefix = prefix.upper()
        self.triggered = False

    @property
    def in_transaction(self):
        return self._real.in_transaction

    def execute(self, sql, *args):
        if str(sql).lstrip().upper().startswith(self._prefix):
            self.triggered = True
            raise sqlite3.OperationalError(f"injected {self._prefix} failure")
        return self._real.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _savepoint_failure_app(tmp_path, monkeypatch, fail_prefix: str):
    app = _real_preview_app(tmp_path)
    old = app.presentations.create("file", {"artifact_id": "old"}, None)
    proxy = {"conns": []}
    orig_write = app.db.write

    @contextmanager
    def write():
        with orig_write() as real:
            wrapped = _FailSavepointConn(real, fail_prefix)
            proxy["conns"].append(wrapped)
            yield wrapped

    monkeypatch.setattr(app.db, "write", write)
    return app, old, proxy


def test_preview_savepoint_rollback_failure_before_pid_rolls_back_outer_transaction(tmp_path, monkeypatch, caplog):
    app, old, proxy = _savepoint_failure_app(tmp_path, monkeypatch, "ROLLBACK TO")
    import pam.tools.widget as widget
    monkeypatch.setattr(widget, "create_html_card",
                        lambda *a, **k: (_ for _ in ()).throw(ValueError("create-card-failed")))
    try:
        with caplog.at_level(logging.ERROR, logger="pam.annual_report.rpc"):
            with pytest.raises(rpc._PreviewSavepointError) as ei:
                with app.db.write():
                    app.presentations.create("html_widget", {"marker": "outer"}, None)
                    rpc._preview(app, HTML, title=TITLE, artifact_id="art_new",
                                 artifact_sha256="sha", artifact_version=1)
        assert isinstance(ei.value.original, ValueError) and "create-card-failed" in str(ei.value.original)
        assert isinstance(ei.value.compensation, sqlite3.OperationalError) and "ROLLBACK TO" in str(ei.value.compensation)
        assert ei.value.__cause__ is ei.value.original
        assert any(c.triggered for c in proxy["conns"])
        assert any("回滚预览保存点也失败" in rec.getMessage() for rec in caplog.records)
        rows = app.db.all("SELECT presentation_id, kind, data FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()


def test_preview_savepoint_rollback_failure_after_pid_rolls_back_outer_transaction(tmp_path, monkeypatch):
    app, old, proxy = _savepoint_failure_app(tmp_path, monkeypatch, "ROLLBACK TO")
    try:
        with pytest.raises(rpc._PreviewSavepointError) as ei:
            with app.db.write():
                monkeypatch.setattr(app.presentations, "patch",
                                    lambda *a, **k: (_ for _ in ()).throw(OSError("version-save-failed")))
                rpc._preview(app, HTML, title=TITLE, artifact_id="art_new",
                             artifact_sha256="sha", artifact_version=1)
        assert isinstance(ei.value.original, OSError) and "version-save-failed" in str(ei.value.original)
        assert isinstance(ei.value.compensation, sqlite3.OperationalError) and "ROLLBACK TO" in str(ei.value.compensation)
        assert ei.value.__cause__ is ei.value.original
        assert any(c.triggered for c in proxy["conns"])
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()


def test_preview_savepoint_release_rollback_failure_with_pid_rolls_back_outer_transaction(tmp_path, monkeypatch):
    app, old, proxy = _savepoint_failure_app(tmp_path, monkeypatch, "RELEASE")
    try:
        with pytest.raises(rpc._PreviewSavepointError) as ei:
            with app.db.write():
                monkeypatch.setattr(app.presentations, "patch",
                                    lambda *a, **k: (_ for _ in ()).throw(OSError("version-save-failed")))
                rpc._preview(app, HTML, title=TITLE, artifact_id="art_new",
                             artifact_sha256="sha", artifact_version=1)
        assert isinstance(ei.value.original, OSError) and "version-save-failed" in str(ei.value.original)
        assert isinstance(ei.value.compensation, sqlite3.OperationalError) and "RELEASE" in str(ei.value.compensation)
        assert ei.value.__cause__ is ei.value.original
        assert any(c.triggered for c in proxy["conns"])
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()


def test_preview_savepoint_release_rollback_failure_without_pid_rolls_back_outer_transaction(tmp_path, monkeypatch):
    app, old, proxy = _savepoint_failure_app(tmp_path, monkeypatch, "RELEASE")
    import pam.tools.widget as widget
    monkeypatch.setattr(widget, "create_html_card",
                        lambda *a, **k: (_ for _ in ()).throw(ValueError("create-card-failed")))
    try:
        with pytest.raises(rpc._PreviewSavepointError) as ei:
            with app.db.write():
                app.presentations.create("html_widget", {"marker": "outer"}, None)
                rpc._preview(app, HTML, title=TITLE, artifact_id="art_new",
                             artifact_sha256="sha", artifact_version=1)
        assert isinstance(ei.value.original, ValueError) and "create-card-failed" in str(ei.value.original)
        assert isinstance(ei.value.compensation, sqlite3.OperationalError) and "RELEASE" in str(ei.value.compensation)
        assert ei.value.__cause__ is ei.value.original
        assert any(c.triggered for c in proxy["conns"])
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()


def test_preview_savepoint_release_success_path_failure_rolls_back_outer_transaction(tmp_path, monkeypatch):
    app, old, proxy = _savepoint_failure_app(tmp_path, monkeypatch, "RELEASE")
    try:
        with pytest.raises(rpc._PreviewSavepointError) as ei:
            with app.db.write():
                rpc._preview(app, HTML, title=TITLE, artifact_id="art_new",
                             artifact_sha256="sha", artifact_version=1)
        assert ei.value.original is None
        assert isinstance(ei.value.compensation, sqlite3.OperationalError) and "RELEASE" in str(ei.value.compensation)
        assert ei.value.__cause__ is ei.value.compensation
        assert any(c.triggered for c in proxy["conns"])
        rows = app.db.all("SELECT presentation_id, kind FROM presentations")
        assert [(r["presentation_id"], r["kind"]) for r in rows] == [(old["presentation_id"], "file")]
    finally:
        app.db.close()
