#!/usr/bin/env python3
"""Core 数据目录的每日冷备（服务器 / 自托管机器上跑，familiar-backup.timer 每天一次；手动跑也无害）。

  python3 backup_daily.py            做一份：<BACKUP_DIR>/pam-<主机>-<UTC 时间>.tar.gz（先写 .part 再改名，0600）
  python3 backup_daily.py --check    只看：最新一份是否在 BACKUP_MAX_H 小时内、数据盘剩余是否 ≥ DISK_MIN_MB；输出一行 JSON，有问题退出 1
  python3 backup_daily.py --dry-run  只做前置检查，打印将打包什么

做法：flock 单实例；umask 077；先查空间（打包内容 ×2 + BACKUP_RESERVE_MB，源盘和目标盘分别查），不够就 logger 一行退出 1、不动盘；
每个 *.db 用 SQLite backup API 拍快照（WAL 下也一致，不用停 Core）并 quick_check；登录令牌表（auth_tokens 等）在快照里清空、不进冷备；其余文件原样打包，跳过日志 / 缓存 / 浏览器 profile /
发布产物 / -wal -shm。只保留最新 KEEP_COPIES 份（默认 3，至少 1；新的一份校验通过后才删旧的，所以永远不会删到最后一份）。
任何位置的 SQLite 文件（按文件头认，不止顶层 pam.db / diary.db）都走在线备份 API，不直接拷运行中的库。
进程自降到 nice 19 + IO idle；备份目录 0700、备份文件 0600；同一秒内重名不覆盖（加 -1、-2 …）。
冷备里有 config.toml、secrets/、keys/ 等明文凭据（恢复后 Core 才能原样起来）——靠 0600/0700 和不出这台机器保护，不做加密；要拷出去请自行加密。
恢复：停 Core → 解包到空目录 → 整个目录换成 PAM_HOME → 起 Core。

环境变量：PAM_HOME（默认 ~/.pam）BACKUP_DIR（默认 ~/pam-backups，不放在 PAM_HOME 里）KEEP_COPIES（3）BACKUP_RESERVE_MB（2048，备份后目标盘至少还剩这么多）
         BACKUP_MAX_H（48）DISK_MIN_MB（2048，--check 里 PAM_HOME 所在盘和备份盘的最低剩余）
"""
from __future__ import annotations

