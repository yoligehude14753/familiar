# 宿主隐私策略读取失败必须 fail closed（codex 评审 P1 第一条）：
#   - 宿主模式下 familiar_context.collect 抛异常 / 返回 None / 返回缺关键字段的半截对象
#     → generate/reangle 不扫描、不出报告、不写状态，返回 ok:false + 明确 note；
#   - 独立 fixture / CLI 模式（显式 ctx=None / app=None，无宿主）仍能照常扫描；
#   - 审计模块缺位时显式标 audited=False / audit_complete=False，不把 checked=0 伪装成已审计。
#
# 纪律：tmp_path 隔离家目录与数据目录；不外发请求；兄弟模块只在要验证的边界上用替身。
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pam.annual_report import census as census_mod
from pam.annual_report import familiar_context, rpc
from pam.annual_report.familiar_context import PrivacyPolicyUnavailable
from pam.base import clock


class _NeverArtifacts:
    """宿主上下文失败时绝不该走到产物落盘。"""

    def create_for_delivery(self, *args, **kwargs):
        raise AssertionError("隐私策略读取失败后不应发布产物")


def _host_app(tmp_path):
    """只够 rpc.generate / reangle 入口使用的宿主壳：数据目录 + 语言 + 会炸的产物口。"""
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
                           db=None, ws=None, artifacts=_NeverArtifacts(), presentations=None)


def _collect_raises(app):
    raise RuntimeError("blocked_folders / ingest.sources 读取失败")


def _collect_none(app):
    return None


def _collect_incomplete(app):
    # 缺 sources_enabled / ingest_all_off / forgotten / scrub：不能按空清单放行
    return SimpleNamespace(blocked_dirs=(), sources_disabled=())


@pytest.fixture(autouse=True)
def _reset_failure_record():
    familiar_context.clear_failure()
    yield
    familiar_context.clear_failure()


@pytest.mark.parametrize("collect,expected", [
    (_collect_raises, "collect_failed"),
    (_collect_none, "context_missing"),
    (_collect_incomplete, "context_incomplete"),
], ids=["raise", "returns-none", "missing-fields"])
def test_host_context_failure_blocks_generate(tmp_path, monkeypatch, collect, expected):
    """宿主模式下上下文读取失败：不扫描、不出报告、不写状态，返回明确 block 结果并记录原因。"""
    scan_calls = []

    def never_scan(**kwargs):
        scan_calls.append(kwargs)
        raise AssertionError("宿主隐私上下文不可用时不得扫描")

    monkeypatch.setattr(census_mod, "scan", never_scan)
    monkeypatch.setattr(familiar_context, "collect", collect)
    app = _host_app(tmp_path)

    result = rpc.generate(app)

    assert scan_calls == [], "宿主上下文失败时一次扫描都不该发生"
    assert result["ok"] is False
    assert result["business_status"] == "failed"
    assert result["reason"] == "privacy_blocked"
    assert result["note"] == rpc.PRIVACY_BLOCKED_NOTE == "暂时无法读取隐私设置，未生成年报。请稍后重试。"
    assert (result["artifact_id"], result["presentation_id"], result["embed_token"], result["preview"]) == (
        None, None, None, None)
    assert result["audit_checked"] == 0 and result["audit_complete"] is False
    assert not rpc.state_path(app).exists(), "block 结果不写状态"

    record = familiar_context.last_failure()
    assert record is not None, "失败原因要记在 familiar_context 模块"
    assert record["reason"].startswith(expected)


