"""本机核的离线种子（pam/core_env.py 的 seed-pack / ensure --seed，docs/design/deps-mirror.md，D4 BUG-44 / NEW-10①）：

- 发版机器上 `seed-pack` 把 3.12 与 site-packages 打成一个 tar.gz；用户机器上 `ensure --seed` 解开就用，全程不联网。
- POSIX：解开后的 pyvenv.cfg 的 home 是**解压后本地 python 的绝对路径**，bin/python 是相对符号链接
  （NEW-10① 的根因：换个数据目录、换台机器照样起）。
- Windows：解开 = 用包里的 uv 以种子的解释器为基建一个**真 venv**（Scripts\\python.exe 是 venv 启动器），
  再把解释器整棵树搬进 venv、pyvenv.cfg 的 home rebase 到最终位置。RC-235e2e02 的真机 bug 就是这里曾把种子的
  裸 python.exe copy 进 Scripts\\：DLL 留在 python\\ 里 → 0xC0000135，且裸解释器不读 pyvenv.cfg → sys.prefix 变成 Scripts\\。
  这一支在 POSIX 上用 `monkeypatch core_env._IS_WIN` 跑（桩 uv 照抄真 uv 的「拒绝往非空目录建 venv」）。
- 没有种子、种子的 uv.lock 不是这一版、不是这台机器的、解开起不来：无缝回退按索引用 deps-mirror 装，端的感受不变；
  自检没过的半成品不留（.ready 只在做成之后写）。

这里的 python 是个 sh 脚本（真执行，不是 mock），造种子、解种子都只在本机临时目录里跑：不装 Python、不联网。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest

from pam import core_env

REQ = (
    "aiohttp==3.13.2 \\\n    --hash=sha256:aa\n"
    "mcp==1.2.0 \\\n    --hash=sha256:bb\n"
)
POLICY = core_env.load_policy()
PYPI = POLICY["indexes"][0]["simple"]

# 假 Python：seed-pack 问版本时报 3.12.8；其余（解开后的 `-c "import pam"` 自检）按 %d 退出。
FAKE_PY = """#!/bin/sh
case "$*" in
  *version_info*) echo 3.12.8 ;;
  *) exit %d ;;
esac
"""


class FakeUv:
    """uv 的命令照 test_core_env.py 的假 uv 应答；解种子时的自检（python -c "import pam"）真执行——
    那一下要走组装出来的符号链接，是不是真能起就是它说了算。认不出的 argv 直接报错：种子用得上时一次 uv 都不该跑
    （Windows 那一支例外：那边就是靠 `uv venv` 建的，见 FakeVenvUv）。"""

    def __init__(self, sync_ok=lambda src: True, installed=None):
        self.calls: list[list[str]] = []
        self.sync_ok = sync_ok
        self.installed = installed or {}

    def __call__(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[1:2] == ["export"]:
            Path(argv[argv.index("-o") + 1]).write_text(REQ)
            return 0, ""
        if argv[1:2] == ["venv"]:
            py = core_env.env_python(Path(argv[-1]))
            py.parent.mkdir(parents=True)
            py.write_text("")
            return 0, ""
        if argv[1:3] == ["cache", "dir"]:
            return 0, "/tmp/uv-cache-fake"
        if argv[1:3] == ["-c", "import pam"]:
            return core_env._run(argv, env)
        raise AssertionError(argv)

    def sync(self, argv: list[str], env: dict[str, str], guard) -> tuple[int, str, bool]:
        self.calls.append(argv)
        src = "wheels" if "--offline" in argv else argv[argv.index("--index-url") + 1]
        return (0, "", False) if self.sync_ok(src) else (2, "error: Failed to fetch: dns error", False)

    def sources(self) -> list[str]:
        return ["wheels" if "--offline" in c else c[c.index("--index-url") + 1] for c in self.calls if c[1:3] == ["pip", "sync"]]


# uv venv 写出来的 Scripts\python.exe：真 uv 拷的是 venv 启动器（它读 ../pyvenv.cfg 的 home 找 python312.dll、
# 把 sys.prefix 设成 venv 根）。这里的替身只做同一件事：home 指错了（比如还指着 .stage）就起不来。
VENV_LAUNCHER = """#!/bin/sh
dir=$(dirname "$0")
home=$(sed -n 's/^home = //p' "$dir/../pyvenv.cfg")
[ -n "$home" ] || { echo "pyvenv.cfg 里没有 home" >&2; exit 8; }
for n in python.exe python3.12 python3; do
  [ -e "$home/$n" ] && exit 0
