"""install_core.sh 的空间闸：量哪个卷、口径、谁挡谁不挡、门槛怎么覆盖。

背景：--dry-run 一个字节都不写，却按真装的 5120 MB 水位退 1——低磁盘机器（数据目录所在卷只剩 1202 MB）上
连「看看会做什么」都不行，测试也没法控制这个门槛（等于把环境当断言）。这里把闸的两条路都钉住：
真装照旧挡、--dry-run 只报告，另外 PAM_INSTALL_MIN_FREE_MB 覆盖默认值、写错了要看得见。

脚本里那段用 `# ---- 空间闸（` / `# ---- 空间闸 end ----` 两行标记圈出来，这里只把那段源进来跑；不跑真装。
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_core.sh"
LOW_MB = 1202  # 低磁盘机器上的实测可用空间
STUB = ("set -euo pipefail\n"
        'die() { echo "错误：$*" >&2; exit 1; }\n'
        'warn() { echo "警告：$*" >&2; }\n'
        "MIN_DISK_MB=5120\n")


def gate_source() -> str:
    src = SCRIPT.read_text(encoding="utf-8")
    head = src.split("# ---- 空间闸（", 1)
    assert len(head) == 2, "空间闸的标记被删了：tests/test_install_disk_gate.py 靠它取这一段源码"
    body = head[1].split("# ---- 空间闸 end ----", 1)
    assert len(body) == 2, "空间闸的结尾标记被删了"
    lines = body[0].split("\n", 1)  # 第 1 行是标记行剩下的那半句说明
    assert len(lines) == 2, "空间闸的标记行后面没有内容"
    return STUB + lines[1]


def run_gate(tmp_path, tail: str, *, dry_run: int = 1, free_mb: int | None = LOW_MB, **env):
    """跑 disk_free_mb / disk_gate 的一条断言：PATH 里的 df 报 free_mb，不碰真磁盘。"""
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    df = b / "df"
    if free_mb is None:  # df 用不了：什么都不打印、退出 1
        df.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    else:
        df.write_text("#!/bin/sh\ncat <<'EOF'\nFilesystem 1024-blocks Used Available Capacity Mounted on\n"
                      f"/dev/fake 1000000 998798 {free_mb * 1024} 99% /\nEOF\n", encoding="utf-8")
    df.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k not in ("PAM_INSTALL_MIN_FREE_MB", "PAM_HOME_DIR", "DRY_RUN", "PATH")}
    e.update(PAM_HOME_DIR=str(tmp_path / "pam"), DRY_RUN=str(dry_run), PATH=f"{b}:/usr/bin:/bin:/usr/sbin:/sbin", **env)
    return subprocess.run(["bash", "-c", gate_source() + "\n" + tail], env=e, capture_output=True, text=True, timeout=60)


def test_measures_the_volume_of_the_data_dir_even_when_it_does_not_exist_yet(tmp_path):
    """--dry-run 不建目录，所以量的是最近的已存在祖先：数据目录还没建也能报数。"""
    r = run_gate(tmp_path, 'disk_free_mb "$PAM_HOME_DIR"')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == str(LOW_MB)


def test_free_space_is_unknown_when_df_cannot_answer(tmp_path):
    """df 用不了时回空，不拿 0 去误判「装不下」，也不拿空值去做算术。"""
    r = run_gate(tmp_path, 'disk_free_mb "$PAM_HOME_DIR"; echo "[end]"', free_mb=None)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[end]"


def test_dry_run_reports_low_disk_and_never_fails_on_it(tmp_path):
    r = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"')
    assert r.returncode == 0, r.stderr
    assert f"可用磁盘：{LOW_MB} MB" in r.stdout and "门槛 5120 MB" in r.stdout
    assert f"磁盘只剩 {LOW_MB} MB" in r.stderr, "低于门槛要说出来"


def test_dry_run_passes_above_the_threshold_without_a_warning(tmp_path):
    r = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', free_mb=8192)
    assert r.returncode == 0 and r.stderr == ""
    assert "门槛 5120 MB" in r.stdout


def test_real_install_still_stops_at_5120_mb(tmp_path):
    """真装那条闸不动：1202 MB 上照旧停，文案和以前一样（docs/troubleshooting.md 引的就是这句）。"""
    r = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', dry_run=0)
    assert r.returncode == 1
    assert f"磁盘不足 5120 MB（当前 {LOW_MB} MB）" in r.stderr


def test_min_free_mb_override_is_read_by_the_real_install_gate(tmp_path):
    """磁盘紧的机器：运维用 PAM_INSTALL_MIN_FREE_MB 显式放行，不必去改脚本。"""
    ok = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', dry_run=0, PAM_INSTALL_MIN_FREE_MB=str(LOW_MB))
    assert ok.returncode == 0, ok.stderr
    assert f"门槛 {LOW_MB} MB" in ok.stdout
    tighter = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', dry_run=0, PAM_INSTALL_MIN_FREE_MB=str(LOW_MB + 1))
    assert tighter.returncode == 1 and f"磁盘不足 {LOW_MB + 1} MB" in tighter.stderr


def test_min_free_mb_zero_disables_the_gate(tmp_path):
    r = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', dry_run=0, PAM_INSTALL_MIN_FREE_MB="0", free_mb=1)
    assert r.returncode == 0, r.stderr
    assert "门槛 0 MB" in r.stdout


@pytest.mark.parametrize("bad", ["abc", "5 GB", "-1", "12.5"])
@pytest.mark.parametrize("dry_run", [0, 1])
def test_min_free_mb_rejects_junk_instead_of_falling_back(tmp_path, bad, dry_run):
    """写错的门槛要当场报错：否则「设了 PAM_INSTALL_MIN_FREE_MB=0」的运维会以为生效了，实际还是 5120。"""
    r = run_gate(tmp_path, 'disk_gate "$PAM_HOME_DIR"', dry_run=dry_run, PAM_INSTALL_MIN_FREE_MB=bad)
    assert r.returncode == 1, (bad, r.stdout + r.stderr)
    assert "PAM_INSTALL_MIN_FREE_MB 要写整数 MB" in r.stderr