def test_host_context_failure_blocks_reangle_without_touching_state(tmp_path, monkeypatch):
    """换视角同样吃宿主隐私上下文：读取失败不重扫、不改写落盘报告。"""
    year = clock.now_local().year
    app = _host_app(tmp_path)
    rpc.save_state(app, {
        "year": year, "timezone": "Asia/Shanghai", "language": "zh", "meta": {},
        "census": {"schema": "pam.annual_report.census/1", "censused_with": census_mod.CENSUS_VERSION,
                   "year": year, "timezone": "Asia/Shanghai", "language": "zh", "empty": False,
                   "tokens": {"total": 1}, "sessions": {"total": 1}, "cost": {"usd": 0.0},
                   "projects": {"count": 0, "top": [],
                                "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1)}},
    })
    before = rpc.state_path(app).read_bytes()

    def never_scan(**kwargs):
        raise AssertionError("换视角不扫描，隐私失败时更不该扫描")

    monkeypatch.setattr(census_mod, "scan", never_scan)
    monkeypatch.setattr(familiar_context, "collect", _collect_raises)

    result = rpc.reangle(app)

    assert result["ok"] is False and result["reason"] == "privacy_blocked"
    assert result["note"] == rpc.PRIVACY_BLOCKED_NOTE
    assert result["artifact_id"] is None
    assert rpc.state_path(app).read_bytes() == before, "失败时落盘报告一个字节都不动"
    assert familiar_context.last_failure()["reason"].startswith("collect_failed")


@pytest.mark.parametrize("broken", ["sources", "blocked-dirs", "forgotten"])
def test_host_context_internal_guard_read_failure_blocks_generate(tmp_path, monkeypatch, broken):
    """真实 collect 的护栏字段读取失败（源开关 / 屏蔽目录 / 遗忘词）也不许软降级成空清单继续扫。"""
    scan_calls = []

    def never_scan(**kwargs):
        scan_calls.append(kwargs)
        raise AssertionError("宿主隐私策略读不出来时不得扫描")

    monkeypatch.setattr(census_mod, "scan", never_scan)
    app = _host_app(tmp_path)
    if broken == "sources":
        app.ingest = SimpleNamespace(on=lambda: True,
                                     sources=lambda: (_ for _ in ()).throw(OSError("ingest db locked")))
        app.db = SimpleNamespace(all=lambda *a, **k: [])
    elif broken == "blocked-dirs":
        app.ingest = SimpleNamespace(on=lambda: True, sources=lambda: [])
        app.db = SimpleNamespace(all=lambda *a, **k: [])
        (tmp_path / "data").mkdir(parents=True, exist_ok=True)
        (tmp_path / "data" / "blocked_folders.json").write_text("{not a list", encoding="utf-8")
    else:
        app.ingest = SimpleNamespace(on=lambda: True, sources=lambda: [])
        app.db = SimpleNamespace(one=lambda *a, **k: None, all=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("pam.db gone")))

    result = rpc.generate(app)

    assert scan_calls == []
    assert result["ok"] is False and result["reason"] == "privacy_blocked"
    assert result["note"] == rpc.PRIVACY_BLOCKED_NOTE
    expected = {"sources": "sources_unreadable", "blocked-dirs": "blocked_dirs_unreadable",
                "forgotten": "forgotten_unreadable"}[broken]
    assert familiar_context.last_failure()["reason"] == expected


def test_independent_cli_mode_without_host_still_scans(tmp_path, monkeypatch):
    """独立模式显式 ctx=None、无宿主：不经过宿主上下文入口，照常扫描。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))

    def forbidden(app):
        raise AssertionError("独立模式不该读取宿主隐私上下文")

    monkeypatch.setattr(familiar_context, "host_context", forbidden)
    monkeypatch.setattr(familiar_context, "collect", forbidden)
    assert rpc._familiar_ctx(None) is None, "app=None 明确表示无宿主独立模式"

    data = census_mod.scan(home=home, year=2026, tz="Asia/Shanghai", workers=1, ctx=None, cache=False)

    assert data["year"] == 2026
    assert data["empty"] is True
    assert data["sessions"]["total"] == 0


def test_host_scope_failure_blocks_usage_without_scanning(tmp_path, monkeypatch):
    """用量查询同样先读宿主隐私范围：读取失败不扫描，返回 ok:false 的用量回执。"""
    app = _host_app(tmp_path)
    called = []
    monkeypatch.setattr(familiar_context, "scan_scope", _collect_raises)
    monkeypatch.setattr(census_mod, "scan_usage", lambda ctx: called.append(ctx))

    result = rpc.usage(app)

    assert called == []
    assert result["ok"] is False and result["business_status"] == "failed"
    assert result["note"] == rpc.PRIVACY_BLOCKED_NOTE
    assert result["sessions"] == 0 and result["agents"] == []
    assert result["coverage"] == {"included": [], "no_records": [], "disabled": []}
    assert familiar_context.last_failure()["reason"] == "scan_scope_failed"


def test_census_rejects_incomplete_ctx_before_scanning(tmp_path, monkeypatch):
    """census 侧同样兜底：非 None 但缺关键字段的 ctx 不进入文件枚举。"""
    def never_iter_files(*args, **kwargs):
        raise AssertionError("ctx 缺关键字段时不应枚举文件")

    monkeypatch.setattr(census_mod, "iter_files", never_iter_files)
    with pytest.raises(PrivacyPolicyUnavailable) as err:
        census_mod.scan(home=tmp_path, year=2026, tz="Asia/Shanghai", workers=1,
                        ctx=SimpleNamespace(blocked_dirs=()), cache=False)
    assert err.value.reason.startswith("context_incomplete")


def test_missing_audit_module_is_marked_not_audited(monkeypatch):
    """审计模块缺位时显式标注未审计：checked=0 不冒充「已审计且 0 处泄漏」。"""
    real_module = rpc._module
    monkeypatch.setattr(rpc, "_module", lambda name: None if name == "privacy" else real_module(name))

    audit = rpc._audit({}, {}, semantic={}, themes={}, angles={}, html="")

    assert audit == {"checked": 0, "leaks": 0, "audited": False}
    payload = rpc._payload(art={}, census={"year": 2026, "language": "zh"},
                           narrative={}, angles={}, themes={}, labels=[], audit=audit,
                           llm="offline", timings={}, title="2026 年终总结", generated_at="", lang="zh")
    assert payload["audit_checked"] == 0 and payload["audit_leaks"] == 0
    assert payload["audit_complete"] is False
    assert payload["meta"]["audit"] == {"checked": 0, "leaks": 0, "audited": False}
    assert payload["meta"]["audit_complete"] is False
