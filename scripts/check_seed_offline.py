#!/usr/bin/env python3
"""干什么：打完带离线种子的桌面包之后，在隔离临时空目录 + UV_OFFLINE=1 + 无效代理下把「用户断网首装」这条路
真跑一遍，10 秒量级内跑不通就非 0 退出、阻断打包（P2 回归 / 跨路契约第 5 条「离线种子单遍落位」）。

用法（CLI 严格这一条，W06 的 build_app.sh 与 windows/scripts/build_{win,linux}.mjs 都按它调）：
  python3 scripts/check_seed_offline.py --seed-dir <含 runtime-seed.tar.gz 与 seed-manifest.json 的目录>

流程（任一失败 → 明确中文原因 + 非 0 退出）：
  1. 读 <seed-dir>/seed-manifest.json，硬校验 lock_hash / platform / arch 与这一版对得上
     （lock_hash 取自同目录 core/uv.lock 的前 12 位，和 core_env.py 的 lock_hash() 同一算法）；
  2. 与 tar 内 manifest.json 逐字段比对（跨路契约第 5 条：两份必须一致，否则端上解开的种子和清单说的不是一回事）；
  3. 在隔离临时空目录里**单遍**解压 runtime-seed.tar.gz（只解一次，不解两遍）；
  4. 调 core_env.py ensure --seed-dir <stage> --project <core> --runtime <临时 runtime>（跳过二次解压原地落位）；
  5. 用落位出来的 <env_python> 跑 `-c "import pam"`（和启动脚本同一条 PYTHONPATH）；
  6. 全程 UV_OFFLINE=1 + HTTP(S)_PROXY/_ALL_PROXY 指到 127.0.0.1:9（连不上、会立刻失败，不会挂住），
     总时长超过 --budget-s（默认 10 秒）也算失败。

为什么值得这一步：0xC0000135（STATUS_DLL_NOT_FOUND）、种子里的 python 起不来、种子和 uv.lock 不是一版、
清单 hash 对不上——这些在打包机上全都能当场看见，漏到真机就是「断网首装必失败」。

为什么不用 --seed（老实现）：--seed 会在 ensure 里把 tar 再解一遍（187s → 35s 的那次收敛就是为了去掉这一遍），
本条自证要卡的正是「单遍落位」这条路。core_env.py 还没接 --seed-dir 的树上，才用 --legacy-seed 显式降级跑老路
（降级会在输出里喊出来，不当成通过）。

参数（都可选，默认值就是发版时该用的那套）：
  --seed-dir DIR      含 runtime-seed.tar.gz 与 seed-manifest.json 的目录（打包产物的 Core 目录）
  --core-env PATH     用哪份 core_env.py；默认先找 <seed-dir>/core/src/pam/core_env.py，没有就用仓库那份
  --project DIR       有 uv.lock 的 pyproject 目录；默认由 --core-env 的位置推（<core>/src/pam/core_env.py → <core>）
  --runtime DIR       临时 runtime 目录（默认在临时目录里新开一个，跑完删掉）
  --uv PATH           包内 uv；默认 <seed-dir>/bin/uv(.exe) → PATH 里的 uv
  --budget-s SECONDS  总时长上限，默认 10；<=0 表示不限时
  --platform PLAT     种子目标平台（win32/linux/darwin），默认本机 sys.platform
  --arch ARCH         种子目标架构，默认本机 platform.machine()
  --strict-target     --platform/--arch 与本机不同也照样跑（跑不了就失败）；不给时跨平台出包只大声告警并跳过
  --legacy-seed       core_env.py 没有 --seed-dir 时，显式降级用 --seed <tar> 跑老路
  --keep-stage        失败/成功后都留着解压目录与 runtime（排查用，默认删）

退出码：0 通过（或跨平台出包按约定跳过）；1 自证失败；2 用法/输入缺失；3 core_env.py 不支持 --seed-dir。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform as host_platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SEED_TAR = "runtime-seed.tar.gz"
SEED_MANIFEST = "seed-manifest.json"
TAR_MANIFEST = "manifest.json"
PY_FIELDS = ("lock_hash", "platform", "arch", "python_rel", "python_version")
BOGUS_PROXY = "http://127.0.0.1:9"  # 立刻连不上的代理：任何想联网的步骤当场失败，而不是挂到超时
DEFAULT_BUDGET_S = 10.0  # P2：首装从 187s 收到 ~35s，打包后这一步必须是 10 秒量级
REPO = Path(__file__).resolve().parents[1]


class Fail(Exception):
    """自证失败：msg 是给人看的中文原因，code 是退出码。"""

    def __init__(self, msg: str, code: int = 1) -> None:
        super().__init__(msg)
        self.msg, self.code = msg, code


def _utf8_stdout() -> None:
    """Windows 控制台默认 GBK：打印 ✓ / 中文路径会 UnicodeEncodeError 把整个自证判失败（真机踩过）。
    这里把 stdout/stderr 统一改成 UTF-8 + replace，子进程也强制 UTF-8 解码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def say(msg: str) -> None:
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        # 控制台编码怎么都改不掉时，直接写 UTF-8 字节，别让一句日志把自证判失败
        sys.stdout.buffer.write((msg + "\n").encode("utf-8", "replace"))
        sys.stdout.buffer.flush()


