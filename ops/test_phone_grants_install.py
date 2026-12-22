"""BUG-19：``ops/phone_grants.py`` 的 ``cmd_install`` 覆盖安装前后亮屏（KEYCODE_WAKEUP）单测。

只 mock 掉 ``Phone`` 的 adb 执行层（``Phone.sh`` / ``Phone.sh_rc`` / ``Phone.run`` / ``Phone.run_rc``，
即 ``adb shell`` / ``adb`` 本身），用例里一条真 adb 都不跑、不连真机；包名 / 序列号 / APK 路径都是占位符。
最后两条用例反过来只替 ``subprocess.run``、留真 ``Phone``：它们的被测对象正是 ``run_rc`` 对超时与 rc 的判定。

文件名带 ``_install`` 后缀是为了和 ``core/tests/test_phone_grants.py`` 分开：两个目录都不是包，
同名测试文件在同一个 pytest 会话里收集两者会因模块名冲突直接 collection error。

跑法（仓库根目录）：
    PYTHONPATH=core/src python -m pytest -q ops/test_phone_grants_install.py
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from unittest import mock

import pytest

# ops/ 不是包：和 core/tests/test_phone_grants.py 一样按文件路径加载被测脚本
SPEC = importlib.util.spec_from_file_location("phone_grants", Path(__file__).resolve().parents[1] / "ops" / "phone_grants.py")
pg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pg)

GOV = pg.GOV_PKG
APK = "PLACEHOLDER_DIR/app-gov.apk"  # 占位符：不指向任何真实包
SERIAL = "SERIAL_PLACEHOLDER"
WAKE = "KEYCODE_WAKEUP"


class Adb:
    """假的 adb 执行层：只记调用顺序与返回值，不跑真命令。

    ``sh`` / ``sh_rc`` / ``run`` / ``run_rc`` 挂在同一张 ``mgr`` 上，所以 ``mgr.mock_calls`` 是它们混在一起的
    **有序**调用表，按下标就能断言「亮屏在 install -r 之前 / 之后」。亮屏走 ``sh_rc``（成败要看退出码），
    其余快照 / 安装走 ``sh`` / ``run``。
    """

    def __init__(self, wakeup_out: str = "", install_out: str = "Success", lockscreen_out: str = "",
                 wakeup_rc: int = 0):
        self.wakeup_out, self.install_out, self.lockscreen_out = wakeup_out, install_out, lockscreen_out
        self.wakeup_rc = wakeup_rc
        self.mgr = mock.MagicMock()
        self.mgr.sh.side_effect = self._sh
        self.mgr.run.side_effect = self._run
        self.mgr.sh_rc.side_effect = self._sh_rc
        self.mgr.run_rc.side_effect = self._run_rc

    def _sh(self, line: str, timeout: int = 30) -> str:
        if WAKE in line:
            return self.wakeup_out
        if "dumpsys window" in line:
            return self.lockscreen_out
        return ""  # 其余 dumpsys/appops/settings 一律空：快照解析成空集合，与本用例无关

    def _sh_rc(self, line: str, timeout: int = 30) -> tuple[int, str]:
        if WAKE in line:
            return self.wakeup_rc, self.wakeup_out
        return 0, self._sh(line, timeout=timeout)

    def _run(self, *args: str, timeout: int = 30) -> str:
        if args[:2] == ("install", "-r"):
            return self.install_out
        return "device" if args[:1] == ("get-state",) else ""

    def _run_rc(self, *args: str, timeout: int = 30) -> tuple[int, str]:
        return 0, self._run(*args, timeout=timeout)

    # ---- 断言辅助 ----
    def idx(self, name: str, pred) -> list[int]:
        return [i for i, c in enumerate(self.mgr.mock_calls) if c[0] == name and pred(c[1])]

    def wake_idx(self) -> list[int]:
        return self.idx("sh_rc", lambda args: WAKE in args[0])

    def install_idx(self) -> list[int]:
        return self.idx("run", lambda args: args[:2] == ("install", "-r"))

    def snapshot_after(self, install_i: int) -> list[int]:
        """安装之后第一次「复检」快照（dumpsys package 是 Phone.snapshot() 的第一条命令）。"""
        return [i for i, c in enumerate(self.mgr.mock_calls)
                if c[0] == "sh" and c[1][0].startswith("dumpsys package") and i > install_i]

    def sh_lines(self) -> list[str]:
        return [c[1][0] for c in self.mgr.mock_calls if c[0] in ("sh", "sh_rc")]


@pytest.fixture
def adb(monkeypatch, tmp_path):
    """装好假 adb 执行层，返回构造器；每个用例一份，pytest 收尾自动还原。"""

    def make(**kw) -> Adb:
        a = Adb(**kw)
        monkeypatch.setattr(pg.Phone, "sh", a.mgr.sh)
        monkeypatch.setattr(pg.Phone, "sh_rc", a.mgr.sh_rc)
        monkeypatch.setattr(pg.Phone, "run", a.mgr.run)
        monkeypatch.setattr(pg.Phone, "run_rc", a.mgr.run_rc)
        monkeypatch.setattr(pg.Phone, "wait_online", lambda self, *x, **k: True)  # 不真等设备上线
        monkeypatch.setattr(pg.time, "sleep", lambda s: None)  # 不睡那 8s / 5s
        monkeypatch.setattr(pg, "LEDGER", str(tmp_path / "ledger.jsonl"))  # 不写用户家目录的账本
        a.report = tmp_path / "report.json"
        return a

    return make


def args_of(a: Adb, **kw):
    base = {"serial": SERIAL, "pkg": GOV, "apk": APK, "wait": 5, "no_repair": False, "report": str(a.report)}
    base.update(kw)
    return pg.argparse.Namespace(**base)


def test_wakeup_runs_before_install(adb):
    """亮屏必须在 adb install -r 之前发（否则熄屏下的装机确认框会被拦掉）。"""
    a = adb()
    assert pg.cmd_install(args_of(a)) == 0
    wake, install = a.wake_idx(), a.install_idx()
    assert install, "install -r 必须被调用"
    assert wake, "install 之前必须有 KEYCODE_WAKEUP"
    assert wake[0] < install[0]


def test_wakeup_runs_after_install_before_repair_and_recheck(adb):
    """安装完成后、授权补救/复检之前再亮一次：最后一次 wakeup 在 install 之后、装后快照之前。"""
    a = adb()
    assert pg.cmd_install(args_of(a)) == 0
    wake, install = a.wake_idx(), a.install_idx()
    assert len(wake) >= 2
    assert wake[-1] > install[-1]
    recheck = a.snapshot_after(install[-1])
    assert recheck, "安装后必须复检（Phone.snapshot）"
    assert wake[-1] < recheck[0]


def test_wakeup_command_is_wakeup_only(adb):
    """只发 KEYCODE_WAKEUP：不带解锁、不甩手势、不输密码、不 dismiss keyguard（幂等且不碰锁屏）。"""
    a = adb(lockscreen_out="mDreamingLockscreen=true\nisStatusBarKeyguard=true")
    assert pg.cmd_install(args_of(a)) == 0
    wakes = [line for line in a.sh_lines() if WAKE in line]
    assert wakes == [pg.WAKEUP_LINE, pg.WAKEUP_LINE]
    banned = ("&&", "input swipe", "input text", "dismiss-keyguard", "wm dismiss", "setpassword", "locksettings")
    assert not [line for line in a.sh_lines() if any(b in line for b in banned)], "亮屏流程不许顺带解锁 / 改密码 / 发手势"


def test_wakeup_failure_aborts_before_install(adb, capsys):
    """亮屏失败：按脚本既有约定打印 stderr + 返回非 0，且不继续进 install -r（不吞、不假装成功）。"""
    a = adb(wakeup_out="error: device offline")
    assert pg.cmd_install(args_of(a)) == pg.WAKEUP_FAIL_RC
    assert a.install_idx() == [], "亮屏失败后不许再跑 install -r"
    assert not a.report.exists(), "没装成就不该产出报告（不能被当成安装成功）"
    err = capsys.readouterr().err
    assert "亮屏失败" in err and "未安装" in err


def test_post_install_wakeup_failure_still_reports_but_exit_nonzero(adb, monkeypatch, capsys):
    """装后那次亮屏失败：包已装上，补救/报告照跑，但退出码非 0 且在 stderr 说清楚。"""
    a = adb()
    n = {"wake": 0}

    def sh_rc(line, timeout=30):
        if WAKE in line:
            n["wake"] += 1
            return (0, "") if n["wake"] == 1 else (0, "Exception occurred while executing 'keyevent'")
        return (0, a._sh(line, timeout=timeout))

    a.mgr.sh_rc.side_effect = sh_rc
    assert pg.cmd_install(args_of(a)) == pg.WAKEUP_FAIL_RC
    assert len(a.install_idx()) == 1, "第二次亮屏失败不该让安装再跑一遍"
    assert a.report.exists(), "包已装上：报告照写，别把能补的项白丢"
    err = capsys.readouterr().err
    assert "亮屏失败（安装后授权补救前）" in err and "不可全信" in err


def test_lockscreen_only_prints_hint(adb, capsys):
    """锁屏只打印提示让人手动解锁，不做任何解锁动作（不破解、不改密码）。"""
    a = adb(lockscreen_out="isStatusBarKeyguard=true\nmShowingLockscreen=true")
    assert pg.cmd_install(args_of(a)) == 0
    out = capsys.readouterr().out
    assert "设备处于锁屏，安装确认可能被拦，请手动解锁" in out
    assert a.wake_idx(), "锁屏时照样要发 KEYCODE_WAKEUP（只亮屏，不解锁）"


def test_install_invocation_unchanged(adb):
    """正常路径：install -r 仍按原样调用（argv 与 timeout 都不变），改造没碰坏原调用。"""
    a = adb()
    assert pg.cmd_install(args_of(a)) == 0
    installs = [(c[1], c[2]) for c in a.mgr.mock_calls if c[0] == "run" and c[1][:2] == ("install", "-r")]
    assert installs == [(("install", "-r", APK), {"timeout": 300})]


def test_install_still_retries_once_and_keeps_rc_2_on_total_failure(adb):
    """既有语义不变：install 失败会等设备回来重试一次，两次都失败 → 退出码 2，且不再往下走。"""
    a = adb(install_out="Failure [INSTALL_FAILED_INVALID_APK]")
    assert pg.cmd_install(args_of(a)) == 2
    assert len(a.install_idx()) == 2
    assert not a.report.exists()


# ── 复核 P2：亮屏成败必须看退出码，不能只看输出词表 ──────────────────────────────
# 上面那组把 ``Phone.run_rc`` 一起替掉了；这两条反过来只替 ``subprocess.run``，留真 ``Phone`` / 真 ``run_rc``，
# 测的就是「adb 超时 / adb 报错 rc≠0」这两条真实路径（复核用真 Phone 类 + 假 subprocess.run 复现的就是它们）。

def _faked_subprocess_run(monkeypatch, tmp_path, on_wake):
    """只替 ``subprocess.run``：KEYCODE_WAKEUP 那一次交给 ``on_wake(cmd, kw)`` 决定（可抛 TimeoutExpired）。

    返回 (所有 argv 记录, 报告路径)。
    """
    monkeypatch.setattr(pg.Phone, "wait_online", lambda self, *x, **k: True)
    monkeypatch.setattr(pg.time, "sleep", lambda s: None)
    monkeypatch.setattr(pg, "LEDGER", str(tmp_path / "ledger.jsonl"))
    seen: list[list[str]] = []

    def run(cmd, **kw):
        argv = list(cmd[cmd.index("-s") + 2:] if "-s" in cmd else cmd[1:])
        seen.append(argv)
        if argv[:1] == ["shell"] and WAKE in argv[1]:
            return on_wake(cmd, kw)
        if argv[:2] == ["install", "-r"]:
            return subprocess.CompletedProcess(cmd, 0, "Success", "")
        if argv[:1] == ["get-state"]:
            return subprocess.CompletedProcess(cmd, 0, "device", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")  # 其余 dumpsys/appops/settings：空输出

    monkeypatch.setattr(pg.subprocess, "run", run)
    return seen, tmp_path / "report.json"


def _install_namespace(report: Path):
    return pg.argparse.Namespace(serial=SERIAL, pkg=GOV, apk=APK, wait=5, no_repair=False, report=str(report))


def test_wakeup_timeout_counts_as_failure_and_blocks_install(monkeypatch, tmp_path, capsys):
    """adb 超时不是「没有输出」：TimeoutExpired 判亮屏失败 → 退出码 4，且不进 install -r（P2 场景一）。"""
    def on_wake(cmd, kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 15))

    seen, report = _faked_subprocess_run(monkeypatch, tmp_path, on_wake)
    assert pg.cmd_install(_install_namespace(report)) == pg.WAKEUP_FAIL_RC
    assert not [argv for argv in seen if argv[:2] == ["install", "-r"]], "亮屏超时后不许再跑 install -r"
    assert not report.exists(), "没装成就不该产出报告"
    err = capsys.readouterr().err
    assert "亮屏失败（安装前）" in err and "timeout" in err, err


def test_wakeup_adb_error_rc_counts_as_failure(monkeypatch, tmp_path, capsys):
    """rc=1 + 真实 adb 文案 "Failure calling service input: Broken pipe (32)"：按 rc 判失败 → 退出码 4（P2 场景二）。"""
    def on_wake(cmd, kw):
        return subprocess.CompletedProcess(cmd, 1, "", "Failure calling service input: Broken pipe (32)")

    seen, report = _faked_subprocess_run(monkeypatch, tmp_path, on_wake)
    assert pg.cmd_install(_install_namespace(report)) == pg.WAKEUP_FAIL_RC
    assert not [argv for argv in seen if argv[:2] == ["install", "-r"]]
    assert not report.exists()
    err = capsys.readouterr().err
    assert "亮屏失败（安装前）" in err and "Broken pipe (32)" in err, err
