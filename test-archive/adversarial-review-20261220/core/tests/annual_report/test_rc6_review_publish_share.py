# RC6 第二轮整改回归（W18-rpc / W28 / W29 Core）：
# - 隐私范围指纹进入年终统计复用判断；遗忘清洗覆盖 keywords.phrases 与全部派生输入/HTML。
# - 发布按数据目录 + 年份串行；等待模型期间用户删除优先；并发首出只保留一份报告。
# - 自动标题随语言更新、用户改名保留；预览建卡 SQLite 写错误不造成半交付。
# - 旧卡分享校验呈现版本；无可用地址/仅中继/切仅局域网有明确可用性字段，撤销能力保留。
from __future__ import annotations

import copy
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from pam.annual_report import census, familiar_context, rpc
from pam.base import clock
from pam.base.rpc_base import RpcError
from pam.conf import familiar_env
from pam.entry.rpc import Rpc

FIXTURE = Path(__file__).with_name("fixtures") / "census_real_2026.json"
FORGOTTEN = "RedApricot"
FORGOTTEN_PHRASE = f"先读 CLAUDE.md 再动代码 {FORGOTTEN}"
NORMAL_PHRASE = "先读 CLAUDE.md 再动代码"
PUBLIC = "https://core.example.org"
SITE = "https://site.example"
RELAY = "https://relay.example"


def _base_census() -> dict:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    year = clock.now_local().year
    data["year"] = year
    data["censused_with"] = census.CENSUS_VERSION
    projects = data.setdefault("projects", {})
    projects["identity_schema"] = getattr(census, "PROJECT_IDENTITY_SCHEMA", 1)
    scan = data.setdefault("scan", {})
    scan.setdefault("source_policy", {"complete": True, "unresolved": [], "blocked": [], "disabled": []})
    return data


def install_offline_pipeline(monkeypatch, *, ctx=None, phrase_rows: bool = False, public_base: bool = False) -> dict:
    """真实 App + 离线确定性年报管线：替身只隔离扫描/模型/审计，渲染走真实模板。"""
    state = {"privacy": "privacy-a", "registry": "registry-a", "scans": 0}
    monkeypatch.setattr(census, "privacy_scope_fingerprint", lambda _ctx: state["privacy"], raising=False)
    monkeypatch.setattr(census, "registry_fingerprint", lambda *a, **k: state["registry"], raising=False)

    def scan(**kw):
        state["scans"] += 1
        data = copy.deepcopy(_base_census())
        if phrase_rows:
            data["keywords"] = {
                "top": [{"word": "正常关键词", "count": 9}],
                "phrases": [
                    {"phrase": NORMAL_PHRASE, "count": 6},
                    {"phrase": FORGOTTEN_PHRASE, "count": 5},
                    {"phrase": "整理测试记录", "count": 4},
                ],
            }
            data["prompt_pool"] = [NORMAL_PHRASE, FORGOTTEN_PHRASE, "整理测试记录"]
        data["language"] = kw.get("language", "zh")
        data["scan"]["privacy_fingerprint"] = state["privacy"]
        data["projects"]["registry_fingerprint"] = state["registry"]
        return data

    monkeypatch.setattr(census, "scan", scan)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_audit", lambda *a, **k: {"checked": 1, "leaks": 0, "audited": True})
    model_ctx = ctx if ctx is not None else familiar_context.FamiliarContext()
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: model_ctx)
    return state


def make_rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def configure_public(app) -> None:
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = PUBLIC
    app.cfg.public_url = PUBLIC


def configure_relay_only(app) -> None:
    app.cfg.internet_url = ""
    app.cfg.public_url = ""
    app.cfg.relay_url = RELAY
    app.cfg.relay_token_file = "relay.token"
    familiar_env.update(app.cfg.data_dir, {"PAM_SITE_URL": SITE})
    assert app.cfg.relay_active


def artifact_rows(app) -> list[dict]:
    return app.db.all("SELECT * FROM artifacts ORDER BY created_at, rowid")


