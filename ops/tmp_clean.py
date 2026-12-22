#!/usr/bin/env python3
# 干什么：清我们自己 pytest 留在测试机（daheng）上的临时目录——兜底。正路是 remote_test.sh 跑完用 trap 删自己的 basetemp；
#   这里处理它没来得及删的（ssh 断了、被 kill、别的 agent 手工跑的 --basetemp=/tmp/pt-xxx、默认的 /tmp/pytest-of-<user>/pytest-N）。
#   背景：11-20 盘点，daheng 根分区每天净增约 95 GB，几乎全是这些目录（每跑一次全量 15–17 GB）。
# 只动这四类，其余一律不碰（docker、strata、别的项目目录都不在名单里）：
#   <TMP>/pamt-*   <TMP>/pt-*   <TMP>/pytest-of-*/*（属主是当前用户）   ~/pam-remote-test/*
# 一个目录要同时满足才删：
#   1. 目录本身是真目录（不是符号链接），路径解析后仍在上面四类之下，属主是当前用户；
#   2. 「最近动过的时间」超过 CLEAN_AGE_H 小时（默认 3）。这个时间取目录和它直接子项的 mtime/ctime 的最大值，**不看目录里的文件**：
#      测试夹具（core/tests/test_diskspace.py，T0=1.8e9 当「现在」）会把几个文件的 mtime 写成 2027-01，find -mtime 因此判不出新旧；
#      晚于「现在」的 mtime 一律不信（改用 ctime，ctime 改不了），所以夹具写的未来时间既不会让目录永远「新」，也不会让新目录显得「旧」；
#   3. 没有进程在用：扫 /proc/*/cwd、/proc/*/fd/*、/proc/*/cmdline（等价于 fuser/lsof +D，但一遍扫完，不会在 15 GB 的树上卡住）；
#      读不到 /proc 就一个都不删（宁可不清）。
# 保留：pam-remote-test 里名为 core-stall-watch 的目录；名为 final-* 的目录里最近的 1 个。
#   失败现场：remote_test.sh 失败时在 basetemp 里放 .pam-keep-fail，这类目录按 CLEAN_FAIL_AGE_H（默认 24）小时算。
# 怎么跑：python3 ops/tmp_clean.py [--dry-run]    --dry-run 只打印计划，什么都不删。
# 参数（环境变量）：CLEAN_AGE_H（3）CLEAN_FAIL_AGE_H（24）CLEAN_LOG（~/.local/share/familiar/tmp-clean.log）
#   测试用：CLEAN_TMP_ROOT（/tmp）CLEAN_HOME（~）CLEAN_PROC（/proc）CLEAN_NOW（epoch 秒，覆盖「现在」）
# 日志：每次运行追加到 CLEAN_LOG：删了什么、各释放多少、总共多少。定时器见 ops/install_tmp_clean_timer.sh。
from __future__ import annotations

import argparse
import fnmatch
import os
import shutil
import sys
import time
from pathlib import Path

KEEP_NAMES = {"core-stall-watch"}
FAIL_MARK = ".pam-keep-fail"


