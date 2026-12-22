# ops/hotcfg.sh（docs/design/hotcfg.md §3）：只用假主机测——假 ssh 把每个别名映射到临时目录当 HOME 在本机跑命令，假 curl 按那台的覆盖目录回 /v1/health。
# 测：主机来自组配置（HA_SERVERS）不写死；写之前按包内默认值核对领域 / 键 / 类型，不对就一台都不写；每台先备份、记日志（谁、何时、改了什么）；
# 写完按 /v1/health.design_overrides 核对；unset 删到空就删文件；diff 看最近一次改动和各台是否一致；rollback 回到改之前、再跑一次撤销回滚；不加 --apply 只预览（--dry-run 同）。
from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ops" / "hotcfg.sh"

FAKE_SSH = r'''#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
i = 0
while i < len(args) and args[i].startswith("-"):
    i += 2 if args[i] == "-o" else 1
host, cmd = args[i], " ".join(args[i + 1:])
if host in os.environ.get("FAKE_DEAD", "").split(","):
    sys.stderr.write("ssh: connect to host %s: Connection refused\n" % host)
    sys.exit(255)
home = os.path.join(os.environ["FAKE_ROOT"], host)
os.makedirs(home, exist_ok=True)
with open(os.path.join(os.environ["FAKE_ROOT"], "ssh.log"), "a") as f:
    f.write(host + "\n")
env = {**os.environ, "HOME": home, "FAKE_HOST": host}
sys.exit(subprocess.run(["bash", "-c", cmd], env=env, stdin=sys.stdin).returncode)
'''

FAKE_CURL = r'''#!/usr/bin/env python3
import hashlib, json, os, sys, tomllib
from pathlib import Path
host = os.environ.get("FAKE_HOST", "")
if host in os.environ.get("FAKE_DOWN", "").split(","):
    sys.exit(7)
if host in os.environ.get("FAKE_OLD", "").split(","):
    print(json.dumps({"ok": True}))
    sys.exit(0)
d = Path(os.environ["HOME"]) / ".pam" / "design" / "policies"
out = {}
for p in sorted(d.glob("*.toml")) if d.is_dir() else []:
    b = p.read_bytes()
    try:
        tomllib.loads(b.decode()); ok = True
    except Exception:
        ok = False
    out["policies/" + p.name] = {"sha": hashlib.sha1(b).hexdigest()[:12], "applied": ok}
print(json.dumps({"ok": True, "design_overrides": out}))
'''