# ───────────────────────── W18：隐私范围指纹 / phrases 遗忘清洗 ─────────────────────────
def test_privacy_scope_fingerprint_invalidates_cache_and_reangle_is_conflict(app, monkeypatch):
    state = install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    assert first["ok"] is True and state["scans"] == 1
    aid = first["artifact_id"]
    assert rpc.load_state(app)["census"]["scan"]["privacy_fingerprint"] == "privacy-a"

    state["privacy"] = "privacy-b"
    second = rpc.generate(app)
    assert second["ok"] is True and second["artifact_id"] == aid
    assert state["scans"] == 2, "隐私范围变化后必须重扫，而不是复用旧 census"
    assert rpc.load_state(app)["census"]["scan"]["privacy_fingerprint"] == "privacy-b"

    before_state = rpc.state_path(app).read_bytes()
    before_html = app.ws.path(app.artifacts._live(aid)["path"]).read_bytes()
    state["privacy"] = "privacy-c"
    with pytest.raises(RpcError) as exc:
        rpc.reangle(app, angle="roast")
    assert exc.value.code == "conflict"
    assert state["scans"] == 2
    assert rpc.state_path(app).read_bytes() == before_state
    assert app.ws.path(app.artifacts._live(aid)["path"]).read_bytes() == before_html

    # latest 是只读：隐私范围又变也不重扫、不重渲染、不改写状态/产物
    state["privacy"] = "privacy-d"
    latest = rpc.latest(app)
    assert latest["artifact_id"] == aid and state["scans"] == 2
    assert rpc.state_path(app).read_bytes() == before_state
    assert app.ws.path(app.artifacts._live(aid)["path"]).read_bytes() == before_html

    # 切语言时隐私范围变化也必须重扫，不能只复用旧盘面换标签
    app.cfg.language = "en"
    state["privacy"] = "privacy-e"
    third = rpc.generate(app)
    assert third["language"] == "en" and third["artifact_id"] == aid
    assert state["scans"] == 3
    assert rpc.load_state(app)["census"]["scan"]["privacy_fingerprint"] == "privacy-e"


def test_privacy_scope_missing_fingerprint_rescans_and_reangle_conflicts(app, monkeypatch):
    state = install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    saved = rpc.load_state(app)
    saved["census"]["scan"].pop("privacy_fingerprint", None)
    rpc.save_state(app, saved)

    with pytest.raises(RpcError) as exc:
        rpc.reangle(app, angle="roast")
    assert exc.value.code == "conflict"
    assert state["scans"] == 1

    second = rpc.generate(app)
    assert second["ok"] is True and second["artifact_id"] == aid
    assert state["scans"] == 2
    assert rpc.load_state(app)["census"]["scan"]["privacy_fingerprint"] == "privacy-a"


