# B5b（块 5 收尾）：exec.run「每条都先问」的兜底值、旧配置迁移、凭据值域的新正反例。
# 覆盖：
#   1) Config 数据类的兜底值就是 true —— desktop / 脚本 / 测试直接构造 App（不经 CLI 的启动期迁移）也吃到；
#   2) load_config：没有 [permissions] 段、或有段缺 exec_ask_all，都读成 true；显式 false 原样保留；load_config 自己不偷偷改文件；
#   3) migrate_exec_ask_all：两种缺法都写 true、写进 [permissions] 段里（不重复起段）、幂等、原子（无 .migrate 残骸、权限不变）、
#      CRLF / 文件末尾无换行 / 注释后缀段头都保持、坏文件不抛；cli 的入口只是转发，行为一致；
#   4) 危险闸：默认配置下不相干的普通命令也要出卡（exec_any），显式 false 才直接跑；
#   5) core/tests/data/credential_cases.json 的 Core 专属值域（9–12 位数字、纯字母强上下文）：hint_core 打码、quiet_core 不动，
#      并且这两组不进三边共用的 hint / quiet（web / Android 的判法是 4–8 位数字 + 无纯字母，加了会让那两边红）。
# 跑：core/.venv/bin/python -m pytest -o addopts="" core/tests/test_b5b_defaults.py -q
from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.conf.config import (
    EXEC_ASK_ALL_DEFAULT,
    Config,
    load_config,
    migrate_exec_ask_all,
    permissions_migration,
)

CASES = json.loads((Path(__file__).parent / "data" / "credential_cases.json").read_text("utf-8"))

LEGACY_TOML = '[locale]\nlanguage = "zh"\n'  # 升级前的文件：只有 [locale]，既没有 [permissions] 段也没有这个键


def _write(tmp_path: Path, text: str, name: str = "config.toml", newline: str = "\n") -> Path:
    p = tmp_path / name
    p.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return p


# ---------------- 1. 数据类兜底值 ----------------
def test_dataclass_default_is_true():
    assert EXEC_ASK_ALL_DEFAULT is True
    assert Config(data_dir=Path("/tmp/pam-b5b")).exec_ask_all is True, "兜底值必须是 true：desktop 直接构造 App 的路径不跑 CLI 迁移"


# ---------------- 2. load_config 的读取兜底 ----------------
def test_legacy_config_without_permissions_section_reads_true(tmp_path):
    p = _write(tmp_path, LEGACY_TOML)
    cfg = load_config(tmp_path, write_default=False)
    assert cfg.exec_ask_all is True, "缺 [permissions] 段 = 每条都问（块 5 收口，不再保留「不问」的旧行为）"
    assert p.read_text(encoding="utf-8") == LEGACY_TOML, "读配置不许顺手改文件：改文件是迁移的事"


def test_section_present_without_key_reads_true(tmp_path):
    text = '[locale]\nlanguage = "zh"\n\n[permissions]\nshare_link_ask = true\n'
    _write(tmp_path, text)
    cfg = load_config(tmp_path, write_default=False)
    assert (cfg.exec_ask_all, cfg.share_link_ask) == (True, True)


def test_explicit_false_is_kept(tmp_path):
    _write(tmp_path, '[locale]\nlanguage = "zh"\n\n[permissions]\nexec_ask_all = false\n')
    assert load_config(tmp_path, write_default=False).exec_ask_all is False


def test_fresh_dir_writes_true(tmp_path):
    root = tmp_path / "pam-new"
    assert load_config(root).exec_ask_all is True
    assert tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))["permissions"]["exec_ask_all"] is True


def test_non_cli_app_path_gets_true(tmp_path):
    """desktop 直接构造 App：不经 cli._permissions_migration，配置里没这一项也必须是「每条都问」。"""
    d = tmp_path / "pam-desktop"
    d.mkdir()
    _write(d, LEGACY_TOML, name="config.toml")
    (d / "config.toml").write_text(LEGACY_TOML, encoding="utf-8")
    assert load_config(d, write_default=False).exec_ask_all is True


async def test_app_open_without_cli_migration_asks(tmp_path):
    """真起一个 App（desktop 的走法）：旧 config.toml、没跑迁移，app.cfg 仍然是每条都问。"""
    from pam.app import App

    d = tmp_path / "pam-open"
    d.mkdir()
    (d / "config.toml").write_text(LEGACY_TOML, encoding="utf-8")
    app = App.open(d, recover=False)
    try:
        assert app.cfg.exec_ask_all is True
        assert (d / "config.toml").read_text(encoding="utf-8") == LEGACY_TOML, "App.open 不替用户改配置（显式升级在迁移里）"
    finally:
        await app.close()


