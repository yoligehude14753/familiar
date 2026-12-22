# ops 自托管脚本：每日冷备 ops/backup_daily.py、定时器安装 ops/install_backup_timer.sh、不提问的安装外壳 ops/self_host.sh。全部本机临时目录，不连任何服务器。
import importlib.util
import json
import os
import re
import shutil
import shlex
import sqlite3
import struct
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[2] / "ops"


def home(tmp_path: Path) -> Path:
    h = tmp_path / "pam"
    (h / "secrets").mkdir(parents=True)
    (h / "logs").mkdir()
    (h / "workspace").mkdir()
    (h / "config.toml").write_text("[gateway]\n")
    (h / "secrets/relay.token").write_text("tok")
    (h / "logs/core.log").write_text("x" * 100)
    (h / "workspace/note.md").write_text("hi")
    c = sqlite3.connect(h / "pam.db")
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t(v)")
    c.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(50)])
    c.commit()  # 不 checkpoint：数据还在 -wal 里，快照也要带上
    return h, c


def run(tmp_path, *args, **env):
    e = {**os.environ, "PAM_HOME": str(tmp_path / "pam"), "BACKUP_DIR": str(tmp_path / "bak"), "BACKUP_RESERVE_MB": "0", **env}
    return subprocess.run([sys.executable, str(OPS / "backup_daily.py"), *args], env=e, capture_output=True, text=True, timeout=60)


def test_backup_snapshots_wal_db_and_skips_logs(tmp_path):
    h, conn = home(tmp_path)
    assert (h / "pam.db-wal").stat().st_size > 0
    p = run(tmp_path)
    assert p.returncode == 0, p.stderr
    (out,) = (tmp_path / "bak").glob("pam-*.tar.gz")
    assert out.stat().st_mode & 0o777 == 0o600
    with tarfile.open(out) as tar:
        names = set(tar.getnames())
        assert {"pam.db", "config.toml", "secrets/relay.token", "workspace/note.md", "backup.json"} <= names
        assert not any(n.startswith("logs") or n.endswith(("-wal", "-shm")) for n in names)
        tar.extract("pam.db", tmp_path / "restore", filter="data")
    r = sqlite3.connect(tmp_path / "restore/pam.db")
    assert r.execute("SELECT count(*) FROM t").fetchone()[0] == 50
    r.close()
    conn.close()


def test_preflight_refuses_without_touching_disk(tmp_path):
    _, conn = home(tmp_path)
    p = run(tmp_path, BACKUP_RESERVE_MB=str(10**9))
    assert p.returncode == 1 and "空间不够" in p.stderr
    assert not list((tmp_path / "bak").glob("*pam-*"))
    conn.close()


def test_check_reports_missing_and_stale_backup(tmp_path):
    _, conn = home(tmp_path)
    p = run(tmp_path, "--check")
    assert p.returncode == 1 and "还没有备份" in json.loads(p.stdout)["problems"][0]
    assert run(tmp_path).returncode == 0
    p = run(tmp_path, "--check")
    assert p.returncode == 0 and json.loads(p.stdout)["ok"] is True
    (newest,) = (tmp_path / "bak").glob("pam-*.tar.gz")
    old = time.time() - 49 * 3600
    os.utime(newest, (old, old))
    p = run(tmp_path, "--check", BACKUP_MAX_H="48")
    assert p.returncode == 1 and "小时" in json.loads(p.stdout)["problems"][0]
    assert run(tmp_path, "--check", BACKUP_MAX_H="72").returncode == 0
    conn.close()


def make_copies(tmp_path, n):
    """造 n 份假的旧备份，mtime 依次递增（最老的名字最小）。"""
    bak = tmp_path / "bak"
    bak.mkdir(exist_ok=True)
    t = time.time() - 10 * 86400
    names = []
    for i in range(n):
        f = bak / f"pam-host-2020010{i + 1}-000000.tar.gz"
        f.write_bytes(b"x")
        os.utime(f, (t + i, t + i))
        names.append(f.name)
    return names


def test_prune_keeps_only_n_newest_copies(tmp_path):
    _, conn = home(tmp_path)
    old = make_copies(tmp_path, 4)
    assert run(tmp_path, KEEP_COPIES="3").returncode == 0
    left = sorted(x.name for x in (tmp_path / "bak").glob("pam-*.tar.gz"))
    assert len(left) == 3 and old[0] not in left and old[1] not in left and old[3] in left  # 新的 1 份 + 最近 2 份旧的
    # 默认也是 3，不是 14
    make_copies(tmp_path, 4)
    time.sleep(1.1)
    assert run(tmp_path).returncode == 0
    assert len(list((tmp_path / "bak").glob("pam-*.tar.gz"))) == 3
    conn.close()


def test_prune_never_deletes_the_last_copy(tmp_path):
    _, conn = home(tmp_path)
    assert run(tmp_path, KEEP_COPIES="0").returncode == 0  # 0 / 负数按 1 算
    assert len(list((tmp_path / "bak").glob("pam-*.tar.gz"))) == 1
    time.sleep(1.1)
    assert run(tmp_path, KEEP_COPIES="-5").returncode == 0
    assert len(list((tmp_path / "bak").glob("pam-*.tar.gz"))) == 1
    conn.close()


def test_low_free_space_skips_warns_and_keeps_old_backups(tmp_path):
    # 备份后盘上要还剩 BACKUP_RESERVE_MB：不够就整份跳过、告警（退出 1），不写半截文件，旧备份一份不删
    _, conn = home(tmp_path)
    old = make_copies(tmp_path, 3)
    p = run(tmp_path, BACKUP_RESERVE_MB=str(10**9), KEEP_COPIES="1")
    assert p.returncode == 1 and "空间不够" in p.stderr
    assert sorted(x.name for x in (tmp_path / "bak").glob("pam-*.tar.gz")) == sorted(old)
    assert not list((tmp_path / "bak").glob(".*part")) and not list((tmp_path / "bak").glob(".snap-*"))
    conn.close()


def test_failed_quick_check_on_copy_alerts_and_keeps_old_backups(tmp_path, monkeypatch):
    # 备份后对副本跑 quick_check 不过：非零退出 + 告警，不留半成品，旧备份不动
    _, conn = home(tmp_path)
    old = make_copies(tmp_path, 3)
    spec = importlib.util.spec_from_file_location("backup_daily", OPS / "backup_daily.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "bak"))
    monkeypatch.setenv("BACKUP_RESERVE_MB", "0")
    monkeypatch.setenv("KEEP_COPIES", "1")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: None)  # 不真发 logger
    warned = []
    monkeypatch.setattr(mod, "say", lambda msg, warn=False: warned.append((msg, warn)))
    real_connect = sqlite3.connect

    class Bad(sqlite3.Connection):
        """快照目标库：quick_check 返回损坏。"""
        def execute(self, sql, *a):
            if "quick_check" in sql:
                return real_connect(":memory:").execute("SELECT '*** in database main ***'")
            return super().execute(sql, *a)

    def connect(path, *a, **k):
        if str(path).startswith("file:"):
            return real_connect(path, *a, **k)
        return real_connect(path, *a, factory=Bad, **k)

    monkeypatch.setattr(mod.sqlite3, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["backup_daily.py"])
    assert mod.main() == 1
    assert any(w and "校验不过" in m for m, w in warned), warned
    assert sorted(x.name for x in (tmp_path / "bak").glob("pam-*.tar.gz")) == sorted(old)
    assert not list((tmp_path / "bak").glob(".*part"))
    conn.close()


def test_same_name_never_overwrites_existing_backup(tmp_path, monkeypatch):
    # 时间戳固定成同一秒：已有同名备份不能被覆盖，新的一份换后缀落盘
    _, conn = home(tmp_path)
    spec = importlib.util.spec_from_file_location("backup_daily2", OPS / "backup_daily.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for k, v in {"PAM_HOME": str(tmp_path / "pam"), "BACKUP_DIR": str(tmp_path / "bak"), "BACKUP_RESERVE_MB": "0", "KEEP_COPIES": "9"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(mod.time, "strftime", lambda fmt, t=None: "20260101-000000")
    monkeypatch.setattr(mod.socket, "gethostname", lambda: "host")
    monkeypatch.setattr(mod, "lower_priority", lambda: None, raising=False)
    monkeypatch.setattr(sys, "argv", ["backup_daily.py"])
    bak = tmp_path / "bak"
    bak.mkdir()
    squat = bak / "pam-host-20260101-000000.tar.gz"
    squat.write_bytes(b"precious")
    assert mod.main() == 0 and mod.main() == 0
    assert squat.read_bytes() == b"precious"
    assert sorted(x.name for x in bak.glob("pam-*.tar.gz")) == sorted([squat.name, "pam-host-20260101-000000-1.tar.gz", "pam-host-20260101-000000-2.tar.gz"])
    conn.close()


def test_every_sqlite_file_is_snapshotted_not_copied_raw(tmp_path):
    # 子目录里的库（如 workspace/.pam-own/pam.db）也走在线备份；非 SQLite 的 .db 文件原样打包、不让整份备份失败
    h, conn = home(tmp_path)
    (h / "workspace/.pam-own").mkdir()
    sub = sqlite3.connect(h / "workspace/.pam-own/diary.db")
    sub.execute("PRAGMA journal_mode=WAL")
    sub.execute("CREATE TABLE d(v)")
    sub.execute("INSERT INTO d VALUES (1)")
    sub.commit()  # 数据只在 -wal 里：直接拷 .db 会得到空库
    (h / "workspace/fake.db").write_text("not sqlite")
    p = run(tmp_path)
    assert p.returncode == 0, p.stderr
    (out,) = (tmp_path / "bak").glob("pam-*.tar.gz")
    with tarfile.open(out) as tar:
        tar.extract("workspace/.pam-own/diary.db", tmp_path / "restore", filter="data")
        assert tar.extractfile("workspace/fake.db").read() == b"not sqlite"
    r = sqlite3.connect(tmp_path / "restore/workspace/.pam-own/diary.db")
    assert r.execute("SELECT count(*) FROM d").fetchone()[0] == 1
    r.close()
    sub.close()
    conn.close()


def test_stale_partials_are_swept_and_dir_is_0700(tmp_path):
    _, conn = home(tmp_path)
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o755)
    (bak / ".pam-host-x.tar.gz.part").write_bytes(b"x" * 10)
    (bak / ".snap-abc").mkdir()
    (bak / ".snap-abc/pam.db").write_bytes(b"x")
    assert run(tmp_path).returncode == 0
    assert not list(bak.glob(".pam-*.part")) and not list(bak.glob(".snap-*"))
    assert bak.stat().st_mode & 0o777 == 0o700
    conn.close()