def test_fresh_scan_without_matching_privacy_fingerprint_is_not_published(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    base_scan = census.scan

    def scan_without_fingerprint(**kw):
        data = base_scan(**kw)
        data["scan"].pop("privacy_fingerprint", None)
        return data

    monkeypatch.setattr(census, "scan", scan_without_fingerprint)
    out = rpc.generate(app)
    assert out["ok"] is False and out["artifact_id"] is None
    assert out["reason"] == "scan"
    assert artifact_rows(app) == []
    assert not rpc.state_path(app).exists()


def test_current_material_scrubs_keyword_phrases_and_keeps_normal_keywords():
    class Ctx:
        forgotten = (FORGOTTEN,)

        @staticmethod
        def scrub(text: str) -> str:
            return "" if FORGOTTEN.lower() in str(text).lower() else text

    data = {
        "keywords": {
            "top": [{"word": "正常关键词", "count": 9}, {"word": FORGOTTEN, "count": 2}],
            "phrases": [{"phrase": NORMAL_PHRASE, "count": 6}, {"phrase": FORGOTTEN_PHRASE, "count": 5}],
        },
        "nested": {"golden_quote": f"句子 {FORGOTTEN} 尾巴", "keep": "正常内容"},
    }
    out = rpc._current_material(data, Ctx())
    assert out["keywords"]["phrases"] == [{"phrase": NORMAL_PHRASE, "count": 6}]
    assert out["keywords"]["top"] == [{"word": "正常关键词", "count": 9}]
    assert out["nested"] == {"golden_quote": "", "keep": "正常内容"}
    assert FORGOTTEN not in json.dumps(out, ensure_ascii=False)


def test_source_policy_copy_reports_exclusion_and_coverage_without_asking_confirmation():
    for lang in ("zh", "en"):
        conflict = rpc._text("source_conflict_note", lang)
        rescan = rpc._text("source_policy_rescan_note", lang)
        if lang == "zh":
            assert "仅覆盖" in conflict and "仅覆盖" in rescan
        else:
            assert "cover only" in conflict.lower() and "cover only" in rescan.lower()
        assert "需要你确认" not in conflict and "请到 设置" not in conflict
        assert "need your confirmation" not in conflict.lower()
        assert "need confirmation" not in rescan.lower()


def test_forgotten_phrase_never_reaches_model_inputs_or_rendered_html(app, monkeypatch):
    normal_ctx = familiar_context.FamiliarContext()
    state = install_offline_pipeline(monkeypatch, ctx=normal_ctx, phrase_rows=True)
    seen: list[object] = []

    sem_build, themes_build, angles_build, narrative_build = (
        rpc._module("semantics").build, rpc._module("themes").build,
        rpc._module("angles").build, rpc._module("narrative").build,
    )

    def spy_sem(c, call=None, context=None):
        seen.append(("semantics", copy.deepcopy(c)))
        return sem_build(c, call=call, context=context)

    def spy_themes(c, call=None, semantic=None):
        seen.append(("themes", copy.deepcopy({"census": c, "semantic": semantic})))
        return themes_build(c, call=call, semantic=semantic)

    def spy_angles(c, angle, *, call=None, semantic=None, context=None):
        seen.append(("angles", copy.deepcopy({"census": c, "semantic": semantic})))
        return angles_build(c, angle, call=call, semantic=semantic, context=context)

    def spy_narrative(c, *, angle=None, semantic=None, themes=None, call=None, lang="zh"):
        seen.append(("narrative", copy.deepcopy({"census": c, "semantic": semantic, "themes": themes, "angle": angle})))
        return narrative_build(c, angle=angle, semantic=semantic, themes=themes, call=call, lang=lang)

    monkeypatch.setattr(rpc._module("semantics"), "build", spy_sem)
    monkeypatch.setattr(rpc._module("themes"), "build", spy_themes)
    monkeypatch.setattr(rpc._module("angles"), "build", spy_angles)
    monkeypatch.setattr(rpc._module("narrative"), "build", spy_narrative)

    first = rpc.generate(app)
    assert first["ok"] is True and state["scans"] == 1
    aid = first["artifact_id"]
    path = app.ws.path(app.artifacts._live(aid)["path"])
    assert FORGOTTEN in path.read_text(encoding="utf-8"), "反证：未遗忘时 phrases 里的词会进入上屏 Prompt"
    assert FORGOTTEN in json.dumps(seen, ensure_ascii=False)

    forgotten_ctx = familiar_context.FamiliarContext(forgotten=(FORGOTTEN.lower(),))
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: forgotten_ctx)
    seen.clear()

    second = rpc.generate(app)
    html = path.read_text(encoding="utf-8")
    assert second["ok"] is True and second["artifact_id"] == aid
    assert FORGOTTEN not in json.dumps(seen, ensure_ascii=False), "模型输入仍含遗忘词"
    assert FORGOTTEN not in html, "替换/重做后的完整 HTML 仍含遗忘词"
    assert NORMAL_PHRASE in html and "正常关键词" in json.dumps(second, ensure_ascii=False) + html

    # 换视角 + 切语言后的完整 HTML 同样不得回流遗忘词
    app.cfg.language = "en"
    seen.clear()
    reangled = rpc.reangle(app, angle="roast")
    html = path.read_text(encoding="utf-8")
    assert reangled["ok"] is True and reangled["artifact_id"] == aid
    assert FORGOTTEN not in json.dumps(seen, ensure_ascii=False)
    assert FORGOTTEN not in html


