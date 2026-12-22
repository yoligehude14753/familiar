# 缺口补扫 G5（store / conf / model 非闸门部分）的回归：每组一条触发 + 一条不误伤。
# 用法：cd core && PYTHONPATH=src:../diary/src uv run pytest tests/test_store_conf_model_misc.py
from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import stat
import subprocess
import threading

import pytest

from pam.conf import familiar_env
from pam.datalife import selfupdate
from pam.model import model_sources, share_receive


# ---- G1 本机密钥和分享号的落盘保证 ----
def test_write_private_flushes_to_disk_and_is_0600(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    f = tmp_path / "models.seal"
    model_sources._write_private(f, b"k" * 32)
    assert f.read_bytes() == b"k" * 32 and synced  # 刷了盘，断电后不会剩空文件
    if os.name != "nt":
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["models.seal"]  # 不留临时文件


def test_exclusive_write_keeps_the_first_key(tmp_path):
    f = tmp_path / "models.seal"
    assert model_sources._write_private(f, b"a" * 32, exclusive=True) is True
    assert model_sources._write_private(f, b"b" * 32, exclusive=True) is False  # 两处同时建密钥，只认先建成的
    assert f.read_bytes() == b"a" * 32 and [p.name for p in tmp_path.iterdir()] == ["models.seal"]


def test_share_device_seed_is_flushed(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    p = tmp_path / "keys" / "share.key"
    d1 = share_receive.Device(p)
    assert synced and len(p.read_bytes()) == 32
    assert share_receive.Device(p).device_id == d1.device_id  # 再读同一把，分享号不变


# ---- G2 familiar.env 写入 ----
def test_update_refuses_to_rewrite_unreadable_file(tmp_path, monkeypatch):
    p = tmp_path / "familiar.env"
    p.write_text("PAM_RELAY_JOIN_TOKEN=secret-abcd\n", encoding="utf-8")
    real = type(p).read_text

    def deny(self, *a, **k):
        if self.name == "familiar.env":
            raise PermissionError(errno.EACCES, "denied")
        return real(self, *a, **k)

    monkeypatch.setattr(type(p), "read_text", deny)
    with pytest.raises(PermissionError):
        familiar_env.update(tmp_path, {"PAM_RELAY_URL": "https://x.example"})
    monkeypatch.undo()
    assert p.read_text(encoding="utf-8") == "PAM_RELAY_JOIN_TOKEN=secret-abcd\n"  # 原文件没被只剩一行的新内容换掉


def test_update_missing_file_starts_from_template(tmp_path):
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": "https://x.example"})
    assert familiar_env.explicit("PAM_RELAY_URL", tmp_path) == "https://x.example"
    assert "#" in (tmp_path / "familiar.env").read_text(encoding="utf-8")  # 模板里的注释还在


def test_seed_leaves_no_half_file_when_write_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    with pytest.raises(OSError):
        familiar_env.seed(tmp_path)
    assert not (tmp_path / "familiar.env").exists()  # 有了文件就不再 seed：不能留半截
    monkeypatch.undo()
    assert familiar_env.seed(tmp_path) is True and (tmp_path / "familiar.env").is_file()
    assert familiar_env.seed(tmp_path) is False


# ---- G3 deploy_config 写 config.toml ----
def test_deploy_config_writes_atomically_and_privately(tmp_path):
    from pam.conf import deploy_config

    cfg = tmp_path / "d" / "config.toml"
    assert deploy_config.main(["mac-solo", "--config", str(cfg)]) == 0
    assert cfg.read_text(encoding="utf-8").strip()
    if os.name != "nt":
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o600  # 新建的配置里可能有口令
    assert [p.name for p in cfg.parent.iterdir()] == ["config.toml"]


def test_deploy_config_failed_write_keeps_old_file(tmp_path, monkeypatch):
    from pam.conf import deploy_config

    cfg = tmp_path / "config.toml"
    cfg.write_text("[locale]\nlanguage = \"zh\"\n", encoding="utf-8")
    os.chmod(cfg, 0o644)
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    with pytest.raises(OSError):
        deploy_config.main(["mac-solo", "--config", str(cfg), "--locale", "en"])
    monkeypatch.undo()
    assert cfg.read_text(encoding="utf-8") == "[locale]\nlanguage = \"zh\"\n"  # 写失败：旧配置原样
    deploy_config.main(["mac-solo", "--config", str(cfg), "--locale", "en"])
    if os.name != "nt":
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o644  # 已有文件沿用原权限，不误伤别的服务读它


# ---- G4 自更新 ----
SHA = "a" * 64


@pytest.fixture
def own(app, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".pam-dist").write_text(SHA)
    monkeypatch.setattr(selfupdate, "REPO", repo)
    monkeypatch.setattr(selfupdate, "current", lambda: ("1.0", 100))
    site: dict = {}

    async def fake_get(url, timeout):
        if site.get("down"):
            raise OSError("down")
        return site.get(url.split("?", 1)[1])

    monkeypatch.setattr(selfupdate, "_get", fake_get)
    monkeypatch.setattr(selfupdate, "bases", lambda app=None: ["https://pub.example/v1/app"])
    (app.cfg.data_dir / "install.json").write_text(json.dumps({"args": ["--data-dir", str(app.cfg.data_dir)], "env": {}}))
    selfupdate._cache.clear()
    yield site
    selfupdate._cache.clear()


def _entry(build):
    return {"version": f"1.1+{build}", "build": build, "url": f"/v1/app/core-src-b{build}.zip", "sha256": SHA, "size": 1, "notes": ""}


async def test_unreachable_site_keeps_known_update(app, own):
    own["platform=core&channel=src"] = _entry(120)
    await selfupdate.check(app)
    assert selfupdate.status(app)["state"] == "available"
    own["down"] = True
    r = await selfupdate.check(app)  # 这次连不上
    assert r["latest"] is True
    assert selfupdate.status(app)["state"] == "available"  # 已知的新版本不能因为一次连不上就消失
    own["down"] = False
    own["platform=core&channel=src"] = _entry(100)
    await selfupdate.check(app)
    assert selfupdate.status(app)["state"] == "latest"  # 站点明确说没有更新：照旧收掉


async def test_failed_fetch_is_cached_only_briefly(app, own):
    own["down"] = True
    assert await selfupdate.fetch(app, "core", "src") is None
    own["down"] = False
    own["platform=core&channel=src"] = _entry(120)
    key = ("core", "src")
    t, _ = selfupdate._cache[key]
    selfupdate._cache[key] = (t - 61, None)  # 过了一分钟
    assert (await selfupdate.fetch(app, "core", "src"))["build"] == 120
    assert (await selfupdate.fetch(app, "core", "src"))["build"] == 120  # 取到的照旧按 cache_s 缓存


async def test_double_click_starts_one_update(app, own, monkeypatch):
    own["platform=core&channel=src"] = _entry(120)
    await selfupdate.check(app)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    started = []

    async def slow_start(argv, **kw):
        started.append(argv)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(selfupdate.subproc, "start", slow_start)
    a, b = await asyncio.gather(selfupdate.apply(app), selfupdate.apply(app))
    assert len(started) == 1 and a["state"] == b["state"] == "updating"  # 同时点两下只起一份安装


async def test_failed_start_does_not_leave_updating(app, own, monkeypatch):
    own["platform=core&channel=src"] = _entry(120)
    await selfupdate.check(app)
    monkeypatch.delenv("INVOCATION_ID", raising=False)

    async def boom(argv, **kw):
        raise OSError("no bash")

    monkeypatch.setattr(selfupdate.subproc, "start", boom)
    with pytest.raises(OSError):
        await selfupdate.apply(app)
    assert selfupdate.status(app)["state"] == "available"  # 没起来：还能再点


# ---- G5 补推表按消息遗忘：一批一趟 ----
def _emit(app, ev, **payload):
    return app.bus.emit(ev, payload)


def test_forget_messages_batches_and_rewrites_replies(app):
    from pam.mem import forget_run
    from pam.store import events

    gone = [f"m{i}" for i in range(30)]
    # stream v2：正文只随 delta.message_done 入补推表（text_append 不入表），这里按表属主入口直接写终态行
    with app.db.write() as c:
        for m in gone:
            app.bus.append_persistent_tx(c, events.DELTA_MESSAGE_DONE, {"session_id": "s1", "message_id": m, "status": "complete", "text": "x"})
        app.bus.append_persistent_tx(c, events.DELTA_MESSAGE_DONE, {"session_id": "s1", "message_id": "keep", "status": "complete", "text": "y"})
        app.bus.append_persistent_tx(c, events.DELTA_MESSAGE_PATCH, {"session_id": "s1", "message_id": "m5", "generation": 1, "text": "核对改写后的正文"})
    _emit(app, events.DELTA_MESSAGE_START, session_id="s1", message_id="r1", reply_to={"message_id": "m3", "role": "user", "excerpt": "原话"})
    _emit(app, events.DELTA_MESSAGE_START, session_id="s1", message_id="r2", reply_to={"message_id": "keep", "role": "user", "excerpt": "留着"})
    writes = []
    real = forget_run.Conn.write

    def counting(self):
        writes.append(1)
        return real(self)

    forget_run.Conn.write = counting
    try:
        out = events.forget(app, forget_run.ForgetScope(messages=tuple(gone)))
    finally:
        forget_run.Conn.write = real
    assert out == {"events": 31} and len(writes) == 1  # 三十条消息一趟，不是三十趟
    rows = {r["type"] + json.loads(r["payload"]).get("message_id", ""): json.loads(r["payload"]) for r in app.db.all("SELECT type,payload FROM events")}
    assert rows["delta.message_donekeep"]["text"] == "y"
    assert not any(k.startswith(("delta.message_donem", "delta.message_patchm")) for k in rows)  # 被忘的正文终态行和补丁一条不剩
    assert rows["delta.message_startr1"]["reply_to"] == {"message_id": "m3", "role": None, "excerpt": "", "missing": True, "deleted": True}
    assert rows["delta.message_startr2"]["reply_to"]["excerpt"] == "留着"  # 别人的引用不动


# ---- G6 旧版本库跨盘搬迁 ----
@pytest.mark.skipif(not shutil.which("git"), reason="没有 git")
def test_cross_device_move_does_not_leave_half_repo(tmp_path, monkeypatch):
    from pam.store import workspace as wsmod

    def repo(root):
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".git" / "objects" / "marker").write_text("x")

    ws_a = wsmod.Workspace(tmp_path / "a")
    repo(tmp_path / "a")
    real_rename = os.rename

    def exdev(src, dst):
        if str(src).endswith(os.sep + ".git"):
            raise OSError(errno.EXDEV, "cross-device")
        return real_rename(src, dst)

    monkeypatch.setattr(wsmod.os, "rename", exdev)
    real_copy = shutil.copytree

    def half(src, dst, **kw):
        os.makedirs(dst)
        (dst_p := os.path.join(dst, "HEAD")) and open(dst_p, "w").write("half")
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(wsmod.shutil, "copytree", half)
    with pytest.raises(OSError):
        ws_a._move_old_repo()
    assert not ws_a.has_git() and (tmp_path / "a" / ".git").is_dir()  # 拷坏了：旧库原样，正式位置没有半个库
    monkeypatch.setattr(wsmod.shutil, "copytree", real_copy)
    ws_a._move_old_repo()
    assert ws_a.has_git() and (ws_a.git_dir / "objects" / "marker").is_file() and not (tmp_path / "a" / ".git").exists()
