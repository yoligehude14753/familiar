# install_engine.sh 的 PROGRESS 契约桩测试：把下载 / 落盘命令换成会造几个文件的假命令（假 curl / 假 strata / 假 systemctl / 假 loginctl），
# 断言：stage=model 的初始行在第一次 tick 之前就出现、stage=download 至少两行、watch_kb 统计多个目录时不重复计数。
# 契约另一侧（engine_win.py 的 Installer.progress）由 tests/test_engine_win.py 断言：同一份字段名与取值口径。
# 全部路径都在 tmp_path 里，不碰真显卡、不联网、不写 ~/.local（HOME 指到临时目录）。
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SH = Path(__file__).resolve().parents[1] / "scripts" / "install_engine.sh"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("awk") is None, reason="没有 bash / awk")

# 契约字段（与 install_engine.sh 文件头、engine_win.py 文件头同一份）
CONTRACT = {"stage", "step_index", "step_total", "done_gb", "total_gb", "mbps", "eta_min", "percent", "text"}
KB_IN_GB = 1048576

# 假 strata：install 边「下载」边造文件、最后写 run config（install_engine.sh 要拿它当 PROFILE）；别的子命令什么都不做
FAKE_STRATA = """#!/bin/bash
echo "strata $*" >> "$FAKE_LOG"
if [ "$1" = install ]; then
  d="$HOME/.local/share/strata"; mkdir -p "$d/install" "$d/Strata-data/models"
  for i in 1 2 3; do head -c 20000000 /dev/zero >"$d/Strata-data/models/part$i"; sleep 1; done
  echo '{"model_name":"fake"}' >"$d/install/strata-fake.json"
fi
exit 0
"""

# 假 curl：拉 install.sh 时造几个文件（模拟「下载中落盘」）、把 strata 放进 ~/.local/bin（真 install.sh 干的事）；
# 探 /v1/models 时不打印（返回 0 就算起来了）
FAKE_CURL = """#!/bin/bash
echo "curl $*" >> "$FAKE_LOG"
case "$*" in
  *install.sh*)
    d="$HOME/.local/share/strata"; mkdir -p "$d/terminal/current/bin" "$HOME/.local/bin"
    for i in 1 2 3; do head -c 20000000 /dev/zero >"$d/terminal/p$i"; sleep 1; done
    printf '#!/bin/sh\\nexit 0\\n' > /tmp/strata-install.sh
    cp "$(command -v strata)" "$HOME/.local/bin/strata" ;;
esac
exit 0
"""

FAKE_NOOP = """#!/bin/bash
echo "$(basename "$0") $*" >> "$FAKE_LOG"
exit 0
"""


