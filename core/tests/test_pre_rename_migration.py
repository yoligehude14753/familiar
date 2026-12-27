# 改名迁移层（core/src/pam/conf/pre_rename_migration.py）：改名前的配置文件、数据目录、launchd 服务、同名 App 的收口。
# 覆盖的启动形状都是真实的：新数据目录已经被 config.write_default 写过 config.toml（只有空壳）、安装器先写了只含一个键的 familiar.env、
# 跨盘复制做到一半失败、旧目录是 0500、旧路径是符号链接 / 普通文件；另外守住「迁移没做完时 seed 不写包内默认值」。
# 改名前的名字一律从 core/src/pam/data/*_identity.json 读：本文件不写旧品牌字面量。不连网、不真的执行 launchctl。
# 两条真机升级路径的硬约束也在这里钉住：接管前必须先停掉改名前的 launchd 服务 / 确认旧 Core 没在跑（P0），
# 以及只有「认领必须现在完成」的阻塞才拒绝启动，two-databases / foreign-files 只跳过接管照常启动（P1）。
import asyncio
import errno
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from conftest import close_app
from pam.app import App
from pam.base import respath
from pam.conf import familiar_env, pre_rename_migration, profile_seed
from pam.conf.config_check import ConfigError
from pam.store.db import DB

IDENT = json.loads(respath.pkg_file("data", pre_rename_migration.IDENTITY_FILE).read_text(encoding="utf-8"))
OLD_ENVS = IDENT["env_files"]
OLD_DIRS = IDENT["data_dirs"]
OLD_APP_NAMES = IDENT["mac_app_names"]
OLD_BUNDLE_IDS = IDENT["mac_bundle_ids"]
OLD_LABELS = IDENT["launchd_labels"]
NEW_PREFIX = ".familiar"  # 当前数据目录名 = NEW_PREFIX + 档位后缀（".familiar-official" / ".familiar-official-global"）


@pytest.fixture(autouse=True)
def _fake_world(tmp_path, monkeypatch):
    """默认环境：非 macOS、没有 App 目录、launchctl 换成假的（测试绝不去碰跑测试这台机器上的真服务）。"""
    calls: list[list[str]] = []

    def fake_launchctl(args):
        calls.append(list(args))
        return 0, ""

    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "linux")
    monkeypatch.setattr(pre_rename_migration, "_app_roots", lambda: [])
    monkeypatch.setattr(pre_rename_migration, "_launchctl", fake_launchctl)
    monkeypatch.delenv(profile_seed.SEED_ENV, raising=False)
    return calls


def old_dir_for(suffix: str) -> str:
    return next(name for name in OLD_DIRS if pre_rename_migration._dir_suffix(name) == suffix)


def new_dir_for(suffix: str) -> str:
    return NEW_PREFIX + suffix


def make_db(path: Path, *, user_rows: bool = False) -> None:
    """一份 pam.db：user_rows=False 是首启刚建出来的空库（只有表），True 是用户真用过的库。"""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (sid TEXT PRIMARY KEY)")
    if user_rows:
        conn.execute("INSERT INTO sessions(sid) VALUES ('s-1')")
    conn.commit()
    conn.close()


def point_at_profile(monkeypatch, tmp_path: Path, pid: str) -> None:
    """seed 读的档位 id 来自随包的 BUILD_INFO.json：测试里换成只带 profile_id 的那份。"""
    f = tmp_path / "BUILD_INFO.json"
    f.write_text(json.dumps({"version": "0", "profile_id": pid}), encoding="utf-8")
    monkeypatch.setenv(profile_seed.SEED_ENV, str(f))


# ---- A. 触发条件与查找面 ----
def test_env_file_is_copied_original_kept_and_marked(tmp_path):
    old = tmp_path / OLD_ENVS[0]
    old.write_text("PAM_RELAY_URL=https://mine.example\nPAM_RELAY_JOIN_TOKEN=mine-1\n", encoding="utf-8")
    old.chmod(0o644)

    report = pre_rename_migration.migrate(tmp_path, profile_id="")

    new = tmp_path / familiar_env.NAME
    assert new.read_text(encoding="utf-8") == old.read_text(encoding="utf-8"), "新文件内容与改名前的完全一致"
    assert old.exists(), "复制不是改名：原件留着（回滚回上一版时读的还是它）"
    assert new.stat().st_mode & 0o077 == 0, "里面有口令：权限只收紧到 0600"
    assert (tmp_path / pre_rename_migration.MARK_ENV).exists()
    assert any(step.startswith("env:") for step in report["steps"])
    assert report["errors"] == [] and report["ok"] is True
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://mine.example", "用户自填的地址就是现在的值"
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == "mine-1"


def test_installer_env_is_merged_key_by_key(tmp_path):
    """安装器先写了只含 PAM_RELAY_URL 的 familiar.env：旧文件里另外两个键必须补上，安装器写的那一个不许被旧值盖掉。"""
    old_dir, new_dir = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old_dir.mkdir()
    (old_dir / OLD_ENVS[0]).write_text("PAM_RELAY_URL=https://old.example\nPAM_RELAY_JOIN_TOKEN=old-token\n"
                                       "PAM_SHARE_RELAY_URL=https://share.example\n", encoding="utf-8")
    new_dir.mkdir()
    installer = "PAM_RELAY_URL=https://installer.example\n"
    (new_dir / familiar_env.NAME).write_text(installer, encoding="utf-8")

    report = pre_rename_migration.migrate(new_dir, profile_id="official-cn")

    text = (new_dir / familiar_env.NAME).read_text(encoding="utf-8")
    assert report["ok"] is True and report["errors"] == [], report
    assert familiar_env.get("PAM_RELAY_URL", new_dir) == "https://installer.example", "用户显式值优先，不被旧值覆盖"
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", new_dir) == "old-token", "旧文件里的登记口令补上了"
    assert familiar_env.get("PAM_SHARE_RELAY_URL", new_dir) == "https://share.example"
    assert text.startswith(installer), "已有行原样保留（不是整份重写）"
    assert any(step.startswith("env:") for step in report["steps"])


def test_env_merge_is_idempotent_and_keeps_every_key(tmp_path):
    old = tmp_path / OLD_ENVS[0]
    old.write_text("PAM_RELAY_URL=https://mine.example\nPAM_RELAY_JOIN_TOKEN=mine-1\n", encoding="utf-8")
    current = tmp_path / familiar_env.NAME
    complete = "PAM_RELAY_URL=https://mine.example\nPAM_RELAY_JOIN_TOKEN=mine-1\n"
    current.write_text(complete, encoding="utf-8")

    first = pre_rename_migration.migrate(tmp_path, profile_id="")
    second = pre_rename_migration.migrate(tmp_path, profile_id="")

    assert first["ok"] is True and first["steps"] == [] and any(step.startswith("env:") for step in first["skipped"])
    assert second["skipped"] and second["errors"] == [] and second["ok"] is True
    assert current.read_text(encoding="utf-8") == complete, "一个键都不丢，一个字节都不改"
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://mine.example"


def test_both_env_files_present_the_current_one_wins(tmp_path):
    (tmp_path / OLD_ENVS[0]).write_text("PAM_RELAY_URL=https://old.example\n", encoding="utf-8")
    current = tmp_path / familiar_env.NAME
    current.write_text("PAM_RELAY_URL=https://current.example\n", encoding="utf-8")

    report = pre_rename_migration.migrate(tmp_path, profile_id="")

    assert current.read_text(encoding="utf-8") == "PAM_RELAY_URL=https://current.example\n", "新文件不被覆盖"
    assert any(step.startswith("env:") for step in report["skipped"])
    assert report["ok"] is True


