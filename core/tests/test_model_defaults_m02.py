"""M02：ModelSources 敏感默认值治理回归（显式目标 / 平台不猜不标全量 / 来源健康隔离）。"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from pam.conf.config import PLATFORM
from pam.model.model_sources import ModelSources, _platform_identity


class _Health:
    def __init__(self):
        self.successes: list[list[str]] = []
        self.failures: list[tuple[str, str, object]] = []

    def success(self, keys, *, generation=""):
        self.successes.append(list(keys))

    def _maybe_generation(self):  # pragma: no cover - 只用于确认不会被调用
        raise AssertionError("must not touch generation")


class _LLM:
    def __init__(self):
        self.health = _Health()
        self._generation = "gen"

    def _maybe_generation(self):
        return self._generation

    def _apply_failure(self, prov, alias, err, *, has_alt=True):
        self.health.failures.append((prov.name, alias, err))


def _prov(name: str, models: set[str]):
    return SimpleNamespace(name=name, user=False, serves=lambda m, models=models: m in models)


def test_m02_security_defaults_are_required():
    def params(fn):
        return inspect.signature(fn).parameters

    assert params(_platform_identity)["model"].default is inspect.Parameter.empty
    assert params(ModelSources._cooler)["session_identity"].default is inspect.Parameter.empty
    assert params(ModelSources.resolve_test_target)["source_id"].default is inspect.Parameter.empty

    for name, kwonly in (
        ("_mark_source_healthy", ("model",)),
        ("_apply_test_health", ("prov", "alias", "target")),
        ("test", ("fixed_provider", "fixed_model", "source_id", "source_kind")),
    ):
        p = params(getattr(ModelSources, name))
        for key in kwonly:
            assert p[key].kind is inspect.Parameter.KEYWORD_ONLY
            assert p[key].default is inspect.Parameter.empty, f"{name}.{key}"


def test_mark_source_healthy_platform_without_model_does_not_mark_all_or_fallback():
    health = _LLM().health
    dummy = SimpleNamespace(
        app=SimpleNamespace(llm=SimpleNamespace(health=health, _maybe_generation=lambda: "gen", _generation="gen")),
        cfg=SimpleNamespace(providers=[_prov("pa", {"m1"}), _prov("pb", {"m2"})],
                            base_model_for=lambda _role: (_ for _ in ()).throw(AssertionError("chat fallback"))),
        sync=lambda **kw: None,
    )
    ModelSources._mark_source_healthy(dummy, PLATFORM, model=None)
    assert health.successes == []

    ModelSources._mark_source_healthy(dummy, PLATFORM, model="m1")
    assert health.successes == [["pa", "pa|m1"]]


def test_apply_test_health_platform_missing_target_does_not_guess_or_mark():
    llm = _LLM()
    dummy = SimpleNamespace(
        app=SimpleNamespace(llm=llm),
        _platform_target=lambda _target: (_ for _ in ()).throw(AssertionError("must not guess target")),
    )
    ModelSources._apply_test_health(dummy, PLATFORM, {"ok": True}, prov=None, alias=None, target=None)
    ModelSources._apply_test_health(dummy, PLATFORM, {"ok": False, "error_kind": "upstream"},
                                    prov=None, alias=None, target={"model": "m1"})
    assert llm.health.successes == [] and llm.health.failures == []


def test_apply_test_health_keeps_locked_provider_and_stale_is_ignored():
    llm = _LLM()
    dummy = SimpleNamespace(app=SimpleNamespace(llm=llm), _platform_target=lambda _t: None)
    prov = SimpleNamespace(name="first", base_url="http://a/v1")
    ModelSources._apply_test_health(dummy, PLATFORM, {"ok": False, "error": "down", "error_kind": "upstream"},
                                    prov=prov, alias="m1", target=None)
    assert [(n, a) for n, a, _ in llm.health.failures] == [("first", "m1")]
    assert llm.health.successes == []

    ModelSources._apply_test_health(dummy, "s1", {"ok": True, "stale": True},
                                    prov=SimpleNamespace(name="user:x#s1"), alias=None, target=None)
    assert llm.health.successes == []

    ModelSources._apply_test_health(dummy, "s1", {"ok": True},
                                    prov=SimpleNamespace(name="user:x#s1"), alias=None, target=None)
    assert llm.health.successes == [["user:x#s1", "user:x#s1|src:s1"]]