done
echo "home 指的地方没有解释器：$home" >&2
exit 7
"""


class FakeVenvUv(FakeUv):
    """`uv venv` 的桩：照真 uv 的样子写出 Scripts\\python.exe（启动器）、空的 Lib\\site-packages、
    pyvenv.cfg（home = `--python` 给的那个解释器所在目录，外加 `uv = …` 的记号，windows/src/firewall.ts 认它）。
    真 uv 拒绝往非空目录里建 venv（"A directory already exists at"），这里照抄这条：实现要是直接往解压目录里建，这条就红。"""

    def __init__(self, venv_rc: int = 0):
        super().__init__()
        self.venv_rc = venv_rc
        self.venv_argv: list[str] | None = None

    def __call__(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        if argv[1:2] != ["venv"]:
            return super().__call__(argv, env)
        self.calls.append(argv)
        self.venv_argv = argv
        target = Path(argv[-1])
        if self.venv_rc != 0:
            return self.venv_rc, "error: Failed to create virtual environment\n  cause: 桩说这次建不出来\n"
        if target.exists() and any(target.iterdir()):
            return 2, f"error: Failed to create virtual environment\n  cause: A directory already exists at: {target}\n"
        base = Path(argv[argv.index("--python") + 1])
        py = core_env.env_python(target)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text(VENV_LAUNCHER)
        py.chmod(0o755)
        (target / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
        (target / "pyvenv.cfg").write_text(
            f"home = {base.parent}\nimplementation = CPython\nuv = 0.13.15\nversion_info = 3.12\n"
            "include-system-site-packages = false\n", encoding="utf-8")
        return 0, "Using CPython 3.12.8\nCreating virtual environment\n"


def offline(url: str, nbytes: int, timeout: float) -> tuple[float, str]:
    return 0.0, "nodename nor servname provided"


def reachable(url: str, nbytes: int, timeout: float) -> tuple[float, str]:
    return 1e6, ""


@pytest.fixture
def project(tmp_path) -> Path:
    p = tmp_path / "Core" / "core"
    p.mkdir(parents=True)
    (p / "uv.lock").write_text("version = 1\n")
    return p


def fake_python(root: Path, exe_exit: int = 0) -> Path:
    """一棵最小的 cpython 目录树：bin/python3.12 是个 sh 脚本（bin/python3 是它的符号链接）。"""
    d = root / "python" / "bin"
    d.mkdir(parents=True)
    exe = d / "python3.12"
    exe.write_text(FAKE_PY % exe_exit)
    exe.chmod(0o755)
    os.symlink("python3.12", d / "python3")
    return root / "python"


def make_venv(root: Path) -> Path:
    """装好了的 venv：site-packages 里放一个包。"""
    pkg = root / "venv" / "lib" / "python3.12" / "site-packages" / "aiohttp"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("__version__ = '3.13.2'\n")
    return root / "venv"


def build_seed(project: Path, tmp_path: Path, *, exe_exit: int = 0, lock_text: str | None = None, sub: str = "build") -> Path:
    """照打包机的样子打一份种子：解释器 + venv 在同一棵临时目录里。"""
    root = tmp_path / sub
    lock = root / "uv.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(lock_text if lock_text is not None else (project / "uv.lock").read_text())
    out = root / "runtime-seed.tar.gz"
    assert core_env.seed_pack(fake_python(root, exe_exit), make_venv(root), lock, out) == 0
    return out


def rewrite_manifest(archive: Path, **kv) -> None:
    """改种子里的 manifest.json（造「别的机器的种子」）。"""
    with tarfile.open(archive) as tf:
        members = [(m, tf.extractfile(m).read() if m.isfile() else None) for m in tf.getmembers()]
    man = json.loads(next(body for m, body in members if m.name == core_env.SEED_MANIFEST))
    man.update(kv)
    tmp = archive.with_name(archive.name + ".new")
    with tarfile.open(tmp, "w:gz") as tf:
        for m, body in members:
            if m.name == core_env.SEED_MANIFEST:
                body = json.dumps(man).encode()
                m.size = len(body)
            tf.addfile(m, None if body is None else io.BytesIO(body))
    os.replace(tmp, archive)


def other_machine() -> tuple[str, str]:
    """一个确定不是这台机器的 (platform, arch)。

    种子能不能用是拿 (sys.platform, platform.machine()) 和 manifest 精确比对的（core_env._seed_install），
    所以「别的机器」必须按本机反推：写死 linux/x86_64 在 Linux x86_64 的 CI 上就是本机，用例会退化成「种子用得上、一次 uv 都不跑」。
    优先换平台（更像真场景：Mac 上打的种子拿到 Linux 用），万一跑在别的系统上就同平台换架构。"""
    here = (sys.platform, core_env._arch())
    for cand in (("linux", "x86_64"), ("darwin", "arm64"), ("win32", "AMD64")):
        if cand[0] != here[0]:
            return cand
    return (here[0], "aarch64" if here[1] != "aarch64" else "x86_64")


def env_dir(project: Path, runtime: Path) -> Path:
    return runtime / "envs" / core_env.lock_hash(project)


def status(runtime: Path) -> dict:
    return json.loads((runtime / core_env.STATUS).read_text())


def install(project: Path, runtime: Path, seed: Path | None = None, *, uv=None, run=None,
            probe=reachable, sync=None, seed_dir: Path | None = None) -> Path:
    uv = uv if uv is not None else FakeUv()
    return core_env.ensure("uv", project, runtime, None, POLICY, seed=seed, seed_dir=seed_dir, probe=probe,
                           run=run if run is not None else uv, sync=sync if sync is not None else uv.sync,
                           log=lambda s: None)


def extract_seed(archive: Path, dest: Path) -> Path:
    """照壳（windows/src/local-core.ts）的做法：系统 tar 一次把整包解到 dest。
    之后 ensure --seed-dir dest 不许再碰 tar —— 那是 P2 里 187s → ~35s 省下来的那一遍。"""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tf:
        tf.extractall(dest, filter="data")
    return dest


def test_seed_installs_without_network_and_relocates(project, tmp_path):
    """种子解开就是这一版的环境：不跑 uv、不探速、不下载；pyvenv.cfg 的 home 是解压后本地 python 的绝对路径。"""
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "home" / "runtime"
    uv = FakeUv()
    py = install(project, runtime, archive, uv=uv)

    env = env_dir(project, runtime)
    assert py == core_env.env_python(env) and py.exists()
    assert [c for c in uv.calls if c[1:3] != ["-c", "import pam"]] == [], "种子用得上时一次 uv / 一次下载都没有"
    h = core_env.lock_hash(project)
    assert status(runtime) | {"at": 0} == {"ok": True, "env": h, "wanted": h, "source": core_env.SEED_SOURCE, "at": 0}
    assert (env / core_env.READY).read_text() == core_env.SEED_SOURCE

    home = dict(ln.split(" = ", 1) for ln in (env / "pyvenv.cfg").read_text().splitlines())["home"]
    assert Path(home) == (env / "python" / "bin").resolve(), "home 指向解压出来的那份 python（NEW-10①：不是打包机的路径）"
    assert Path(home).is_dir() and ".tmp" not in home
    assert os.readlink(env / "bin" / "python") == "../python/bin/python3.12", "相对符号链接：整棵树搬到哪都能用"
    assert (env / "lib" / "python3.12" / "site-packages" / "aiohttp" / "__init__.py").is_file()
    assert not (env / "packages").exists(), "包已经归到 lib/python3.x/site-packages"
    assert sorted(p.name for p in (runtime / "envs").iterdir()) == [".lock", h], "解压用的 .tmp 不留"


def test_windows_seed_builds_a_real_venv_with_the_bundled_uv(project, tmp_path, monkeypatch):
    """Windows 那一支（RC-235e2e02 的根因）：解压到 .stage → 用包里的 uv 建真 venv → 解释器整棵树搬进 venv →
    Scripts\\python.exe 是 uv 的启动器（不是种子里的裸 python.exe）→ pyvenv.cfg 的 home 指向种子 python 目录的最终位置。
    sunny 上断网首装挂掉，就是因为原来往 Scripts\\ 拷了裸 python.exe（0xC0000135 + sys.prefix 变成 Scripts\\）。"""
    monkeypatch.setattr(core_env, "_IS_WIN", True)
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "runtime"
    h = core_env.lock_hash(project)
    env = env_dir(project, runtime)
    uv = FakeVenvUv()
    py = install(project, runtime, archive, uv=uv)

    assert py == env / "Scripts" / "python.exe" and py.is_file()
    # 直接在最终路径建空 venv，自检后不再给整个目录改名。
    assert uv.venv_argv[1:4] == ["venv", "--no-project", "--python"], uv.venv_argv
    assert Path(uv.venv_argv[4]) == env.with_name(h + ".stage") / "python" / "bin" / "python3.12"
    assert uv.venv_argv[5] == str(env)
    # 拷的是启动器：启动器自己起得来，而且和种子里的裸解释器不是一份东西
    assert py.read_text() == VENV_LAUNCHER and core_env._run([str(py), "-c", "import pam"], dict(os.environ))[0] == 0
    seed_py = env / "python" / "bin" / "python3.12"
    assert seed_py.is_file() and seed_py.read_text() != VENV_LAUNCHER, "解释器整棵树搬进 venv 的 python/"
    # pyvenv.cfg 的 home 指向种子 python 目录（最终位置，不是 .stage / .tmp），uv 的记号留着给防火墙认启动器
    cfg = dict(ln.split(" = ", 1) for ln in (env / "pyvenv.cfg").read_text().splitlines() if " = " in ln)
    assert Path(cfg["home"]) == env / "python" / "bin", cfg
    assert ".stage" not in cfg["home"] and ".tmp" not in cfg["home"]
    assert cfg.get("uv") == "0.13.15"
    # 包并进 venv 的 site-packages；自检只跑一次（uv venv 一次、python 一次）；.stage / .tmp 不留
    assert (env / "Lib" / "site-packages" / "aiohttp" / "__init__.py").is_file() and not (env / "packages").exists()
    assert [c[1:3] for c in uv.calls] == [["venv", "--no-project"], ["-c", "import pam"]], uv.calls
    assert uv.calls[-1][0] == str(py)
    assert sorted(p.name for p in (runtime / "envs").iterdir()) == [".lock", h]
    assert (env / core_env.READY).read_text() == core_env.SEED_SOURCE
    assert status(runtime) | {"at": 0} == {"ok": True, "env": h, "wanted": h, "source": core_env.SEED_SOURCE, "at": 0}


def test_windows_seed_that_cannot_build_a_venv_leaves_nothing_behind(project, tmp_path, monkeypatch):
    """Windows 上 uv venv 建不出来：种子算用不上（原因进 tried），.stage / .tmp 都不留，照旧回退在线装。"""
    monkeypatch.setattr(core_env, "_IS_WIN", True)
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "offline"
    with pytest.raises(RuntimeError) as e:
        install(project, runtime, archive, uv=FakeVenvUv(venv_rc=2), probe=offline)
    assert "离线种子用不上（uv 建 venv 失败（退出码 2）" in str(e.value)
    assert [p.name for p in (runtime / "envs").iterdir() if p.is_dir()] == [], ".stage / .tmp / 正式目录都不留"
    uv = FakeUv()
    install(project, tmp_path / "runtime", archive, uv=uv)
    assert uv.sources() == [PYPI]


def test_the_assembled_environment_really_runs_from_where_it_was_unpacked(project, tmp_path):
    """真拿解开的 bin/python 跑一次（符号链接 + pyvenv.cfg 都是组装出来的），换两个数据目录都行。"""
    archive = build_seed(project, tmp_path)
    for name in ("one", "two"):
        runtime = tmp_path / name / "runtime"
        py = install(project, runtime, archive, run=core_env._run)
        assert core_env._run([str(py), "-c", "import pam"], dict(os.environ))[0] == 0
        assert py.resolve() == (env_dir(project, runtime) / "python" / "bin" / "python3.12").resolve()


def test_second_start_reuses_the_installed_environment(project, tmp_path):
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "runtime"
    py = install(project, runtime, archive)
    uv = FakeUv()
    assert install(project, runtime, archive, uv=uv) == py and uv.calls == [], "已经 .ready：下次启动什么都不做"


def test_a_ready_environment_wins_over_the_seed(project, tmp_path):
    """目录里已经装好过一版（.ready 在）：种子连读都不读。"""
    runtime = tmp_path / "runtime"
    env = env_dir(project, runtime)
    core_env.env_python(env).parent.mkdir(parents=True)
    core_env.env_python(env).write_text("")
    (env / core_env.READY).write_text("PyPI")
    uv = FakeUv()
    assert install(project, runtime, tmp_path / "nope.tar.gz", uv=uv) == core_env.env_python(env)
    assert uv.calls == [] and (env / core_env.READY).read_text() == "PyPI"


def test_without_a_seed_it_is_the_same_deps_mirror_install(project, tmp_path):
    uv = FakeUv()
    py = install(project, tmp_path / "runtime", None, uv=uv)
    assert uv.sources() == [PYPI] and status(tmp_path / "runtime")["source"] == "PyPI"
    assert py == core_env.env_python(env_dir(project, tmp_path / "runtime"))


def test_a_missing_seed_file_is_said_and_falls_back(project, tmp_path):
    runtime = tmp_path / "runtime"
    with pytest.raises(RuntimeError) as e:
        install(project, runtime, tmp_path / "nope.tar.gz", probe=offline)
    assert f"没有离线种子（{tmp_path / 'nope.tar.gz'}）" in str(e.value)
    assert status(runtime)["ok"] is False and not env_dir(project, runtime).exists()


def test_a_seed_from_another_uv_lock_falls_back(project, tmp_path):
    """uv.lock 变了：种子里那套包不是这一版要的，按索引装（不拿旧包凑）。"""
    archive = build_seed(project, tmp_path, lock_text="version = 2\n")
    uv = FakeUv()
    install(project, tmp_path / "runtime", archive, uv=uv)
    assert uv.sources() == [PYPI]
    with pytest.raises(RuntimeError) as e:
        install(project, tmp_path / "offline", archive, probe=offline)
    assert "离线种子用不上（种子里的依赖不是这一版（uv.lock 变了））" in str(e.value)


def test_a_seed_for_another_machine_falls_back(project, tmp_path):
    """别的系统 / 架构的种子不装：改走索引装（「别的机器」按本机反推，不写死 linux/x86_64）。"""
    archive = build_seed(project, tmp_path)
    plat, arch = other_machine()
    rewrite_manifest(archive, platform=plat, arch=arch)
    uv = FakeUv()
    install(project, tmp_path / "runtime", archive, uv=uv)
    assert uv.sources() == [PYPI], "别的系统 / 架构的种子不装"
    with pytest.raises(RuntimeError) as e:
        install(project, tmp_path / "offline", archive, probe=offline)
    assert f"种子是 {plat}/{arch} 的" in str(e.value)


def test_a_seed_whose_python_does_not_start_leaves_nothing_behind(project, tmp_path):
    """自检 import pam 不过：不写 .ready、不留半成品（.tmp 和正式目录都不留 = 不存在），照旧按索引装。"""
    archive = build_seed(project, tmp_path, exe_exit=1)
    runtime = tmp_path / "offline"
    with pytest.raises(RuntimeError) as e:
        install(project, runtime, archive, probe=offline)
    assert "解开的 python 起不来" in str(e.value)
    assert [p.name for p in (runtime / "envs").iterdir() if p.is_dir()] == [], "自检没过的半成品（.tmp / 正式目录）都不留"
    uv = FakeUv()
    install(project, tmp_path / "runtime", archive, uv=uv)
    assert uv.sources() == [PYPI]


def test_seed_pack_needs_a_python_and_site_packages(tmp_path):
    lock = tmp_path / "uv.lock"
    lock.write_text("version = 1\n")
    only_venv = tmp_path / "a"
    make_venv(only_venv)
    assert core_env.seed_pack(tmp_path / "a" / "nope", only_venv / "venv", lock, tmp_path / "s1.tar.gz") == 2
    only_py = tmp_path / "b"
    fake_python(only_py)
    assert core_env.seed_pack(only_py / "python", only_py / "nope", lock, tmp_path / "s2.tar.gz") == 2
    assert not (tmp_path / "s1.tar.gz").exists() and not (tmp_path / "s2.tar.gz").exists()


def test_seed_pack_writes_the_manifest_the_unpacker_needs(project, tmp_path):
    archive = build_seed(project, tmp_path)
    with tarfile.open(archive) as tf:
        names = {m.name.split("/")[0] for m in tf.getmembers()}
        man = json.loads(tf.extractfile(core_env.SEED_MANIFEST).read())
    assert names == {core_env.SEED_MANIFEST, core_env.SEED_PYTHON, core_env.SEED_PACKAGES}
    assert man == {"lock_hash": core_env.lock_hash(project), "platform": sys.platform, "arch": core_env._arch(),
                   "python_rel": "python/bin/python3.12", "python_version": "3.12.8"}


def test_main_plumbs_seed_pack_and_seed(project, tmp_path, monkeypatch):
    archive = build_seed(project, tmp_path)
    assert core_env.main(["seed-pack", "--python", str(tmp_path / "build" / "python"), "--venv", str(tmp_path / "build" / "venv"),
                          "--lock", str(project / "uv.lock"), "--out", str(tmp_path / "again.tar.gz")]) == 0
    assert (tmp_path / "again.tar.gz").is_file()

    seen = {}
    monkeypatch.setattr(core_env, "ensure", lambda *a, **kw: seen.update(kw) or tmp_path / "py")
    argv = ["ensure", "--uv", "/x/uv", "--project", str(project), "--runtime", str(tmp_path / "runtime"), "--seed", str(archive)]
    assert core_env.main(argv) == 0 and seen["seed"] == archive


# ---- --seed-dir：单遍落位（P2：187s 三遍解压 → 一次解压）----
# 壳用系统 tar 把整包一次解到 <runtime>/envs/<哈希>.stage，再拿 <stage>/<python_rel> 跑 ensure --seed-dir <stage>。
# 这一支的关键不是「跑得通」，而是「tar 一次都不碰」：所以下面的用例直接把 core_env.tarfile.open 换成炸雷。

def no_tar(*_a, **_kw):
    raise AssertionError("--seed-dir 这一支不该再解一次 tar（P2：那一遍正是要省掉的 120s）")


def test_seed_dir_lands_without_touching_the_tar_once(project, tmp_path, monkeypatch):
    """已解好的目录直接落位：0 次解压、0 次 uv、目录搬空、原子改名后 .tmp 不留。"""
    archive = build_seed(project, tmp_path)
    stage = extract_seed(archive, tmp_path / "stage")
    runtime = tmp_path / "runtime"
    uv = FakeUv()
    monkeypatch.setattr(core_env.tarfile, "open", no_tar)  # 再解一遍 tar 就红
    # 种子包路径故意给一个不存在的：只要它去读 tar，这条用例就红
    py = install(project, runtime, tmp_path / "gone.tar.gz", uv=uv, seed_dir=stage)

    env = env_dir(project, runtime)
    assert py == core_env.env_python(env) and py.exists()
    assert [c for c in uv.calls if c[1:3] != ["-c", "import pam"]] == [], "命中已解好的树：一次 uv / 一次下载都没有"
    assert status(runtime) | {"at": 0} == {"ok": True, "env": core_env.lock_hash(project), "wanted": core_env.lock_hash(project),
                                          "source": core_env.SEED_SOURCE, "at": 0}
    assert (env / core_env.READY).read_text() == core_env.SEED_SOURCE
    # 形状与 --seed 那一支完全一致（同一个 bin/python 相对符号链接、home 指向本地那份 python）
    assert os.readlink(env / "bin" / "python") == "../python/bin/python3.12"
    home = dict(ln.split(" = ", 1) for ln in (env / "pyvenv.cfg").read_text().splitlines())["home"]
    assert Path(home) == (env / "python" / "bin").resolve() and ".tmp" not in home
    assert (env / "lib" / "python3.12" / "site-packages" / "aiohttp" / "__init__.py").is_file()
    # 原子改名：正式目录在、.tmp 不在；解好的目录被搬空（只剩 manifest.json，壳的 finally 会整个删掉）
    assert sorted(p.name for p in (runtime / "envs").iterdir()) == [".lock", core_env.lock_hash(project)]
    assert not (stage / core_env.SEED_PYTHON).exists() and not (stage / core_env.SEED_PACKAGES).exists()
    assert (stage / core_env.SEED_MANIFEST).is_file()


def test_seed_dir_at_the_stage_path_the_shell_extracts_to(project, tmp_path, monkeypatch):
    """壳解到的位置就是 core_env 自己的 .stage（<runtime>/envs/<哈希>.stage）：原地用，不删调用方刚解出来的树。"""
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "runtime"
    h = core_env.lock_hash(project)
    stage = extract_seed(archive, runtime / "envs" / (h + ".stage"))
    monkeypatch.setattr(core_env.tarfile, "open", no_tar)
    py = install(project, runtime, seed_dir=stage)

    env = env_dir(project, runtime)
    assert py == core_env.env_python(env) and py.exists()
    assert sorted(p.name for p in (runtime / "envs").iterdir()) == [".lock", h], ".stage 搬空后删掉，不留半成品"
    assert not (runtime / "envs" / (h + ".tmp")).exists()


def test_a_missing_seed_dir_is_said_and_falls_back(project, tmp_path):
    runtime = tmp_path / "runtime"
    with pytest.raises(RuntimeError) as e:
        install(project, runtime, seed_dir=tmp_path / "nope", probe=offline)
    assert f"没有解好的种子目录（{tmp_path / 'nope'}）" in str(e.value)
    assert status(runtime)["ok"] is False and not env_dir(project, runtime).exists()


def test_a_seed_dir_from_another_uv_lock_falls_back(project, tmp_path, monkeypatch):
    """解好的树也是上一次打的那一版（uv.lock 变了）：不当这一版用，回在线路径，理由进 tried。"""
    archive = build_seed(project, tmp_path, lock_text="version = 2\n")
    stage = extract_seed(archive, tmp_path / "stage")
    uv = FakeUv()
    install(project, tmp_path / "runtime", uv=uv, seed_dir=stage)
    assert uv.sources() == [PYPI]
    with pytest.raises(RuntimeError) as e:
        install(project, tmp_path / "offline", probe=offline, seed_dir=stage)
    assert "离线种子用不上（种子里的依赖不是这一版（uv.lock 变了））" in str(e.value)


@pytest.mark.parametrize("bootstrap", [False, True], ids=["offline-check", "desktop-shell"])
def test_seed_dir_on_windows_builds_a_real_venv(project, tmp_path, monkeypatch, bootstrap):
    """自证从外部解释器启动，壳从 .stage 启动。两条路径均在最终位置自检，之后只发布 .ready。"""
    monkeypatch.setattr(core_env, "_IS_WIN", True)
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "runtime"
    h = core_env.lock_hash(project)
    env = env_dir(project, runtime)
    stage = extract_seed(archive, env.with_suffix(".stage") if bootstrap else tmp_path / "stage")
    base = stage / core_env.SEED_PYTHON / "bin" / "python3.12"
    if bootstrap:
        monkeypatch.setattr(sys, "executable", str(base))
    env.mkdir(parents=True)
    (env / "incomplete").touch()  # 上次中断，没写 .ready 的目录要先清理
    uv = FakeVenvUv()
    monkeypatch.setattr(core_env.tarfile, "open", no_tar)
    replace = os.replace

    def deny_directory_replace(src, dst):
        if Path(src).is_dir():
            raise PermissionError("[WinError 5] 拒绝访问")
        return replace(src, dst)

    def run(argv, environ):
        assert not (env / core_env.READY).exists()
        if argv[1:3] == ["-c", "import pam"]:
            assert Path(argv[0]) == core_env.env_python(env)
            assert base.is_file() == bootstrap
        return uv(argv, environ)

    monkeypatch.setattr(os, "replace", deny_directory_replace)
    py = install(project, runtime, uv=uv, seed_dir=stage, run=run, probe=offline)

    assert py == env / "Scripts" / "python.exe" and py.is_file()
    assert uv.venv_argv[1:4] == ["venv", "--no-project", "--python"], uv.venv_argv
    assert Path(uv.venv_argv[4]) == base and uv.venv_argv[5] == str(env)
    assert uv.calls == [uv.venv_argv, [str(py), "-c", "import pam"]]
    assert (env / core_env.READY).read_text() == status(runtime)["source"] == core_env.SEED_SOURCE
    cfg = dict(ln.split(" = ", 1) for ln in (env / "pyvenv.cfg").read_text().splitlines() if " = " in ln)
    assert Path(cfg["home"]) == env / "python" / "bin", "home 落在最终位置，不是 .stage / .tmp"
    assert not (env / core_env.SEED_PACKAGES).exists()
    assert sorted(p.name for p in (runtime / "envs").iterdir()) == [".lock", h] + ([h + ".stage"] if bootstrap else [])
    assert base.is_file() == bootstrap  # 壳的引导解释器要等 ensure 退出后再由壳清理


def test_windows_seed_access_denied_does_not_publish_or_download(project, tmp_path, monkeypatch):
    monkeypatch.setattr(core_env, "_IS_WIN", True)
    archive = build_seed(project, tmp_path)
    runtime = tmp_path / "runtime"
    uv = FakeVenvUv()

    def denied(*args):
        raise PermissionError("[WinError 5] 拒绝访问")

    monkeypatch.setattr(core_env, "_rebase_pyvenv_cfg", denied)
    with pytest.raises(PermissionError, match="WinError 5"):
        install(project, runtime, archive, uv=uv)
    assert uv.calls == [uv.venv_argv]
    assert not env_dir(project, runtime).exists()
    assert not (runtime / core_env.STATUS).exists()


def test_main_plumbs_seed_dir(project, tmp_path, monkeypatch):
    """命令行认得 --seed-dir，并原样交给 ensure（壳是这么调的：<stage>/<python_rel> core_env.py ensure --seed-dir <stage>）。"""
    archive = build_seed(project, tmp_path)
    stage = extract_seed(archive, tmp_path / "stage")
    seen = {}
    monkeypatch.setattr(core_env, "ensure", lambda *a, **kw: seen.update(kw) or tmp_path / "py")
    argv = ["ensure", "--uv", "/x/uv", "--project", str(project), "--runtime", str(tmp_path / "runtime"),
            "--seed-dir", str(stage)]
    assert core_env.main(argv) == 0 and seen["seed_dir"] == stage and seen["seed"] is None