def test_refuses_backup_dir_inside_home_and_non_core_dir(tmp_path):
    h, conn = home(tmp_path)
    p = run(tmp_path, BACKUP_DIR=str(h / "backups"))
    assert p.returncode == 1 and "不能在 PAM_HOME 里面" in p.stderr
    p = run(tmp_path, PAM_HOME=str(tmp_path / "nope"))
    assert p.returncode == 1 and "不是 Core 数据目录" in p.stderr
    conn.close()


def test_timer_installer_prints_persistent_timer_by_default(tmp_path):
    p = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "heyi"], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert p.returncode == 0, p.stderr
    for want in ("Persistent=true", "RandomizedDelaySec=5min", "OnCalendar=*-*-* 04:10:00", "Environment=PAM_HOME=%h/.pam",
                 "Environment=BACKUP_DIR=%h/pam-backups", "Environment=KEEP_COPIES=3", "Nice=19", "IOSchedulingClass=idle"):
        assert want in p.stdout
    d = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "heyi", "--dry-run"], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert d.returncode == 0 and d.stdout == p.stdout  # --dry-run 和默认一样，只打印
    zero = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "heyi"], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "KEEP_COPIES": "0"})
    assert zero.returncode == 2
    bad = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "heyi"], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "BACKUP_DIR": "~/x;rm -rf /"})
    assert bad.returncode == 2


@pytest.mark.parametrize("flags,extra_env,want,absent", [
    ([], {"PAM_PORT": "18821"}, ["--no-relay", "--port", "18821"], ["--join"]),
    (["--join", "J-abcd1234"], {}, ["--join", "J-abcd1234"], ["--no-relay", "--extra-host", "--port"]),
    (["--local-only"], {}, ["--no-relay"], ["--join", "--extra-host", "--port"]),
])
def test_self_host_asks_nothing_and_keeps_secrets_off_argv(tmp_path, flags, extra_env, want, absent):
    stub = tmp_path / "installer.sh"
    stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {tmp_path}/args\ncat > {tmp_path}/stdin\n')
    p = subprocess.run(["bash", str(OPS / "self_host.sh"), "--dry-run", *flags], input="", capture_output=True, text=True, timeout=30,
                       env={**{k: v for k, v in os.environ.items() if k not in ("PAM_HOME", "PAM_PORT", "PAM_CLAIM")},
                            "PAM_SELF_HOST_INSTALLER": str(stub), "HOME": str(tmp_path), "PAM_CLAIM": "claim-0123456789abcdef",
                            **extra_env})
    assert p.returncode == 0, p.stderr
    assert "sudo 密码" not in p.stdout + p.stderr
    args = (tmp_path / "args").read_text().splitlines()
    for w in want:
        assert w in args
    for a in absent:
        assert a not in args
    assert {"--dry-run", "--secrets-stdin", "--local-src"} <= set(args)
    assert args[args.index("--data-dir") + 1] == str(tmp_path / ".pam-own")
    assert "claim-0123456789abcdef" not in " ".join(args) + p.stdout
    assert (tmp_path / "stdin").read_text().splitlines() == ["", "claim-0123456789abcdef"]


# scripts/release.sh 在临时仓库里单独运行时需要一起带过去的仓库内文件（它按 "$ROOT/…" 引用）：
# 版本号格式的唯一权威 ops/lib/variant_version.py。新增依赖时必须同步这张清单，
# test_release_sh_fixture_deps_are_complete 会把 release.sh 里的 "$ROOT/…" 引用与清单对表，漏了在这里明确报错而不是让 release.sh 退出 2。
RELEASE_SH_DEPS = ("ops/lib/variant_version.py", "ops/lib/release_remote.sh")


def stage_script(root: Path, dest: Path, script: str, deps: tuple[str, ...]) -> None:
    """把 script 和它依赖的仓库文件按原相对路径拷进 dest；依赖文件在仓库里不存在就当场报错。"""
    for rel in (script, *deps):
        src = root / rel
        assert src.is_file(), f"夹具依赖清单里的 {rel} 在仓库里不存在，清单过期了"
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest / rel)


def test_release_sh_fixture_deps_are_complete():
    root = Path(__file__).resolve().parents[2]
    refs = set(re.findall(r'\$ROOT/([\w./-]+)', (root / "scripts/release.sh").read_text()))
    missing = {r for r in refs if (root / r).is_file()} - set(RELEASE_SH_DEPS)
    assert not missing, f"scripts/release.sh 新依赖了 {sorted(missing)}，加进 RELEASE_SH_DEPS（临时仓库夹具要一起拷）"


# ops/publish_public.sh 在临时仓库里真跑（release_sandbox）时按 "$REPO/…" 直接引用的仓库文件，三种带法：
#   PUBLISH_PUBLIC_DEPS   原样拷进去（stage_script 按原相对路径放）；
#   PUBLISH_PUBLIC_STUBS  换成桩（真身要连 R2 / 魔搭 GitHub，沙箱里既跑不通也不该跑）；
#   PUBLISH_PUBLIC_TREES  整目录拷过去（夹具用 copytree，口令页闸门的 ops/ci 就走这条）。
# 新增依赖必须同步这张清单：test_publish_public_fixture_deps_are_complete 拿 publish_public.sh 里
# python3 "$REPO/…" 的调用点对表，漏了在这里明确报错，而不是让发版流程的用例红在「can't open file …」上
# （0ce082e67 让 publish_public.sh 调上 ops/publish_dist.py、夹具没跟上，就是这么红的）。
# 注意 "${SITE}/render_site.py" 只在自己配了站点域名的分支才跑（夹具里是官方域名，走不到），不在对表范围。
PUBLISH_PUBLIC_DEPS = (
    "ops/ha_env.sh", "ops/mirror_probe.py", "ops/apk_check.sh", "ops/VerifyApkLineage.java",
    "core/scripts/deploy_core.sh", "scripts/lib/write_build_info.py",
    # 发版脚本现在按配置档取身份（产物路径带档名、打包前断言 bundle id），所以要能真编译档
    "profiles/compile.py", "profiles/open.toml", "core/src/pam/data/config_table.json",
    "core/src/pam/modules/REGISTRY.toml")
PUBLISH_PUBLIC_STUBS = ("ops/publish_dist.py",)
PUBLISH_PUBLIC_TREES = ("ops/ci",)


def test_publish_public_fixture_deps_are_complete():
    """夹具的 publish_public.sh 依赖清单得盖住它真跑时 python3 "$REPO/…" 调到的每个仓库脚本：
    漏一个，发版流程的用例就红在和被测逻辑无关的「文件不存在」上。"""
    root = Path(__file__).resolve().parents[2]
    refs = set(re.findall(r'python3\s+"\$\{REPO\}/([\w./-]+)"', (root / "ops/publish_public.sh").read_text()))
    assert refs, "没在 publish_public.sh 里找到 python3 \"${REPO}/…\" 调用点：对表正则过期了"
    covered = set(PUBLISH_PUBLIC_DEPS) | set(PUBLISH_PUBLIC_STUBS) | {
        r for r in refs if any(r == t or r.startswith(t + "/") for t in PUBLISH_PUBLIC_TREES)}
    missing = refs - covered
    assert not missing, (f"ops/publish_public.sh 新调了 {sorted(missing)}：加进 PUBLISH_PUBLIC_DEPS（真身能拷就跑）"
                         f" 或 PUBLISH_PUBLIC_STUBS（要在夹具里换桩），否则发版流程的用例会在临时仓库里红")
    gone = {p for p in (*PUBLISH_PUBLIC_DEPS, *PUBLISH_PUBLIC_STUBS) if not (root / p).is_file()}
    assert not gone, f"夹具清单里的 {sorted(gone)} 在仓库里不存在，清单过期了"


def _release_repo(tmp_path: Path, remote: str = "origin"):
    """临时仓库 + 一个叫 remote 的本地裸库，VERSION/CHANGELOG 已是 9.9.9（直接进第②段）。返回 (git, sh)。"""
    root = Path(__file__).resolve().parents[2]
    git = lambda *a, cwd=tmp_path / "w": subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)  # noqa: E731
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "o.git")], check=True)
    (tmp_path / "w/scripts").mkdir(parents=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t"), git("config", "user.name", "t")
    stage_script(root, tmp_path / "w", "scripts/release.sh", RELEASE_SH_DEPS)
    (tmp_path / "w/VERSION").write_text("9.9.9\n")
    (tmp_path / "w/CHANGELOG.md").write_text("## [Unreleased]\n\n## [9.9.9] - 2026-11-09\n")
    git("add", "."), git("commit", "-qm", "init"), git("remote", "add", remote, str(tmp_path / "o.git")), git("push", "-q", remote, "main")
    env = {k: v for k, v in os.environ.items() if k not in ("RELEASE_REMOTE", "RELEASE_BASE_BRANCH")}
    sh = lambda *a, **e: subprocess.run(["bash", "scripts/release.sh", "9.9.9", *a], cwd=tmp_path / "w", capture_output=True, text=True, encoding="utf-8", env={**env, **e})  # noqa: E731
    return git, sh


def test_release_tag_needs_local_main_equal_to_remote(tmp_path):
    git, sh = _release_repo(tmp_path)
    p = sh()
    assert p.returncode == 0 and "[dry-run] git tag -a 'v9.9.9'" in p.stdout, p.stderr
    (tmp_path / "w/x").write_text("local only")
    git("add", "x"), git("commit", "-qm", "local")
    p = sh()
    assert p.returncode == 1 and "不一致" in p.stderr and "origin/main" in p.stderr


def test_release_pushes_tag_to_origin_by_default(tmp_path):
    """默认仍推 origin（和原来一致：GitHub 的 release.yml 由 tag 触发），不提示 release.yml 不会触发。"""
    git, sh = _release_repo(tmp_path)
    p = sh("--apply")
    assert p.returncode == 0, p.stderr
    assert "git push 'origin' 'v9.9.9'" in p.stdout and "不会触发" not in p.stdout
    assert "v9.9.9" in git("ls-remote", "--tags", "origin").stdout


def test_release_remote_is_configurable_and_missing_remote_stops(tmp_path):
    git, sh = _release_repo(tmp_path, remote="gitee")  # 只有 gitee：默认的 origin 不存在要当场停，不静默回退
    p = sh("--apply")
    assert p.returncode == 1 and "origin" in p.stderr and "git tag" not in p.stdout
    assert git("tag", "-l").stdout.strip() == ""
    p = sh("--apply", RELEASE_REMOTE="gitee")
    assert p.returncode == 0 and "git push 'gitee' 'v9.9.9'" in p.stdout and "release.yml 不会触发" in p.stdout
    assert "v9.9.9" in git("ls-remote", "--tags", "gitee").stdout


@pytest.mark.parametrize("ready", [False, True])
def test_release_sh_uses_only_the_configured_remote(tmp_path, ready):
    git, sh = _release_repo(tmp_path, remote="test-release")
    if not ready:
        (tmp_path / "w/VERSION").write_text("9.9.8\n")
        git("add", "VERSION")
        git("commit", "-qm", "previous version")
    real_git = shutil.which("git")
    calls = tmp_path / "git-calls.jsonl"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "git"
    stub.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                    f'with open({str(calls)!r}, "a") as f: f.write(json.dumps(sys.argv[1:]) + "\\n")\n'
                    f'os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n')
    stub.chmod(0o755)
    p = sh("--apply", RELEASE_REMOTE="test-release", PATH=f"{bindir}:{os.environ['PATH']}")
    assert p.returncode == 0, p.stderr
    network = [json.loads(line) for line in calls.read_text().splitlines() if json.loads(line)[0] in ("push", "pull", "fetch")]
    assert network and any(call[0] == "push" for call in network)
    for call in network:
        assert next(arg for arg in call[1:] if not arg.startswith("-")) == "test-release", call