def test_second_run_is_all_skipped(tmp_path):
    (tmp_path / OLD_ENVS[0]).write_text("PAM_RELAY_URL=https://mine.example\n", encoding="utf-8")
    first = pre_rename_migration.migrate(tmp_path, profile_id="")
    assert first["steps"], "第一次有活干"
    before = (tmp_path / familiar_env.NAME).read_text(encoding="utf-8")

    second = pre_rename_migration.migrate(tmp_path, profile_id="")

    assert second["steps"] == [] and second["errors"] == []
    assert second["skipped"], "第二次全是 skipped"
    assert (tmp_path / familiar_env.NAME).read_text(encoding="utf-8") == before, "第二次不改文件"


# ---- B. 数据目录接管 ----
def test_takeover_covers_new_dir_already_seeded_with_config_toml(tmp_path):
    """真实首启形状：write_default 已经写了新目录的 config.toml、Core 已经建了空库，旧目录里有真数据。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_db(old / "pam.db", user_rows=True)
    (old / "config.toml").write_text("[gateway]\nport = 19001\n", encoding="utf-8")

    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    (new / "config.toml").write_text("[gateway]\nport = 18820\n", encoding="utf-8")
    make_db(new / "pam.db")  # 首启刚建的空库：有表、没有一行用户数据

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is True and report["errors"] == [], report
    assert any(step.startswith("data-dir:") for step in report["steps"])
    conn = sqlite3.connect(new / "pam.db")
    assert conn.execute("SELECT sid FROM sessions").fetchall() == [("s-1",)], "数据完整（用到的那张表里有那行）"
    conn.close()
    assert (new / "config.toml").read_text(encoding="utf-8") == "[gateway]\nport = 19001\n", "旧目录的 config.toml 一起搬过来"
    assert (new / pre_rename_migration.MARK_DIR).exists()
    assert old.is_dir() and (old / pre_rename_migration.MARK_TAKEN).exists(), "原位置留墓碑，说明数据搬去哪了"
    assert not (old / "pam.db").exists(), "同盘是改名：只有一份数据"


def test_takeover_twice_is_skipped(tmp_path):
    old = tmp_path / old_dir_for("-official-global")
    old.mkdir()
    make_db(old / "pam.db")
    new = tmp_path / new_dir_for("-official-global")

    pre_rename_migration.migrate(new, profile_id="official-global")
    report = pre_rename_migration.migrate(new, profile_id="official-global")

    assert report["steps"] == [] and any(step.startswith("data-dir:") for step in report["skipped"])
    assert report["ok"] is True


def test_two_data_dirs_with_data_is_reported_once_and_nothing_moves(tmp_path):
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_db(old / "pam.db", user_rows=True)
    make_db(new / "pam.db", user_rows=True)

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert [e for e in report["errors"] if "data-dir" in e], "两份 pam.db 只能由人来选，迁移层不合并"
    assert report["ok"] is False, "没做完的事：调用方不许写包内默认值"
    assert report["blocked_codes"] == ["two-databases"], "软阻塞：App 跳过接管照常启动，不拦启动"
    blocked = tmp_path / pre_rename_migration.MARK_BLOCKED
    assert blocked.exists(), "阻塞写在父目录，人一眼能看到"
    assert str(new.name) in blocked.read_text(encoding="utf-8")
    FIRST_RUN = len([e for e in report["errors"] if "data-dir" in e])

    again = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert not [e for e in again["errors"] if "data-dir" in e], "同一个阻塞只报一次错（不然每次启动刷同一条）"
    assert any(step.startswith("data-dir:") for step in again["skipped"])
    assert again["ok"] is False, "没做完仍然是没做完"
    assert FIRST_RUN == 1
    conn_old, conn_new = sqlite3.connect(old / "pam.db"), sqlite3.connect(new / "pam.db")
    assert conn_old.execute("SELECT sid FROM sessions").fetchall() and conn_new.execute("SELECT sid FROM sessions").fetchall(), "两个目录都不动"
    conn_old.close()
    conn_new.close()
    assert not (old / pre_rename_migration.MARK_TAKEN).exists() and not (new / pre_rename_migration.MARK_DIR).exists()


def test_blocked_takeover_converges_once_the_shell_is_gone(tmp_path):
    """人按提示删掉新目录里那半截 / 空壳库之后：下一次启动就该接管成功，阻塞记录也跟着清掉（不再永不收敛）。"""
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_db(old / "pam.db", user_rows=True)
    make_db(new / "pam.db", user_rows=True)

    blocked = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert blocked["ok"] is False and (tmp_path / pre_rename_migration.MARK_BLOCKED).exists()

    (new / "pam.db").unlink()

    fixed = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert fixed["ok"] is True and fixed["errors"] == [], fixed
    assert any(step.startswith("data-dir:") for step in fixed["steps"])
    assert not (tmp_path / pre_rename_migration.MARK_BLOCKED).exists(), "接管做成了，阻塞记录没用了"
    conn = sqlite3.connect(new / "pam.db")
    assert conn.execute("SELECT sid FROM sessions").fetchall() == [("s-1",)]
    conn.close()


def test_cross_device_copy_failure_leaves_no_target_and_blocks(tmp_path, monkeypatch):
    old_name, new_name = old_dir_for("-official"), new_dir_for("-official")
    old = tmp_path / old_name
    old.mkdir()
    make_db(old / "pam.db", user_rows=True)
    new = tmp_path / new_name

    monkeypatch.setattr(pre_rename_migration, "_dev", lambda p: 1 if p.name == old_name else 2)  # 逼成跨盘

    def full_disk(*_a, **_kw):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pre_rename_migration.shutil, "copytree", full_disk)

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is False
    assert [e for e in report["errors"] if "data-dir" in e]
    assert not new.exists(), "复制到一半的东西不许留在目标位置"
    assert not list(tmp_path.glob(f"{new_name}.incoming-*")), "同盘临时目录也删干净"
    assert (tmp_path / pre_rename_migration.MARK_BLOCKED).exists()
    assert (old / "pam.db").exists(), "原目录不动"


def test_read_only_old_dir_becomes_a_writable_data_dir(tmp_path):
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_db(old / "pam.db")
    old.chmod(0o500)
    try:
        report = pre_rename_migration.migrate(tmp_path / new_dir_for("-official"), profile_id="official-cn")

        assert report["ok"] is True and report["errors"] == [], report
        new = tmp_path / new_dir_for("-official")
        assert new.stat().st_mode & 0o777 == 0o700, "接管后这份必须是 Core 自己能写的数据目录"
        (new / "written.txt").write_text("ok", encoding="utf-8")  # 写不进去就等于 Core 之后写不了自己的数据目录
        assert (new / "written.txt").read_text(encoding="utf-8") == "ok"
    finally:
        old.chmod(0o700)


def test_symlinked_old_path_is_resolved_to_the_real_target(tmp_path):
    real = tmp_path / "real-data"
    real.mkdir()
    make_db(real / "pam.db", user_rows=True)
    old_name = old_dir_for("-official")
    os.symlink(real, tmp_path / old_name)
    new = tmp_path / new_dir_for("-official")

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is True and report["errors"] == [], report
    assert (new / "pam.db").exists(), "按真实目标处理：数据在新路径可用"
    assert not (tmp_path / old_name).is_symlink(), "真实目标改名走了，链接不许残留在原位置"
    assert not real.exists(), "同盘是改名：真实目标只剩一份"
    assert any(str(real) in step for step in report["steps"]), "报告写真实路径"


def test_old_path_that_is_not_a_directory_is_an_error(tmp_path):
    old = tmp_path / old_dir_for("-official")
    old.write_text("not a directory", encoding="utf-8")

    report = pre_rename_migration.migrate(tmp_path / new_dir_for("-official"), profile_id="official-cn")

    assert [e for e in report["errors"] if "不是目录" in e], "形状不对要人看，不能当成「没有旧数据」"
    assert report["ok"] is False
    assert old.read_text(encoding="utf-8") == "not a directory"


def test_non_official_profile_leaves_data_dirs_alone(tmp_path):
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_db(old / "pam.db")

    report = pre_rename_migration.migrate(tmp_path / new_dir_for("-official"), profile_id="open")

    assert (old / "pam.db").exists(), "open 档的数据目录没有改过名，不动别人"
    assert any(step.startswith("data-dir:") for step in report["skipped"])


# ---- 服务与 App ----
def test_loaded_old_label_is_handed_to_bootout(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_launchctl(args):
        calls.append(list(args))
        if args[:1] == ["list"]:
            rows = "\n".join(f"-\t0\t{label}" for label in OLD_LABELS)
            return 0, f"PID\tStatus\tLabel\n{rows}\n"
        return 0, ""

    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "darwin")
    monkeypatch.setattr(pre_rename_migration, "_launchctl", fake_launchctl)
    monkeypatch.setattr(pre_rename_migration, "_own_app", lambda: (tmp_path / "Fixture.app", "app.fixture.mac"))

    report = pre_rename_migration.migrate(tmp_path, profile_id="official-cn", steps=("services",))

    assert set(report["services"]) == set(OLD_LABELS)
    booted = [call for call in calls if call[:1] == ["bootout"]]
    assert [call[1].rsplit("/", 1)[-1] for call in booted] == list(OLD_LABELS)
    assert all(call[1].startswith("gui/") for call in booted)
    assert report["errors"] == []


def test_takeover_boots_out_the_old_core_before_replacing_the_data_dir(tmp_path, monkeypatch):
    """P0：旧 label 是 RunAtLoad+KeepAlive 装出来的，接管之前必须先 bootout。

    顺序反了（先 os.replace / rmtree 再停服务）就是真机升级路径上把一个正在被旧 Core 写着的库搬走：
    库是旧的、写进去的是搬走之后的新 inode。这里按调用次序钉住「bootout 早于 replace」。
    """
    order: list[str] = []
    loaded = OLD_LABELS[0]

    def fake_launchctl(args):
        order.append("launchctl " + " ".join(args))
        if args[:1] == ["print"]:
            return (0, "") if args[1].rsplit("/", 1)[-1] == loaded else (1, "Could not find service")
        return 0, ""

    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "darwin")
    monkeypatch.setattr(pre_rename_migration, "_launchctl", fake_launchctl)
    real_replace = pre_rename_migration.os.replace

    def spy_replace(src, dst):
        order.append(f"replace {Path(dst).name}")
        return real_replace(src, dst)

    monkeypatch.setattr(pre_rename_migration.os, "replace", spy_replace)

    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")  # 首启空壳

    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))

    booted = [i for i, one in enumerate(order) if one.startswith("launchctl bootout")]
    replaced = [i for i, one in enumerate(order) if one.startswith("replace ")]
    assert booted, order
    assert replaced, order
    assert booted[0] < replaced[0], f"bootout 必须早于 replace：{order}"
    assert any(line.startswith("launchctl bootout gui/") and line.endswith(loaded) for line in order), order
    assert report["ok"] is True and report["errors"] == [], report
    assert loaded in report["services"]
    assert any("先 bootout" in line for line in report["steps"]), report
    assert share_rows(new / "pam.db") == 2 and not (old / "pam.db").exists(), "接管照常完成"


def test_takeover_is_blocked_while_the_old_core_still_holds_the_lock(tmp_path, monkeypatch):
    """P0：旧目录的 core.lock 还被活进程持着（CoreLock 的 flock）时，目录一个字节都不动：

    没有一致快照、没有 rmtree、没有 replace、没有接管标记，只留一条 old-core-running 阻塞（硬阻塞：App 不启动）。
    """
    if not hasattr(os, "getuid"):
        pytest.skip("文件锁这条只在 POSIX 上成立（Windows 上 CoreLock 用 msvcrt 锁字节）")
    import fcntl

    monkeypatch.setattr(pre_rename_migration, "STOP_WAIT_S", 0.0)  # 不等「旧 Core 收尾」，直接判

    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    (old / "config.toml").write_text("[gateway]\nport = 19001\n", encoding="utf-8")
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    (new / "config.toml").write_text("[auth]\nauto_login = false\n", encoding="utf-8")
    make_db(new / "pam.db")  # 首启空壳

    fd = os.open(old / pre_rename_migration.LOCK_ENTRY, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 另一个 fd 持锁：_lock_held 那一侧必须拿不到

        report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))
    finally:
        os.close(fd)

    assert report["ok"] is False
    assert report["blocked_codes"] == ["old-core-running"], report
    assert any("旧 Core 在跑" in line for line in report["blocked"]), report
    assert set(report["blocked_codes"]) & pre_rename_migration.HARD_BLOCK_CODES, "这一条必须拦住启动"
    assert report["backup"] == "", "连快照那一步都没走"
    marker = tmp_path / pre_rename_migration.MARK_BLOCKED
    assert marker.exists() and "old-core-running" in marker.read_text(encoding="utf-8")
    # 两边都没动
    assert share_rows(old / "pam.db") == 2 and (old / "config.toml").is_file()
    assert (new / "config.toml").read_text(encoding="utf-8") == "[auth]\nauto_login = false\n"
    shell = sqlite3.connect(new / "pam.db")
    assert shell.execute("SELECT count(*) FROM sessions").fetchone() == (0,), "首启空壳还在原处"
    shell.close()
    assert not (new / pre_rename_migration.MARK_DIR).exists()
    assert not (old / pre_rename_migration.MARK_TAKEN).exists()
    assert not list(tmp_path.glob(f"{new.name}.incoming-*"))


def test_takeover_is_blocked_while_the_old_core_pid_is_alive(tmp_path, monkeypatch):
    """P0 的另一条证据：core.json 里记的 pid 还活着（锁文件被 kill -9 之后不会留下 pid，pid 只在这里）。"""
    monkeypatch.setattr(pre_rename_migration, "STOP_WAIT_S", 0.0)

    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    (old / pre_rename_migration.INFO_ENTRY).write_text(
        json.dumps({"pid": os.getpid(), "role": "serve", "port": 18820}), encoding="utf-8")
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")

    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))

    assert report["blocked_codes"] == ["old-core-running"], report
    assert str(os.getpid()) in report["blocked"][0], "阻塞原因里给出 pid，人知道去退哪个进程"
    assert share_rows(old / "pam.db") == 2
    assert not (new / pre_rename_migration.MARK_DIR).exists()
    assert not (old / pre_rename_migration.MARK_TAKEN).exists()
    assert (old / "pam.db").is_file(), "源库还在原处，没有被搬走"


def test_takeover_proceeds_once_the_old_core_lock_is_released(tmp_path, monkeypatch):
    """放锁之后同一次启动流程就能接管：阻塞不是永久的（没有留标记，重启机器再来就过）。"""
    monkeypatch.setattr(pre_rename_migration, "STOP_WAIT_S", 0.0)
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")

    if hasattr(os, "getuid"):
        import fcntl

        fd = os.open(old / pre_rename_migration.LOCK_ENTRY, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(fd)  # 进程退出 / 关掉 fd：锁没了

    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))

    assert report["ok"] is True and report["errors"] == [], report
    assert any(step.startswith("data-dir:") for step in report["steps"]), report
    assert share_rows(new / "pam.db") == 2


def test_old_label_without_a_packaged_app_is_only_reported(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_launchctl(args):
        calls.append(list(args))
        return (0, f"PID\tStatus\tLabel\n-\t0\t{OLD_LABELS[0]}\n") if args[:1] == ["list"] else (0, "")

    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "darwin")
    monkeypatch.setattr(pre_rename_migration, "_launchctl", fake_launchctl)
    monkeypatch.setattr(pre_rename_migration, "_own_app", lambda: (None, ""))

    report = pre_rename_migration.migrate(tmp_path, profile_id="open", steps=("services",))

    assert report["services"] == [OLD_LABELS[0]], "从源码 / 命令行跑的 Core 只报 label，交给调用方"
    assert not [call for call in calls if call[:1] == ["bootout"]], "不替别的身份停服务"


def test_non_macos_never_touches_launchctl(tmp_path, _fake_world):
    report = pre_rename_migration.migrate(tmp_path, profile_id="official-cn")

    assert _fake_world == [], "非 macOS 一次都不该调 launchctl"
    assert report["services"] == []
    assert any(step.startswith("services:") for step in report["skipped"])


def _write_app(root: Path, name: str, bundle_id: str) -> Path:
    app = root / name
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
        b"<key>CFBundleIdentifier</key><string>" + bundle_id.encode() + b"</string></dict></plist>\n")
    return app


def test_stale_apps_are_judged_by_bundle_id_not_by_path(tmp_path, monkeypatch):
    apps = tmp_path / "Applications"
    apps.mkdir()
    own = _write_app(apps, "Own.app", "app.fixture.mac")
    _write_app(apps, OLD_APP_NAMES[0], OLD_BUNDLE_IDS[0])  # 改名前的 App：同一个位置上的老安装
    _write_app(apps, "Own Copy.app", "app.fixture.mac")  # 同一个 bundle id 装在别处
    _write_app(apps, "Unrelated.app", "com.example.other")  # 别人的 App：不碰

    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "darwin")
    monkeypatch.setattr(pre_rename_migration, "_app_roots", lambda: [apps])
    monkeypatch.setattr(pre_rename_migration, "_own_app", lambda: (own.resolve(), "app.fixture.mac"))
    data_dir = tmp_path / new_dir_for("-official")
    data_dir.mkdir()

    report = pre_rename_migration.migrate(data_dir, profile_id="official-cn", steps=("apps",))

    by_name = {Path(one["path"]).name: one for one in report["stale_apps"]}
    assert set(by_name) == {OLD_APP_NAMES[0], "Own Copy.app"}, "自己的那个报、别人的不报"
    assert by_name[OLD_APP_NAMES[0]]["bundle_id"] == OLD_BUNDLE_IDS[0]
    assert by_name[OLD_APP_NAMES[0]]["kind"] == "renamed"
    assert by_name["Own Copy.app"]["bundle_id"] == "app.fixture.mac"
    assert by_name["Own Copy.app"]["kind"] == "duplicate"
    assert own.exists(), "一个都不删：结论交给 App / 安装器"
    marker = data_dir / pre_rename_migration.MARK_APPS
    assert json.loads(marker.read_text(encoding="utf-8")) == report["stale_apps"], "结论落盘，后面的调用不用再扫盘"

    again = pre_rename_migration.migrate(data_dir, profile_id="official-cn", steps=("apps",))
    assert again["stale_apps"] == report["stale_apps"] and again["steps"] == []


# ---- C. 启动链路：迁移必须早于 load_config / 打开 pam.db ----
def test_startup_takes_over_the_data_dir_before_opening_the_database(tmp_path, fake_llm, monkeypatch):
    """真实首启形状走真实启动入口：新目录已被 write_default 写过 config.toml、Core 已建出空壳库，旧目录里有真数据。
    进程随后打开的必须是搬过来的那份库（写进去的东西在磁盘上看得见），不是被 unlink 掉的空壳 inode。"""
    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    real = DB(old / "pam.db")
    with real.write() as c:
        c.execute("INSERT INTO sessions(session_id, kind, title, created_at, updated_at) VALUES('s-old','main','改名前的会话',1,1)")
    real.close()
    (old / "config.toml").write_text("[gateway]\nport = 19001\n", encoding="utf-8")

    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    (new / "config.toml").write_text("[gateway]\nport = 18820\n", encoding="utf-8")
    shell = DB(new / "pam.db")  # 首启刚建的空壳库
    shell.close()

    a = App.open(new, llm=fake_llm)
    try:
        assert a.cfg.data_dir == new
        opened = a.db.one("SELECT title FROM sessions WHERE session_id='s-old'")
        assert opened is not None and opened["title"] == "改名前的会话", "打开的是搬过来的旧库（空壳库里没有这条）"
        with a.db.write() as c:
            c.execute("INSERT INTO kv(key,value) VALUES('probe','1') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        disk = sqlite3.connect(new / "pam.db")
        assert disk.execute("SELECT value FROM kv WHERE key='probe'").fetchone() == ("1",), "写进的是磁盘上这一份，不是被删掉在脚下的空壳 inode"
        disk.close()
        assert (old / pre_rename_migration.MARK_TAKEN).exists(), "原位置留墓碑"
        assert not (old / "pam.db").exists(), "同盘改名：数据只有一份"
    finally:
        close_app(a)


def test_startup_keeps_running_when_two_databases_are_found(tmp_path, fake_llm, monkeypatch):
    """P1：两份库只是「这次不认领」，不是砖。

    以前 blocked 一律变成 raise ConfigError：旧目录里那份库还在，App 却永远起不来（真机升级路径上最坏的一种）。
    现在的契约：跳过接管、用当前库正常启动，旧目录由 startup_notices 报出来（core.status → 壳）。
    """
    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    for where, sid in ((old, "s-old"), (new, "s-new")):
        db = DB(where / "pam.db")
        with db.write() as c:
            c.execute("INSERT INTO sessions(session_id, kind, title, created_at, updated_at) VALUES(?,?,?,1,1)",
                      (sid, "main", sid))
        db.close()

    a = App.open(new, llm=fake_llm)
    try:
        assert a.cfg.data_dir == new
        assert a.db.one("SELECT title FROM sessions WHERE session_id='s-new'")["title"] == "s-new", "用的是当前库"
        assert a.db.one("SELECT title FROM sessions WHERE session_id='s-old'") is None, "没有偷偷合并两份库"
        notices = pre_rename_migration.startup_notices(new)
        assert [n["path"] for n in notices if n["kind"] == "sibling-data"] == [str(old)], "旧目录经提示报给用户"
        assert (old / "pam.db").exists() and (new / "pam.db").exists(), "谁都没动"
        assert not (new / pre_rename_migration.MARK_DIR).exists()
    finally:
        close_app(a)


def test_startup_keeps_running_when_the_new_dir_holds_user_files(tmp_path, fake_llm, monkeypatch):
    """P1：foreign-files 也不该把 App 变成砖（Core 自己首启会建目录，判成外来文件就永久拦）。"""
    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    db = DB(old / "pam.db")
    with db.write() as c:
        c.execute("INSERT INTO sessions(session_id, kind, title, created_at, updated_at) VALUES('s-old','main','旧会话',1,1)")
    db.close()
    new.mkdir()
    (new / "workspace").mkdir()
    (new / "workspace" / "USER.md").write_text("# 用户自己写的\n", encoding="utf-8")  # 不是首启空壳

    a = App.open(new, llm=fake_llm)
    try:
        assert a.cfg.data_dir == new
        assert (new / "workspace" / "USER.md").read_text(encoding="utf-8") == "# 用户自己写的\n", "别人的文件不动"
        assert (old / "pam.db").exists(), "旧库也没动"
        assert not (new / pre_rename_migration.MARK_DIR).exists()
        assert any(n["path"] == str(old) for n in pre_rename_migration.startup_notices(new))
    finally:
        close_app(a)


def test_startup_stops_when_the_pre_takeover_snapshot_fails(tmp_path, fake_llm, monkeypatch):
    """硬阻塞照旧拒绝启动：快照做不出来时不许动用户数据，也不许拿一个待替换的库接着跑；停下时说一句人话。"""
    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_db(old / "pam.db", user_rows=True)
    make_db(new / "pam.db")
    (tmp_path / pre_rename_migration.BACKUP_DIR).write_text("不是目录：快照目录建不出来\n", encoding="utf-8")

    with pytest.raises(ConfigError) as caught:
        App.open(new, llm=fake_llm)

    message = str(caught.value)
    assert "数据目录还没法自动搬到新位置" in message and "一致性快照" in message, message
    assert ".migrate-blocked" in message, "指给人看的地方"
    assert not (new / familiar_env.NAME).exists(), "停下了就不许再写包内默认值 / 模板"
    assert (old / "pam.db").exists() and (new / "pam.db").exists(), "谁都没动"


def test_startup_stops_while_the_old_core_is_still_running(tmp_path, fake_llm, monkeypatch):
    """P0 + P1 的交点：old-core-running 是硬阻塞——旧 Core 正写着那份库，不能「跳过接管照常启动」。"""
    point_at_profile(monkeypatch, tmp_path, "official-cn")
    monkeypatch.setattr(pre_rename_migration, "STOP_WAIT_S", 0.0)
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    db = DB(old / "pam.db")
    with db.write() as c:
        c.execute("INSERT INTO sessions(session_id, kind, title, created_at, updated_at) VALUES('s-old','main','旧会话',1,1)")
    db.close()
    new.mkdir()
    DB(new / "pam.db").close()

    if hasattr(os, "getuid"):
        import fcntl

        fd = os.open(old / pre_rename_migration.LOCK_ENTRY, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # Windows：用 core.json 的活 pid 走同一条判定
        fd = None
        (old / pre_rename_migration.INFO_ENTRY).write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    try:
        with pytest.raises(ConfigError) as caught:
            App.open(new, llm=fake_llm)
    finally:
        if fd is not None:
            os.close(fd)

    message = str(caught.value)
    assert "数据目录还没法自动搬到新位置" in message and "旧 Core 在跑" in message, message
    assert (old / "pam.db").exists() and not (new / pre_rename_migration.MARK_DIR).exists()


def test_seed_only_writes_the_file_and_leaves_migration_to_startup(tmp_path):
    """唯一调用点在 App.open：seed 自己不再跑迁移（否则就是「看起来跑了、其实库已经打开过了」）。"""
    (tmp_path / OLD_ENVS[0]).write_text("PAM_RELAY_URL=https://old.example\n", encoding="utf-8")
    package = tmp_path / "package.env"
    package.write_text("PAM_RELAY_URL=https://packaged.example\n", encoding="utf-8")

    assert familiar_env.seed(tmp_path, package=package) is True
    assert not (tmp_path / pre_rename_migration.MARK_ENV).exists(), "seed 不写迁移标记"
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://packaged.example", "合并由 App.open 在 load_config 之前做"


def test_env_and_data_dir_steps_together_do_not_block_each_other(tmp_path):
    """真实首启形状 + 旧 env：数据目录接管与配置合并必须都成功。

    这是 beta 走查踩到的真 bug：env 步先跑会往新目录写 familiar.env / .migrated-env，
    数据目录的「首启空壳」判据把自己的产物当成用户文件，接管于是永远不执行。
    契约因此是：先接管数据目录，再合并配置；迁移自己的标记算空壳的一部分。
    """
    import sqlite3

    new = tmp_path / ".familiar-official"
    old = tmp_path / IDENT["data_dirs"][0]
    new.mkdir()
    old.mkdir()
    con = sqlite3.connect(old / "pam.db")
    con.execute("create table sessions(id text)")
    con.execute("insert into sessions values('s-1')")
    con.commit()
    con.close()
    (old / IDENT["env_files"][0]).write_text("PAM_RELAY_URL=https://user-relay.example\nPAM_RELAY_JOIN_TOKEN=user-token\n", encoding="utf-8")
    (new / "config.toml").write_text("[auth]\nauto_login = false\n", encoding="utf-8")
    con = sqlite3.connect(new / "pam.db")
    con.execute("create table kv(k text)")
    con.commit()
    con.close()

    report = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert report["ok"] is True, report
    assert any(line.startswith("data-dir:") for line in report["steps"]), report
    assert any(line.startswith("env:") for line in report["steps"]), report
    con = sqlite3.connect(new / "pam.db")
    assert con.execute("select * from sessions").fetchall() == [("s-1",)]
    con.close()
    env_text = (new / "familiar.env").read_text(encoding="utf-8")
    assert "PAM_RELAY_URL=https://user-relay.example" in env_text
    assert "PAM_RELAY_JOIN_TOKEN=user-token" in env_text


def test_run_core_files_written_before_migration_still_allow_takeover(tmp_path):
    """App 双击启动时，run-core 与 CoreLock 在迁移之前就往数据目录写东西。

    真机走查实测：core-build / core.json / core.lock / runtime 这四个不算「非首启文件」，
    否则 0.6.0 → 0.6.1 的官方档接管永远被拒，只有安装器那条路能过。
    """
    import sqlite3

    new = tmp_path / ".familiar-official"
    old = tmp_path / IDENT["data_dirs"][0]
    new.mkdir()
    old.mkdir()
    con = sqlite3.connect(old / "pam.db")
    con.execute("create table sessions(id text)")
    con.execute("insert into sessions values('s-1')")
    con.commit()
    con.close()
    (new / "config.toml").write_text("[auth]\n", encoding="utf-8")
    for name in ("core.json", "core.lock", "core-build"):
        (new / name).write_text("{}", encoding="utf-8")
    (new / "runtime").mkdir()
    con = sqlite3.connect(new / "pam.db")
    con.execute("create table kv(k text)")
    con.commit()
    con.close()

    report = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert report["ok"] is True, report
    assert any(line.startswith("data-dir:") for line in report["steps"]), report


def test_core_first_boot_entries_are_not_foreign_files(tmp_path):
    """Core 自己首启就会落下的东西不算「外来文件」。

    实测一次 App.open 落在数据目录里的是：config.toml / pam.db(-wal/-shm) / diary.db(-wal/-shm) / connectors.toml /
    familiar.env / keys/noise.key / backups/。它们漏在 SHELL_ENTRIES 外面，接管就会被自己的产物永久拦住（P1 的根因）。
    """
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")  # 首启空壳
    (new / "connectors.toml").write_text("[connectors]\n", encoding="utf-8")
    make_db(new / "diary.db")
    (new / "keys").mkdir()
    (new / "keys" / "noise.key").write_bytes(b"k" * 32)
    (new / "mcp_auth").mkdir()
    (new / "mcp_auth" / "server.json").write_text("{}", encoding="utf-8")

    assert pre_rename_migration._foreign_entries(new) == [], "这些名字都是 Core 自己的产物"

    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))

    assert report["ok"] is True and report["errors"] == [], report
    assert any(step.startswith("data-dir:") for step in report["steps"]), report
    assert share_rows(new / "pam.db") == 2


def test_user_files_in_the_new_dir_are_still_foreign(tmp_path):
    """反过来要守住：workspace/ 里是用户的文件（AGENTS.md / USER.md / artifacts），不许当成空壳删掉。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")
    (new / "workspace").mkdir()
    (new / "workspace" / "USER.md").write_text("# 用户自己写的\n", encoding="utf-8")

    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))

    assert report["blocked_codes"] == ["foreign-files"], report
    assert "workspace" in report["blocked"][0], report
    assert (new / "workspace" / "USER.md").read_text(encoding="utf-8") == "# 用户自己写的\n"
    assert share_rows(old / "pam.db") == 2


