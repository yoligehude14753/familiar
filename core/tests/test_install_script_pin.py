# npx @yoliyoli/familiar install 只运行 sha256 对得上的安装脚本：随包的 cli/data/install_core.sh 与它的 .sha256 必须由 cli/scripts/sync-data.mjs 从 core/scripts/install_core.sh 生成。
# 改了安装脚本却忘了同步，发版后 npx @yoliyoli/familiar install 会拒绝运行；cli/test 不在任何自动流程里，这里让 core 的 pytest（CI 与 daheng 全量）守住。
import hashlib
from pathlib import Path
import os
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "core" / "scripts" / "install_core.sh"
COPY = ROOT / "cli" / "data" / "install_core.sh"
PIN = ROOT / "cli" / "data" / "install_core.sh.sha256"
HINT = "改了 core/scripts/install_core.sh 之后要跑 node cli/scripts/sync-data.mjs 并提交 cli/data"


def test_bundled_install_script_is_identical_to_source():
    assert COPY.read_bytes() == SRC.read_bytes(), HINT


def test_pinned_sha_matches_install_script():
    pins = [ln.strip() for ln in PIN.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    assert pins == [hashlib.sha256(SRC.read_bytes()).hexdigest()], HINT


@pytest.mark.parametrize("mode", [[], ["--background"], ["--dry-run"]])
def test_update_without_existing_config_does_not_start_install(tmp_path, mode):
    data_dir = tmp_path / "not-installed"
    repo_dir = tmp_path / "existing-code"
    repo_dir.mkdir()
    marker = repo_dir / "keep"
    marker.write_text("unchanged")
    result = subprocess.run(["bash", SRC, "--update", "--data-dir", data_dir, "--no-relay", "--no-systemd", *mode],
                            env={**os.environ, "HOME": str(tmp_path), "PAM_REPO_DIR": str(repo_dir)},
                            capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 2 and "config.toml" in result.stderr, (result.stdout, result.stderr)
    assert "STEP:start" not in result.stdout and "BG:started" not in result.stdout
    assert not data_dir.exists() and marker.read_text() == "unchanged"
