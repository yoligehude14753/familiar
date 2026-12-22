from __future__ import annotations

import pytest

from faithful import faithful


class Real:
    def take(self, text, *, via, ref=None):
        return (text, via, ref)


def real_fn(a, b=1):
    return a, b


def test_wrapper_rejects_unknown_and_missing_arguments():
    fake = faithful(lambda *a, **kw: "ok", real_fn)
    assert fake(1, b=2) == "ok"
    with pytest.raises(TypeError, match="替身签名与真实函数不符"):
        fake(1, steer=False)
    with pytest.raises(TypeError):
        fake()
    with pytest.raises(TypeError):
        fake(1, 2, 3)


async def test_wrapper_keeps_coroutine():
    async def fake(*a, **kw):
        return "ok"

    wrapped = faithful(fake, real_fn)
    assert await wrapped(1) == "ok"
    with pytest.raises(TypeError):
        await wrapped(1, nope=1)


def test_monkeypatch_setattr_is_checked_on_module_and_string_target(monkeypatch):
    import sys

    mod = sys.modules[__name__]
    monkeypatch.setattr(mod, "real_fn", lambda *a, **kw: "x")
    with pytest.raises(TypeError):
        mod.real_fn(1, drift=True)
    monkeypatch.setattr(f"{__name__}.real_fn", lambda *a, **kw: "y")
    with pytest.raises(TypeError):
        mod.real_fn(1, drift=True)
    assert mod.real_fn(1, b=3) == "y"


def test_monkeypatch_setattr_on_class_and_instance(monkeypatch):
    monkeypatch.setattr(Real, "take", lambda self, *a, **kw: "cls")
    r = Real()
    assert r.take("t", via="v") == "cls"
    with pytest.raises(TypeError):
        r.take("t", via="v", steer=False)
    monkeypatch.undo()
    inst = Real()
    monkeypatch.setattr(inst, "take", lambda *a, **kw: "inst")
    with pytest.raises(TypeError):
        inst.take("t")
