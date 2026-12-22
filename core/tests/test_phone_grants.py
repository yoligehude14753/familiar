# 升级保持授权校验脚本 ops/phone_grants.py：解析、对比、补救计划、拒碰日常包、安装流程（假 adb，不碰真机）。
import importlib.util
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

PHONE_GRANTS = Path(__file__).resolve().parents[2] / "ops" / "phone_grants.py"
# ops/phone_grants.py 是升级保持授权的运维脚本，不进开源仓；本文件全部用例都在验它，缺席即整模块跳过。
if not PHONE_GRANTS.is_file():
    pytest.skip("ops 私有授权校验脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)

SPEC = importlib.util.spec_from_file_location("phone_grants", PHONE_GRANTS)
pg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pg)

GOV = pg.GOV_PKG
L = f"{GOV}/{pg.LISTENER}"


def snap(**kw):
    base = {"signature": "aa", "granted": ["android.permission.POST_NOTIFICATIONS"], "appops": {"SYSTEM_ALERT_WINDOW": "allow"},
            "listener_enabled": True, "a11y_enabled": True, "battery_whitelist": True,
            "prefs": ["pam_secure.xml"], "paired": True, "adb_key": True}
    base.update(kw)
    return base


def test_parse_list_has_handles_both_component_forms_and_other_pkg():
    assert pg.parse_list_has(f"x/y:{L}", L)
    assert not pg.parse_list_has("dev.yoli.pam/" + pg.LISTENER, L)  # 日常包不算治理版
    assert not pg.parse_list_has("null", L) and not pg.parse_list_has(None, L)


def test_diff_no_loss():
    assert pg.diff(snap(), snap()) == []


def test_diff_only_reports_what_was_there_before():
    # 装前就没开悬浮窗：装后没有也不算丢（不替用户新开）
    assert pg.diff(snap(appops={"SYSTEM_ALERT_WINDOW": "default"}), snap(appops={"SYSTEM_ALERT_WINDOW": "default"})) == []


def test_diff_each_item_and_fix_mapping():
    lost = pg.diff(snap(), snap(listener_enabled=False, a11y_enabled=False, battery_whitelist=False, granted=[],
                                appops={"SYSTEM_ALERT_WINDOW": "default"}, prefs=[], paired=False, adb_key=False, signature="bb"))
    items = {i["item"]: i["fix"] for i in lost}
    assert items["notification_listener"] == "allow_listener" and items["accessibility"] == "a11y"
    assert items["battery_whitelist"] == "battery" and items["perm:android.permission.POST_NOTIFICATIONS"].startswith("grant:")
    assert items["appop:SYSTEM_ALERT_WINDOW"] == "appop:SYSTEM_ALERT_WINDOW:allow"
    # 钥匙、配对标记、私有状态、签名只能报告
    for k in ("adb_key", "helper_paired_flag", "prefs:pam_secure.xml", "signature"):
        assert items[k] is None
    cmds = pg.repair_commands(GOV, lost)
    assert ["cmd", "notification", "allow_listener", L] in cmds
    assert ["pm", "grant", GOV, "android.permission.POST_NOTIFICATIONS"] in cmds
    assert ["dumpsys", "deviceidle", "whitelist", "+" + GOV] in cmds
    assert all(GOV in " ".join(c) or c[0] == "@a11y" for c in cmds)  # 只动治理版


def test_a11y_new_value_appends_without_touching_others():
    v = pg.a11y_new_value("dev.yoli.pam/x.Svc", GOV)
    assert v.split(":") == ["dev.yoli.pam/x.Svc", f"{GOV}/{pg.A11Y}"]
    assert pg.a11y_new_value(v, GOV) == v and pg.a11y_new_value("null", GOV) == f"{GOV}/{pg.A11Y}"


def test_guard_refuses_daily_package():
    with pytest.raises(SystemExit):
        pg.guard_pkg(pg.DAILY_PKG, False)
    pg.guard_pkg(GOV, False)
    pg.guard_pkg(pg.DAILY_PKG, True)


def test_parsers():
    out = "  android.permission.INTERNET: granted=true\n  android.permission.X: granted=false\n    versionCode=7 minSdk=29"
    assert pg.parse_granted(out) == ["android.permission.INTERNET"] and pg.parse_version(out) == "7"
    assert pg.parse_appops("Uid mode: A: allow\nSYSTEM_ALERT_WINDOW: allow; time=+1s\nCAMERA: ignore") == {"SYSTEM_ALERT_WINDOW": "allow", "CAMERA": "ignore"}


class FakePhone(pg.Phone):
    """装后丢监听与悬浮窗；补救命令执行后恢复"""
    def __init__(self):
        super().__init__("S", GOV)
        self.installed = False
        self.state = snap()
        self.log = []

    def run(self, *a, timeout=30):
        if a[:2] == ("install", "-r"):
            self.installed = True
            self.state = snap(listener_enabled=False, appops={"SYSTEM_ALERT_WINDOW": "default"})
            return "Success"
        return "device" if a[0] == "get-state" else ""

    def sh(self, line, timeout=30):
        self.log.append(line)
        if "allow_listener" in line:
            self.state["listener_enabled"] = True
        if "appops set" in line:
            self.state["appops"]["SYSTEM_ALERT_WINDOW"] = "allow"
        return ""

    def sh_rc(self, line, timeout=30):
        """亮屏现在按退出码判成败（ops/phone_grants.py 的 wake 走 sh_rc，超时/rc≠0 都算失败）：
        替身照样成功（rc=0），输出仍由上面的 sh 决定。只补替身契约，不动任何断言。"""
        return 0, self.sh(line, timeout=timeout)

    def snapshot(self):
        return dict(self.state)


