# W4-T1 年终总结插件边界契约：模块注册、旧模块删除、核心通用层零硬编码、三类通用 hook 均已登记。
from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest

from pam.annual_report import plugin as annual_plugin
from pam.base import design
from pam.base.rpc_base import RpcError
from pam.chat import first_screen
from pam.entry.rpc import Rpc
from pam.jobs import delegated
from pam.modules import load_registry
from pam.works import artifacts

ROOT = Path(__file__).resolve().parents[2]
CORE_GENERIC = (
    "core/src/pam/chat/first_screen.py",
    "core/src/pam/chat/user_input.py",
    "core/src/pam/entry/chat_rpc.py",
    "core/src/pam/entry/runs_rpc.py",
    "core/src/pam/turn/turn_queue.py",
    "core/src/pam/turn/agent.py",
    "core/src/pam/turn/session_loop.py",
    "core/src/pam/initiative/proactive_exits.py",
    "core/src/pam/jobs/delegated.py",
    "core/src/pam/works/artifacts.py",
    "core/src/pam/tools/widget/__init__.py",
    "core/src/pam/tools/reply/__init__.py",
    "core/src/pam/entry/files_http.py",
    "core/src/pam/entry/gateway.py",
)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def test_proactive_module_is_deleted_and_units_registry_updated():
    assert not (ROOT / "core/src/pam/annual_report/proactive.py").exists()
    assert importlib.util.find_spec("pam.annual_report.proactive") is None
    units = tomllib.loads((ROOT / "core/UNITS.toml").read_text(encoding="utf-8"))
    mods = [m for u in units["unit"] for m in u["modules"]]
    assert "annual_report.plugin" in mods
    assert "annual_report.proactive" not in mods


def test_registry_owns_annual_report_as_first_class_plugin():
    specs = {s.id: s for s in load_registry()}
    spec = specs["annual_report"]
    assert spec.name_zh == "年度总结" and spec.name_en == "Year in Review"
    assert spec.group == "assistant" and spec.default is True and spec.hidden is False and spec.core is False
    assert spec.owns["rpc"] == ("annual_report.",)
    assert spec.owns["tools"] == ("annual_report",)
    assert set(spec.owns["prompts"]) == {"annual_report.narrative", "annual_report.semantic",
                                         "annual_report.themes", "annual_report.angles"}
    assert spec.owns["jobs"] == ()
    for key, values in spec.owns.items():
        for name in values:
            owners = [s.id for s in specs.values() if any(
                (n.startswith(name) if name.endswith(".") and key == "rpc" else
                 (n == name or n.startswith(name + ".")) if key == "tools" else n == name)
                for n in s.owns[key])]
            assert owners == ["annual_report"], (key, name, owners)


async def test_module_off_removes_rpc_tool_and_prompts_then_restores(app):
    app.modules.set("annual_report", True)
    assert app.modules.enabled("annual_report")
    assert app.tools.get("annual_report") is not None
    spec = app.modules.specs["annual_report"]
    assert all(app.modules.prompt_ok(next(u["path"] for u in design.registry()
                                           if u["id"] == pid).removesuffix(".md")) for pid in spec.owns["prompts"])
    app.modules.set("annual_report", False)
    assert not app.modules.enabled("annual_report")
    assert app.tools.get("annual_report") is None
    with pytest.raises(RpcError) as e:
        await rpc(app).call("annual_report.usage", {})
    assert e.value.code == "module_disabled"
    for pid in spec.owns["prompts"]:
        path = next(u["path"] for u in design.registry() if u["id"] == pid).removesuffix(".md")
        assert not app.modules.prompt_ok(path)
    app.modules.set("annual_report", True)
    assert app.modules.enabled("annual_report")
    assert app.tools.get("annual_report") is not None


def test_generic_core_files_have_zero_annual_report_hacks():
    banned = re.compile(r"annual_report|ANNUAL_REPORT|fs_annual|annual_report_trigger|annual_report_year|"
                        r"annual_report_message_id|annual_report_delivery|annual_view|shared_annual|NO_OPTIONS", re.I)
    bad = []
    for rel in CORE_GENERIC:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if banned.search(line):
                bad.append(f"{rel}:{i}:{line.strip()[:120]}")
    assert not bad, bad
    annual_tool_src = (ROOT / "core/src/pam/tools/annual_report/__init__.py").read_text(encoding="utf-8")
    assert "NO_OPTIONS =" not in annual_tool_src
    assert "from ..reply import DELIVERABLE_DELIVERED" in annual_tool_src


def test_plugin_registers_all_three_generic_hooks_and_boot_hook(app):
    provider = first_screen.direct_action_provider("annual_report")
    assert provider is not None and provider.owns_starter_id("fs_annual_abc")
    hooks = artifacts.delivery_owner_hooks("annual_report")
    assert hooks is not None and hooks.can_guest_view({"kind": "html"}, {"delivery_owner": "annual_report"})
    assert hooks.can_guest_view({"kind": "markdown"}, {"delivery_owner": "annual_report"}) is False
    assert delegated.supports_view("annual_report") and "annual_report" in delegated.registered_kinds()
    boot = annual_plugin.boot_hooks()
    assert [b["id"] for b in boot] == ["annual_report.pending"] and boot[0]["phase"] == "after_net"
    assert "annual_report.pending" in app.job_manager.boot_table.order("after_net")
    assert hasattr(artifacts.Artifacts, "shared_annual_html")
    assert hasattr(artifacts.Artifacts, "annual_view_url")


def test_plugin_register_is_idempotent(app):
    annual_plugin.register(app.tools, app)
    annual_plugin.register(app.tools, app)
    assert first_screen.direct_action_provider("annual_report") is not None
    assert artifacts.delivery_owner_hooks("annual_report") is not None
    assert [b["id"] for b in annual_plugin.boot_hooks()] == ["annual_report.pending"]


def test_reset_all_leaves_registries_empty_and_register_all_reassembles_hooks(app):
    from pam.entry import layer_wiring

    layer_wiring.reset_all()
    assert first_screen.direct_action_provider("annual_report") is None
    assert artifacts.delivery_owner_hooks("annual_report") is None
    assert not delegated.supports_view("annual_report")

    layer_wiring.register_all(app.tools, app)
    assert first_screen.direct_action_provider("annual_report") is not None
    assert artifacts.delivery_owner_hooks("annual_report") is not None
    assert delegated.supports_view("annual_report")
    assert "annual_report" in delegated.registered_kinds()