def clock_left(clock: tuple[float, float]) -> float:
    start, budget = clock
    return float("inf") if budget <= 0 else budget - (time.monotonic() - start)


def clock_used(clock: tuple[float, float]) -> float:
    return time.monotonic() - clock[0]


def need_time(clock: tuple[float, float], what: str) -> float:
    """还剩多少时间；已经超了就当场失败，别让一步拖到天荒地老。"""
    left = clock_left(clock)
    if left <= 0:
        raise Fail(f"总时长已用 {clock_used(clock):.2f}s，超出预算 {clock[1]:.2f}s（{what}）："
                   f"断网自证必须是 {DEFAULT_BUDGET_S:.0f} 秒量级，慢慢来就是真机上首装慢")
    return left


def lock_hash(project: Path) -> str:
    """与 core_env.py 的 lock_hash() 同一算法：uv.lock 的 sha256 前 12 位。"""
    lock = project / "uv.lock"
    if not lock.is_file():
        raise Fail(f"{project} 下没有 uv.lock：算不出这一版的 lock_hash，没法核对种子是不是这一版依赖的")
    return hashlib.sha256(lock.read_bytes()).hexdigest()[:12]


def read_json(path: Path, what: str) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Fail(f"读不了{what} {path}：{e}") from None
    if not isinstance(doc, dict):
        raise Fail(f"{what} {path} 不是 JSON 对象（应是 {{{', '.join(PY_FIELDS)}}}）")
    return doc


def check_manifest(man: dict, want_lock: str, want_platform: str, want_arch: str, where: str) -> None:
    """三个硬字段：依赖版本、平台、架构。缺一个都别往下走——端上就是靠它们决定用不用这份种子。"""
    miss = [f for f in PY_FIELDS if not str(man.get(f) or "").strip()]
    if miss:
        raise Fail(f"{where} 缺字段 {', '.join(miss)}：种子清单不完整，ensure 会在端上静默跳过它（首装退回联网）")
    if man["lock_hash"] != want_lock:
        raise Fail(f"{where} 的 lock_hash={man['lock_hash']} ≠ 这一版 uv.lock 的 {want_lock}："
                   f"种子里的依赖不是这一版（改了 uv.lock 就得重打种子）")
    if (man["platform"], man["arch"]) != (want_platform, want_arch):
        raise Fail(f"{where} 是 {man['platform']}/{man['arch']} 的种子，要的是 {want_platform}/{want_arch}："
                   f"平台/架构不对的种子端上一定跳过（首装退回联网，断网就装不上）")


def compare_with_tar_manifest(tar: Path, outer: dict) -> None:
    """跨路契约第 5 条：打包产出的 seed-manifest.json 必须与 tar 内 manifest.json 一致。"""
    try:
        with tarfile.open(tar, "r:gz") as tf:
            fp = tf.extractfile(TAR_MANIFEST)
            inner = json.loads(fp.read()) if fp is not None else None
    except (OSError, tarfile.TarError, ValueError) as e:
        raise Fail(f"读不了 {tar} 里的 {TAR_MANIFEST}：{e}") from None
    if not isinstance(inner, dict):
        raise Fail(f"{tar} 里没有 {TAR_MANIFEST}：这份种子 ensure 用不上（端上会静默跳过）")
    diff = [f"{f}（清单 {outer.get(f)!r} / tar 内 {inner.get(f)!r}）" for f in PY_FIELDS
            if str(outer.get(f) or "") != str(inner.get(f) or "")]
    if diff:
        raise Fail(f"同目录 {SEED_MANIFEST} 与 tar 内 {TAR_MANIFEST} 不一致：{'；'.join(diff)}"
                   f"（打包时两份要同源写出，契约第 5 条）")