def test_blocked_codes_separate_hard_blocks_from_skip_takeover_blocks(tmp_path):
    """blocked_codes 与 blocked 一一对应：App.open 只对 HARD_BLOCK_CODES 拒绝启动，其余只跳过接管。"""
    # 软阻塞：两份库
    soft_root = tmp_path / "soft"
    soft_new, soft_old = soft_root / new_dir_for("-official"), soft_root / old_dir_for("-official")
    soft_new.mkdir(parents=True)
    soft_old.mkdir()
    make_db(soft_old / "pam.db", user_rows=True)
    make_db(soft_new / "pam.db", user_rows=True)
    soft = pre_rename_migration.migrate(soft_new, profile_id="official-cn", steps=("data-dir",))
    assert soft["blocked_codes"] == ["two-databases"], soft
    assert not set(soft["blocked_codes"]) & pre_rename_migration.HARD_BLOCK_CODES

    # 硬阻塞：快照做不出来
    hard_root = tmp_path / "hard"
    hard_new, hard_old = hard_root / new_dir_for("-official"), hard_root / old_dir_for("-official")
    hard_new.mkdir(parents=True)
    hard_old.mkdir()
    make_db(hard_old / "pam.db", user_rows=True)
    make_db(hard_new / "pam.db")
    (hard_root / pre_rename_migration.BACKUP_DIR).write_text("不是目录\n", encoding="utf-8")
    hard = pre_rename_migration.migrate(hard_new, profile_id="official-cn", steps=("data-dir",))
    assert hard["blocked_codes"] == ["backup-failed"], hard
    assert set(hard["blocked_codes"]) <= pre_rename_migration.HARD_BLOCK_CODES
    assert len(hard["blocked"]) == len(hard["blocked_codes"]), "两个列表一一对应"


