from __future__ import annotations

import functools
import inspect
from unittest import mock

import pytest
from _pytest.monkeypatch import derive_importpath

_MARK = "__faithful_real__"
_UNSET = object()


def faithful(fake, real):
    """替身按真函数的签名校验每次调用：参数个数、名字、必填项对不上就抛 TypeError，再交给替身；替身吞 **kw 也不会放过过期参数。"""
    if getattr(fake, _MARK, None) is not None or not callable(fake):
        return fake
    try:
        sig = inspect.signature(real)
    except (TypeError, ValueError):
        return fake
    where = f"{getattr(real, '__qualname__', real)} ← {getattr(fake, '__qualname__', fake)}"

    def check(args, kw):
        try:
            sig.bind(*args, **kw)
        except TypeError as e:
            raise TypeError(f"替身签名与真实函数不符：{where}：{e}") from None

    if inspect.iscoroutinefunction(fake):
        @functools.wraps(fake)
        async def wrapper(*a, **kw):
            check(a, kw)
            return await fake(*a, **kw)
    else:
        @functools.wraps(fake)
        def wrapper(*a, **kw):
            check(a, kw)
            return fake(*a, **kw)
    setattr(wrapper, _MARK, real)
    return wrapper


def _real_of(target, name):
    try:
        raw = inspect.getattr_static(target, name)
    except AttributeError:
        return None
    if (prev := getattr(raw, _MARK, None)) is not None:
        return prev
    if isinstance(raw, (classmethod, staticmethod)) or isinstance(raw, mock.NonCallableMock) or not callable(raw):
        return None
    if inspect.isclass(target) and inspect.isfunction(raw):
        return raw
    try:
        return getattr(target, name)
    except Exception:
        return None


def install() -> None:
    orig = pytest.MonkeyPatch.setattr
    if getattr(orig, _MARK, False):
        return

    def setattr_(self, target, name=_UNSET, value=_UNSET, raising=True):
        if value is _UNSET:
            if not isinstance(target, str):
                return orig(self, target, name, value, raising)
            value = name
            name, target = derive_importpath(target, raising)
        elif name is _UNSET:
            return orig(self, target, name, value, raising)
        if inspect.isfunction(value) and not hasattr(value, _MARK):
            real = _real_of(target, name)
            if real is not None:
                value = faithful(value, real)
        return orig(self, target, name, value, raising)

    setattr(setattr_, _MARK, True)
    pytest.MonkeyPatch.setattr = setattr_