def extract_once(tar: Path, dest: Path) -> None:
    """单遍解压：先按成员名/链接目标挡掉越界，再解。只解这一次（--seed-dir 的意义就在这里）。"""
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(tar, "r:gz") as tf:
            for m in tf.getmembers():
                p = Path(m.name)
                if p.is_absolute() or ".." in p.parts:
                    raise Fail(f"种子里有越界路径 {m.name}：拒绝解压")
                if m.issym() or m.islnk():
                    target = Path(m.linkname)
                    if target.is_absolute():
                        raise Fail(f"种子里的链接是绝对路径 {m.name} -> {m.linkname}：换台机器就断，拒绝解压")
                    # 相对链接要按「链接自己所在的目录」解析后再判越界：python/share/terminfo/1/x -> ../a/y
                    # 是解压后仍在包内的正常写法（../ 出现在中间不等于跑出包外）
                    resolved = os.path.normpath(os.path.join(os.path.dirname(m.name), m.linkname))
                    if resolved == ".." or resolved.startswith("../"):
                        raise Fail(f"种子里的链接指向包外 {m.name} -> {m.linkname}（解析为 {resolved}）：拒绝解压")
            # 上面已经自己按成员名/链接目标挡过越界（含「相对链接按链接所在目录解析」），
            # 不再交给 tarfile 的 data 过滤器：它对 python/share/terminfo/1/x -> ../a/y 这类
            # 合法写法会按「相对解压根」解析，误判成越界（daheng 实测直接拒绝解压）。
            try:
                tf.extractall(dest, filter="fully_trusted")
            except TypeError:  # py3.11 及更早没有 filter 参数；上面已经按成员名挡过
                tf.extractall(dest)
    except (OSError, tarfile.TarError) as e:
        raise Fail(f"解压 {tar} 失败：{e}") from None


def offline_env() -> dict[str, str]:
    """断网自证的环境：uv 离线 + 所有代理指到 127.0.0.1:9（连不上、立刻报错，不挂住）。
    PYTHONPATH 与 site 相关变量一律不动（要的就是「干净机器上首装」那份环境）。"""
    env = dict(os.environ)
    env["UV_OFFLINE"] = "1"
    env["UV_PYTHON_DOWNLOADS"] = "never"  # 断网时别去下解释器，直接报错
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[k] = BOGUS_PROXY
    for k in ("NO_PROXY", "no_proxy"):
        env[k] = ""
    env.pop("VIRTUAL_ENV", None)  # 别把构建机的 venv 带进自证
    env.pop("PYTHONPATH", None)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run(cmd: list[str], clock: tuple[float, float], what: str, *, env: dict[str, str] | None = None,
        cwd: Path | None = None) -> tuple[int, str, str]:
    """跑一条子进程，超时按剩余预算算（不是各自一个固定超时）。"""
    left = need_time(clock, what)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=cwd,
                           timeout=None if left == float("inf") else max(1.0, left))
    except subprocess.TimeoutExpired:
        raise Fail(f"{what} 超时（预算 {clock[1]:.2f}s，已用 {clock_used(clock):.2f}s）：{_short(cmd)}") from None
    except OSError as e:
        raise Fail(f"{what} 起不来（{e}）：{_short(cmd)}") from None
    return p.returncode, p.stdout or "", p.stderr or ""


def _short(cmd: list[str], n: int = 220) -> str:
    s = " ".join(cmd)
    return s if len(s) <= n else s[:n] + " …"


def tail(text: str, n: int = 400) -> str:
    t = (text or "").strip()
    return t[-n:] if len(t) > n else t


def supports_seed_dir(py: str, core_env: Path, clock: tuple[float, float], env: dict[str, str]) -> bool:
    """core_env.py 的 ensure 认不认 --seed-dir（跨路契约第 5 条，W05 落地的那个）。"""
    rc, out, err = run([py, str(core_env), "ensure", "--help"], clock, "问 core_env.py ensure 的参数", env=env)
    if rc != 0:
        raise Fail(f"{core_env} 连 `ensure --help` 都跑不通（退出码 {rc}）：{tail(err or out)}")
    return "--seed-dir" in (out + err)


def env_python(runtime: Path, lock: str) -> Path:
    env = runtime / "envs" / lock
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def resolve_uv(seed_dir: Path, override: str | None) -> str:
    if override:
        return override
    for name in ("uv.exe", "uv"):
        cand = seed_dir / "bin" / name
        if cand.is_file():
            return str(cand)
    return shutil.which("uv") or "uv"


