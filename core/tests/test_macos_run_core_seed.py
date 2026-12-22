"""macos/scripts/run_core.sh 断网首装：先找已经能用的解释器（装好的环境 → 包里种子 → 才轮到 uv 联网）。

根因：老顺序是 find_python（uv python find --no-python-downloads）→ 失败就按镜像 uv python install（联网）→ 拿到 PY 才有机会
跑 core_env.py ensure --seed。干净机器断网时 uv python install 全灭 exit 5，包里那份 0 网络的种子永远轮不到（鸡生蛋）。
这里造一个最小 Core 沙箱（假 uv / 假 curl / 假 core_env.py / 假种子）真跑一遍脚本：命中种子时不许有任何一次联网调用
（没有 uv python find/install/export，也没有 curl），ensure 必须收到 --seed-dir，最后由 env python 起 Core。

沙箱里全是桩，不联网、不装东西：假 uv / 假 curl 被调一次就记一笔并非 0 退出，所以「日志里有 uv / curl」就等于
「这一轮试图联网了」。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "macos" / "scripts" / "run_core.sh"
BASH = "/bin/bash"  # 用户机上就是 3.2：沙箱也按它跑，别只测开发机的 bash 5

# 假解释器：run_core 用「$PY -I core_env.py ensure …」跑依赖这一步，这里记一笔再把 core_env.py 当脚本执行（真身是 python，
# 沙箱里没有 python 可用也不想有）。种子里的解释器、装好的环境里的解释器都用这同一个桩。
PY_SHIM = """#!/bin/sh
# 假解释器：只认 run_core 的调用形状「-I <脚本> <参数…>」。
log="${SEED_FIXTURE_LOG:?}"
printf 'interp %s %s\\n' "$(basename "$0")" "$*" >> "$log"
[ "${1:-}" = "-I" ] && shift
exec /bin/sh "$@"
"""

# 假 core_env.py：把 ensure 收到的 --seed / --seed-dir / --uv 各是什么记下来，再把「起 Core 用哪个 python」打到 stdout
#（真身就是这么约定的）。单遍落位时 run_core 传的是 --seed-dir <stage>，不再传 --seed <tar>。
FAKE_CORE_ENV = """#!/bin/sh
# 假 core_env.py：只记参数、只吐 env python 路径，不装任何东西。
log="${SEED_FIXTURE_LOG:?}"
seed="-"; seed_dir="-"; uv="-"; prev=""
for a in "$@"; do
  case "$prev" in
    --uv) uv="$a" ;;
    --seed) seed="$a" ;;
    --seed-dir) seed_dir="$a" ;;
  esac
  case "$a" in
    --uv) prev="--uv" ;;
    --seed) prev="--seed" ;;
    --seed-dir) prev="--seed-dir" ;;
    *) prev="" ;;
  esac
done
printf 'ensure seed=%s seed-dir=%s uv=%s\\n' "$seed" "$seed_dir" "$uv" >> "$log"
printf '%s\\n' "${SEED_FIXTURE_PYTHON:?}"
exit 0
"""

# 假 env python：被 run_core exec 起 Core（真身是 pam.cli）。① 里它也可能被当成 PY 去跑 ensure，所以两种调用都要认。
FAKE_ENV_PY = """#!/bin/sh
# 假的环境解释器：记下这次调用；带 -I 的是跑 core_env.py ensure，不带的是被 exec 起的 Core。
log="${SEED_FIXTURE_LOG:?}"
if [ "${1:-}" = "-I" ]; then
  shift
  printf 'env-python -I %s\\n' "$*" >> "$log"
  exec /bin/sh "$@"
