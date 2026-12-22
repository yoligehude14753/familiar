# ModelSources 的免费算力视图和用户称呼由构造方传入（不向上 import free_compute / persona）；models.free_compute.* 由 free_compute 自己登记。
from __future__ import annotations

import pytest

from pam.model.model_sources import ModelSources
from pam.entry.rpc import Rpc


def build(app, free_view, call_name) -> ModelSources:
    return ModelSources(app, free_view=free_view, call_name=call_name)


def test_view_free_compute_comes_from_free_view(app):
    ms = build(app, lambda m: {"state": "on", "name": "x", "id": None, "in_order": False}, lambda: "")
    assert ms.view(refresh=False)["free_compute"]["state"] == "on"
    ms = build(app, lambda m: {"state": "off"}, lambda: "")
    assert "free_compute" not in ms.view(refresh=False)


def test_user_name_uses_call_name(app):
    assert build(app, lambda m: {"state": "off"}, lambda: "小明")._user_name() == "小明"
    assert build(app, lambda m: {"state": "off"}, lambda: "用户")._user_name() == ""
    assert build(app, lambda m: {"state": "off"}, lambda: "长" * 30)._user_name() == "长" * 20

    def boom() -> str:
        raise OSError("no USER.md")

    assert build(app, lambda m: {"state": "off"}, boom)._user_name() == ""


def test_ctor_requires_both_callables(app):
    with pytest.raises(TypeError):
        ModelSources(app)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ModelSources(app, free_view=lambda m: {"state": "off"})  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ModelSources(app, call_name=lambda: "")  # type: ignore[call-arg]


def test_free_compute_methods_still_registered(app):
    rpc = Rpc(app, background=lambda c: None)
    assert rpc._table.handler("models.free_compute.get") and rpc._table.handler("models.free_compute.use")
