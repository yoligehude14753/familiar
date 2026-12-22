# Core 的数据只给本人读写（G-D35-18 / G-D33-14）：数据目录 700，config.toml（含密钥）和库文件 600，新建的文件跟着进程 umask 077；
# 服务器 systemd 单元带 UMask=077。
# 运行：cd core && uv run pytest tests/test_file_modes.py -q
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from pam.conf.config import load_config, private_umask

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows 没有 POSIX 权限位")


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_new_data_dir_config_is_private(tmp_path):
    root = tmp_path / "new"
    load_config(root)
    assert mode(root / "config.toml") == 0o600
    assert mode(root) == 0o700


def test_old_world_readable_data_dir_is_tightened(tmp_path):
    root = tmp_path / "old"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    (root / "config.toml").write_text('[free_compute]\ncode = "secret"\n')
    (root / "pam.db").write_bytes(b"")
    (root / "relay.token").write_text("t")
    for f in ("config.toml", "pam.db", "relay.token"):
        os.chmod(root / f, 0o644)
    load_config(root)
    assert mode(root) == 0o700
    assert all(mode(root / f) == 0o600 for f in ("config.toml", "pam.db", "relay.token"))


def test_process_umask_makes_new_files_private(tmp_path):
    old = os.umask(0o022)
    try:
        private_umask()
        (tmp_path / "core.log").write_text("x")
        (tmp_path / "ws").mkdir()
        assert mode(tmp_path / "core.log") == 0o600 and mode(tmp_path / "ws") == 0o700
    finally:
        os.umask(old)


def test_server_unit_sets_umask(tmp_path):
    import configparser
    import subprocess
    import textwrap

    script = Path(__file__).resolve().parents[1] / "scripts" / "install_core.sh"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PAM_")}
    result = subprocess.run(["bash", str(script), "--dry-run", "--data-dir", str(tmp_path / "pam"),
                             "--local-src", str(script.parents[2]), "--no-relay", "--port", "18820"],
                            env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "[Unit]")
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "WantedBy=default.target")
    # systemd 允许重复 Environment=，其余字段仍严格解析，重复 UMask 也应报错。
    unit = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    unit.optionxform = str
    unit.read_string(textwrap.dedent("\n".join(line for line in lines[start:end + 1] if not line.lstrip().startswith("Environment="))))
    assert int(unit["Service"]["UMask"], 8) == 0o077