@pytest.fixture
def env(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, src in (("ssh", FAKE_SSH), ("curl", FAKE_CURL)):
        (bin_ / name).write_text(src)
        (bin_ / name).chmod(0o755)
    root = tmp_path / "hosts"
    root.mkdir()
    group = tmp_path / "ha_group.env"
    group.write_text('HA_SERVERS="srv-a:fake-a srv-b:fake-b"\n')
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HA_", "PAM_"))}
    e.update({"PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_ROOT": str(root), "PAM_HA_GROUP": str(group),
              "PAM_HOTCFG_WHO": "tester", "PAM_HOTCFG_LOG": str(tmp_path / "local.log")})
    return e


def run(env, *args, **extra):
    r = subprocess.run(["bash", str(SCRIPT), *args], env={**env, **extra}, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def override(env, host, domain) -> Path:
    return Path(env["FAKE_ROOT"]) / host / ".pam" / "design" / "policies" / f"{domain}.toml"


def backups(env, host) -> list[str]:
    d = Path(env["FAKE_ROOT"]) / host / ".pam" / "design" / ".hotcfg-backup"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_set_writes_every_group_host_with_backup_log_and_verify(env):
    rc, out = run(env, "set", "goals", "history.pull", "false", "--apply")
    assert rc == 0, out
    for h in ("fake-a", "fake-b"):  # 主机只来自组配置
        p = override(env, h, "goals")
        assert tomllib.loads(p.read_text()) == {"history": {"pull": False}}
        assert backups(env, h) and backups(env, h)[0].endswith(".absent")  # 改之前没有文件：记一个「原本没有」
        log = (p.parent.parent / "hotcfg.log").read_text()
        assert "tester@" in log and "set goals history.pull = false" in log and log.startswith("20")  # 谁、何时、改了什么
    assert out.count("已生效") == 2
    assert "set goals history.pull = false" in Path(env["PAM_HOTCFG_LOG"]).read_text()

    rc, out = run(env, "set", "goals", "history.pull", "false", "--apply")  # 已经是这样：不写、不多备份
    assert rc == 0 and "没写" in out and len(backups(env, "fake-a")) == 1

    rc, out = run(env, "set", "features", "feed", "false", "--apply")
    assert rc == 0, out
    assert tomllib.loads(override(env, "fake-a", "features").read_text()) == {"feed": False}


def test_validation_rejects_before_touching_any_host(env):
    cases = [
        (("set", "goals", "history.pull", "nope"), "布尔"),  # 类型不对：Core 会忽略
        (("set", "goals", "history.batch", "1.5"), "数字"),  # 整数位置给小数：Core 也会忽略
        (("set", "goals", "history.pulll", "false"), "拼错"),  # 包内没有这个键
        (("set", "no_such_domain", "a", "1"), "包里没有这个领域"),
        (("set", "../etc", "a", "1"), "领域名"),
        (("set", "goals", "history", "1"), "一整张表"),
        (("set", "goals", "a b = c", "1"), "键写得不对"),
    ]
    for args, why in cases:
        rc, out = run(env, *args, "--apply")
        assert rc == 2 and why in out and "没改" in out, (args, out)
    assert not (Path(env["FAKE_ROOT"]) / "fake-a" / ".pam").exists()
    rc, out = run(env, "set", "goals", "history.brand_new", "1", "--new-key", "--apply")
    assert rc == 0 and "不在包内默认值里" in out


def test_number_and_quoted_text_keys(env):
    rc, out = run(env, "set", "client", "route.switch_down_max_ratio", "5", "--apply")
    assert rc == 0, out
    rc, out = run(env, "set", "client", "route.switch_down_max_cost_ms", "1500.5", "--apply")  # 小数位置给整数、小数都行
    assert rc == 0, out
    rc, out = run(env, "set", "client", 'text.zh."share.foot"', "Familiar · 新的一行", "--apply")
    assert rc == 0, out
    rc, out = run(env, "set", "client", "links.download", "https://example.com/dl", "--apply")
    assert rc == 0, out
    v = tomllib.loads(override(env, "fake-b", "client").read_text())
    assert v == {"route": {"switch_down_max_ratio": 5, "switch_down_max_cost_ms": 1500.5}, "text": {"zh": {"share.foot": "Familiar · 新的一行"}}, "links": {"download": "https://example.com/dl"}}


def test_unset_down_to_empty_removes_file(env):
    run(env, "set", "features", "feed", "false", "--apply")
    run(env, "set", "features", "ideas", "false", "--apply")
    rc, out = run(env, "unset", "features", "feed", "--apply")
    assert rc == 0 and tomllib.loads(override(env, "fake-a", "features").read_text()) == {"ideas": False}
    rc, out = run(env, "unset", "features", "ideas", "--apply")
    assert rc == 0 and not override(env, "fake-a", "features").exists() and "已回到包内默认" in out


def test_default_is_preview_only(env):
    def untouched():
        assert not (Path(env["FAKE_ROOT"]) / "fake-a" / ".pam" / "design" / "policies").exists()
        assert not (Path(env["FAKE_ROOT"]) / "fake-a" / ".pam" / "design" / ".hotcfg-backup").exists()
        assert not Path(env["PAM_HOTCFG_LOG"]).exists()

    rc, out = run(env, "set", "features", "feed", "false")  # 不加 --apply：只预览
    assert rc == 0 and "将写到 2 台：fake-a, fake-b" in out and "只是预览，没写" in out and "--apply" in out
    assert "== fake-a：feed  true（包内默认） → false" in out and "+feed = false" in out
    untouched()
    rc, out = run(env, "set", "features", "feed", "false", "--dry-run")  # 旧写法照旧只预览
    assert rc == 0 and "没写" in out
    rc, out = run(env, "set", "features", "feed", "false", "--dry-run", "--apply")  # 两个都给：按预览
    assert rc == 0 and "没写" in out
    untouched()

    run(env, "set", "features", "feed", "false", "--apply")
    rc, out = run(env, "unset", "features", "feed", "--host", "fake-a")
    assert rc == 0 and "将写到 1 台：fake-a" in out and "feed  false → true（包内默认）" in out and "没写" in out
    assert override(env, "fake-a", "features").exists()
    rc, out = run(env, "rollback", "features")
    assert rc == 0 and "将写到 2 台" in out and "回到 features." in out and "没写" in out
    assert tomllib.loads(override(env, "fake-b", "features").read_text()) == {"feed": False}


def test_rollback_and_undo_rollback(env):
    run(env, "set", "features", "feed", "false", "--apply")
    run(env, "set", "features", "ideas", "false", "--apply")
    rc, out = run(env, "rollback", "features", "--apply")
    assert rc == 0, out
    assert tomllib.loads(override(env, "fake-a", "features").read_text()) == {"feed": False}  # 回到最近一次改动之前
    rc, out = run(env, "rollback", "features", "--apply")  # 再跑一次：撤销这次回滚
    assert tomllib.loads(override(env, "fake-a", "features").read_text()) == {"feed": False, "ideas": False}
    log = (override(env, "fake-a", "features").parent.parent / "hotcfg.log").read_text()
    assert log.count("rollback features") == 2


def test_diff_shows_last_change_and_drift(env):
    run(env, "set", "features", "feed", "false", "--apply")
    rc, out = run(env, "diff", "features")
    assert rc == 0 and "+feed = false" in out
    run(env, "set", "features", "ideas", "false", "--host", "fake-b", "--apply")  # 只改一台：两台不一致
    rc, out = run(env, "diff", "features")
    assert rc == 1 and "各台的覆盖文件不一样" in out


def test_unreachable_host_stops_before_writing(env):
    rc, out = run(env, "set", "features", "feed", "false", "--apply", FAKE_DEAD="fake-b")
    assert rc == 2 and "fake-b" in out
    assert not override(env, "fake-a", "features").exists()  # 先读完所有台再写：一台连不上就都不写


def test_verify_reports_core_not_running_and_old_core(env):
    rc, out = run(env, "set", "features", "feed", "false", "--apply", FAKE_DOWN="fake-a", FAKE_OLD="fake-b")
    assert rc == 0, out  # 文件写了：没跑的那台启动后生效，旧 Core 没法核对，都不算失败
    assert "Core 没在跑" in out and "太旧" in out
    assert override(env, "fake-a", "features").exists() and override(env, "fake-b", "features").exists()


def test_no_group_hosts(env, tmp_path):
    empty = tmp_path / "empty.env"
    empty.write_text("")
    rc, out = run(env, "list", PAM_HA_GROUP=str(empty))
    assert rc == 2 and "HA_SERVERS" in out


def test_get_list_log(env):
    run(env, "set", "features", "feed", "false", "--apply")
    rc, out = run(env, "get", "features")
    assert rc == 0 and out.count("feed = false") == 2
    rc, out = run(env, "list")
    assert rc == 0 and "fake-a：features" in out
    rc, out = run(env, "log")
    assert rc == 0 and "set features feed = false" in out


def test_script_finds_uv_in_local_bin_when_path_lacks_it(env, tmp_path):
    """ssh 非交互 shell 的 PATH 不含 ~/.local/bin：系统 python3 低于 3.11 时脚本要自己找到 uv，不能 exit 127。
    假 python3 对「版本检查」报低版本；假 uv 只放在 $HOME/.local/bin，转手用真解释器跑 hotcfg.py。"""
    import sys

    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    old = tmp_path / "oldbin"
    old.mkdir()
    (old / "python3").write_text(f'#!/bin/bash\n[ "$1" = -c ] && exit 1\nexec {sys.executable} "$@"\n')  # 只有「版本检查」报低版本，假 ssh / curl 的脚本照常跑
    uv = home / ".local" / "bin" / "uv"
    uv.write_text(f'#!/bin/bash\nwhile [ "$1" != python ]; do shift; done; shift\nexec {sys.executable} "$@"\n')
    for p in (old / "python3", uv):
        p.chmod(0o755)
    keep = f"{Path(env['PATH'].split(os.pathsep)[0])}"  # 假 ssh / curl 所在目录
    rc, out = run(env, "list", HOME=str(home), PATH=f"{keep}:{old}:/usr/bin:/bin")
    assert rc == 0, out
