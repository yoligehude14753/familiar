# 运行环境管理步 6：运行中心「占着的环境」栏（设计文档 §4.7、§5.3 C4，开关 runtime.ui，默认关）。
# runs.status 带这一栏，列浏览器窗口 / 后台命令 / 手机后台屏（朋友的云电脑第十步才有），状态、谁要的、占多少、限额没生效要直说；
# 「清理残留」只删没人用的临时目录 / 文件、从不动进程；用户可见的字不含禁用词（术语表第 11 条）。全是假进程表 / 临时目录。
# 跑：uv run pytest tests/test_runtime_ui.py
from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


from pam.jobs import run_center
from pam.browser import runtime as br
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.runtime import procinfo, ui
from pam.runtime.registry import proc_entry

ROOT = Path(__file__).resolve().parents[2]
NOW = time.time()


def reg(app, profile="browser", kind="window", ref="bt1", owner="self", **kw):
    return app.runtime_env.registry.register(profile, kind, kw.pop("procs", [proc_entry(1200, "xvfb", NOW - 100)]), owner=owner, ref=ref, **kw)


def fake_procs(monkeypatch, *pids):
    """假进程表：登记里写死的 pid（如 1200）在真机上不一定存在，usage 采样会得 0；测试自己给一张表，不依赖宿主机。"""
    monkeypatch.setattr(procinfo, "snapshot", lambda *a, **k: [procinfo.Row(pid=p, ppid=1, start=NOW - 100, command="xvfb") for p in pids] or [procinfo.Row(1, 0, NOW - 1000, "init")])
    monkeypatch.setattr(procinfo, "rss_map", lambda *a, **k: {p: 2048 for p in pids})


def fake_runs(monkeypatch, rows):
    monkeypatch.setattr(run_center, "delegated_rows", lambda app: rows)


def run_row(kind, key, title, tier="delegated", **kw):
    return {"kind": kind, "key": key, "title": title, "tier": tier, "state": "running", "started_at": int(NOW * 1000), **kw}


# ---------- 总览里的栏 ----------
# ---------- 行 ----------
def test_rows_window_command_phone(app, monkeypatch):
    fake_procs(monkeypatch, 1200)
    fake_runs(monkeypatch, [run_row("browser", "bt1", "看购物车"), run_row("command", "p1", "npm run build", tier="scheduled"),
                            run_row("phone", "ph1", "订车票", tier="user", state="running")])
    w = reg(app)
    c = reg(app, "cmd", "exec", ref="p1")
    out = {r["kind"]: r for r in ui.rows(app, app.runtime_env)}
    assert set(out) == {"browser_window", "bg_command", "phone_screen"}
    assert out["browser_window"]["rt_id"] == w and out["browser_window"]["title"] == "看购物车" and out["browser_window"]["by"] == "you"
    assert out["browser_window"]["state"] == "using" and out["browser_window"]["usage"]["procs"] == 1
    assert out["bg_command"]["rt_id"] == c and out["bg_command"]["by"] == "schedule" and out["bg_command"]["run"] == {"kind": "command", "key": "p1"}
    assert out["phone_screen"]["rt_id"] is None and out["phone_screen"]["by"] == "you" and out["phone_screen"]["stoppable"] is True
    assert "friend_pc" in ui.ALL_KINDS  # 朋友的云电脑：名字留好，第十步才有行


def test_status_carries_envs_when_ui_on(app, monkeypatch, tmp_path):
    # 残留扫描默认看真实的 tmp 根和 /tmp/.X11-unix、用量采样看真实进程表：宿主机上有旧残留就会让 count 不是 0。全指向空目录 + 假进程表。
    fake_procs(monkeypatch, 1200)
    real = ui.residue
    monkeypatch.setattr(ui, "residue", lambda env, *a, **k: real(env, *a, **{"tmp": tmp_path / "tmp", "x11_dir": tmp_path / "x11", **k}))
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": []}), raising=False)
    fake_runs(monkeypatch, [])
    reg(app)
    st = run_center.status(app)["envs"]
    assert [r["kind"] for r in st["rows"]] == ["browser_window"] and st["residue"] == {"count": 0, "kinds": []} and st["registry"] is True


def test_paused_and_closing_states_and_previous_boot_not_listed(app, monkeypatch):
    fake_runs(monkeypatch, [])
    a, b, old = reg(app, ref="a"), reg(app, ref="b"), reg(app, ref="c")
    app.runtime_env.registry.set_state(a, "paused", reason="disk_readonly")
    app.runtime_env.registry.set_state(b, "stopping")
    app.runtime_env.registry._recs[old]["boot_id"] = "older"
    rows = {r["ref"]: r for r in ui.rows(app, app.runtime_env)}
    assert rows["a"]["state"] == "paused" and rows["a"]["reason"] == "disk_readonly" and rows["b"]["state"] == "closing" and "c" not in rows