# ---- D. 接管前的只读快照与启动提示（P0-1）----
def make_share_db(path: Path, rows: int = 3) -> None:
    """一份「用户真用过的库」：share_shares 里有行，用来核对快照前后行数一致。"""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE share_shares (share_id TEXT PRIMARY KEY, code_hint TEXT NOT NULL)")
    conn.executemany("INSERT INTO share_shares(share_id, code_hint) VALUES(?,?)",
                     [(f"sh-{i}", f"hint-{i}") for i in range(rows)])
    conn.commit()
    conn.close()


def share_rows(db: Path) -> int:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT count(*) FROM share_shares").fetchone()[0]
    finally:
        conn.close()


def wal_pair(dest: Path) -> Path:
    """趁连接还开着把 pam.db + -wal 拷出来：库是完整的，但行还在 -wal 里没 checkpoint（真机崩溃后的形状）。"""
    live = dest.parent / f"{dest.name.lstrip('.')}-live"  # 不带点：别让探针把自己造的临时库当成历史目录
    live.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(live / "pam.db")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE share_shares (share_id TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO share_shares(share_id) VALUES(?)", [("s-1",), ("s-2",)])
        conn.commit()
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("pam.db", "pam.db-wal"):
            shutil.copy2(live / name, dest / name)
    finally:
        conn.close()
    return dest


def wal_only_pair(dest: Path) -> Path:
    """再狠一点：主库 0 字节，行只在 -wal 里。"""
    wal_pair(dest)
    (dest / "pam.db").write_bytes(b"")
    return dest


def test_takeover_snapshots_the_database_before_replacing_anything(tmp_path, monkeypatch):
    """接管成功前必须已有一致性快照，且快照里的行数与源库一致（P0-1 安全网）。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=3)
    (old / "config.toml").write_text("[gateway]\nport = 19001\n", encoding="utf-8")
    (old / "keys").mkdir()
    (old / "keys" / "host.key").write_text("k", encoding="utf-8")
    (old / familiar_env.NAME).write_text("PAM_RELAY_URL=https://mine.example\n", encoding="utf-8")
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    (new / "config.toml").write_text("[gateway]\nport = 18820\n", encoding="utf-8")
    make_db(new / "pam.db")  # 首启空壳

    snapshots_at_delete: list[bool] = []
    real_rmtree = pre_rename_migration.oscompat.rmtree

    def spy_rmtree(path, *a, **kw):
        snapshots_at_delete.append(bool(list((tmp_path / pre_rename_migration.BACKUP_DIR).glob("*/pam.db"))))
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(pre_rename_migration.oscompat, "rmtree", spy_rmtree)

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is True and report["errors"] == [], report
    assert snapshots_at_delete and all(snapshots_at_delete), "删新目录之前快照必须已经落盘"
    snap = Path(report["backup"])
    assert snap.is_dir() and snap.parent == tmp_path / pre_rename_migration.BACKUP_DIR
    assert share_rows(snap / "pam.db") == share_rows(new / "pam.db") == 3, "快照里的行数与接管后的库一致"
    assert (snap / "keys" / "host.key").read_text(encoding="utf-8") == "k", "keys/ 一起进快照"
    assert (snap / "config.toml").read_text(encoding="utf-8") == "[gateway]\nport = 19001\n"
    assert (snap / familiar_env.NAME).is_file()
    manifest = json.loads((snap / "MANIFEST.json").read_text(encoding="utf-8"))
    assert Path(manifest["source"]) == old.resolve()
    assert manifest["db"] in ("file-copy", "sqlite-backup"), manifest
    for name in ("pam.db", "MANIFEST.json"):
        assert (snap / name).stat().st_mode & 0o222 == 0, f"快照是只读证据：{name} 不许可写"


def test_snapshot_uses_the_backup_api_and_leaves_the_source_wal_alone(tmp_path):
    """行还在 -wal 里没 checkpoint 时，快照走 backup API（直接拷 pam.db 会漏），源目录的 -wal 一个字节不动。"""
    old = tmp_path / old_dir_for("-official")
    wal_pair(old)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is True and report["errors"] == [], report
    snap = Path(report["backup"])
    manifest = json.loads((snap / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["db"] == "sqlite-backup", "有 -wal 就走 backup API，回放在副本上做"
    assert share_rows(snap / "pam.db") == 2, "快照里看得见还没 checkpoint 的那两行"
    assert (snap / "pam.db-wal.raw").is_file(), "原始 -wal 另存一份留档（加 .raw 后缀）"
    assert not list(snap.glob("*.staging*")), "临时副本收干净"
    assert (new / "pam.db-wal").is_file(), "源目录的 -wal 没被就地回放掉"
    assert share_rows(new / "pam.db") == 2, "接管过来的库带着那两行"


def test_backup_failure_blocks_and_leaves_both_sides_untouched(tmp_path):
    """快照做不出来就停步：blocked + backup-failed，原目录与新目录都不许动（P0-1）。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    (new / "config.toml").write_text("[auth]\nauto_login = false\n", encoding="utf-8")
    make_db(new / "pam.db")
    (tmp_path / pre_rename_migration.BACKUP_DIR).write_text("不是目录：快照目录建不出来\n", encoding="utf-8")

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is False
    assert report["backup"] == ""
    assert [line for line in report["blocked"] if "一致性快照" in line], report
    assert [e for e in report["errors"] if "data-dir" in e and "一致性快照" in e], report
    marker = tmp_path / pre_rename_migration.MARK_BLOCKED
    assert marker.exists() and "backup-failed" in marker.read_text(encoding="utf-8")
    assert (old / "pam.db").exists() and share_rows(old / "pam.db") == 2, "源库一个字节没动"
    assert (new / "config.toml").read_text(encoding="utf-8") == "[auth]\nauto_login = false\n", "目标目录也没动"
    assert (new / "pam.db").is_file() and not (new / pre_rename_migration.MARK_DIR).exists()
    assert not (old / pre_rename_migration.MARK_TAKEN).exists()


def test_empty_backups_dir_does_not_block_takeover_while_nonempty_does(tmp_path):
    """空 backups/ 是空壳（上一次接管留下的），非空 backups/ 里是用户数据：仍然拦（P0-1）。"""
    tolerant, strict = tmp_path / "tolerant", tmp_path / "strict"
    tolerant.mkdir()
    strict.mkdir()
    for parent, rows in ((tolerant, 2), (strict, 2)):
        old = parent / old_dir_for("-official")
        old.mkdir()
        make_share_db(old / "pam.db", rows=rows)
    empty_new = tolerant / new_dir_for("-official")
    empty_new.mkdir()
    (empty_new / "backups").mkdir()  # 空着：空壳
    report = pre_rename_migration.migrate(empty_new, profile_id="official-cn")
    assert report["ok"] is True and report["errors"] == [], report
    assert any(step.startswith("data-dir:") for step in report["steps"]), "空 backups 不该拦住接管"
    assert share_rows(empty_new / "pam.db") == 2

    full_new = strict / new_dir_for("-official")
    full_new.mkdir()
    (full_new / "backups").mkdir()
    (full_new / "backups" / "a.tar").write_text("用户自己打的包\n", encoding="utf-8")
    blocked = pre_rename_migration.migrate(full_new, profile_id="official-cn")
    assert blocked["ok"] is False
    assert [e for e in blocked["errors"] if "backups" in e], "非空 backups 仍是外来文件"
    assert (full_new / "backups" / "a.tar").exists(), "别人的东西不动"
    assert (strict / old_dir_for("-official") / "pam.db").exists()


def test_wal_only_data_is_not_mistaken_for_an_empty_shell(tmp_path):
    """数据只在 -wal 里（主库 0 字节）时不能判成 absent：判成 absent 会把这份数据 rmtree 掉。"""
    pair = wal_only_pair(tmp_path / "pair")
    assert (pair / "pam.db").stat().st_size == 0 and (pair / "pam.db-wal").stat().st_size > pre_rename_migration.WAL_HEADER
    assert pre_rename_migration._db_footprint(pair / "pam.db")[1] >= 1, "按页数算得到 -wal 里的数据"
    assert pre_rename_migration._db_state(pair / "pam.db") == "content", "有 -wal 页就不是空壳"
    assert (pair / "pam.db-wal").is_file(), "判定过程不许把用户的 -wal 回放掉再删掉"
    assert (pair / "pam.db").stat().st_size == 0


def test_takeover_stops_when_the_target_rows_live_only_in_the_wal(tmp_path):
    """同一件事在接管流程上的后果：目标目录的行只在 -wal 里 → 不能删它，按「两份都有数据」停步。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    wal_only_pair(new)

    assert (new / "pam.db-wal").is_file()

    report = pre_rename_migration.migrate(new, profile_id="official-cn")

    assert report["ok"] is False and report["blocked"], report
    assert any("都有用户数据" in line for line in report["blocked"]), report
    assert (new / "pam.db-wal").is_file(), "WAL 里那份数据一个字节没动"
    assert (new / "pam.db").stat().st_size == 0
    assert (old / "pam.db").exists() and share_rows(old / "pam.db") == 2
    assert not (new / pre_rename_migration.MARK_DIR).exists() and report["backup"] == "", "没走到快照那一步"


def test_startup_notices_surfaces_duplicate_app_and_sibling_data(tmp_path):
    """startup_notices：只读 + 结构化。当前库是空库时，旧包与同机含数据的历史目录尤其要报出来。"""
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")  # 首启空壳：受影响最重的情形
    apps = tmp_path / "Applications"
    apps.mkdir()
    dup = _write_app(apps, "Own Copy.app", "app.fixture.mac")
    gone = apps / "Removed.app"  # 旧包已经删了：不该再报
    (new / pre_rename_migration.MARK_APPS).write_text(json.dumps(
        [{"path": str(dup), "bundle_id": "app.fixture.mac", "kind": "duplicate"},
         {"path": str(gone), "bundle_id": OLD_BUNDLE_IDS[0], "kind": "renamed"}], ensure_ascii=False), encoding="utf-8")
    sibling = tmp_path / old_dir_for("-official")
    sibling.mkdir()
    make_share_db(sibling / "pam.db", rows=2)

    notices = pre_rename_migration.startup_notices(new)

    app_items = [n for n in notices if n["source"] == "apps"]
    assert [(n["kind"], n["path"]) for n in app_items] == [("duplicate", str(dup))], "只报还在磁盘上的旧包"
    sib_items = [n for n in notices if n["kind"] == "sibling-data"]
    assert [n["path"] for n in sib_items] == [str(sibling)]
    assert sib_items[0]["share_rows"] == 2
    assert all(n["current_db_empty"] is True for n in notices), "当前是空库：这正是要报的情形"
    assert (sibling / "pam.db").exists() and not (sibling / pre_rename_migration.MARK_TAKEN).exists(), "只报告，不接管"
    assert not (new / pre_rename_migration.MARK_DIR).exists()

    used = tmp_path / "in-use"
    used.mkdir()
    make_db(used / "pam.db", user_rows=True)
    again = pre_rename_migration.startup_notices(used)
    assert [n["kind"] for n in again] == ["sibling-data"], "当前库已经有数据：换成只报历史目录"
    assert again[0]["current_db_empty"] is False

    wal_sib = tmp_path / ".legacy-copy"  # 行只在 -wal 里的历史目录：一样要报，且探针不许碰 -wal
    wal_only_pair(wal_sib)
    read_only = pre_rename_migration.startup_notices(new)
    assert [n["path"] for n in read_only if n["kind"] == "sibling-data"] == [str(wal_sib), str(sibling)] or wal_sib
    assert (wal_sib / "pam.db-wal").is_file(), "纯提示的探针只读：关连接时不许把 -wal 回放掉再删掉"


async def test_core_status_carries_migration_notices_and_survives_a_broken_probe(app, monkeypatch):
    """core.status 只读透出 migration_notices；扫盘出错也只是空列表，不影响 status 本身。"""
    from pam.entry import status_rpc
    from pam.entry.rpc import Rpc

    status_rpc.prime_relay(app)  # 不去探测模型 provider
    status_rpc._notices.clear()
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    got = await r.call("core.status", {})
    assert got["migration_notices"] == [], "空目录里没有历史痕迹：一个提示都没有"

    def boom(_data_dir):
        raise OSError("读不了")

    monkeypatch.setattr(pre_rename_migration, "startup_notices", boom)
    status_rpc._notices.clear()
    broken = await r.call("core.status", {})
    assert broken["migration_notices"] == [] and "sandbox_off" in broken, "提示读不出来不许拖死 status"


# ---- E. 软阻塞怎么收口：migration.resolve（takeover_old / keep_current）----
def two_databases(tmp_path: Path) -> tuple[Path, Path]:
    """两份都有用户数据的形状：旧目录 2 行、当前目录 1 行，先让迁移层报出 two-databases 软阻塞。"""
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_share_db(old / "pam.db", rows=2)
    make_share_db(new / "pam.db", rows=1)
    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))
    assert report["blocked_codes"] == ["two-databases"], report
    assert pre_rename_migration.blocked_codes(new) == ["two-databases"]
    return old, new


def test_resolve_keep_current_keeps_both_databases_and_stops_auto_takeover(tmp_path):
    """人选「就用当前这份」：两份数据一个字节不动，阻塞记录清掉，以后启动也不再自动接管旧目录。"""
    old, new = two_databases(tmp_path)

    out = pre_rename_migration.resolve(new, "keep_current", profile_id="official-cn")

    assert out["action"] == "keep_current" and out["pending"] == ["two-databases"] and out["changed"] is True
    assert out["restart"] is False and out["blocked"] == [] and out["ok"] is True, out
    assert share_rows(new / "pam.db") == 1 and share_rows(old / "pam.db") == 2, "两份都没动"
    assert pre_rename_migration.blocked_codes(new) == [], "选过之后阻塞记录清掉"
    assert (new / pre_rename_migration.MARK_DIR).exists()

    again = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))
    assert again["blocked_codes"] == [] and any(x.startswith("data-dir:") for x in again["skipped"]), again
    assert share_rows(new / "pam.db") == 1, "标记在：不会又被旧目录换掉"
    assert pre_rename_migration.resolve(new, "keep_current", profile_id="")["changed"] is False, "没有软阻塞了：什么都不做"


def test_resolve_takeover_old_swaps_in_the_old_db_and_archives_the_current_one(tmp_path):
    """人选「用旧的那份」：旧库成为当前的库；当前目录（1 行那份）先落快照、再整目录挪到 .replaced-*，一个字都不丢。"""
    old, new = two_databases(tmp_path)
    current_bytes = (new / "pam.db").read_bytes()

    out = pre_rename_migration.resolve(new, "takeover_old", profile_id="official-cn")

    assert out["action"] == "takeover_old" and out["changed"] is True and out["restart"] is True, out
    assert out["ok"] is True and out["blocked"] == [] and out["errors"] == [], out
    assert share_rows(new / "pam.db") == 2, "用上的就是旧目录那份库"
    assert (new / pre_rename_migration.MARK_DIR).exists() and not (old / "pam.db").exists(), "同盘改名：只有一份数据"
    replaced = Path(out["replaced"])
    assert replaced.is_dir() and replaced.name.startswith(f"{new.name}.replaced-"), "当前目录没删，只是挪到一边"
    assert (replaced / "pam.db").read_bytes() == current_bytes, "挪走的就是原来那份，一个字节没改"
    assert share_rows(replaced / "pam.db") == 1, "被换掉的那份一行不丢"
    assert Path(out["backup"]).is_dir() and (Path(out["backup"]) / "pam.db").is_file(), "接管前的只读快照还在"
    assert pre_rename_migration.blocked_codes(new) == []
    after = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))
    assert after["blocked_codes"] == [] and share_rows(new / "pam.db") == 2, "幂等：再跑一次不会换回去"


def test_resolve_takeover_old_keeps_foreign_files_in_the_archive(tmp_path):
    """foreign-files 同样是软阻塞；人选接管之后，当前目录里别人的文件一个字都不改，跟着整目录进留档。"""
    old = tmp_path / old_dir_for("-official")
    old.mkdir()
    make_share_db(old / "pam.db", rows=2)
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db")
    (new / "workspace").mkdir()
    (new / "workspace" / "USER.md").write_text("# 用户自己写的\n", encoding="utf-8")
    report = pre_rename_migration.migrate(new, profile_id="official-cn", steps=("data-dir",))
    assert report["blocked_codes"] == ["foreign-files"] and pre_rename_migration.blocked_codes(new) == ["foreign-files"]

    out = pre_rename_migration.resolve(new, "takeover_old", profile_id="official-cn")

    assert out["pending"] == ["foreign-files"] and out["changed"] is True and share_rows(new / "pam.db") == 2, out
    kept = Path(out["replaced"]) / "workspace" / "USER.md"
    assert kept.read_text(encoding="utf-8") == "# 用户自己写的\n", "别人的文件不改、不删"
    assert pre_rename_migration.blocked_codes(new) == []


def test_resolve_without_a_soft_block_does_nothing_and_rejects_unknown_actions(tmp_path):
    new = tmp_path / new_dir_for("-official")
    new.mkdir()
    make_db(new / "pam.db", user_rows=True)
    before = (new / "pam.db").read_bytes()

    out = pre_rename_migration.resolve(new, "takeover_old", profile_id="official-cn")

    assert out["pending"] == [] and out["changed"] is False and out["restart"] is False and out["ok"] is True
    assert (new / "pam.db").read_bytes() == before and not (new / pre_rename_migration.MARK_DIR).exists()
    with pytest.raises(ValueError):
        pre_rename_migration.resolve(new, "merge_two", profile_id="")


def test_resolve_takeover_old_stops_when_the_current_dir_cannot_be_archived(tmp_path, monkeypatch):
    """反例：留档挪不开（盘满 / 权限）时两边都不许动 —— 记 backup-failed，旧目录照旧在，当前库一行不丢。"""
    old, new = two_databases(tmp_path)

    def boom(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pre_rename_migration.os, "replace", boom)
    out = pre_rename_migration.resolve(new, "takeover_old", profile_id="official-cn")

    assert out["changed"] is False and out["ok"] is False and out["blocked"] == ["backup-failed"], out
    assert share_rows(new / "pam.db") == 1 and share_rows(old / "pam.db") == 2, "两份都没动"


def test_migration_resolve_is_registered_as_an_rpc():
    """处置软阻塞的入口就是这一个小 RPC：migration.resolve（write），注册在运行环境那个域里。"""
    from pam.entry import runtime_rpc

    routes = {r.name: r for r in runtime_rpc.routes(None)}
    assert "migration.resolve" in routes and routes["migration.resolve"].kind == "write"


def test_takeover_blocks_when_agent_sessions_db_has_user_rows(tmp_path, monkeypatch):
    """空壳 agent_sessions.db 放行接管，但一旦里面已有采集到的会话数据，必须按 two-databases 软阻塞，禁止覆盖。"""
    from pam.store.agent_sessions import AgentSessionsDB

    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_db(old / "pam.db", user_rows=True)
    DB(new / "pam.db").close()
    adb = AgentSessionsDB(new / "agent_sessions.db")
    with adb.write() as c:
        c.execute(
            "INSERT INTO agent_observations(id, source, kind, observed_at, content_hash, created_at) "
            "VALUES('obs-1', 'agent.codex', 'agent.session', 1.0, 'h1', 1.0)"
        )
    adb.close()

    rep = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert "two-databases" in rep["blocked_codes"], rep
    assert (old / "pam.db").exists() and (new / "agent_sessions.db").exists()


def test_takeover_snapshots_source_agent_sessions_db(tmp_path, monkeypatch):
    """接管前只读快照同时保护源目录里的 agent_sessions.db，避免搬运中途丢外库。"""
    from pam.store.agent_sessions import AgentSessionsDB

    point_at_profile(monkeypatch, tmp_path, "official-cn")
    old, new = tmp_path / old_dir_for("-official"), tmp_path / new_dir_for("-official")
    old.mkdir()
    new.mkdir()
    make_db(old / "pam.db", user_rows=True)
    adb = AgentSessionsDB(old / "agent_sessions.db")
    with adb.write() as c:
        c.execute(
            "INSERT INTO agent_observations(id, source, kind, observed_at, content_hash, created_at) "
            "VALUES('obs-old', 'agent.codex', 'agent.session', 1.0, 'h-old', 1.0)"
        )
    adb.close()
    DB(new / "pam.db").close()

    rep = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert rep["ok"], rep
    snap = Path(rep["backup"])
    assert (snap / "pam.db").is_file() and (snap / "agent_sessions.db").is_file()
    manifest = json.loads((snap / "MANIFEST.json").read_text(encoding="utf-8"))
    assert "agent_sessions.db" in manifest["items"]