import argparse
import fcntl
import io
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SKIP_DIRS = {"logs", "cache", "browser", "dist", "inspiration-cache", "upload-sessions", "models", "release", "backups", "pending", "merge-queue"}
SKIP_SUFFIXES = ("-wal", "-shm", "-journal", ".part", ".pid", ".lock")
PREFIX = "pam-"
# 登录令牌表不进冷备：令牌恢复后也没用（该重新登录），冷备文件却可能被拷走。快照里这几张表清空（表还在，恢复后 Core 照常起、设备重新登录）
TOKEN_TABLES = ("auth_tokens", "apns_tokens", "apns_live_tokens")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def say(msg: str, *, warn: bool = False) -> None:
    print(msg, file=sys.stderr if warn else sys.stdout, flush=True)
    if warn:
        try:
            subprocess.run(["logger", "-t", "familiar-backup", "-p", "user.warning", msg], check=False, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def is_sqlite(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def plan(home: Path) -> tuple[list[Path], list[Path], int]:
    """(数据库, 其余文件, 估算字节数)。数据库 = 任何位置、文件头是 SQLite 的 *.db / *.sqlite*，大小算上 -wal（还没 checkpoint 的部分快照里也会有）。"""
    dbs, files, size = [], [], 0
    for d, dirs, names in os.walk(home):
        rel = Path(d).relative_to(home)
        dirs[:] = sorted(n for n in dirs if not (rel == Path(".") and n in SKIP_DIRS) and not os.path.islink(os.path.join(d, n)))
        for n in sorted(names):
            p = Path(d) / n
            st = p.lstat()
            if not stat.S_ISREG(st.st_mode) or n.endswith(SKIP_SUFFIXES):
                continue
            if n.endswith((".db", ".sqlite", ".sqlite3")) and is_sqlite(p):
                dbs.append(p)
                wal = p.with_name(n + "-wal")
                size += st.st_size + (wal.stat().st_size if wal.is_file() else 0)
            else:
                files.append(p)
                size += st.st_size
    return dbs, files, size


# 出处：nanoMuse cloud/deploy/nanomuse-hk/backup_preflight.py（GPL-3.0-or-later，commit f86708a）inspect_capacity：按文件系统去重后分别查 f_bavail
def capacity(home: Path, out: Path, size: int, reserve: int) -> dict:
    required = 2 * size + reserve
    fs: dict[int, Path] = {}
    for p in (home, out):
        fs.setdefault(p.stat().st_dev, p)
    avail = [os.statvfs(p).f_bavail * os.statvfs(p).f_frsize for p in fs.values()]
    return {"ok": min(avail) >= required, "bytes": size, "required_bytes": required, "available_bytes": avail}


def snapshot(src: Path, dst: Path) -> None:
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
        r = d.execute("PRAGMA quick_check").fetchone()[0]
        if r != "ok":
            raise RuntimeError(f"{src.name} 快照校验不过：{r}")
        have = {n for (n,) in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        stripped = [t for t in TOKEN_TABLES if t in have]
        for t in stripped:
            d.execute(f"DELETE FROM {t}")  # noqa: S608  表名来自上面的常量
        if stripped:
            d.commit()
            d.execute("VACUUM")  # 清掉空闲页里残留的令牌
        r = d.execute("PRAGMA quick_check").fetchone()[0]  # 清空 + VACUUM 之后再验一次：进包的是这一份
        if r != "ok":
            raise RuntimeError(f"{src.name} 清令牌后的快照校验不过：{r}")
    finally:
        s.close()
        d.close()


def newest(out: Path) -> Path | None:
    xs = sorted(out.glob(f"{PREFIX}*.tar.gz"), key=lambda p: p.stat().st_mtime)
    return xs[-1] if xs else None


def prune(out: Path, keep_copies: int) -> list[str]:
    """只留最新 keep_copies 份（至少 1）。只在新的一份已经落盘之后调，所以不会删到最后一份。"""
    xs = sorted(out.glob(f"{PREFIX}*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    gone = []
    for p in xs[max(1, keep_copies):]:
        p.unlink()
        gone.append(p.name)
    return gone


def sweep_leftovers(out: Path) -> None:
    """上次被杀 / 断电留下的 .part 和 .snap-* 临时目录（持着 flock 才调，不会误删正在跑的）。"""
    for p in out.glob(".pam-*.part"):
        p.unlink(missing_ok=True)
    for p in out.glob(".snap-*"):
        shutil.rmtree(p, ignore_errors=True)


def lower_priority() -> None:
    try:
        os.nice(19)
    except OSError:
        pass
    try:
        subprocess.run(["ionice", "-c3", "-p", str(os.getpid())], check=False, timeout=5, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass  # 没有 ionice（macOS）就算了


def check(home: Path, out: Path) -> int:
    max_h, disk_min = env_int("BACKUP_MAX_H", 48), env_int("DISK_MIN_MB", 2048)
    problems = []
    free_mb = os.statvfs(home).f_bavail * os.statvfs(home).f_frsize // 2**20 if home.is_dir() else 0
    if free_mb < disk_min:
        problems.append(f"{home} 所在盘只剩 {free_mb} MB（下限 {disk_min} MB）")
    probe = out
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    out_free_mb = os.statvfs(probe).f_bavail * os.statvfs(probe).f_frsize // 2**20
    if os.stat(probe).st_dev != os.stat(home).st_dev and out_free_mb < disk_min:
        problems.append(f"备份盘 {probe} 只剩 {out_free_mb} MB（下限 {disk_min} MB）")
    n = newest(out) if out.is_dir() else None
    age_h = None if n is None else round((time.time() - n.stat().st_mtime) / 3600, 1)
    if n is None:
        problems.append(f"{out} 里还没有备份")
    elif age_h > max_h:
        problems.append(f"最新备份 {n.name} 已经 {age_h} 小时（上限 {max_h}）")
    print(json.dumps({"ok": not problems, "problems": problems, "free_mb": free_mb, "newest": n.name if n else None, "age_h": age_h},
                     ensure_ascii=False))
    return 0 if not problems else 1


def backup(home: Path, out: Path, dry: bool) -> int:
    sweep_leftovers(out)
    dbs, files, size = plan(home)
    cap = capacity(home, out, size, env_int("BACKUP_RESERVE_MB", 2048) * 2**20)
    if not cap["ok"]:
        say(f"备份没做：空间不够（要 {cap['required_bytes'] // 2**20} MB，可用 {min(cap['available_bytes']) // 2**20} MB）", warn=True)
        return 1
    if dry:
        print(json.dumps({"dbs": [p.name for p in dbs], "files": len(files), **cap}, ensure_ascii=False))
        return 0
    host = socket.gethostname().split(".")[0] or "host"
    name = f"{PREFIX}{host}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.tar.gz"
    part = out / f".{name}.part"
    try:
        with tempfile.TemporaryDirectory(dir=out, prefix=".snap-") as tmp, tarfile.open(part, "w:gz", compresslevel=3) as tar:
            for db in dbs:
                rel = db.relative_to(home)
                snap = Path(tmp) / rel.as_posix().replace("/", "__")
                snapshot(db, snap)
                tar.add(snap, rel.as_posix())
            for p in files:
                try:
                    tar.add(p, p.relative_to(home).as_posix(), recursive=False)
                except FileNotFoundError:  # 打包途中被 Core 删掉的临时文件
                    continue
            meta = json.dumps({"format": "familiar-cold-backup", "version": 1, "created_at": int(time.time()), "home": str(home),
                               "dbs": [p.relative_to(home).as_posix() for p in dbs], "files": len(files)}, ensure_ascii=False).encode()
            info = tarfile.TarInfo("backup.json")
            info.size, info.mtime, info.mode = len(meta), int(time.time()), 0o600
            tar.addfile(info, io.BytesIO(meta))
        part.chmod(0o600)
        n = 0
        while True:  # 不覆盖已有备份：硬链接遇到同名会报错，换个后缀
            final = out / (name if n == 0 else name.replace(".tar.gz", f"-{n}.tar.gz"))
            try:
                os.link(part, final)
                break
            except FileExistsError:
                n += 1
        part.unlink()
        name = final.name
    except Exception as e:  # noqa: BLE001  任何失败：删半成品，留一行日志
        part.unlink(missing_ok=True)
        say(f"备份失败：{e}", warn=True)
        return 1
    gone = prune(out, env_int("KEEP_COPIES", 3))
    mb = (out / name).stat().st_size / 2**20
    print(f"备份：{out / name}（{mb:.1f} MB，{len(dbs)} 个数据库，{len(files)} 个文件）" + (f"；删掉过期 {len(gone)} 份" if gone else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    os.umask(0o077)
    home = Path(os.environ.get("PAM_HOME") or "~/.pam").expanduser()
    out = Path(os.environ.get("BACKUP_DIR") or "~/pam-backups").expanduser()
    if a.check:
        return check(home, out)
    lower_priority()
    if not (home / "config.toml").is_file():
        say(f"备份没做：{home} 不是 Core 数据目录（没有 config.toml）", warn=True)
        return 1
    if out.resolve().is_relative_to(home.resolve()):
        say(f"备份没做：BACKUP_DIR 不能在 PAM_HOME 里面（{out}）", warn=True)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o700)
    with open(out / ".lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say("备份没做：另一个备份正在跑")
            return 0
        return backup(home, out, a.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