def test_registry_review_private_fact_stays_in_state_only(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    base_scan = census.scan
    secret_path = "/tmp/rc6-registry-review-secret-path"

    def scan_with_review(**kw):
        data = base_scan(**kw)
        data["scan"]["source_policy"]["_registry_review"] = {"candidate_cwds": [secret_path]}
        return data

    monkeypatch.setattr(census, "scan", scan_with_review)
    seen = []
    orig_sem = rpc._semantics_of

    def spy_sem(c, call=None, ctx=None):
        seen.append(json.dumps(c, ensure_ascii=False))
        return orig_sem(c, call, ctx=ctx)

    monkeypatch.setattr(rpc, "_semantics_of", spy_sem)
    out = rpc.generate(app)
    state = rpc.load_state(app)
    html = app.ws.path(app.artifacts._live(out["artifact_id"])["path"]).read_text(encoding="utf-8")
    latest = json.dumps(rpc.latest(app), ensure_ascii=False)
    assert state["census"]["scan"]["source_policy"]["_registry_review"]["candidate_cwds"] == [secret_path]
    assert "_registry_review" not in json.dumps(out, ensure_ascii=False)
    assert secret_path not in json.dumps(out, ensure_ascii=False)
    assert "_registry_review" not in html and secret_path not in html
    assert secret_path not in "".join(seen)
    assert "_registry_review" not in latest and secret_path not in latest


# ───────────────────────── W28：发布并发 / 删除优先 / 标题 / 预览异常 ─────────────────────────
def test_delete_during_generation_wins_and_restore_leaves_one_report(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    old_bytes = app.ws.path(app.artifacts._live(aid)["path"]).read_bytes()
    old_state = rpc.state_path(app).read_bytes()

    entered, release = threading.Event(), threading.Event()
    orig = rpc._angles_of

    def blocking_angles(census_data, *, angle, call, semantic, ctx=None):
        entered.set()
        assert release.wait(10), "测试同步点超时"
        return orig(census_data, angle=angle, call=call, semantic=semantic, ctx=ctx)

    monkeypatch.setattr(rpc, "_angles_of", blocking_angles)
    out: dict = {}
    errors: list[BaseException] = []

    def worker():
        try:
            out.update(rpc.reangle(app, angle="roast"))
        except (AssertionError, RpcError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=worker, name="annual-stale-publish")
    t.start()
    try:
        assert entered.wait(10), "生成未进入阻塞模型点"
        app.artifacts.trash(aid)  # 另一端的用户删除先发生
        release.set()
    finally:
        release.set()
    t.join(10)
    assert not t.is_alive() and not errors, errors

    assert len(artifact_rows(app)) == 1, "旧请求不得在删除后 create_for_delivery 重建新报告"
    assert artifact_rows(app)[0]["deleted"] == 2
    assert rpc.state_path(app).read_bytes() == old_state, "删除优先：旧请求不得改写状态"
    assert rpc.latest(app)["artifact_id"] is None
    assert out.get("ok") is False and out.get("artifact_id") is None

    app.artifacts.restore(aid)
    assert len(artifact_rows(app)) == 1
    assert rpc.latest(app)["artifact_id"] == aid
    assert app.ws.path(app.artifacts._live(aid)["path"]).read_bytes() == old_bytes, "恢复的必须是用户删除前的版本"


def test_permanent_delete_during_generation_does_not_recreate_report(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    old_state = rpc.state_path(app).read_bytes()
    entered, release = threading.Event(), threading.Event()
    orig = rpc._angles_of

    def blocking_angles(census_data, *, angle, call, semantic, ctx=None):
        entered.set()
        assert release.wait(10)
        return orig(census_data, angle=angle, call=call, semantic=semantic, ctx=ctx)

    monkeypatch.setattr(rpc, "_angles_of", blocking_angles)
    out: dict = {}

    def worker():
        out.update(rpc.reangle(app))

    t = threading.Thread(target=worker)
    t.start()
    try:
        assert entered.wait(10)
        app.artifacts.remove(aid)
        release.set()
    finally:
        release.set()
    t.join(10)
    assert not t.is_alive()
    rows = artifact_rows(app)
    assert len(rows) == 1 and rows[0]["artifact_id"] == aid and rows[0]["deleted"] == 1
    assert rpc.state_path(app).read_bytes() == old_state
    assert out.get("ok") is False and rpc.latest(app)["artifact_id"] is None


def test_two_first_generates_are_serialized_to_one_report(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    orig = rpc._semantics_of
    calls = {"n": 0}
    lock = threading.Lock()

    def blocking_first(census_data, call, ctx=None):
        with lock:
            calls["n"] += 1
            nth = calls["n"]
        if nth == 1:
            entered.set()
            assert release.wait(10), "测试同步点超时"
        return orig(census_data, call, ctx=ctx)

    monkeypatch.setattr(rpc, "_semantics_of", blocking_first)
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(rpc.generate(app))
        except (AssertionError, RpcError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=worker, name="annual-first-a")
    t1.start()
    assert entered.wait(10), "首个生成未进入阻塞模型点"
    t2 = threading.Thread(target=worker, name="annual-first-b")
    try:
        t2.start()
        # 第二个线程已启动；它必须被发布锁挡在模型/发布之前，而不是同时进入并各自建一份。
        serialized = not entered.is_set() or calls["n"] == 1
        assert serialized
        assert t1.is_alive()
        release.set()
        t1.join(10)
        t2.join(10)
    finally:
        release.set()
        t1.join(1)
        t2.join(1)

    assert not t1.is_alive() and not t2.is_alive()
    assert not errors, errors
    rows = artifact_rows(app)
    assert len(rows) == 1, f"双端首次并发生成出现了 {len(rows)} 份 artifact"
    aid = rows[0]["artifact_id"]
    assert {r["artifact_id"] for r in results} == {aid}
    saved = rpc.load_state(app)
    assert saved["artifact"]["artifact_id"] == aid
    assert rpc.latest(app)["artifact_id"] == aid
    assert calls["n"] == 2, "第二个请求应串行后继续自己的生成，但复用同一份年度报告"


def test_language_switch_updates_auto_title_and_preserves_user_rename(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    configure_public(app)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    year = first["year"]
    assert app.artifacts._live(aid)["title"] == rpc.report_title(year, "zh")
    app.artifacts.share(aid, link=True)

    app.cfg.language = "en"
    en = rpc.generate(app)
    en_title = rpc.report_title(year, "en")
    assert en["title"] == en_title
    assert app.artifacts._live(aid)["title"] == en_title
    listed = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert listed["title"] == en_title
    shares = app.artifacts.shares()
    assert [s["title"] for s in shares if s["artifact_id"] == aid] == [en_title]
    assert rpc.latest(app)["title"] == en_title

    # 用户主动改名必须优先于后续语言切换的自动标题
    custom = "我的 2026 私人年记"
    app.artifacts.rename(aid, custom)
    app.cfg.language = "zh"
    zh = rpc.generate(app)
    assert zh["title"] == custom
    assert app.artifacts._live(aid)["title"] == custom
    listed = next(x for x in app.artifacts.list_items() if x["artifact_id"] == aid)
    assert listed["title"] == custom
    shares = app.artifacts.shares()
    assert [s["title"] for s in shares if s["artifact_id"] == aid] == [custom]
    assert rpc.latest(app)["title"] == custom
    assert rpc.report_title(year, "zh") in app.ws.path(app.artifacts._live(aid)["path"]).read_text(encoding="utf-8") or zh["language"] == "zh"


def test_preview_sqlite_operational_error_does_not_half_deliver(app, monkeypatch):
    install_offline_pipeline(monkeypatch)
    create = app.presentations.create

    def refuse_preview(kind, data, session_id, **kw):
        if kind == "html_widget":
            raise sqlite3.OperationalError("database is locked")
        return create(kind, data, session_id, **kw)

    monkeypatch.setattr(app.presentations, "create", refuse_preview)
    out = rpc.generate(app)
    aid = out["artifact_id"]
    assert out["ok"] is True and aid and out["presentation_id"]
    assert out["preview"] is None
    rows = artifact_rows(app)
    assert len(rows) == 1 and rows[0]["artifact_id"] == aid and rows[0]["deleted"] == 0
    state = rpc.load_state(app)
    assert state["artifact"]["artifact_id"] == aid
    assert state["artifact"]["presentation_id"] == out["presentation_id"]
    file_card = app.presentations.get(out["presentation_id"])
    assert file_card["kind"] == "file" and file_card["data"]["artifact_id"] == aid
    assert not app.db.all("SELECT 1 AS x FROM presentations WHERE kind='html_widget'")

    # 故障恢复后重做：仍复用同一产物，不会因为上次半交付而重复创建
    monkeypatch.setattr(app.presentations, "create", create)
    again = rpc.generate(app)
    assert again["artifact_id"] == aid and again["ok"] is True
    assert len(artifact_rows(app)) == 1
    assert again["preview"] and again["preview"]["presentation_id"]


# ───────────────────────── W29：旧卡版本一致 / 分享地址可用性 ─────────────────────────
@pytest.mark.parametrize("change", ["language", "reangle"])
async def test_old_card_share_is_stale_and_current_card_serves_matching_content(app, monkeypatch, change):
    install_offline_pipeline(monkeypatch)
    configure_public(app)
    first = rpc.generate(app)
    aid = first["artifact_id"]
    old_pid = first["preview"]["presentation_id"]
    old_card = app.presentations.get(old_pid)
    old_sha = old_card["data"].get("artifact_sha256")
    assert old_sha

    if change == "language":
        app.cfg.language = "en"
        second = rpc.generate(app)
    else:
        second = rpc.reangle(app)
    assert second["artifact_id"] == aid and second["ok"] is True
    new_pid = second["preview"]["presentation_id"]
    assert new_pid != old_pid
    new_card = app.presentations.get(new_pid)
    new_sha = new_card["data"].get("artifact_sha256")
    assert new_sha and new_sha != old_sha

    client = make_rpc(app)
    stale = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": old_pid})
    assert stale["ok"] is False and stale["error"] == "stale"
    assert stale["stale"] is True and stale["conflict"] is True
    assert stale["available"] is False and stale["copyable"] is False and stale["visitor_url"] is None
    for key in ("share_url", "annual_view_url", "url", "path", "share_path"):
        assert key not in stale
    assert app.artifacts._share_tokens() == {}, "旧卡拒绝分享时不得签发指向新内容的 token"

    good = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": new_pid})
    assert good["ok"] is True and good["shared"] is True
    assert good["available"] is True and good["copyable"] is True
    assert good["visitor_url"] == good["share_url"]
    token = good["share_path"].rsplit("/", 1)[1]
    served = app.artifacts.shared_annual_html(token)
    current = app.ws.path(app.artifacts._live(aid)["path"]).read_bytes()
    assert served == current
    if change == "language":
        assert second["language"] == "en"
        assert b'"lang": "en"' in served or b'lang="en"' in served

    # 已有当前版本分享令牌后，旧卡再次点分享仍只回 stale，绝不把当前 B 链接交给旧卡
    stale_again = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": old_pid})
    assert stale_again["ok"] is False and stale_again["error"] == "stale"
    assert stale_again["stale"] is True and stale_again["conflict"] is True
    for key in ("share_url", "annual_view_url", "visitor_url", "url", "path", "share_path"):
        assert key not in stale_again or stale_again.get(key) is None

    # 旧版预览卡没有 artifact_sha256：无法证明卡面等于当前文件，也必须保守按 stale 拒绝
    legacy_pid = second["preview"]["presentation_id"]
    legacy = app.presentations.get(legacy_pid)
    legacy_data = {k: v for k, v in legacy["data"].items() if k not in ("artifact_sha256", "artifact_version")}
    app.presentations.patch(legacy_pid, data=json.dumps(legacy_data, ensure_ascii=False))
    legacy_out = await client.call("artifacts.share", {"artifact_id": aid, "link": True, "presentation_id": legacy_pid})
    assert legacy_out["ok"] is False and legacy_out["error"] == "stale"


async def test_share_availability_fields_for_relay_only_and_lan_only_keep_unshare(app, monkeypatch):
    configure_relay_only(app)
    report = "<!doctype html><html><body>" + "年度回顾" * 200 + "</body></html>"
    aid = app.artifacts.create_for_delivery("AI 年报", report, "html", session_id=None, delivery_owner="annual_report")["artifact_id"]
    client = make_rpc(app)

    made = await client.call("artifacts.share", {"artifact_id": aid, "link": True})
    assert made["ok"] is True and made["shared"] is True
    assert made["available"] is True and made["copyable"] is True
    assert made["app_url_available"] is False
    assert "url" not in made and "path" not in made
    assert made["visitor_url"] == made["share_url"] == made["annual_view_url"]
    assert made["visitor_url"].startswith(SITE + "/annual-report-viewer.html#relay=")
    tok = app.db.kv_get("artifacts.share:" + aid)

    listed = (await client.call("artifacts.shares", {}))["shares"]
    assert len(listed) == 1
    row = listed[0]
    assert row["artifact_id"] == aid and row["shared"] is True
    assert row["available"] is True and row["copyable"] is True
    assert row["visitor_url"] == row["share_url"] == made["share_url"]

    app.access.set_mode("lan")
    listed = (await client.call("artifacts.shares", {}))["shares"]
    assert len(listed) == 1, "仅局域网后仍要列出已有分享，用户才能停止分享"
    row = listed[0]
    assert row["shared"] is True and row["available"] is False and row["copyable"] is False
    assert row["visitor_url"] is None and "share_url" not in row
    assert row["unavailable"] == "no_public_base"

    got = await client.call("artifacts.get", {"artifact_id": aid})
    assert got["shared"] is True and got["available"] is False and got["copyable"] is False
    assert got["visitor_url"] is None and got["unavailable"] == "no_public_base"
    assert "share_url" not in got

    with pytest.raises(RpcError) as exc:
        await client.call("artifacts.share", {"artifact_id": aid, "link": True})
    assert exc.value.code == "no_public_base"
    assert exc.value.extra.get("available") is False and exc.value.extra.get("copyable") is False

    stopped = await client.call("artifacts.unshare", {"artifact_id": aid})
    assert stopped["shared"] is False and stopped["revoked"] is True
    assert app.artifacts.shared(tok) is None and app.artifacts._share_tokens() == {}
    assert (await client.call("artifacts.shares", {}))["shares"] == []