def test_limit_not_effective_is_said_out_loud(app, monkeypatch):
    fake_runs(monkeypatch, [])
    eff = {"mode": "systemd-scope", "keys": {"cpu_quota": {"declared": "200%", "effective": None, "ok": False, "why": "这台机器没开放 CPU 限额"},
                                             "memory_max": {"declared": "2G", "effective": "2G", "ok": True, "why": None}}}
    reg(app, limits={"cpu_quota": "200%"}, effective=eff)
    (r,) = ui.rows(app, app.runtime_env)
    assert r["limits"] == {"ok": False, "why": ["这台机器没开放 CPU 限额"]}


def test_restart_leftover_window_is_marked_reclaimed_not_in_use(app, monkeypatch):
    """C4：重启后列回来的窗口进程早没了，只剩记录——栏里不能写「在用」。"""
    fake_runs(monkeypatch, [])
    e = SimpleNamespace(lost=True, runtime=None, dismissed=False, task=SimpleNamespace(title="上次的窗口", created_at=NOW - 3600))
    app._browser_manager = SimpleNamespace(entries={"bt-old": e})
    (r,) = ui.rows(app, app.runtime_env)
    assert r["state"] == "reclaimed" and r["stoppable"] is False and r["run"] is None and r["title"] == "上次的窗口"
    e.dismissed = True  # 用户从列表移除了就不再列
    assert ui.rows(app, app.runtime_env) == []


# ---------- 清理残留：只在用户点了才清，只清临时目录 / 文件，不动进程 ----------
def _rows(*r):
    return list(r) or [procinfo.Row(1, 0, NOW - 99999, "/sbin/init")]


def _make(path: Path, age: int, dir_=False) -> str:
    path.mkdir() if dir_ else path.write_text("x")
    os.utime(path, (NOW - age, NOW - age))
    return str(path)


def test_clean_residue_removes_only_old_unused_temp_things(app, tmp_path):
    x11 = tmp_path / "x11"
    x11.mkdir()
    old, fresh, used, regd = (_make(tmp_path / f"playwright_chromiumdev_profile-{n}", a, True) for n, a in (("old", 5000), ("new", 5), ("used", 5000), ("reg", 5000)))
    pw = _make(tmp_path / "pam-vncpw-aaa", 5000)
    sock = _make(x11 / f"X{br.display_base() + 4}", 5000)
    reg(app, handles={"profile_dirs": [regd]})
    rows = _rows(procinfo.Row(1200, 1, NOW - 100, "Xvfb :1"), procinfo.Row(1201, 1, NOW - 100, f"chrome --user-data-dir={used}"))
    rep = ui.clean_residue(app.runtime_env, None, rows, tmp=tmp_path, x11_dir=x11, now=NOW)
    assert set(rep["removed"]) == {old, pw, sock} and rep["errors"] == []
    assert all(os.path.exists(p) for p in (fresh, used, regd))  # 新的、有进程在用的、登记里的，都不动
    assert not any(os.path.exists(p) for p in (old, pw, sock))
    audit = app.runtime_env.registry.audit_path().read_text()
    assert "residue_cleaned" in audit


def test_clean_residue_only_the_asked_paths_and_only_ones_just_found(app, tmp_path):
    a, b = (_make(tmp_path / f"playwright_chromiumdev_profile-{n}", 5000, True) for n in "ab")
    outside = _make(tmp_path / "not-a-residue.txt", 5000)
    rep = ui.clean_residue(app.runtime_env, [a, outside, "/etc/passwd"], _rows(), tmp=tmp_path, x11_dir=tmp_path / "none", now=NOW)
    assert rep["removed"] == [a] and b in rep["skipped"]
    assert os.path.exists(b) and os.path.exists(outside) and os.path.exists("/etc/passwd")  # 调用方给的路径不算数，必须是这次重新查到的


def test_clean_residue_never_touches_processes_and_needs_a_process_table(app, tmp_path, monkeypatch):
    d = _make(tmp_path / "playwright_chromiumdev_profile-x", 5000, True)
    killed = []
    monkeypatch.setattr("pam.runtime.shutdown.kill_tree", lambda pids: killed.append(pids))
    monkeypatch.setattr("pam.runtime.reconcile.default_killer", lambda *a, **k: killed.append(a))
    rows = _rows(procinfo.Row(77, 1, NOW - 99999, "orphan-looking-process --headless"))  # 看起来像孤儿的进程：只会被列出，不会被清
    assert ui.clean_residue(app.runtime_env, None, rows, tmp=tmp_path, x11_dir=tmp_path / "none", now=NOW)["removed"] == [d]
    assert killed == []
    d2 = _make(tmp_path / "playwright_chromiumdev_profile-y", 5000, True)
    assert ui.clean_residue(app.runtime_env, None, [], tmp=tmp_path, x11_dir=tmp_path / "none", now=NOW) == {"removed": [], "skipped": [], "errors": []}  # 没进程表：判不了谁在用，不删
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: [])
    assert os.path.exists(d2)