def _env_f(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        raise SystemExit(f"{name} 要是数字")
    if v <= 0:
        raise SystemExit(f"{name} 要大于 0")
    return v


def roots(tmp: Path, home: Path) -> list[tuple[str, Path, str]]:
    """(类别, 目录, 子项 glob)。候选 = 目录下匹配 glob 的直接子项。"""
    out = [("pamt", tmp, "pamt-*"), ("pt", tmp, "pt-*"), ("remote-test", home / "pam-remote-test", "*")]
    if tmp.is_dir():
        for d in sorted(tmp.glob("pytest-of-*")):
            if d.is_dir() and not d.is_symlink():
                out.append(("pytest-of", d, "*"))
    return out


def stamp(st: os.stat_result, now: float) -> float:
    m = st.st_mtime if st.st_mtime <= now + 60 else 0.0   # 未来的 mtime 不可信
    return max(m, st.st_ctime if st.st_ctime <= now + 60 else 0.0)


def recent(path: Path, now: float) -> float:
    """目录自身和直接子项里最近的一次变动；不下钻到文件里。"""
    best = stamp(path.lstat(), now)
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    best = max(best, stamp(e.stat(follow_symlinks=False), now))
                except OSError:
                    pass
    except OSError:
        pass
    return best


def du(path: Path) -> int:
    n = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in files + dirs:
            try:
                n += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return n


def procs_using(proc: Path) -> tuple[list[str], int]:
    """所有进程正在用的路径（cwd、打开的文件、命令行里出现的绝对路径）；返回 (路径列表, 读不到的进程数)。"""
    used: list[str] = []
    denied = 0
    for p in proc.iterdir():
        if not p.name.isdigit():
            continue
        try:
            used.append(os.readlink(p / "cwd"))
        except FileNotFoundError:
            continue          # 进程刚退出
        except OSError:
            denied += 1       # 别的用户的进程：读不到
        try:
            for fd in os.scandir(p / "fd"):
                try:
                    used.append(os.readlink(fd.path))
                except OSError:
                    pass
        except OSError:
            pass
        try:
            used += [a for a in (p / "cmdline").read_bytes().decode("utf-8", "replace").split("\0") if a]
        except OSError:
            pass
    return used, denied


def in_use(path: str, used: list[str]) -> str | None:
    for u in used:
        if u == path or u.startswith(path + "/") or path in u:   # cmdline 里 `--basetemp=/tmp/pamt-1` 这种带前缀的也算
            return u
    return None


def plan(tmp: Path, home: Path, now: float, age_h: float, fail_age_h: float, used: list[str]) -> list[dict]:
    uid = os.getuid()
    items: list[dict] = []
    for cat, base, pat in roots(tmp, home):
        if not base.is_dir():
            continue
        real_base = os.path.realpath(base)
        for name in sorted(os.listdir(base)):
            if not fnmatch.fnmatchcase(name, pat):
                continue
            p = base / name
            it = {"path": str(p), "cat": cat, "name": name, "action": "delete", "why": ""}
            try:
                st = p.lstat()
            except OSError:
                continue
            if p.is_symlink() or not p.is_dir():
                continue   # 符号链接（pytest-current）和零散文件不碰
            if os.path.realpath(p) != os.path.join(real_base, name) or st.st_uid != uid:
                it.update(action="keep", why="不是本人的真目录（白名单外）")
            elif cat == "remote-test" and name in KEEP_NAMES:
                it.update(action="keep", why="保留名单")
            else:
                it["recent"] = recent(p, now)
                limit = (fail_age_h if (p / FAIL_MARK).exists() else age_h) * 3600
                if now - it["recent"] < limit:
                    it.update(action="keep", why=f"最近动过（{(now - it['recent']) / 3600:.1f} 小时前，阈值 {limit / 3600:g}）")
            items.append(it)
    finals = sorted((i for i in items if i["cat"] == "remote-test" and fnmatch.fnmatchcase(i["name"], "final-*")),
                    key=lambda i: i.get("recent") or recent(Path(i["path"]), now), reverse=True)
    if finals and finals[0]["action"] == "delete":
        finals[0].update(action="keep", why="final-* 里最近的 1 个")
    for it in items:
        if it["action"] == "delete":
            u = in_use(it["path"], used)
            if u:
                it.update(action="keep", why=f"有进程在用（{u}）")
    return items


def rm(path: str) -> None:
    def onerr(fn, p, exc):
        try:
            os.chmod(os.path.dirname(p), 0o700)
            os.chmod(p, 0o700)
            fn(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清我们自己 pytest 留下的临时目录（见文件开头说明）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不删")
    args = ap.parse_args(argv)
    now = float(os.environ.get("CLEAN_NOW") or time.time())
    age_h, fail_age_h = _env_f("CLEAN_AGE_H", 3), _env_f("CLEAN_FAIL_AGE_H", 24)
    tmp = Path(os.environ.get("CLEAN_TMP_ROOT", "/tmp"))
    home = Path(os.environ.get("CLEAN_HOME", os.path.expanduser("~")))
    proc = Path(os.environ.get("CLEAN_PROC", "/proc"))
    log = Path(os.environ.get("CLEAN_LOG", home / ".local/share/familiar/tmp-clean.log"))
    if not proc.is_dir():
        print(f"读不到 {proc}，没法确认有没有进程在用，一个都不删", file=sys.stderr)
        return 2
    used, denied = procs_using(proc)
    items = plan(tmp, home, now, age_h, fail_age_h, used)
    stamp_s = time.strftime("%F %T", time.localtime(now))
    lines = [f"[{stamp_s}] {'DRY-RUN ' if args.dry_run else ''}阈值 {age_h:g}h（失败现场 {fail_age_h:g}h），候选 {len(items)} 个，读不到的进程 {denied} 个"]
    freed = 0
    for it in items:
        if it["action"] == "keep":
            lines.append(f"  保留 {it['path']}：{it['why']}")
            continue
        size = du(Path(it["path"]))
        if args.dry_run:
            lines.append(f"  将删 {it['path']}（{size / 2**30:.2f} GB，{(now - it['recent']) / 3600:.1f} 小时前动过）")
        else:
            rm(it["path"])
            gone = not os.path.lexists(it["path"])
            lines.append(f"  已删 {it['path']}（{size / 2**30:.2f} GB）" if gone else f"  没删干净 {it['path']}")
            freed += size if gone else 0
        if args.dry_run:
            freed += size
    lines.append(f"  合计{'预计' if args.dry_run else ''}释放 {freed / 2**30:.2f} GB")
    text = "\n".join(lines)
    print(text)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError as e:
        print(f"日志写不进 {log}：{e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