def check(args: argparse.Namespace) -> int:
    clock = (time.monotonic(), float(args.budget_s))
    seed_dir = Path(args.seed_dir).expanduser().resolve()
    if not seed_dir.is_dir():
        raise Fail(f"--seed-dir {seed_dir} 不是一个目录（应指向打包产物里含 {SEED_TAR} 与 {SEED_MANIFEST} 的 Core 目录）", 2)
    tar, man_path = seed_dir / SEED_TAR, seed_dir / SEED_MANIFEST
    for f in (tar, man_path):
        if not f.is_file():
            why = (f"缺 {f.name}：打包时要把 runtime-seed.tar.gz 与 seed-manifest.json 同目录写出（契约第 5 条）；"
                   f"只有 tar 没有清单就等于「包里带了种子，端上不知道是不是这一版」") if f is man_path else \
                  (f"缺 {f.name}：这不是离线首装包的 Core 目录（轻 OTA 包本来就没有种子，也就没得自证）")
            raise Fail(why, 2)

    core_env = Path(args.core_env).expanduser() if args.core_env else None
    if core_env is None:
        cand = seed_dir / "core" / "src" / "pam" / "core_env.py"
        core_env = cand if cand.is_file() else REPO / "core" / "src" / "pam" / "core_env.py"
    core_env = core_env.resolve()
    if not core_env.is_file():
        raise Fail(f"找不到 core_env.py（{core_env}）：--core-env 指一份，或用默认的 <seed-dir>/core/src/pam/core_env.py", 2)
    project = Path(args.project).expanduser().resolve() if args.project else core_env.parents[2]
    if not (project / "src" / "pam" / "__init__.py").is_file():
        raise Fail(f"{project} 看起来不是 Core 的 pyproject 目录（没有 src/pam/__init__.py）：--project 指错了", 2)

    want_platform = args.platform or sys.platform
    want_arch = args.arch or host_platform.machine()
    cross = (want_platform, want_arch) != (sys.platform, host_platform.machine())
    if cross and not args.strict_target:
        say(f"！跨平台出包（种子目标 {want_platform}/{want_arch}，本机 {sys.platform}/{host_platform.machine()}）："
            f"本机跑不了这份种子的 10 秒自证，跳过。目标平台上（CI / 真机）必须跑一遍，别把这一步当通过。")
        return 0

    lock = lock_hash(project)
    want = {"lock_hash": lock, "platform": want_platform, "arch": want_arch}
    say(f"[1/5] 校验 {man_path.name}：目标 {want_platform}/{want_arch}，uv.lock 的 lock_hash={lock}")
    man = read_json(man_path, "种子清单")
    check_manifest(man, lock, want_platform, want_arch, man_path.name)

    say(f"[2/5] 比对 tar 内 {TAR_MANIFEST} 与同目录 {SEED_MANIFEST}")
    compare_with_tar_manifest(tar, man)

    py = sys.executable or "python3"
    uv = resolve_uv(seed_dir, args.uv)
    if args.runtime:
        runtime = Path(args.runtime).expanduser().resolve()
        runtime.mkdir(parents=True, exist_ok=True)
        keep_runtime = True
    else:
        runtime = Path(tempfile.mkdtemp(prefix="pam-seed-smoke-rt-"))
        keep_runtime = False
    stage_parent = Path(tempfile.mkdtemp(prefix="pam-seed-smoke-"))
    stage = stage_parent / "stage"  # 隔离临时空目录：解出来的东西一件都不落在包目录里
    env = offline_env()
    try:
        say(f"[3/5] 单遍解压 {tar.name} → {stage}")
        extract_once(tar, stage)
        rel = str(man["python_rel"])
        if not (stage / rel).is_file():
            raise Fail(f"解压后 stage 里没有 python_rel={rel}：种子内容与清单说的不一致"
                       f"（stage 顶层：{', '.join(sorted(p.name for p in stage.iterdir())) or '空'}）")
        if not (stage / "packages").is_dir():
            raise Fail("解压后 stage 里没有 packages/：种子缺 site-packages，ensure 落位后 import pam 必失败")

        say(f"[4/5] core_env.py ensure（UV_OFFLINE=1，代理 {BOGUS_PROXY}，runtime={runtime}）")
        if not supports_seed_dir(py, core_env, clock, env):
            if not args.legacy_seed:
                raise Fail(f"{core_env} 的 ensure 还不认 --seed-dir（跨路契约第 5 条，W05 负责）："
                           f"用老实现会让首装把种子再解一遍（187s→35s 的那次收敛就白做了）；"
                           f"要在这棵树上先自测老路，显式加 --legacy-seed", 3)
            say("！降级：这份 core_env.py 没有 --seed-dir，改用 --seed <tar> 跑老路（会多解一遍，不算单遍落位）")
            seed_arg = ["--seed", str(tar)]
        else:
            seed_arg = ["--seed-dir", str(stage)]
        cmd = [py, str(core_env), "ensure", "--uv", uv, "--project", str(project), "--runtime", str(runtime), *seed_arg]
        rc, out, err = run(cmd, clock, "core_env.py ensure", env=env)
        if rc != 0:
            raise Fail(f"ensure 失败（退出码 {rc}）：{tail(err or out) or '（没有输出）'}")
        env_py = env_python(runtime, lock)  # ensure 成功时把 env python 打在最后一行；下面是更稳的兜底
        for ln in reversed(out.strip().splitlines()):
            cand = ln.strip()
            if cand and Path(cand).is_file():
                env_py = Path(cand)
                break
        if not env_py.is_file():
            raise Fail(f"ensure 说成功了，但 {env_py} 不在：种子没落地（ensure 输出：{tail(out, 200) or '空'}）")

        pam_src = project / "src"
        env2 = dict(env)
        env2["PYTHONPATH"] = str(pam_src)
        say(f"[5/5] {env_py.relative_to(runtime) if str(env_py).startswith(str(runtime)) else env_py} -c 'import pam'")
        rc, out, err = run([str(env_py), "-c", "import pam; print(pam.__file__)"], clock, "import pam", env=env2)
        if rc != 0:
            raise Fail(f"落位后的环境 import pam 失败（退出码 {rc}）：{tail(err or out) or '（没有输出）'}"
                       f"：真机上就是首启起不来（0xC0000135 这一类）")
        where = (out or "").strip().splitlines()[-1] if (out or "").strip() else "pam"
        used = clock_used(clock)
        mode = ("ensure --seed-dir 单遍落位（种子的 tar 只解这一次）" if not args.legacy_seed
                else "ensure --seed 降级路径（ensure 内部会再解一遍 tar，不算单遍落位）")
        say(f"✓ 10 秒断网自证通过（{used:.2f}s，预算 {clock[1]:.2f}s）：{man_path.name} 与 tar 一致、"
            f"stage 解压一次、{mode}、import pam → {where}")
        return 0
    finally:
        if not args.keep_stage:
            shutil.rmtree(stage_parent, ignore_errors=True)
            if not keep_runtime:
                shutil.rmtree(runtime, ignore_errors=True)
        else:
            say(f"（--keep-stage：解压目录 {stage_parent}，runtime {runtime}）")