# ---------------- 3. 迁移 ----------------
def test_migration_adds_missing_section(tmp_path):
    p = _write(tmp_path, '[locale]\nlanguage = "zh"\n\n[gateway]\nport = 18811\n')
    assert migrate_exec_ask_all(p) == {"present": False, "written": True, "error": None}
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["permissions"]["exec_ask_all"] is True
    assert data["gateway"]["port"] == 18811 and data["locale"]["language"] == "zh", "别的段落不能被弄坏"


def test_migration_fills_section_that_lacks_the_key(tmp_path):
    p = _write(tmp_path, '[locale]\nlanguage = "zh"\n\n[permissions]\nshare_link_ask = true\n\n[gateway]\nport = 18811\n')
    assert migrate_exec_ask_all(p) == {"present": False, "written": True, "error": None}
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["permissions"] == {"share_link_ask": True, "exec_ask_all": True}
    assert data["gateway"]["port"] == 18811
    text = p.read_text(encoding="utf-8")
    assert text.count("[permissions]") == 1, "有段缺键只许插一行，不许再起一个同名段"


def test_migration_tolerates_header_with_trailing_comment(tmp_path):
    """`[permissions]  # 权限` 这种段头也得认出来：认不出就会补出第二个 [permissions]，文件直接成坏配置。"""
    p = _write(tmp_path, '[locale]\nlanguage = "zh"\n\n[permissions]  # 权限\n\n[gateway]\nport = 18811\n')
    assert migrate_exec_ask_all(p)["written"] is True
    text = p.read_text(encoding="utf-8")
    assert text.count("[permissions]") == 1
    data = tomllib.loads(text)
    assert data["permissions"]["exec_ask_all"] is True and data["gateway"]["port"] == 18811


def test_migration_keeps_explicit_false(tmp_path):
    text = "[permissions]\nexec_ask_all = false\n"
    p = _write(tmp_path, text)
    assert migrate_exec_ask_all(p) == {"present": True, "written": False, "error": None}
    assert p.read_text(encoding="utf-8") == text, "显式 false 是用户的明确选择：迁移一个字都不动"


def test_migration_is_idempotent(tmp_path):
    p = _write(tmp_path, LEGACY_TOML)
    assert migrate_exec_ask_all(p)["written"] is True
    once = p.read_bytes()
    again = migrate_exec_ask_all(p)
    assert again == {"present": True, "written": False, "error": None}
    assert p.read_bytes() == once, "第二次调用必须字节不变"


def test_migration_is_atomic_and_keeps_mode(tmp_path):
    p = _write(tmp_path, LEGACY_TOML)
    p.chmod(0o600)
    assert migrate_exec_ask_all(p)["written"] is True
    assert not list(tmp_path.glob("*.migrate")), "不许留临时文件"
    assert (p.stat().st_mode & 0o777) == 0o600, "config.toml 是 600，迁移后不能变宽"


def test_migration_preserves_crlf_and_missing_final_newline(tmp_path):
    p = _write(tmp_path, '[locale]\nlanguage = "zh"\n\n[gateway]\nport = 18811', newline="\r\n")
    assert migrate_exec_ask_all(p)["written"] is True
    raw = p.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), "行尾符保持 CRLF"
    assert tomllib.loads(raw.decode("utf-8"))["permissions"]["exec_ask_all"] is True


def test_migration_without_file_reports_and_does_not_raise(tmp_path):
    out = migrate_exec_ask_all(tmp_path / "config.toml")
    assert out["written"] is False and out["error"], out


def test_migration_leaves_broken_file_alone(tmp_path):
    text = "[permissions\nexec_ask_all = true\n"
    p = _write(tmp_path, text)
    out = migrate_exec_ask_all(p)
    assert out["written"] is False and "解析失败" in out["error"]
    assert p.read_text(encoding="utf-8") == text


def test_permissions_migration_wrapper(tmp_path):
    _write(tmp_path, LEGACY_TOML)
    assert permissions_migration(tmp_path)["written"] is True
    assert permissions_migration(tmp_path)["present"] is True