def test_release_sh_names_a_missing_dependency_instead_of_a_usage_error(tmp_path):
    """单拷 release.sh（漏带 ops/lib/variant_version.py）时要明确说缺文件（退出 3），不能伪装成版本号格式错误（退出 2）。"""
    root = Path(__file__).resolve().parents[2]
    stage_script(root, tmp_path, "scripts/release.sh", ())
    p = subprocess.run(["bash", "scripts/release.sh", "9.9.9"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 3 and "缺少" in p.stderr and "variant_version.py" in p.stderr, p.stderr


def _seed(tmp_path, *args, group=None, **env):
    e = {k: v for k, v in os.environ.items() if k not in ("PAM_BOOTSTRAP", "PAM_HA_TOKEN", "HA_PUBLIC_URLS")}
    g = tmp_path / "ha_group.env"
    if group is not None:
        g.write_text(group)
    e.update(PAM_HA_GROUP=str(g), **env)
    return subprocess.run(["bash", str(OPS / "bootstrap_seed.sh"), *args], env=e, capture_output=True, text=True, timeout=30)


def test_bootstrap_seed_is_always_empty(tmp_path):
    """安装包一律不写服务器入口（用户 2026-11-12）：组配置有公网入口也打印空；发版环境里谁还设了 PAM_BOOTSTRAP 就当场停。"""
    group = 'HA_SERVERS="a:srv"\nHA_PUBLIC_URLS="https://familiar.example.com/ https://edge.example.net:8443"\n'
    r = _seed(tmp_path, group=group)
    assert r.returncode == 0 and r.stdout.strip() == "", r.stderr
    assert _seed(tmp_path, group=group, PAM_BOOTSTRAP="").stdout.strip() == ""
    bad = _seed(tmp_path, group=group, PAM_BOOTSTRAP="http://10.0.2.2:18810")
    assert bad.returncode == 2 and "不能设值" in bad.stderr


def test_bootstrap_seed_check_refuses_packages_with_entries(tmp_path):
    """发版前查本轮的包：带入口就不发。部署主机上没有组配置时 APK 只告警，Mac / Windows 照样按结构字段查。"""
    import plistlib
    import zipfile

    def apk(name, body):
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("classes.dex", b"dex\n035\0junk")
            z.writestr("classes2.dex", body)
        return str(p)

    def mac(name, boot):
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("Familiar.app/Contents/Info.plist", plistlib.dumps({"CFBundleName": "Familiar", "PamBootstrap": boot}))
        return str(p)

    group = 'HA_PUBLIC_URLS="https://familiar.example.com https://edge.example.net:8443"\n'
    seed = "https://familiar.example.com,https://edge.example.net:8443"
    # 入口常量后面还有几 MB：整个 dex 都要读到
    seeded = apk("seeded.apk", bytes([len(seed.encode())]) + seed.encode() + b"\x00" + os.urandom(4 << 20))
    clean = apk("clean.apk", b"\x00no entries here\x00")
    assert _seed(tmp_path, "--check", clean, mac("clean.zip", []), group=group).returncode == 0
    bad = _seed(tmp_path, "--check", clean, seeded, group=group)
    assert bad.returncode == 2 and "seeded.apk" in bad.stderr and "clean.apk" not in bad.stderr
    # 没有组配置：APK 没法查只告警；Mac 的 PamBootstrap 不依赖配置，照样拦
    (tmp_path / "ha_group.env").unlink()
    r = _seed(tmp_path, "--check", seeded)
    assert r.returncode == 0 and "没查" in r.stderr
    r = _seed(tmp_path, "--check", seeded, mac("seeded.zip", [seed.split(",")[0]]))
    assert r.returncode == 2 and "seeded.zip" in r.stderr
    # --absent（公开分发）不知道查什么就不放行
    assert _seed(tmp_path, "--absent", clean).returncode == 2


def _asar(files: dict) -> bytes:
    body, tree, off = b"", {"files": {}}, 0
    for path, data in files.items():
        node = tree
        *dirs, name = path.split("/")
        for d in dirs:
            node = node["files"].setdefault(d, {"files": {}})
        node["files"][name] = {"size": len(data), "offset": str(off)}
        body, off = body + data, off + len(data)
    h = json.dumps(tree).encode()
    pad = h + b"\0" * (-len(h) % 4)
    return struct.pack("<IIII", 4, len(pad) + 8, len(pad) + 4, len(h)) + pad + body


def test_bootstrap_seed_absent_blocks_public_packages_with_entries(tmp_path):
    """分享页 / 下载页给出去的包里不许有服务器入口（朋友装了内部包直接连进分享人的 Core）。"""
    import plistlib
    import shutil
    import zipfile

    group = 'HA_PUBLIC_URLS="https://familiar.example.com https://edge.example.net:8443"\n'

    def apk(name, body):
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("classes.dex", b"dex\n035\0" + body)
        return str(p)

    def mac(name, boot):
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("Familiar.app/Contents/Info.plist", plistlib.dumps({"CFBundleName": "Familiar", "PamBootstrap": boot}))
        return str(p)

    def s(text):  # dex 字符串：ULEB128 长度 + 内容 + \0
        b = text.encode()
        return bytes([len(b)]) + b + b"\0" if len(b) < 128 else bytes([len(b) & 0x7F | 0x80, len(b) >> 7]) + b + b"\0"

    # 分享页链接、App 内嵌安装说明里提到的站点地址都是正文，不能当入口
    prose = s("https://familiar.example.com/s") + s("打不开就把 https://familiar.example.com 都换成 https://edge.example.net:8443 。" * 3)
    seeded = apk("seeded.apk", prose + s("https://familiar.example.com,https://edge.example.net:8443"))
    clean = apk("clean.apk", prose)
    ok = _seed(tmp_path, "--absent", clean, mac("clean.zip", []), group=group)
    assert ok.returncode == 0, ok.stderr
    bad = _seed(tmp_path, "--absent", clean, seeded, mac("seeded.zip", ["https://edge.example.net:8443"]), group=group)
    assert bad.returncode == 2 and "seeded.apk" in bad.stderr and "seeded.zip" in bad.stderr and "clean.apk" not in bad.stderr
    # 发版显式不带入口（PAM_BOOTSTRAP=）时照样按组配置查；单独打进去的入口也查
    assert _seed(tmp_path, "--absent", seeded, group=group, PAM_BOOTSTRAP="").returncode == 2
    lone = apk("lone.apk", s("http://10.0.2.2:18810"))
    assert _seed(tmp_path, "--absent", lone, group=group, PAM_BOOTSTRAP="http://10.0.2.2:18810").returncode == 2
    # 不知道查什么就不放行
    (tmp_path / "ha_group.env").unlink()
    assert _seed(tmp_path, "--absent", clean).returncode == 2

    sz = shutil.which("7z") or shutil.which("7za")
    if not sz:
        return
    for name, boot in (("clean", []), ("seeded", ["https://familiar.example.com"])):
        d = tmp_path / name
        info = json.dumps({"version": "1", "bootstrap": boot}).encode()
        (d / "resources").mkdir(parents=True)
        (d / "resources" / "app.asar").write_bytes(_asar({"dist/main.js": b"x", "resources/build-info.json": info}))
        (d / "$PLUGINSDIR").mkdir()
        subprocess.run([sz, "a", str(d / "$PLUGINSDIR" / "app-64.7z"), "resources"], cwd=d, check=True, capture_output=True)
        subprocess.run([sz, "a", "-t7z", str(tmp_path / f"{name}.exe"), "$PLUGINSDIR"], cwd=d, check=True, capture_output=True)
    win = _seed(tmp_path, "--absent", str(tmp_path / "clean.exe"), str(tmp_path / "seeded.exe"), group=group)
    assert win.returncode == 2 and "seeded.exe" in win.stderr and "clean.exe" not in win.stderr, win.stderr


@pytest.fixture
def release_sandbox(tmp_path):
    """执行真实发布脚本；编译器、签名器和网络命令全部换成本机记录桩。"""
    root = tmp_path / "repo"
    stage_script(OPS.parent, root, "ops/release_ota.sh", ("ops/publish_public.sh", *PUBLISH_PUBLIC_DEPS))
    for directory in ("web/node_modules", "macos/build", "site/public/_site", "core/src/pam/conf", "bin", "sdk/build-tools/1", "java/bin", "home"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text("9.9.9\n")
    (root / "ha.token").write_text("fake token")
    (root / "android").mkdir(exist_ok=True)
    (root / "android/local.properties").write_text(f"sdk.dir={root}/sdk\n")
    (root / "site/public/_site/site.js").write_text("test site")
    # 站点发布前的口令页闸门（ops/ci/check_site_codes_ref.py，97a1b2ac 起 publish_public.sh 会调）：沙箱里也得有
    # 真的 s.html 与认口令的生成物，否则闸门只会报「脚本不存在」而把测试本身卡成红
    shutil.copytree(OPS.parent / "ops/ci", root / "ops/ci", dirs_exist_ok=True)
    shutil.copy2(OPS.parent / "site/public/s.html", root / "site/public/s.html")
    shutil.copy2(OPS.parent / "site/public/_site/codes.generated.js", root / "site/public/_site/codes.generated.js")
    (root / "core/src/pam/conf/deploy_config.py").write_text("print('test providers')\n")
    (root / "ops/lib").mkdir(exist_ok=True)
    (root / "ops/lib/build_env.sh").write_text('familiar_build_get() { case "$1" in PAM_SITE_URL) echo https://familiar.yoliyoli.uk ;; PAM_PUBLIC_BASE) echo https://public.invalid/v1/app ;; esac; }\n')
    stub = f"#!{sys.executable}\n" + r'''
import json, os, sys, zipfile
from pathlib import Path
root = Path(os.environ["TEST_RELEASE_ROOT"])
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with (root / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"name": name, "args": args, "seed": os.environ.get("PAM_BOOTSTRAP"),
                        "manifest": (root / "build/ota/ota-manifest.json").exists(),
                        "downloads": (root / "site/public/_site/dl.json").exists()}) + "\n")
def put(path, data=b"test package"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
if name == "git":
    print("1767226200" if "--format=%ct" in args else "a" * 40)
elif name == "gradlew":
    # 真实的 Gradle 配置会编译 open 档。公开分发流程只通过 Gradle 生成这份产物。
    profile = root / "profiles/out/open.json"
    if not profile.exists():
        put(profile, json.dumps({"identity": {"android_app_id": "dev.yoli.pam"}, "android": {
            "cn": {"app_id": "dev.yoli.pam"}, "global": {"app_id": "dev.yoli.pam.global"}}}).encode())
    for ch in ("cn", "global"):
        put(root / f"android/app/build/outputs/apk/{ch}/release/app-{ch}-release.apk")
        put(root / f"android/app/build/generated/source/buildConfig/{ch}/release/dev/yoli/pam/BuildConfig.java", b'BOOTSTRAP_URLS = "";')
elif name == "node":
    out = Path(args[args.index("--out") + 1])
    put(out, b"MZ")
    with out.open("r+b") as f: f.truncate((21 << 20) + 1)
    put(root / "windows/release/win-unpacked/resources/app.asar", b'{"build": 10,}')
elif name == "ditto":
    put(Path(args[-1]))
elif name == "aapt2":
    assert args[:2] == ["dump", "badging"] and Path(args[-1]).is_file()
    package = "dev.yoli.pam.global" if "global" in Path(args[-1]).name else "dev.yoli.pam"
    print(f"package: name='{package}' versionCode='10' versionName='9.9.9'")
elif name == "apksigner":
    assert args[0] == "verify" and set(args[1:-1]) == {"--verbose", "--print-certs"} and Path(args[-1]).is_file()
    print("Verified using v1 scheme (JAR signing): false")
    print("Verified using v2 scheme (APK Signature Scheme v2): false")
    print("Verified using v3 scheme (APK Signature Scheme v3): true")
    print("Verified using v3.1 scheme (APK Signature Scheme v3.1): false")
    print("Number of signers: 1")
    print("Signer #1 certificate DN: CN=Familiar Release")
    print("Signer #1 certificate SHA-256 digest: " + os.environ.get("TEST_CERT", "a" * 64))
elif name == "java":
    assert args[:3] == ["-cp", str(root / "sdk/build-tools/1/lib/apksigner.jar"), str(root / "ops/VerifyApkLineage.java")]
    assert Path(args[3]).is_file() and args[4] == str(root / "proto/android_signing.lineage")
    assert args[5:] == ["d" * 64, "a" * 64]
    if os.environ.get("TEST_NO_LINEAGE"):
        sys.exit("apk missing signing history")
elif name == "codesign":
    print("designated => identifier test and anchor trusted")
elif name == "plutil":
    if "raw" not in args:
        print("[]")
    else:
        key = args[args.index("-extract") + 1]
        app = Path(args[-1]).parent.parent.name
        mac = json.loads((root / "profiles/out/open.json").read_text())["mac"]
        entry = next(v for v in mac.values() if f"{v['app_name']}.app" == app)
        print(entry["bundle_id"] if key == "CFBundleIdentifier" else entry["app_name"])
elif name == "bootstrap_seed.sh":
    if args:
        assert all(Path(p).is_file() for p in args[1:]), args
        sys.exit(int(os.environ.get("TEST_SEED_RC", "0")))
elif name == "package_core_src.sh":
    with zipfile.ZipFile(args[0], "w") as z:
        for p in ("core/pyproject.toml", "core/uv.lock", "core/scripts/install_core.sh", "diary/pyproject.toml"):
            z.writestr(p, "test")
elif name == "curl":
    print("404" if "-w" in args else "test site", end="")
elif name not in ("npm", "npx", "ssh", "rsync", "unzip", "verify_build.sh", "build_app.sh", "deploy_group.sh"):
    raise SystemExit(f"unexpected command: {name} {args}")
'''
    for path in ("android/gradlew", "ops/bootstrap_seed.sh", "ops/package_core_src.sh", "ops/verify_build.sh", "ops/deploy_group.sh",
                 "macos/scripts/build_app.sh", "sdk/build-tools/1/aapt2", "sdk/build-tools/1/apksigner", "java/bin/java",
                 *(f"bin/{name}" for name in ("git", "node", "npm", "npx", "codesign", "plutil", "ditto", "ssh", "rsync", "curl", "unzip"))):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(stub)
        file.chmod(0o755)
    (root / "profiles/out").mkdir(parents=True, exist_ok=True)
    # 配置档校验会逐个核对 defaults.policies.* 在包内的同名策略文件
    shutil.copytree(OPS.parent / "core/src/pam/prompts/policies", root / "core/src/pam/prompts/policies")
    # ops/publish_dist.py 真身要连 R2 / 魔搭（缺凭据退 2、publish_public.sh 就当分发没过），沙箱里换成桩：
    # 只干真身那件夹具要用的事——按真实契约把「离线首装包清单」落到 --manifest-out（--site-only 与 dl.json 的唯一来源），退 0。
    (root / "ops/publish_dist.py").write_text("#!" + sys.executable + "\n" + r'''
import hashlib, json, os, sys
from pathlib import Path
root = Path(os.environ["TEST_RELEASE_ROOT"])
args = sys.argv[1:]
def opt(key, default=None):
    return args[args.index(key) + 1] if key in args else default
names = (("macos-zh", "familiar-mac.zip"), ("macos-en", "familiar-mac-global.zip"),
         ("windows-zh", "windows-zh.exe"), ("windows-en", "windows-en.exe"),
         ("linux-deb", "linux.deb"), ("linux-appimage", "linux.appimage"),
         ("android-cn", "familiar-android.apk"), ("android-global", "familiar-android-global.apk"))
assets = {}
for d in [args[i + 1] for i, a in enumerate(args) if a == "--seed-dir"]:
    for key, name in names:
        p = Path(d) / name
        if p.is_file() and key not in assets:
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            assets[key] = {"key": key, "role": "seed", "file": name, "sha256": sha, "size": p.stat().st_size,
                           "url": "https://dl.invalid/v1/app/i/" + sha[:16] + "/" + name,
                           "cn_url": "https://ms.invalid/stable/" + name, "github_url": None}
with (root / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"name": "publish_dist.py", "args": args, "seed": os.environ.get("PAM_BOOTSTRAP"),
                        "manifest": (root / "build/ota/ota-manifest.json").exists(),
                        "downloads": (root / "site/public/_site/dl.json").exists()}) + "\n")
if not assets:
    raise SystemExit("publish_dist.py 桩：没有可推的离线首装包")
ver = opt("--version", "0.0.0")
out = Path(opt("--manifest-out", str(root / "build/dist/dist-manifest.json")))
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps({"version": ver, "build": int(opt("--build", "0")), "tag": "v" + ver,
                           "assets": assets, "ota": {}}, ensure_ascii=False, indent=1) + "\n")
print("# 桩：已写 %s（%d 个离线首装包）" % (out, len(assets)))
''')
    (root / "proto").mkdir(parents=True, exist_ok=True)
    (root / "proto/android_signing.json").write_text(json.dumps({
        "schema": 1, "sha256_cert_fingerprints": [":".join(["AA"] * 32)],
        "previous_sha256_cert_fingerprints": [":".join(["DD"] * 32)]}))
    (root / "proto/android_signing.lineage").write_bytes(b"test signing history")
    (root / "sdk/build-tools/1/lib").mkdir()
    (root / "sdk/build-tools/1/lib/apksigner.jar").write_bytes(b"sdk")
    # build_app.sh 是桩、不产 .app：按 open 档的两个变体造出包，供发版脚本的身份断言与 ditto 使用
    for app_name in ("Familiar", "Familiar Global"):
        info = root / f"macos/build/open/{app_name}.app/Contents/Info.plist"
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_text("fake")
    (root / "bin/python3").symlink_to(sys.executable)
    env = {"PATH": f"{root}/bin:/usr/bin:/bin", "HOME": str(root / "home"), "TEST_RELEASE_ROOT": str(root),
           "JAVA_HOME": str(root / "java"), "APK_BUILD_TOOLS": str(root / "sdk/build-tools/1"),
           "PAM_BUILD": "10", "PAM_HA_TOKEN": str(root / "ha.token"),
           "HOST": "test-host", "CLOUDFLARE_API_TOKEN": "test-token", "PAM_INSPIRATION_SITE": "0"}
    return root, env


def _release_calls(root):
    return [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("mode", ["--apply", "--site-only"])
@pytest.mark.parametrize("seed_rc", [0, 2])
def test_publish_public_gates_downloads_on_seed(release_sandbox, mode, seed_rc):
    root, env = release_sandbox
    if mode == "--site-only":
        import hashlib

        # --site-only 不构建、不调 publish_dist.py：dl.json 的唯一来源是上一轮分发落的 build/dist/dist-manifest.json
        # （0ce082e67 之前是 build/ota/ota-manifest.json）。清单里的包按文件名 + sha256 在本机认：
        # 认得到才会真调 bootstrap_seed.sh --absent（认不到只是「不在本机」的告警，测不出 TEST_SEED_RC）。
        dist = root / "build/dist"
        dist.mkdir(parents=True)
        assets = {}
        for key, name in (("macos-zh", "familiar-mac.zip"), ("android-cn", "familiar-android.apk")):
            (dist / name).write_bytes(b"test")
            assets[key] = {"key": key, "role": "seed", "file": name, "size": 4,
                           "sha256": hashlib.sha256(b"test").hexdigest(),
                           "url": f"https://dl.invalid/v1/app/i/0000000000000000/{name}",
                           "cn_url": f"https://ms.invalid/stable/{name}", "github_url": None}
        (dist / "dist-manifest.json").write_text(json.dumps({"version": "9.9.9", "build": 10, "assets": assets}))
    p = subprocess.run(["bash", str(root / "ops/publish_public.sh"), mode], env={**env, "TEST_SEED_RC": str(seed_rc)}, capture_output=True, text=True, timeout=30)
    assert p.returncode == seed_rc, p.stderr
    calls = _release_calls(root)
    gate = next(i for i, c in enumerate(calls) if c["name"] == "bootstrap_seed.sh" and c["args"][0] == "--absent")
    effects = [i for i, c in enumerate(calls) if c["name"] in ("ssh", "rsync", "npx")]
    if seed_rc:
        assert not effects
    else:
        assert effects and all(i > gate for i in effects)
    if mode == "--apply":
        for tool, index in (("apksigner", -1), ("java", 3)):
            assert {Path(c["args"][index]).name for c in calls[:gate] if c["name"] == tool} >= {
                "familiar-android.apk", "familiar-android-global.apk"}
    if mode == "--site-only":
        assert calls[gate]["downloads"]
        assert json.loads((root / "site/public/_site/dl.json").read_text())["ready"] is True


@pytest.mark.parametrize("seed_rc", [0, 2])
def test_release_ota_ships_packages_without_entries(release_sandbox, seed_rc):
    root, env = release_sandbox
    p = subprocess.run(["bash", str(root / "ops/release_ota.sh")], env={**env, "TEST_SEED_RC": str(seed_rc)}, capture_output=True, text=True, timeout=30)
    assert p.returncode == seed_rc, p.stderr
    calls = _release_calls(root)
    inject = next(i for i, c in enumerate(calls) if c["name"] == "bootstrap_seed.sh" and not c["args"])
    builds = [i for i, c in enumerate(calls) if c["name"] in ("gradlew", "node", "build_app.sh")]
    check = next(i for i, c in enumerate(calls) if c["name"] == "bootstrap_seed.sh" and c["args"])
    for tool, index in (("apksigner", -1), ("java", 3)):
        assert {Path(c["args"][index]).name for c in calls[:check] if c["name"] == tool} >= {
            "android-cn.apk", "android-global.apk"}
    assert builds and inject < min(builds) <= max(builds) < check
    assert all(calls[i]["seed"] == "" for i in builds)
    assert calls[check]["args"][0] == "--check" and not calls[check]["manifest"]
    assert {Path(p).name for p in calls[check]["args"][1:]} == {
        "android-cn.apk", "android-global.apk", "macos-zh.zip", "macos-en.zip", "windows-zh.exe", "windows-en.exe"}
    assert (root / "build/ota/ota-manifest.json").exists() is (seed_rc == 0)
    deployed = [c for c in calls if c["name"] == "deploy_group.sh"]
    assert bool(deployed) is (seed_rc == 0)
    if deployed:
        assert deployed[0]["manifest"]


def test_release_ota_ships_windows_every_release(release_sandbox):
    root, env = release_sandbox
    p = subprocess.run(["bash", str(root / "ops/release_ota.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    ota = root / "build/ota"
    manifest = json.loads((ota / "ota-manifest.json").read_text())
    for key in ("windows-zh", "windows-en"):
        assert manifest[key]["file"] == f"{key}.exe"
        assert manifest[key]["size"] == (ota / f"{key}.exe").stat().st_size
    p = subprocess.run(["bash", str(root / "core/scripts/deploy_core.sh"), "test-host"],
                       env={**env, "PAM_OTA_DIR": str(ota), "PAM_EXTRA_HOSTS": "127.0.0.2"}, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    commands = [shlex.split(line[2:]) for line in p.stdout.splitlines() if line.startswith("+ rsync ")]
    uploads = {Path(c[-2]).name for c in commands if c[-1].endswith(".uploading")}
    assert {"windows-zh.exe", "windows-en.exe"} <= uploads


@pytest.mark.parametrize("script,args", [("release_ota.sh", []), ("publish_public.sh", ["--apply"])])
@pytest.mark.parametrize("failure", [{"TEST_CERT": "b" * 64}, {"TEST_CERT": "d" * 64}, {"TEST_NO_LINEAGE": "1"}])
def test_release_refuses_unregistered_apk_before_publish(release_sandbox, script, args, failure):
    root, env = release_sandbox
    result = subprocess.run(["bash", str(root / "ops" / script), *args], env={**env, **failure},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2, result.stderr
    calls = _release_calls(root)
    assert any(c["name"] == "apksigner" for c in calls)
    if "TEST_CERT" in failure:
        assert failure["TEST_CERT"] in result.stderr
    else:
        assert any(c["name"] == "java" for c in calls)
    assert not any(c["name"] in ("deploy_group.sh", "publish_dist.py", "rsync", "ssh", "npx") for c in calls)
    assert not (root / "build/ota/ota-manifest.json").exists()


@pytest.mark.parametrize("cert,checks,ok", [
    ("a" * 64, ["apk_check", "seed", "signing_lineage"], True),
    ("b" * 64, ["apk_check", "seed", "signing_lineage"], False),
    ("d" * 64, ["apk_check", "seed", "signing_lineage"], False),
    ("a" * 64, ["apk_check", "seed"], False),
    ("a" * 64, ["apk_check", "signing_lineage"], False),
    ("a" * 64, ["seed", "signing_lineage"], False),
])
def test_release_ota_android_remote_keeps_checks(release_sandbox, cert, checks, ok):
    root, env = release_sandbox
    (root / "android/local.properties").unlink()
    remote = root / "android.json"
    remote.write_text(json.dumps({"sha": "a" * 40, "version": "9.9.9", "build": 10, "bootstrap": "", "cert": cert, "checks": checks,
                                 "host": "test-host", "dir": "test-build", "files": {
                                     key: {"file": f"{key}.apk", "sha256": "b" * 64, "size": 21 << 20} for key in ("android-cn", "android-global")}}))
    p = subprocess.run(["bash", str(root / "ops/release_ota.sh")], env={**env, "PAM_ANDROID_REMOTE": str(remote)}, capture_output=True, text=True, timeout=30)
    assert p.returncode == (0 if ok else 2), p.stderr
    manifest = root / "build/ota/ota-manifest.json"
    assert manifest.exists() is ok
    assert not any(c["name"] in ("gradlew", "apksigner", "aapt2", "java") for c in _release_calls(root))
    if ok:
        published = json.loads(manifest.read_text())
        for key, entry in json.loads(remote.read_text())["files"].items():
            assert {field: published[key][field] for field in entry} == entry
    else:
        assert ("cert=" if cert != "a" * 64 else "checks=") in p.stderr
        assert not any(c["name"] == "deploy_group.sh" for c in _release_calls(root))


# ---------- 本机模型服务健康看守 ops/model_guard.py / ops/install_model_guard.sh ----------
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402


class _Model(BaseHTTPRequestHandler):
    vision_ok = True
    seen: list = []
    in_flight = None  # None：没有 /v1/status
    slow = 0.0
    full = False

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/v1/status":
            if _Model.in_flight is None:
                return self._send(404, {})
            return self._send(200, {"activity": {"in_flight": _Model.in_flight, "requests": 1}})
        self._send(200, {"data": [{"id": "m"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        img = isinstance(body["messages"][0]["content"], list)
        _Model.seen.append(("image" if img else "text", body["model"]))
        if _Model.slow:
            time.sleep(_Model.slow)
            return
        if _Model.full:
            return self._send(429, {"error": {"message": "queue full"}})
        if img and not _Model.vision_ok:
            self._send(503, {"error": {"type": "server_error", "message": "the vision encoder failed to start"}})
        else:
            self._send(200, {"choices": [{"message": {"content": "x"}}]})


@pytest.fixture
def model_srv():
    _Model.vision_ok, _Model.seen, _Model.in_flight, _Model.slow, _Model.full = True, [], None, 0.0, False
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def guard(tmp_path, url, state="active", since="1", timeout="5"):
    fake = tmp_path / "systemctl"
    fake.write_text(f'#!/bin/sh\nif [ "$1" = show ]; then echo ActiveState={state}; echo ActiveEnterTimestampMonotonic={since}; '
                    f'else echo "$@" >> {tmp_path}/calls; fi\n')
    fake.chmod(0o755)
    e = {**os.environ, "GUARD_URL": url, "GUARD_SYSTEMCTL": str(fake), "GUARD_LOG": str(tmp_path / "logs/model-guard.log"),
         "GUARD_STATE": str(tmp_path / "state.json"), "GUARD_TIMEOUT_S": timeout, "GUARD_GRACE_S": "600"}
    p = subprocess.run([sys.executable, str(OPS / "model_guard.py")], env=e, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    calls = tmp_path / "calls"
    return calls.read_text().splitlines() if calls.exists() else []


def test_guard_healthy_probes_text_and_fresh_image(tmp_path, model_srv):
    url = f"http://127.0.0.1:{model_srv.server_port}/v1"
    assert guard(tmp_path, url) == []
    assert _Model.seen == [("text", "m"), ("image", "m")]
    assert not (tmp_path / "logs/model-guard.log").exists()


def test_guard_restarts_after_three_failures_and_respects_gap(tmp_path, model_srv):
    url = f"http://127.0.0.1:{model_srv.server_port}/v1"
    _Model.vision_ok = False
    assert guard(tmp_path, url) == [] and guard(tmp_path, url) == []
    assert guard(tmp_path, url) == ["restart strata.service"]
    for _ in range(3):  # 又连续失败 3 轮，但离上次重启不到 10 分钟：不再重启
        assert guard(tmp_path, url) == ["restart strata.service"]
    log = (tmp_path / "logs/model-guard.log").read_text()
    assert log.count("重启 strata.service") == 1 and "读图请求 HTTP 503" in log and "这轮不重启" in log
    assert (tmp_path / "logs/alerts.log").read_text().count("ALERT: 重启 strata.service") == 1
    _Model.vision_ok = True
    guard(tmp_path, url)
    assert "恢复" in (tmp_path / "logs/model-guard.log").read_text().splitlines()[-1]


def test_guard_busy_queue_timeout_is_not_counted(tmp_path, model_srv):
    url = f"http://127.0.0.1:{model_srv.server_port}/v1"
    _Model.slow, _Model.in_flight = 1.5, 3  # 引擎里有别的请求在跑，探测排队超时
    for _ in range(4):
        assert guard(tmp_path, url, timeout="0.5") == []
    assert json.loads((tmp_path / "state.json").read_text())["fails"] == 0
    assert "这一轮不计" in (tmp_path / "logs/model-guard.log").read_text()
    _Model.slow, _Model.full = 0.0, True  # 排队满回 429 也是忙
    assert guard(tmp_path, url) == []
    assert json.loads((tmp_path / "state.json").read_text())["fails"] == 0


def test_guard_idle_timeout_still_restarts(tmp_path, model_srv):
    url = f"http://127.0.0.1:{model_srv.server_port}/v1"
    _Model.slow, _Model.in_flight = 1.5, 0  # 空闲还超时：编码器卡死那类，照样计数重启
    assert guard(tmp_path, url, timeout="0.5") == [] and guard(tmp_path, url, timeout="0.5") == []
    assert guard(tmp_path, url, timeout="0.5") == ["restart strata.service"]
    assert "空闲" in (tmp_path / "logs/model-guard.log").read_text()


def test_guard_leaves_stopped_or_loading_service_alone(tmp_path):
    dead = "http://127.0.0.1:9/v1"
    for _ in range(4):
        assert guard(tmp_path, dead, state="inactive") == []
        assert guard(tmp_path, dead, since="0") == []  # 刚启动、端口没开：在加载
    assert json.loads((tmp_path / "state.json").read_text())["fails"] == 0


def test_install_model_guard_prints_units_by_default():
    p = subprocess.run(["bash", str(OPS / "install_model_guard.sh"), "--local"], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "GUARD_UNIT": "x.service"})
    assert p.returncode == 0 and "Environment=GUARD_UNIT=x.service" in p.stdout and "OnUnitActiveSec=60s" in p.stdout
    bad = subprocess.run(["bash", str(OPS / "install_model_guard.sh"), "--local"], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "GUARD_FAILS": "3;rm"})
    assert bad.returncode == 2


def test_backup_has_no_token_tables_rows(tmp_path):
    # 冷备里不带令牌：auth_tokens / apns_tokens 的行在快照里清空，其余表照常
    h, conn = home(tmp_path)
    conn.execute("CREATE TABLE auth_tokens (token_hash TEXT PRIMARY KEY, kind TEXT)")
    conn.execute("INSERT INTO auth_tokens VALUES ('deadbeef-secret-hash', 'refresh')")
    conn.execute("CREATE TABLE apns_tokens (node_id TEXT PRIMARY KEY, token TEXT)")
    conn.execute("INSERT INTO apns_tokens VALUES ('phone', 'apns-secret-token')")
    conn.commit()
    p = run(tmp_path)
    assert p.returncode == 0, p.stderr
    (out,) = (tmp_path / "bak").glob("pam-*.tar.gz")
    with tarfile.open(out) as tar:
        tar.extract("pam.db", tmp_path / "restore", filter="data")
    r = sqlite3.connect(tmp_path / "restore/pam.db")
    assert r.execute("SELECT count(*) FROM auth_tokens").fetchone()[0] == 0
    assert r.execute("SELECT count(*) FROM apns_tokens").fetchone()[0] == 0
    assert r.execute("SELECT count(*) FROM t").fetchone()[0] == 50
    r.close()
    raw = (tmp_path / "restore/pam.db").read_bytes()
    assert b"deadbeef-secret-hash" not in raw and b"apns-secret-token" not in raw  # VACUUM 后空闲页里也没有
    assert conn.execute("SELECT count(*) FROM auth_tokens").fetchone()[0] == 1  # 线上库没被动
    conn.close()


def test_verify_build_quick_core_runs_ratchets():
    """step_core 在 --quick 下也跑只减不增的检查（pre-push 与发版开头都走 verify_build.sh --quick core）；core.yml 在装浏览器前先跑。"""
    repo = Path(__file__).resolve().parents[2]
    sh = (repo / "ops/verify_build.sh").read_text(encoding="utf-8")
    body = sh[sh.index("step_core()"):sh.index("step_web()")]
    ratchets = body.index("core-ratchets")
    assert body.index("core-compileall") < ratchets < body.index("if ${QUICK}")
    assert (repo / "ops/ci/check_ratchets.sh").is_file()
    wf = (repo / ".github/workflows/core.yml").read_text(encoding="utf-8")
    assert wf.index("check_ratchets.sh") < wf.index("playwright install")


# ---- 全量扫描补的回归（claude/scan-ops-scripts-diary）----
def _git_repo_with_commit(tmp_path: Path, epoch: int) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    env = {**os.environ, "GIT_AUTHOR_DATE": f"{epoch} +0000", "GIT_COMMITTER_DATE": f"{epoch} +0000",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=env)
    return r


def _release_ota_build_line(script: Path) -> str:
    (line,) = [ln for ln in script.read_text().splitlines() if ln.startswith('PAM_BUILD="${PAM_BUILD:-')]
    return line


@pytest.mark.parametrize("script", ["release_ota.sh", "release/tools/release_ota.remote.sh", "release/tools/release_ota.win-remote.sh"])
def test_release_ota_default_build_comes_from_head_commit_time(tmp_path, script):
    """AGENTS.md 不变量 1：-PpamBuild 由 HEAD 提交时间推导；用当前时间会让同一 SHA 每次号都不同，gradle 缓存全失效。"""
    epoch = 1767225600 + 60 * 12345
    repo = _git_repo_with_commit(tmp_path, epoch)
    line = _release_ota_build_line(OPS / script)

    def build() -> str:
        env = {k: v for k, v in os.environ.items() if k != "PAM_BUILD"}
        p = subprocess.run(["bash", "-c", f'REPO="{repo}"\n{line}\necho "$PAM_BUILD"'], capture_output=True, text=True, env=env, timeout=30)
        assert p.returncode == 0, p.stderr
        return p.stdout.strip()

    assert build() == "12345"
    time.sleep(1.1)
    assert build() == "12345"  # 与墙钟无关
    p = subprocess.run(["bash", "-c", f'REPO="{repo}"\n{line}\necho "$PAM_BUILD"'], capture_output=True, text=True,
                       env={**os.environ, "PAM_BUILD": "777"}, timeout=30)
    assert p.stdout.strip() == "777"  # 显式指定（发版链路传进来的）仍然优先


def _notes(tmp_path: Path, version: str) -> str:
    cl = tmp_path / "CHANGELOG.md"
    cl.write_text("# C\n\n## [Unreleased]\n- u\n\n## [0.4.0.1] - 2026-11-20\n- 修复版\n\n## [0.4.0] - 2026-11-19\n- 正式版甲\n- 正式版乙\n\n## 0.3.9\n- 旧版\n")
    p = subprocess.run(["bash", str(OPS / "lib/changelog_section.sh"), version, str(cl)], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_changelog_section_is_exact_match_not_prefix(tmp_path):
    """release.yml 取 0.4.0 的说明时，不能把排在上面的 [0.4.0.1] 当成它。"""
    assert _notes(tmp_path, "0.4.0").splitlines() == ["- 正式版甲", "- 正式版乙", ""]
    assert _notes(tmp_path, "0.4.0.1").strip() == "- 修复版"
    assert _notes(tmp_path, "0.3.9").strip() == "- 旧版"
    assert _notes(tmp_path, "0.4") == ""  # 前缀不算


def test_release_workflow_uses_the_exact_changelog_helper():
    wf = (OPS.parent / ".github/workflows/release.yml").read_text()
    assert "ops/lib/changelog_section.sh" in wf and "$0 ~ \"^## " not in wf


def test_timer_installer_rejects_whitespace_in_paths(tmp_path):
    """路径里的空格会让 systemd 单元里 Environment=BACKUP_DIR=… 被拆成两个赋值，备份落到错误位置。"""
    for var in ("BACKUP_DIR", "PAM_HOME"):
        p = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "--local"], capture_output=True, text=True, timeout=30,
                           env={**os.environ, var: "~/my backups"})
        assert p.returncode == 2 and "空格" in p.stderr, var
    ok = subprocess.run(["bash", str(OPS / "install_backup_timer.sh"), "--local"], capture_output=True, text=True, timeout=30,
                        env={**os.environ, "BACKUP_AT": "Mon *-*-* 03:00:00"})
    assert ok.returncode == 0 and "OnCalendar=Mon *-*-* 03:00:00" in ok.stdout  # 日历表达式里的空格是合法的


def test_agents_md_lists_exactly_the_seven_release_assets():
    """AGENTS.md、release.yml 的发版附件要和唯一清单 scripts/lib/release_assets.txt 一一对应（数量和名字都对）。"""
    manifest = (OPS.parent / "scripts/lib/release_assets.txt").read_text()
    names = [line.strip() for line in manifest.splitlines() if line.strip() and not line.startswith("#")]
    assert len(names) == len(set(names))
    wf = (OPS.parent / ".github/workflows/release.yml").read_text()
    agents = (OPS.parent / "AGENTS.md").read_text()
    for n in names:
        assert n in agents, n
        assert n.replace("<tag>", "${GITHUB_REF_NAME}") in wf, n
    assert f"恰好 {len(names)} 个" in agents
    assert f"共 {len(names)} 个附件" in wf
    assert "scripts/lib/check_release_assets.sh" in wf


# ---- 测试临时目录治理（11-20 daheng 磁盘盘点：pytest 的 --basetemp 没人清，每天净增约 95 GB）：ops/tmp_clean.py、ops/install_tmp_clean_timer.sh、basetemp 清理函数 ----
TMP_CLEAN = OPS / "tmp_clean.py"
GUARD_FILE = OPS / "lib" / "basetemp_guard.sh"
HOUR = 3600
NOW = 1_800_000_000.0   # 假「现在」；目录的 ctime 是真实时间（远早于它），所以只有 mtime 能让目录显得「新」


def _mk(path: Path, age_h: float, size: int = 10, now: float = NOW) -> Path:
    """建一个目录，里面放个文件，目录 mtime 设成 now 之前 age_h 小时（子文件 mtime 同；ctime 改不了，见 NOW 注释）。"""
    path.mkdir(parents=True)
    (path / "f").write_bytes(b"x" * size)
    t = now - age_h * HOUR
    os.utime(path / "f", (t, t))
    os.utime(path, (t, t))
    return path


def _clean(tmp_path, *args, proc=None, now=NOW, **env):
    e = {**os.environ, "CLEAN_TMP_ROOT": str(tmp_path / "tmp"), "CLEAN_HOME": str(tmp_path / "home"), "CLEAN_PROC": str(proc or tmp_path / "proc"),
         "CLEAN_NOW": str(now), "CLEAN_LOG": str(tmp_path / "tc.log"), **env}
    (tmp_path / "proc").mkdir(exist_ok=True)
    return subprocess.run([sys.executable, str(TMP_CLEAN), *args], env=e, capture_output=True, text=True, timeout=60)


def _world(tmp_path):
    tmp, rt = tmp_path / "tmp", tmp_path / "home" / "pam-remote-test"
    w = {
        "pamt_old": _mk(tmp / "pamt-111", 5),
        "pamt_new": _mk(tmp / "pamt-222", 1),            # 3 小时内：不动
        "pt_old": _mk(tmp / "pt-abc", 9),
        "pyt_old": _mk(tmp / "pytest-of-ai" / "pytest-7", 6),
        "rt_old": _mk(rt / "claude-feat-x", 7),
        "stall": _mk(rt / "core-stall-watch", 30),       # 保留名单
        "final_old": _mk(rt / "final-aaa", 40),
        "final_new": _mk(rt / "final-bbb", 20),          # final-* 里最近的 1 个
        "outside": _mk(tmp / "docker-stuff", 99),        # 白名单外：任何年龄都不碰
        "other_home": _mk(tmp_path / "home" / "strata", 99),
    }
    return w


def test_tmp_clean_selects_only_old_whitelisted_dirs(tmp_path):
    w = _world(tmp_path)
    p = _clean(tmp_path)
    assert p.returncode == 0, p.stderr
    gone = {"pamt_old", "pt_old", "pyt_old", "rt_old", "final_old"}
    for k, v in w.items():
        assert v.exists() is (k not in gone), k
    assert "合计释放" in p.stdout and "已删" in p.stdout
    log = (tmp_path / "tc.log").read_text()  # 每次删了什么都落日志
    assert str(w["pamt_old"]) in log and str(w["outside"]) not in log.split("保留")[0]


def test_tmp_clean_dry_run_deletes_nothing_but_prints_the_plan(tmp_path):
    w = _world(tmp_path)
    p = _clean(tmp_path, "--dry-run")
    assert p.returncode == 0, p.stderr
    assert all(v.exists() for v in w.values())
    assert f"将删 {w['pamt_old']}" in p.stdout and f"将删 {w['rt_old']}" in p.stdout
    assert "保留" in p.stdout and "final-* 里最近的 1 个" in p.stdout and "保留名单" in p.stdout
    assert str(w["outside"]) not in p.stdout  # 白名单外的目录连候选都不是


def test_tmp_clean_skips_dirs_a_process_is_using(tmp_path):
    w = _world(tmp_path)
    proc = tmp_path / "fakeproc"
    for pid, how in (("101", "cwd"), ("102", "fd"), ("103", "cmdline")):
        d = proc / pid
        (d / "fd").mkdir(parents=True)
        os.symlink("/", d / "cwd")
        (d / "cmdline").write_bytes(b"python\0-m\0pytest\0")
        if how == "cwd":
            (d / "cwd").unlink(); os.symlink(w["pamt_old"], d / "cwd")
        elif how == "fd":
            os.symlink(w["pt_old"] / "f", d / "fd" / "3")
        else:
            (d / "cmdline").write_bytes(b"pytest\0--basetemp=" + str(w["pyt_old"]).encode() + b"\0")
    p = _clean(tmp_path, proc=proc)
    assert p.returncode == 0, p.stderr
    assert w["pamt_old"].exists() and w["pt_old"].exists() and w["pyt_old"].exists()   # cwd / 打开的文件 / 命令行里的路径，都算在用
    assert not w["rt_old"].exists()                                                    # 没人用的照删
    assert "有进程在用" in p.stdout


def test_tmp_clean_refuses_to_delete_when_it_cannot_see_processes(tmp_path):
    w = _world(tmp_path)
    p = _clean(tmp_path, proc=tmp_path / "no-such-proc")
    assert p.returncode == 2 and all(v.exists() for v in w.values())


def test_tmp_clean_never_follows_symlinks_out_of_the_whitelist(tmp_path):
    precious = _mk(tmp_path / "precious", 99)
    tmp = tmp_path / "tmp"; tmp.mkdir()
    os.symlink(precious, tmp / "pamt-link")                 # 名字对、但是个符号链接指向白名单外
    p = _clean(tmp_path)
    assert p.returncode == 0 and precious.exists() and (precious / "f").exists() and (tmp / "pamt-link").is_symlink()


def test_tmp_clean_ignores_future_mtime_written_by_test_fixtures(tmp_path):
    """core/tests/test_diskspace.py 把文件 mtime 写成 2027-01（T0=1.8e9 当「现在」）：find -mtime 因此判不出新旧。
    这里目录自身 mtime 在「未来」：不能因此永远算新；同时新建的目录（ctime 新）也不能被误判成旧。"""
    tmp = tmp_path / "tmp"
    stale = _mk(tmp / "pamt-9", 0)
    os.utime(stale, (NOW + 400 * 86400, NOW + 400 * 86400))                 # 目录 mtime 在一年后
    os.utime(stale / "f", (NOW + 400 * 86400, NOW + 400 * 86400))
    p = _clean(tmp_path, now=time.time() + 10 * HOUR)                       # 真实时间 +10h：ctime（真实创建时刻）已经老了
    assert p.returncode == 0 and not stale.exists(), p.stdout
    fresh = _mk(tmp / "pamt-10", 0, now=time.time())
    os.utime(fresh, (time.time() + 400 * 86400,) * 2)
    p = _clean(tmp_path, now=time.time())                                    # ctime 是刚才：不算旧
    assert fresh.exists() and "最近动过" in p.stdout


def test_tmp_clean_env_age_threshold_and_failure_scenes(tmp_path):
    tmp = tmp_path / "tmp"
    a = _mk(tmp / "pamt-1", 5)
    scene = _mk(tmp / "pamt-2", 5)
    (scene / ".pam-keep-fail").write_text("")
    os.utime(scene, (NOW - 5 * HOUR,) * 2)
    p = _clean(tmp_path, CLEAN_AGE_H="6")
    assert a.exists() and scene.exists()                    # 5 小时 < 6 小时阈值
    p = _clean(tmp_path)
    assert not a.exists() and scene.exists()                # 失败现场按 24 小时算
    p = _clean(tmp_path, CLEAN_FAIL_AGE_H="4")
    assert not scene.exists(), p.stdout
    assert _clean(tmp_path, CLEAN_AGE_H="0").returncode != 0


def test_tmp_clean_timer_installer_prints_hourly_low_priority_units(tmp_path):
    sh = str(OPS / "install_tmp_clean_timer.sh")
    p = subprocess.run(["bash", sh, "daheng"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    for want in ("familiar-tmp-clean.service", "familiar-tmp-clean.timer", "OnCalendar=hourly", "Persistent=true", "Nice=19", "IOSchedulingClass=idle",
                 "Environment=CLEAN_AGE_H=3", "ExecStart=/usr/bin/env python3 %h/.local/share/familiar/tmp_clean.py"):
        assert want in p.stdout, want
    d = subprocess.run(["bash", sh, "daheng", "--dry-run"], capture_output=True, text=True, timeout=30)
    assert d.returncode == 0 and d.stdout == p.stdout        # 默认和 --dry-run 都只打印
    for bad in ({"CLEAN_AGE_H": "0"}, {"CLEAN_AGE_H": "3;rm -rf /"}, {"CLEAN_EVERY": "hourly\nExecStart=/bin/x"}):
        r = subprocess.run(["bash", sh, "daheng"], capture_output=True, text=True, timeout=30, env={**os.environ, **bad})
        assert r.returncode == 2, bad


def _guard_run(tmp_path, bt, rc):
    env = {**os.environ, "PAMT_TMP": str(tmp_path / "tmp"), "HOME": str(tmp_path / "home")}
    script = f'source "{GUARD_FILE}"; pamt_finish "{bt}" "{rc}"'
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)


def test_basetemp_guard_deletes_on_success_and_interrupt_keeps_only_newest_failure(tmp_path):
    tmp = tmp_path / "tmp"
    ok = _mk(tmp / "pamt-1", 0); intr = _mk(tmp / "pt-2", 0)
    assert _guard_run(tmp_path, ok, 0).returncode == 0 and not ok.exists()
    _guard_run(tmp_path, intr, "intr"); assert not intr.exists()
    f1 = _mk(tmp / "pamt-3", 0); f2 = _mk(tmp / "pamt-4", 0)
    _guard_run(tmp_path, f1, 1); assert f1.exists() and (f1 / ".pam-keep-fail").exists()   # 失败：留现场
    _guard_run(tmp_path, f2, 1); assert f2.exists() and not f1.exists()                    # 再失败一次：只留最近 1 份
    _guard_run(tmp_path, f2, ""); assert f2.exists()                                       # 退出码没取到按失败算，不误删现场


def test_basetemp_guard_refuses_paths_outside_the_whitelist(tmp_path):
    victim = _mk(tmp_path / "home" / "pam-remote-test" / "x" / "build" / "keep", 0)
    other = _mk(tmp_path / "tmp" / "elsewhere", 0)
    bt_ok = _mk(tmp_path / "home" / "pam-remote-test" / "x" / "build" / "bt", 0)
    for bad in (victim, other, tmp_path / "tmp", tmp_path / "home", f"{tmp_path}/tmp/pamt-1/../elsewhere", "", "/", f"{tmp_path}/tmp/pamt-"):
        r = _guard_run(tmp_path, bad, 0)
        assert r.returncode == 0
    assert victim.exists() and other.exists() and (tmp_path / "tmp").exists() and (tmp_path / "home").exists()
    _guard_run(tmp_path, bt_ok, 0)
    assert not bt_ok.exists()                                # ~/pam-remote-test/<本次>/build/bt 在白名单内


def test_basetemp_guard_trap_cleans_even_when_the_script_dies(tmp_path):
    bt = _mk(tmp_path / "tmp" / "pamt-5", 0)
    env = {**os.environ, "PAMT_TMP": str(tmp_path / "tmp"), "HOME": str(tmp_path / "home")}
    s = (f'source "{GUARD_FILE}"; BT="{bt}"; PT_RC=""; trap \'pamt_finish "$BT" "${{PT_RC:-}}"\' EXIT; '
         f"trap 'PT_RC=intr; exit 143' HUP INT TERM; PT_RC=0; kill -TERM $$; sleep 1")
    subprocess.run(["bash", "-c", s], env=env, capture_output=True, timeout=30)
    assert not bt.exists()                                   # 脚本被 TERM 也删（信号 trap 把状态改成 intr）


def test_basetemp_guard_is_inlined_verbatim_and_used_by_every_daheng_pytest_entry():
    """内联副本必须逐字一致；入口的 basetemp 清理另以执行测试验证。"""
    guard = GUARD_FILE.read_text()
    rt = (OPS / "release/tools/remote_test.sh").read_text()
    rc = (OPS / "release/merger/daheng/run_core.sh").read_text()
    assert guard in rt and guard in rc
    for f in (OPS / "release/tools/remote_test.sh", OPS / "release/merger/daheng/run_core.sh", GUARD_FILE):
        assert subprocess.run(["bash", "-n", str(f)]).returncode == 0


@pytest.mark.parametrize("entry", ["tools/remote_test.sh", "merger/daheng/run_core.sh"])
@pytest.mark.parametrize("pytest_rc", [0, 1])
def test_pytest_entries_clean_success_and_keep_failure(tmp_path, entry, pytest_rc):
    """ssh 在临时 HOME 内执行传来的脚本，pytest 桩创建真实 basetemp，验证退出后的现场。"""
    import hashlib

    home_dir = tmp_path / "home"
    bin_dir = home_dir / ".local/bin"
    bin_dir.mkdir(parents=True)
    repo = home_dir / ("pam-merge0393/repo" if entry.endswith("run_core.sh") else "pam-remote-test/test")
    (repo / "core/.venv/bin").mkdir(parents=True)
    (repo / "core/.venv/bin/pytest").touch(mode=0o755)
    record = tmp_path / "basetemp.txt"
    tag = hashlib.sha256(str(tmp_path).encode()).hexdigest()[:16]
    stub = f"#!{sys.executable}\n" + r'''
import gzip, os, subprocess, sys
from pathlib import Path
name, args = Path(sys.argv[0]).name, sys.argv[1:]
if name == "git":
    if "ls-files" not in args: print(os.environ["TEST_TAG"])
elif name == "ssh":
    data = sys.stdin.buffer.read()
    if args[-1] == "bash -s":
        sys.exit(subprocess.run(["bash"], input=data).returncode)
    sys.stdout.buffer.write(gzip.compress(b""))
elif name in ("flock", "rsync"):
    pass
elif name == "timeout":
    os.execvp(args[1], args[1:])
elif name == "uv" and args[0] == "sync":
    pass
elif "pytest" in args:
    # 没指定 basetemp 就失败，不能因未执行断言而假绿。
    bt = Path(next(a.split("=", 1)[1] for a in args if a.startswith("--basetemp=")))
    assert not bt.exists(), bt
    Path(os.environ["TEST_BASETEMP_RECORD"]).write_text(str(bt))
    bt.mkdir()
    (bt / "test-artifact").write_text("pytest ran")
    sys.exit(int(os.environ["TEST_PYTEST_RC"]))
elif name == "python" and args == ["-V"]:
    print("Python test stub")
else:
    raise SystemExit(f"unexpected command: {name} {args}")
'''
    for name in ("git", "ssh", "uv", "python", "flock", "rsync", "timeout"):
        file = bin_dir / name
        file.write_text(stub)
        file.chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    script = tmp_path / "entry.sh"
    # 两入口把 basetemp 根写死为 /tmp；只重定向该路径，避免失败保留策略清理别的任务现场。
    temp_dir = tmp_path / "tmp"
    temp_dir.mkdir()
    script.write_text((OPS / "release" / entry).read_text().replace('"/tmp/', f'"{temp_dir}/'))
    env = {"HOME": str(home_dir), "PATH": f"{bin_dir}:/usr/bin:/bin", "REPO": str(repo),
           "REMOTE_HOST": "test-host", "REMOTE_DIR": "pam-remote-test/test", "LOCAL_LOGS": str(tmp_path / "logs"),
           "REMOTE_SCOPE": "all", "PAMT_TMP": str(temp_dir), "TEST_TAG": tag,
           "TEST_BASETEMP_RECORD": str(record), "TEST_PYTEST_RC": str(pytest_rc)}
    try:
        p = subprocess.run(["bash", str(script), tag if entry.endswith("run_core.sh") else "core"],
                           env=env, capture_output=True, text=True, timeout=30)
        assert p.returncode == pytest_rc, p.stdout + p.stderr
        assert record.exists(), p.stdout + p.stderr
        bt = Path(record.read_text())
        if pytest_rc:
            assert (bt / "test-artifact").read_text() == "pytest ran"
            assert (bt / ".pam-keep-fail").is_file()
        else:
            assert not bt.exists()
    finally:
        if record.exists():
            shutil.rmtree(record.read_text(), ignore_errors=True)


# ---- ops/release/sync.sh：仓库 ↔ 正在用的发版工具 ----
SYNC = OPS / "release/sync.sh"
_REL_SH = OPS / "release/tools/release_now.sh"


def _sync_env(tmp_path):
    live = tmp_path / "live-tools"; live.mkdir(exist_ok=True)
    return live, {**os.environ, "HOME": str(tmp_path / "home"), "PAM_TOOLS_DIR": str(live), "PAM_RECORD_DIR": str(tmp_path / "rec"),
                  "PAM_MERGER_TMP": str(tmp_path / "mtmp"), "PAM_MERGE_HOST": ""}


def _sync(env, *args):
    return subprocess.run(["bash", str(SYNC), *args], env=env, capture_output=True, text=True, timeout=60)


def _tool_files():
    m = re.search(r'^TOOL_FILES="(.*?)"$', SYNC.read_text(), re.S | re.M)
    return m.group(1).split()


def test_sync_check_reports_differences_and_push_defaults_to_compare_only(tmp_path):
    live, env = _sync_env(tmp_path)
    (live / "release_env.sh").write_text("old\n")
    r = _sync(env, "--check")
    assert r.returncode == 1 and "不一致 tools/release_env.sh" in r.stdout
    r = _sync(env, "--push")                                       # 不加 --apply：只比较，不写
    assert r.returncode == 1 and "不一致 tools/release_env.sh" in r.stdout
    assert (live / "release_env.sh").read_text() == "old\n"
    assert not list(live.glob(".bak-*"))
    (live / "release_env.sh").write_bytes((OPS / "release/tools/release_env.sh").read_bytes())
    for f in _tool_files():                                        # 全部拷成一样后 --check 要报一致
        src = OPS / "release/tools" / f
        if src.exists():
            (live / f).parent.mkdir(parents=True, exist_ok=True); (live / f).write_bytes(src.read_bytes())
    r = _sync(env, "--check")
    assert "tools/" not in r.stdout, r.stdout                      # tools 部分无差异（chain/merger 在临时环境里本来就缺，不看）


def test_sync_push_apply_backs_up_overwritten_file_then_writes(tmp_path):
    live, env = _sync_env(tmp_path)
    (live / "release_env.sh").write_text("old live copy\n")
    r = _sync(env, "--push", "--apply")
    assert "写回 tools/release_env.sh" in r.stdout
    assert (live / "release_env.sh").read_bytes() == (OPS / "release/tools/release_env.sh").read_bytes()
    baks = list((live / f".bak-{time.strftime('%Y%m%d')}").glob("release_env.sh.*"))
    assert len(baks) == 1 and baks[0].read_text() == "old live copy\n"      # 被覆盖的旧内容完整留在备份里
    assert not list(live.glob("*.new"))                                      # 临时名已 mv 掉
    assert "tools/release_env.sh" not in _sync(env, "--push").stdout        # 写完再比较：这个文件已一致
    assert not (tmp_path / "mtmp").exists()                                  # 守候/合并员脚本不凭空新建


def test_sync_rejects_apply_without_push(tmp_path):
    _live, env = _sync_env(tmp_path)
    assert _sync(env, "--apply").returncode == 2 and _sync(env, "--pull", "--apply").returncode == 2


def test_sync_tool_list_covers_every_script_the_release_chain_references():
    """release_now/release_daheng_build 等发版链路经 $TOOLS/<脚本> 调用的文件都必须在 TOOL_FILES 里，否则外面那份和仓库永远对不上（mirror_check_bg.sh 漏过一次，部署后镜像直传静默不生效）。"""
    listed = set(_tool_files())
    refs = set()
    for f in (OPS / "release/tools").glob("*.sh"):
        refs |= set(re.findall(r'\$\{?TOOLS(?:_DIR)?\}?/([A-Za-z0-9_.-]+\.(?:sh|py|txt))', f.read_text()))
    refs |= set(re.findall(r'pam-muse-ref/tools/([A-Za-z0-9_.-]+\.(?:sh|py))', _REL_SH.read_text()))
    assert {"mirror_check_bg.sh", "dev_event.sh", "with_timeout.sh", "with_idle_timeout.sh"} <= refs   # 扫描本身有效
    assert not (refs - listed), f"发版链路引用了但不在 sync.sh TOOL_FILES 里：{sorted(refs - listed)}"
    for f in listed:                                                        # 清单里的文件仓库里都得有，--push 才有东西可放
        assert (OPS / "release/tools" / f).exists(), f