def main(argv: list[str] | None = None) -> int:
    _utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--seed-dir", required=True, help="含 runtime-seed.tar.gz 与 seed-manifest.json 的目录")
    ap.add_argument("--core-env", help="用哪份 core_env.py（默认 <seed-dir>/core/src/pam/core_env.py，没有就用仓库那份）")
    ap.add_argument("--project", help="有 uv.lock 的 pyproject 目录（默认由 --core-env 的位置推）")
    ap.add_argument("--runtime", help="临时 runtime 目录（默认新建一个，跑完删掉）")
    ap.add_argument("--uv", help="包内 uv（默认 <seed-dir>/bin/uv(.exe) → PATH）")
    ap.add_argument("--budget-s", type=float, default=DEFAULT_BUDGET_S, help=f"总时长上限秒数，默认 {DEFAULT_BUDGET_S:.0f}；<=0 不限")
    ap.add_argument("--platform", help="种子目标平台（默认本机 sys.platform）")
    ap.add_argument("--arch", help="种子目标架构（默认本机 machine()）")
    ap.add_argument("--strict-target", action="store_true", help="目标与本机不同也照样跑（跑不了就失败）")
    ap.add_argument("--legacy-seed", action="store_true", help="core_env.py 没有 --seed-dir 时显式降级用 --seed")
    ap.add_argument("--keep-stage", action="store_true", help="保留解压目录与 runtime 便于排查")
    args = ap.parse_args(argv)
    try:
        return check(args)
    except Fail as f:
        print(f"✗ {f.msg}", file=sys.stderr, flush=True)
        return f.code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