fi
printf 'core %s\\n' "$*" >> "$log"
exit 0
"""

# 假包内 uv：离线路径下一条都不该被调到，调到就是联网动作（uv python install / uv export / uv pip sync）。
FAKE_UV = """#!/bin/sh
# 假 uv：记一笔并非 0 退出。日志里出现 uv = 这一轮试图联网。
printf 'uv %s\\n' "$*" >> "${SEED_FIXTURE_LOG:?}"
exit 1
"""

# 假 curl：断网哨兵。run_core 只在种子用不上、回退在线路径时才用 curl 测速；沙箱里把它放在 PATH 最前面，
# 真被调用也出不了网，还能在日志里留下证据（离线用例断言一条 curl 都没有）。
FAKE_CURL = """#!/bin/sh
# 假 curl：记一笔并非 0 退出（等价于断网）。
printf 'curl %s\\n' "$*" >> "${SEED_FIXTURE_LOG:?}"
exit 7
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_seed(core: Path, manifest: dict, *, dot_prefix: bool = False) -> Path:
    """打一份种子：manifest.json（indent=1）+ 可执行 python/ + packages/，并像 package_core.sh 一样写出同级
    seed-manifest.json 旁证（内容与 tar 里的 manifest.json 一致）。

    dot_prefix：package_core.sh 也收一个装好的 runtime 目录直接 `tar -czf … -C <目录> .` 打包（成员带 ./ 前缀）；
    两种形状都由 run_core.sh 单遍解压到 .stage，旁证让它在解压前 1 ms 判完 lock_hash / platform / arch。"""
    root = core.parent / "seedroot"
    interp = _write(root / "python" / "bin" / "python3.12", PY_SHIM)
    assert interp.stat().st_mode & 0o100
    (root / "packages").mkdir(exist_ok=True)
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=1)
    (root / "manifest.json").write_text(manifest_text, encoding="utf-8")
    seed = core / "runtime-seed.tar.gz"
    if dot_prefix:
        subprocess.run(["/usr/bin/tar", "-czf", str(seed), "-C", str(root), "."], check=True)
    else:
        with tarfile.open(seed, "w:gz") as tf:
            tf.add(root / "manifest.json", arcname="manifest.json")
            tf.add(root / "python", arcname="python")
            tf.add(root / "packages", arcname="packages")
    (core / "seed-manifest.json").write_text(manifest_text, encoding="utf-8")
    return seed


def _sandbox(tmp_path: Path, *, seed_manifest: dict | None) -> dict:
    """最小 Core 沙箱：Core/run-core + core/uv.lock + 假 core_env.py + 假 bin/uv（可选种子）。"""
    core = tmp_path / "Core"
    (core / "bin").mkdir(parents=True)
    (core / "core" / "src" / "pam").mkdir(parents=True)
    shutil.copy2(SCRIPT, core / "run-core")  # 脚本从 dirname $0 认 RUNTIME，所以副本就放在 Core 根上
    lock = core / "core" / "uv.lock"
    lock.write_text("version = 1\n", encoding="utf-8")
    _write(core / "core" / "src" / "pam" / "core_env.py", FAKE_CORE_ENV)
    uv = _write(core / "bin" / "uv", FAKE_UV)
    env_py = _write(tmp_path / "env-python", FAKE_ENV_PY)
    netbin = tmp_path / "netbin"  # 比 /usr/bin 先命中：真走在线路径也出不了网，只会留下 curl 日志
    _write(netbin / "curl", FAKE_CURL)
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    (tmp_path / "tmp").mkdir()
    (tmp_path / "home").mkdir()
    manifest = {"lock_hash": hashlib.sha256(lock.read_bytes()).hexdigest()[:12], "platform": "darwin",
                "arch": platform.machine(), "python_rel": "python/bin/python3.12", "python_version": "3.12.11"}
    seed = None
    if seed_manifest is not None:
        seed = _make_seed(core, {**manifest, **seed_manifest})
    env = {
        "PATH": f"{netbin}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path / "tmp"),
        "PAM_STANDALONE": "1",
        "PAM_HOME": str(tmp_path / "pam"),
        "PAM_RUNTIME_DIR": str(tmp_path / "runtime"),
        "PAM_CAFFEINATE": str(tmp_path / "no-such-caffeinate"),  # 别让沙箱真起 caffeinate
        "SEED_FIXTURE_LOG": str(log),
        "SEED_FIXTURE_PYTHON": str(env_py),
    }
    return {"core": core, "uv": uv, "env_py": env_py, "log": log, "env": env, "seed": seed, "manifest": manifest}


