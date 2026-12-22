# B24 E-19：运维与调试命令统一放到 `pam dev <命令>` 下，旧顶层命令名保留一版并提示弃用。不连网、不开 App。
# 跑：uv run pytest tests/test_cli_dev.py
from __future__ import annotations

import pytest

from pam import cli


_ARGS = {"design": ["list"], "soul": ["stats"], "proactive": ["log"]}


@pytest.mark.parametrize("name", cli.DEV_CMDS)
def test_dev_prefix_parses_to_same_command(name):
    a = cli.build_parser().parse_args(["dev", name] + _ARGS.get(name, []))
    assert a.cmd == name


def test_global_options_before_dev_still_work():
    a = cli.build_parser().parse_args(["--data-dir", "/tmp/x", "-v", "dev", "doctor"])
    assert a.cmd == "doctor" and a.data_dir == "/tmp/x" and a.verbose


def test_old_name_still_works_and_warns_only_for_the_client(capsys):
    assert cli.build_parser().parse_args(["doctor"]).cmd == "doctor"
    assert capsys.readouterr().err == ""  # Core 进程里替命令行解析时不打印
    assert cli.build_parser(warn=True).parse_args(["doctor"]).cmd == "doctor"
    err = capsys.readouterr().err
    assert "pam dev doctor" in err and "下一版移除" in err


def test_new_spelling_does_not_warn(capsys):
    cli.build_parser(warn=True).parse_args(["dev", "events", "--tail", "3"])
    assert capsys.readouterr().err == ""


def test_non_dev_commands_do_not_warn_or_change(capsys):
    a = cli.build_parser(warn=True).parse_args(["owner", "status"])
    assert a.cmd == "owner" and capsys.readouterr().err == ""


def test_unknown_dev_command_and_bare_dev(capsys):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["dev", "serve"])
    assert e.value.code == 2 and "没有这个命令" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["dev"])
    assert e.value.code == 0 and "doctor" in capsys.readouterr().out


def test_default_help_hides_dev_commands_but_lists_dev(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["-h"])
    out = capsys.readouterr().out
    assert "pam dev" in out or "dev " in out
    for n in ("outbox", "heartbeat", "subagents"):
        assert f"\n    {n} " not in out and f"\n    {n}\n" not in out