def test_cli_entry_point_only_delegates(tmp_path):
    from pam import cli

    assert cli.EXEC_ASK_ALL_DEFAULT is EXEC_ASK_ALL_DEFAULT
    assert (cli.PERMISSIONS_SECTION, cli.EXEC_ASK_ALL_KEY) == ("permissions", "exec_ask_all")
    via_cli, direct = _write(tmp_path, LEGACY_TOML, name="cli.toml"), _write(tmp_path, LEGACY_TOML, name="direct.toml")
    assert cli.migrate_exec_ask_all(via_cli) == migrate_exec_ask_all(direct)  # 同一份实现在两边给出同一答案
    assert via_cli.read_bytes() == direct.read_bytes()
    assert tomllib.loads(via_cli.read_text(encoding="utf-8"))["permissions"]["exec_ask_all"] is True


# ---------------- 4. 危险闸按兜底值出卡 ----------------
class _Sentinel:
    def __init__(self):
        self.calls = []

    async def gate_for_turn(self, tool, args, ctx, message_id=None):
        self.calls.append(args)
        return SimpleNamespace(allowed=False, spoke=False, decision="denied", approval_id="ap-1", reason="", hint="")


async def _gate(exec_ask_all: bool, command: str = "echo hi", execution_mode: str = "workspace"):
    from pam.base.tool_api import ToolContext
    from pam.tasking import danger

    sentinel = _Sentinel()
    app = SimpleNamespace(cfg=SimpleNamespace(language="zh", exec_ask_all=exec_ask_all, execution_mode=execution_mode), sentinel=sentinel)
    ctx = ToolContext("s1", origin="chat", job_id=None, turn_id="t1", allow=frozenset(), turn={})
    out, _ = await danger.gate(app, ctx, command, "zh", "/tmp", None, "本机")
    return out, sentinel


# W02 / P16（双层权限）改了这里的一句话语义：`exec_ask_all = true` 不再等于「每条命令都问」——workspace / full 只问危险命令，
# 只有把沙箱显式关掉（PAM_EXEC_BWRAP=0）时才回到「每条都问」（沙箱不在就别静默执行）。
async def test_gate_cards_harmless_command_when_sandbox_is_off(monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    out, sentinel = await _gate(True)
    assert out and out["decision"] == "denied"
    assert [c["key"] for c in sentinel.calls[0]["classes"]] == ["exec_any"]


async def test_gate_lets_harmless_command_through_in_workspace_mode(monkeypatch):
    monkeypatch.delenv("PAM_EXEC_BWRAP", raising=False)
    out, sentinel = await _gate(True)  # 沙箱在：工作区里的普通命令免逐条弹卡（P16 要的体验）
    assert out is None and not sentinel.calls


async def test_gate_lets_harmless_command_through_when_false(monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    out, sentinel = await _gate(False)
    assert out is None and not sentinel.calls


# ---------------- 5. 凭据值域（Core 专属正反例） ----------------
@pytest.mark.parametrize("c", CASES["hint_core"], ids=lambda c: c["text"])
def test_core_only_credential_cases_are_masked(c):
    from pam.guard import credentials

    out, kinds = credentials.redact(c["text"])
    assert kinds == [c["kind"]], c["text"]
    assert c["value"] not in out
    assert credentials.redact(out) == (out, []), "打码必须幂等"
    assert credentials.found(c["text"])


@pytest.mark.parametrize("s", CASES["quiet_core"])
def test_core_only_quiet_cases_are_left_alone(s):
    from pam.guard import credentials

    assert credentials.redact(s) == (s, [])
    assert not credentials.found(s)


def test_core_only_cases_stay_out_of_the_shared_contract():
    """hint / quiet 是三边共用（Core + web + Android）。Core 认 9–12 位数字和纯字母强上下文，web / Android 还只认 4–8 位数字，
    新值域只能放 hint_core / quiet_core，混进共用数组会让那两边红。"""
    shared = {c["text"] for c in CASES["hint"]}
    assert not shared & {c["text"] for c in CASES["hint_core"]}
    assert not set(CASES["quiet"]) & set(CASES["quiet_core"])
    assert "hint_core" in CASES["_about"] and "quiet_core" in CASES["_about"]


def test_digit_width_and_letter_context_are_the_new_domain():
    """值域本身就是这几条用例的意义：9 / 10 / 12 位数字与纯字母口令，都要落在打码里；13 位起是订单号，不动。"""
    from pam.guard import credentials

    for text, value in (("密码是 123456789", "123456789"), ("支付密码：9876543210", "9876543210"),
                        ("登录密码 123456789012", "123456789012"), ("密码是 zhangwei", "zhangwei")):
        out, kinds = credentials.redact(text)
        assert kinds and value not in out, text
    assert credentials.redact("订单号 1234567890123")[0] == "订单号 1234567890123"