def _run(sb: dict) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(sb["core"] / "run-core")], env=sb["env"], capture_output=True, text=True, timeout=180)


def _lines(sb: dict) -> list[str]:
    return [x for x in sb["log"].read_text(encoding="utf-8").splitlines() if x]


def _stage(sb: dict) -> Path:
    """run_core 单遍解压的落点：<runtime>/envs/<锁哈希>.stage（ensure 收到的 --seed-dir 就是它）。"""
    return Path(sb["env"]["PAM_RUNTIME_DIR"]) / "envs" / f"{sb['manifest']['lock_hash']}.stage"


def _network_lines(lines: list[str]) -> list[str]:
    """离线用例的哨兵：日志里出现 uv / curl 就说明这一轮试图联网（桩会立刻失败，真网络也出不去）。"""
    return [x for x in lines if x.startswith(("uv ", "curl "))]


def test_offline_seed_first_install_touches_no_network(tmp_path):
    """断网首装：本机没有装好的环境、包里有这份锁的种子 → 全程 0 次 uv/curl 调用，ensure 收到 --seed-dir
    （单遍解压，不再把整包解两遍），最后由 env python 起 Core。"""
    sb = _sandbox(tmp_path, seed_manifest={})
    p = _run(sb)
    lines = _lines(sb)
    assert p.returncode == 0, p.stderr
    assert "老种子包" not in p.stderr, f"这一版应走 seed-manifest.json 旁证：{p.stderr}"
    assert not _network_lines(lines), f"离线首装不该有任何联网调用：{lines}"
    stage = _stage(sb)
    assert f"ensure seed=- seed-dir={stage} uv={sb['uv']}" in lines, lines
    assert f"interp python3.12 -I {sb['core'] / 'core' / 'src' / 'pam' / 'core_env.py'} ensure" in " ".join(lines), \
        f"ensure 该用种子里的解释器跑，并带 -I（pam/ 目录里的 locale.py 不能盖掉标准库）：{lines}"
    assert f"core -m pam.cli serve --port 18820" in lines, f"最终 exec 的不是 env python：{lines}"
    assert not stage.exists(), "解种子的 .stage 没清掉"
    assert not list((tmp_path / "tmp").glob("pam-seed*")), "解种子的临时目录没清掉"


def test_ready_env_wins_and_seed_is_not_unpacked(tmp_path):
    """上一轮装好的环境（.ready + 解释器在）优先：不解种子、不碰 uv，ensure 用它自己的解释器确认后就起 Core。"""
    sb = _sandbox(tmp_path, seed_manifest={})
    ready = tmp_path / "runtime" / "envs" / sb["manifest"]["lock_hash"]
    _write(ready / "bin" / "python", PY_SHIM)
    (ready / ".ready").write_text("离线种子", encoding="utf-8")
    p = _run(sb)
    lines = _lines(sb)
    assert p.returncode == 0, p.stderr
    assert not _network_lines(lines), f"有装好的环境还去联网：{lines}"
    assert f"interp python -I {sb['core'] / 'core' / 'src' / 'pam' / 'core_env.py'} ensure" in " ".join(lines), lines
    assert "python3.12" not in " ".join(lines), f"有现成环境不该再解种子：{lines}"
    assert "core -m pam.cli serve --port 18820" in lines, lines
    assert not list((tmp_path / "tmp").glob("pam-seed*")), "用不上种子时临时目录也要清掉"