def _env(home: Path, bin_dir: Path, fake_log: Path, **over) -> dict:
    """干净的环境：把测试机上的 ENGINE_* / HF_* / XDG_* / STRATA_* 都摘掉，别让开发机的设置漏进断言。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENGINE_", "HF_", "XDG_", "STRATA_"))}
    env.update(HOME=str(home), PATH=f"{bin_dir}:{os.environ.get('PATH', '')}", FAKE_LOG=str(fake_log))
    env.update({k: str(v) for k, v in over.items()})
    return env


def fake_bin(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("strata", FAKE_STRATA), ("curl", FAKE_CURL), ("systemctl", FAKE_NOOP), ("loginctl", FAKE_NOOP)):
        p = bin_dir / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
    return bin_dir, tmp_path / "fake.log"


def run_install(tmp_path: Path, *args: str, **over):
    """跑一遍 install_engine.sh（钩子模式：ENGINE_NVIDIA_SMI_OUT 一设就不碰真机器），返回 (结果, 输出行, HOME)。"""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    bin_dir, fake_log = fake_bin(tmp_path)
    env = _env(home, bin_dir, fake_log, ENGINE_NVIDIA_SMI_OUT="NVIDIA A10, 23028", ENGINE_MEM_GB="64",
               ENGINE_DF_KB=str(500 * KB_IN_GB), ENGINE_PROGRESS_S="1", ENGINE_DL_PROGRESS_S="1", **over)
    try:
        r = subprocess.run(["bash", str(SH), *args], env=env, capture_output=True, text=True, timeout=180)
    finally:
        Path("/tmp/strata-install.sh").unlink(missing_ok=True)  # 假 curl 造的假安装脚本（真脚本也用这个路径）
    return r, r.stdout.splitlines(), home


def progress_of(lines) -> list[dict]:
    return [json.loads(line[len("PROGRESS:"):]) for line in lines if line.startswith("PROGRESS:")]


@needs_bash
def test_progress_lines_keep_the_shared_contract_while_downloading(tmp_path):
    """下载两段都出 PROGRESS：terminal 段（stage=download）至少两行、model 段第一条在 sleep 之前，
    字段名与 engine_win.py 那一侧一字不差，不知道的值（terminal 段的总大小）不写而不是写 0。"""
    r, lines, home = run_install(tmp_path, "--yes")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    prog = progress_of(lines)
    assert prog, "一条 PROGRESS 都没有"

    # 字段集合：只允许契约里的键，且必须有 stage（原先是 step，前端和 engines.py 现在按 stage 认）
    for p in prog:
        assert set(p) <= CONTRACT, p
        assert p["stage"] in ("download", "model", "unit", "wait", "done"), p
        assert isinstance(p["text"], str) and p["text"], p

    # 1) model 段的初始行：紧跟「==> [model] …」，在第一个 tick 之前（原来要等 10 秒的 sleep）
    model_at = next(i for i, line in enumerate(lines) if line.startswith("==> [model]"))
    first_model = next(i for i, line in enumerate(lines) if line.startswith("PROGRESS:") and json.loads(line[9:])["stage"] == "model")
    assert first_model == model_at + 1, lines[model_at:model_at + 3]
    head = json.loads(lines[first_model][9:])
    assert head["done_gb"] == 0 and head["percent"] == 0 and "开始下载模型" in head["text"]
    assert head["step_index"] == 4 and head["step_total"] == 6

    # 2) terminal 段（stage=download）至少两行：这一段上游没给总大小，所以不写 total_gb / eta_min / percent
    dl = [p for p in prog if p["stage"] == "download"]
    assert len(dl) >= 2, dl
    for p in dl:
        assert "done_gb" in p and "mbps" in p
        assert "total_gb" not in p and "eta_min" not in p and "percent" not in p, p
        assert p["step_index"] == 3 and p["step_total"] == 6, p

    # 3) model 段的后续行带总量和百分比（plan 估的 93.6 GB 那一档）
    later = [p for p in prog if p["stage"] == "model" and "total_gb" in p]
    assert later, [p for p in prog if p["stage"] == "model"]
    for p in later:
        assert p["total_gb"] > 0 and 0 <= p["percent"] <= 100 and "eta_min" in p and p["step_index"] == 4

    # 4) 最后一行 stage=done、percent=100：前端按它收进度条
    assert prog[-1]["stage"] == "done" and prog[-1]["percent"] == 100, prog[-1]


@needs_bash
def test_watch_kb_counts_every_directory_once(tmp_path):
    """watch_kb 盯的目录：存在才算、同一个目录（HF_HOME 指到 ~/.cache/huggingface 这种）只算一次、
    不存在的（状态目录、~/.cache/strata）跳过。用 --watch-json 直接看统计口径，不用真下载。"""
    home = tmp_path / "home"
    data = home / ".local" / "share" / "strata"
    hf = home / ".cache" / "huggingface"
    ms = home / ".cache" / "modelscope"
    for d in (data, hf, ms):
        d.mkdir(parents=True)
        (d / "part.bin").write_bytes(b"x" * 1048576)  # 每个目录 1 MiB
    bin_dir, fake_log = fake_bin(tmp_path)
    env = _env(home, bin_dir, fake_log, HF_HOME=str(hf))  # HF_HOME 和 ~/.cache/huggingface 是同一个目录
    r = subprocess.run(["bash", str(SH), "--watch-json"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    dirs = out["dirs"]
    assert len(dirs) == len(set(dirs)) == 3, dirs  # 数据目录 + huggingface + modelscope，状态目录和 ~/.cache/strata 不存在
    assert sum(1 for d in dirs if d.endswith("huggingface")) == 1, dirs
    assert not any(d.endswith(".cache/strata") for d in dirs), dirs
    # 3 个 1 MiB 的目录 ≈ 3072 KB；算两遍就是 6144：只允许块对齐带来的小误差
    assert 3000 <= out["kb"] <= 3300, out["kb"]


@needs_bash
def test_shell_script_parses_under_system_bash(tmp_path):
    """macOS 自带的 bash 3.2（/bin/bash）和 PATH 里的 bash 都要能解析：不用关联数组、不用 ${v^^}、不用 GNU 专有参数。"""
    for bash in {"/bin/bash", shutil.which("bash") or "bash"}:
        r = subprocess.run([bash, "-n", str(SH)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"{bash} -n 失败：{r.stderr}"