async def test_rpc_clean_residue_validates_and_runs(app, tmp_path, monkeypatch):
    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError):
        await rpc.call("runtime.clean_residue", {"paths": "nope"})
    monkeypatch.setattr(ui, "clean_residue", lambda env, ids=None, **k: {"removed": ["/x"], "skipped": [], "errors": []})
    assert await rpc.call("runtime.clean_residue", {"paths": ["/x"]}) == {"enabled": True, "removed": ["/x"], "skipped": [], "errors": []}


# ---------- 用户可见的字（术语表第 11 条）----------
BANNED = ("沙箱", "租约", "登记", "运行环境", "容器", "sandbox", "lease", "registry", "container")
TS_STRING = r'''(?:'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")'''


def _tr_strings(text: str) -> set[str]:
    return {ast.literal_eval(s) for s in re.findall(rf"\btr\(\s*({TS_STRING})", text)}


def _check_column_copy(keys: set[str], en: str) -> None:
    # 共用词条（如「停止」）分散在字典各处，按调用的 key 找对应译文。
    wanted = "|".join(map(re.escape, keys))
    entries = re.findall(rf'''^\s*(['"])({wanted})\1\s*:\s*({TS_STRING})''', en, re.M)
    translations = {key: ast.literal_eval(value) for _, key, value in entries}
    for key in keys:
        assert translations.get(key, "").strip(), f"en.ts 缺英文：{key}"
        for text in (key.split("@@")[0], translations[key]):
            assert not [w for w in BANNED if w in text.lower()], (key, text)


def test_column_copy_has_no_banned_words_and_four_names_are_fixed():
    web = ROOT / "web" / "src"
    strings = _tr_strings((web / "lib/runtimeEnv.ts").read_text(encoding="utf-8"))
    assert {"浏览器窗口", "后台命令", "手机后台屏", "朋友的云电脑"} <= strings
    panel = (web / "components/BackgroundPanel.tsx").read_text(encoding="utf-8")
    section = re.search(r'''<section\b[^>]*aria-labelledby=["']bg-env["'][^>]*>(.*?)</section>''', panel, re.S)
    assert section
    labels = _tr_strings(section[1])
    assert "占着的环境" in labels
    _check_column_copy(strings | labels, (web / "i18n/en.ts").read_text(encoding="utf-8"))


def test_column_copy_ignores_unrelated_entries():
    _check_column_copy({"停止", "朋友的云电脑"}, """
        '停止': 'Stop',
        '另一栏的沙箱': 'Sandbox',
        '朋友的云电脑': "Friend's cloud PC",
        '容器': 'Container',
    """)


@pytest.mark.parametrize(("key", "entry", "error"), [
    ("停止", "'停止': 'Stop the Sandbox',", "Sandbox"),
    ("沙箱", "'沙箱': 'Window',", "沙箱"),
    ("停止", "'其他': '停止',", "缺英文"),  # 只在别人的译文中出现不算有翻译
])
def test_column_copy_rejects_banned_or_missing_translation(key, entry, error):
    with pytest.raises(AssertionError, match=error):
        _check_column_copy({key}, entry)


# ---------- 残留扫的是 TMPDIR（Playwright / mkstemp 写的地方），不是写死的 /tmp ----------
def test_residue_scans_tmpdir_not_hardcoded_tmp(app, tmp_path, monkeypatch):
    """回归：扫描曾写死 /tmp，别的进程留在 /tmp 的目录会混进来（daheng 上 status 用例红），而 TMPDIR 指到别处时又扫不到自己这边留下的。"""
    mine = tmp_path / "mytmp"
    mine.mkdir()
    old = _make(mine / "playwright_chromiumdev_profile-old", 5000, True)
    monkeypatch.setenv("TMPDIR", str(mine))
    rows = _rows()
    assert [x["path"] for x in ui.residue(app.runtime_env, rows, now=NOW, x11_dir=tmp_path / "none")] == [old]
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("TMPDIR", str(empty))
    assert ui.residue(app.runtime_env, rows, now=NOW, x11_dir=tmp_path / "none") == []
    monkeypatch.delenv("TMPDIR")
    from pam.runtime import reconcile
    assert reconcile.tmp_root() == Path("/tmp")