def test_seed_for_another_platform_falls_back_to_uv_with_same_error(tmp_path):
    """种子不是这台机器的（打包机是 linux 的）就当没有：走原来的在线路径，报错文案与 exit 5 不变。"""
    sb = _sandbox(tmp_path, seed_manifest={"platform": "linux"})
    p = _run(sb)
    lines = _lines(sb)
    assert p.returncode == 5, (p.returncode, p.stderr)
    assert "下载不了 Python 3.12（网络不通），联网后再启动一次。" in p.stderr, p.stderr
    assert any(x.startswith("uv python install") for x in lines), f"该回退到 uv 装 Python：{lines}"
    assert not [x for x in lines if x.startswith("ensure ")], f"没种子就不该跑 ensure：{lines}"
    assert not list((tmp_path / "tmp").glob("pam-seed*")), "用不上种子时临时目录也要清掉"


def test_seed_packed_from_a_runtime_dir_still_hits(tmp_path):
    """package_core.sh 直接收一个装好的 runtime 目录（`tar -C <目录> .`，成员带 ./ 前缀）并同步写 seed-manifest.json
    旁证：单遍解压到 .stage 照样命中，ensure 收到 --seed-dir，离线路径不变。"""
    sb = _sandbox(tmp_path, seed_manifest=None)
    _make_seed(sb["core"], sb["manifest"], dot_prefix=True)
    p = _run(sb)
    lines = _lines(sb)
    assert p.returncode == 0, p.stderr
    assert "老种子包" not in p.stderr, f"package_core 会同步写 seed-manifest.json，不该走老包回退：{p.stderr}"
    assert not _network_lines(lines), f"离线首装不该有任何联网调用：{lines}"
    stage = _stage(sb)
    assert f"ensure seed=- seed-dir={stage} uv={sb['uv']}" in lines, lines
    assert f"interp python3.12 -I {sb['core'] / 'core' / 'src' / 'pam' / 'core_env.py'} ensure" in " ".join(lines), lines
    assert "core -m pam.cli serve --port 18820" in lines, lines
    assert not stage.exists(), "解种子的 .stage 没清掉"


def test_old_seed_without_sidecar_still_hits(tmp_path):
    """老种子包没有 seed-manifest.json 旁证：run_core 从 tar 里读一次 manifest.json，仍走离线 --seed-dir（不联网）。"""
    sb = _sandbox(tmp_path, seed_manifest={})
    (sb["core"] / "seed-manifest.json").unlink()
    p = _run(sb)
    lines = _lines(sb)
    assert p.returncode == 0, p.stderr
    assert "包里没有 seed-manifest.json（老种子包）" in p.stderr, p.stderr
    assert not _network_lines(lines), f"老种子包也不该联网：{lines}"
    stage = _stage(sb)
    assert f"ensure seed=- seed-dir={stage} uv={sb['uv']}" in lines, lines
    assert not stage.exists(), "解种子的 .stage 没清掉"
    assert not list((tmp_path / "tmp").glob("pam-seed*")), "读老包 manifest 的临时目录没清掉"


def test_seed_and_ready_probe_run_before_find_python():
    """顺序即根因：种子 / 已装环境的探测必须在 find_python 之前，否则断网首装又回到「先联网装 Python」。"""
    code = [x for x in SCRIPT.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#")]
    first_seed = next(i for i, x in enumerate(code) if "runtime-seed.tar.gz" in x)
    first_ready = next(i for i, x in enumerate(code) if "/.ready" in x)
    first_python_call = next(i for i, x in enumerate(code) if "find_python)" in x)
    assert first_seed < first_python_call, "种子的探测跑到了 find_python 之后（断网首装又会 exit 5）"
    assert first_ready < first_python_call, "已装环境的探测跑到了 find_python 之后"


def test_script_is_present_and_executable_source():
    assert SCRIPT.is_file() and os.access(BASH, os.X_OK)
    assert "mktemp -d" in SCRIPT.read_text(encoding="utf-8")