def test_install_flow_restores_lost_items(monkeypatch, tmp_path):
    ph = FakePhone()
    monkeypatch.setattr(pg, "Phone", lambda s, p: ph)
    monkeypatch.setattr(pg.time, "sleep", lambda s: None)
    a = pg.argparse.Namespace(serial="S", pkg=GOV, apk="x.apk", wait=5, no_repair=False, report=str(tmp_path / "r.json"))
    assert pg.cmd_install(a) == 0
    rep = json.loads((tmp_path / "r.json").read_text())
    assert {i["item"] for i in rep["lost_first"]} == {"notification_listener", "appop:SYSTEM_ALERT_WINDOW"} and rep["lost_final"] == []


def test_install_reports_unrecoverable(monkeypatch, tmp_path):
    ph = FakePhone()
    ph.sh = lambda line, timeout=30: ""  # 补救无效
    monkeypatch.setattr(pg, "Phone", lambda s, p: ph)
    monkeypatch.setattr(pg.time, "sleep", lambda s: None)
    a = pg.argparse.Namespace(serial="S", pkg=GOV, apk="x.apk", wait=5, no_repair=False, report=str(tmp_path / "r.json"))
    assert pg.cmd_install(a) == 1


def test_plan_grants_splits_todo_unsupported_already():
    cat = [{"op": "SYSTEM_ALERT_WINDOW", "mode": "allow", "why": ""}, {"op": "10021", "mode": "allow", "why": ""},
           {"op": "RUN_IN_BACKGROUND", "mode": "allow", "why": ""}]
    todo, unsup = pg.plan_grants({"SYSTEM_ALERT_WINDOW": "default", "RUN_IN_BACKGROUND": "allow"}, cat)
    assert [t["op"] for t in todo] == ["SYSTEM_ALERT_WINDOW"] and todo[0]["prev"] == "default"
    assert [u["op"] for u in unsup] == ["10021"]  # ROM 没列出的不硬写
    assert any(c["op"] == "10021" for c in pg.GRANT_CATALOG)


class OpsPhone(pg.Phone):
    def __init__(self, ops, writable=True):
        super().__init__("S", GOV)
        self.ops, self.writable, self.cmds = dict(ops), writable, []

    def sh(self, line, timeout=30):
        self.cmds.append(line)
        if line.startswith("appops get"):
            return "\n".join(f"{k}: {v}" for k, v in self.ops.items())
        if line.startswith("appops set") and self.writable:
            _, _, pkg, op, mode = line.split()
            assert pkg == GOV
            self.ops[op] = mode
        return ""


def test_grant_writes_ledger_and_revoke_restores(monkeypatch, tmp_path):
    monkeypatch.setattr(pg, "LEDGER", str(tmp_path / "l.jsonl"))
    ph = OpsPhone({"SYSTEM_ALERT_WINDOW": "default", "10021": "ignore", "RUN_IN_BACKGROUND": "allow"})
    r = ph.grant_catalog()
    assert {g["op"] for g in r["granted"]} == {"10021"} and not r["failed"] and r["report_only"] == {"SYSTEM_ALERT_WINDOW": "default"}
    assert ph.ops["10021"] == "allow" and "RUN_IN_BACKGROUND" in r["already"] and "START_FOREGROUND" in r["unsupported"]
    assert len(pg.ledger_read(GOV)) == 1
    ph.revoke_from_ledger()
    assert ph.ops["10021"] == "ignore"
    assert all(GOV in c for c in ph.cmds if c.startswith("appops set"))  # 只动治理版


def test_grant_reports_rom_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(pg, "LEDGER", str(tmp_path / "l.jsonl"))
    r = OpsPhone({"10021": "ignore"}, writable=False).grant_catalog()
    assert [f["op"] for f in r["failed"]] == ["10021"] and not r["granted"]


def test_manual_only_list_documents_reason_and_step():
    assert pg.MANUAL_ONLY and all(m["why"] and m["step"] for m in pg.MANUAL_ONLY)


def test_miui_op_names_are_parsed():
    assert pg.parse_appops("MIUIOP(10021): allow\nMIUIOP(10008): ignore; time=+1s\nRUN_ANY_IN_BACKGROUND: allow") == {"10021": "allow", "10008": "ignore", "RUN_ANY_IN_BACKGROUND": "allow"}


def test_catalog_does_not_contain_permission_the_manifest_never_declares():
    # 真机实测：未声明的权限 appops/pm grant 被静默忽略（SYSTEM_ALERT_WINDOW 读回仍 default）
    manifest = ET.parse(Path(__file__).resolve().parents[2] / "android/app/src/main/AndroidManifest.xml")
    declared = {node.attrib["{http://schemas.android.com/apk/res/android}name"] for node in manifest.findall("uses-permission")}
    # MIUI 后台弹出与 Android 后台运行 appops 没有对应的 manifest 权限。
    permissions = {"10021": None, "RUN_IN_BACKGROUND": None, "RUN_ANY_IN_BACKGROUND": None,
                   "START_FOREGROUND": "android.permission.FOREGROUND_SERVICE",
                   "SYSTEM_ALERT_WINDOW": "android.permission.SYSTEM_ALERT_WINDOW"}
    assert pg.GRANT_CATALOG
    for c in pg.GRANT_CATALOG:
        assert c["op"] in permissions, f"新 appop 需要登记 manifest 权限映射：{c['op']}"
        permission = permissions[c["op"]]
        assert permission is None or permission in declared, c["op"]
