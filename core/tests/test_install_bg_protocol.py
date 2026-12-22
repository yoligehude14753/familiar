# install_core.sh 后台安装协议（契约「后台安装」、proto/vectors/install-output.json）：
# --poll2 的状态行带下次起点、\r 不算换行；pid 被复用（启动标识对不上）报 BG:dead；同码只接上活着的或成功装完的那次。
# 不真装：假的 nohup / setsid 只记一笔就退出。跑：uv run pytest tests/test_install_bg_protocol.py -q
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "core" / "scripts" / "install_core.sh"
VECTORS = json.loads((ROOT / "proto" / "vectors" / "install-output.json").read_text(encoding="utf-8"))

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="要有 bash")


def run(data: Path, *args: str, path_prefix: Path | None = None) -> list[str]:
    env = {**os.environ, "HOME": str(data.parent)}
    if path_prefix:
        env["PATH"] = f"{path_prefix}:{env['PATH']}"
    out = subprocess.run(["bash", str(SCRIPT), "--data-dir", str(data), *args], capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
    return out.stdout.splitlines()


def run_dir(tmp_path: Path, log: bytes, exit_code: str | None = None) -> Path:
    data = tmp_path / "data"
    d = data / "install-run"
    d.mkdir(parents=True)
    (d / "log").write_bytes(log)
    if exit_code is not None:
        (d / "exit").write_text(exit_code + "\n")
    return data


def test_poll2_carries_next_and_strips_cr(tmp_path):
    v = VECTORS["poll"]
    data = run_dir(tmp_path, v["log"].encode(), "0")
    out = run(data, "--poll2", "0")
    assert out == v["expect_lines"] + [f"BG:exit:0:{v['expect_next']}"]
    assert run(data, "--poll2", str(v["expect_next"])) == [f"BG:exit:0:{v['expect_next']}"]  # 从脚本给的起点接着读，不丢不重
    assert run(data, "--poll", "0")[-1] == "BG:exit:0"  # 旧格式照旧，给旧客户端


def test_reused_pid_reports_dead(tmp_path):
    data = run_dir(tmp_path, b"STEP:start:preflight\n")
    d = data / "install-run"
    (d / "pid").write_text(f"{os.getpid()}\n")  # 一个活着的进程，但不是那次安装
    (d / "start").write_text("not-the-install\n")
    assert run(data, "--poll2", "1")[-1] == "BG:dead"
    (d / "start").unlink()  # 旧版本没记启动标识：只看 pid
    assert run(data, "--poll2", "1")[-1] == "BG:running:1"


def fake_launchers(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("nohup", "setsid", "systemd-run"):
        p = bin_dir / name
        p.write_text(f"#!/bin/sh\necho {name} >> {tmp_path}/launched\n")
        p.chmod(0o755)
    return bin_dir


def test_same_code_attaches_only_to_success(tmp_path):
    bin_dir = fake_launchers(tmp_path)
    data = run_dir(tmp_path, b"STEP:fail:start:boom\n", "0")
    (data / "install-run" / "join").write_text("J-abcd1234\n")
    assert run(data, "--join", "J-abcd1234", "--background", path_prefix=bin_dir)[-1] == "BG:attached"
    assert not (tmp_path / "launched").exists()
    (data / "install-run" / "exit").write_text("3\n")  # 上一次失败了：同码重试要重新跑，不接上
    assert run(data, "--join", "J-abcd1234", "--background", path_prefix=bin_dir)[-1].startswith("BG:started:")
    launched = tmp_path / "launched"
    for _ in range(200):  # 后台起进程是异步的：等假的 nohup/setsid 真被调用（最多 2s）
        if launched.exists():
            break
        import time as _t; _t.sleep(0.01)
    assert launched.exists()
