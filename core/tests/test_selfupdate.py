# 自己装服务器的 Core 跟上新版（docs/design/self-update.md，N-D34-06）：只对安装包装的 Core 生效；每天查公开站点、每个版本说一次；
# 点了才照 install.json 跑 install_core.sh --update；各端 App 的清单转给公开站点的包（绝对地址）。
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from pam.datalife import selfupdate
from test_gateway import client  # noqa: F401  （client 是夹具）

SHA = "a" * 64
INSTALL = Path(__file__).resolve().parents[1] / "scripts" / "install_core.sh"


@pytest.fixture
def own(app, tmp_path, monkeypatch):
    """装成「安装包装的 Core」：代码根有 .pam-dist，本机 build 100；公开站点的清单由 site 决定。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".pam-dist").write_text(SHA + "\n")
    monkeypatch.setattr(selfupdate, "REPO", repo)
    monkeypatch.setattr(selfupdate, "current", lambda: ("0.3.9.35", 100))
    site: dict = {}
    asked: list[str] = []

    async def fake_get(url, timeout):
        asked.append(url)
        if "bad.example" in url:
            raise OSError("down")
        q = url.split("?", 1)[1]
        return site.get(q)

    monkeypatch.setattr(selfupdate, "_get", fake_get)
    monkeypatch.setattr(selfupdate, "bases", lambda app=None: ["https://bad.example/v1/app", "https://pub.example:8443/v1/app"])
    selfupdate._cache.clear()
    yield site, asked
    selfupdate._cache.clear()


def entry(build, file="core-src-b{}.zip", **kw):
    return {"version": f"0.3.9.36+{build}", "build": build, "url": "/v1/app/" + file.format(build), "sha256": SHA, "size": 9, "notes": "更快了", **kw}


def said(app):
    sid = app.session_store.main_session_id()
    return app.db.all("SELECT content FROM messages WHERE session_id=? AND json_extract(meta,'$.self_update') IS NOT NULL ORDER BY rowid", (sid,))


def test_off_unless_installed_from_package(app, monkeypatch, tmp_path):
    monkeypatch.setattr(selfupdate, "REPO", tmp_path)
    assert "安装包" in selfupdate.why_off(app)  # 开发目录：不查、不转
    (tmp_path / ".pam-dist").write_text(SHA)
    assert selfupdate.why_off(app) == ""
    (app.cfg.data_dir / "dist").mkdir()
    (app.cfg.data_dir / "dist" / "ota-manifest.json").write_text("{}")
    assert "发布方" in selfupdate.why_off(app)  # 发布方自己的服务器：更新随发版走


async def test_check_says_once_per_version(app, own):
    site, asked = own
    assert (await selfupdate.check(app))["latest"]  # 公开站点没有清单
    site["platform=core&channel=src"] = entry(100)
    assert (await selfupdate.check(app))["latest"]  # 同一个 build 不算新
    assert said(app) == []
    site["platform=core&channel=src"] = entry(120)
    r = await selfupdate.check(app)
    assert r == {"available": "0.3.9.36+120", "build": 120}
    assert any(u.startswith("https://bad.example") for u in asked)  # 第一个站点不通就换下一个
    rows = said(app)
    assert len(rows) == 1 and "0.3.9.36" in rows[0]["content"] and "复制更新命令" in rows[0]["content"]
    assert "install_core.sh" not in rows[0]["content"] and "更快了" in rows[0]["content"]
    await selfupdate.check(app)
    assert len(said(app)) == 1  # 每个版本只说一次
    (app.cfg.data_dir / "install.json").write_text(json.dumps({"args": ["--data-dir", str(app.cfg.data_dir)], "env": {}}))
    site["platform=core&channel=src"] = entry(130)
    await selfupdate.check(app)
    rows = said(app)
    assert len(rows) == 2 and "设置 › 关于" in rows[-1]["content"]
    st = selfupdate.status(app)
    assert st["state"] == "available" and st["available"]["build"] == 130 and st["can_apply"]


async def test_check_skips_when_off(app):
    assert "skipped" in await selfupdate.check(app)  # 测试环境是开发目录


@pytest.mark.parametrize("can_apply", [True, False])
async def test_english_update_chat_push_and_failure_reasons(app, own, monkeypatch, can_apply):
    app.cfg.language = "en"
    if can_apply:
        (app.cfg.data_dir / "install.json").write_text('{"args":[]}')
    pushed = {}
    monkeypatch.setattr(app.session_store, "emit_bot_message", lambda *a, **k: pushed.update(k))
    site, _ = own
    site["platform=core&channel=src"] = entry(120)
    await selfupdate.check(app)
    text = said(app)[0]["content"]
    assert pushed["notify_title"] == "Familiar 0.3.9.36 is available"
    assert text == pushed["notify_title"] + "\n" + pushed["notify_text"]
    assert "Settings › About" in text and not any("\u4e00" <= c <= "\u9fff" for c in text)
    assert ("restart" if can_apply else "Copy the update command") in text
    assert "更快了" not in text and str(app.cfg.data_dir) not in text and "install_core.sh" not in text
    app.db.kv_set(selfupdate.KV_RUNNING, "1:120")
    assert selfupdate.status(app)["reason"] == "The Agent Computer is still running the previous version after 30 minutes."
    log = selfupdate._log(app)
    log.parent.mkdir(exist_ok=True)
    log.write_text("STEP:fail:download:下载失败 /tmp/private\nSTEP:fail:install:磁盘不足 /tmp/private\n")
    assert selfupdate.status(app)["reason"] == "Free up disk space on the Agent Computer and try again."


async def test_manifest_rejects_unverifiable(app, own):
    site, _ = own
    site["platform=core&channel=src"] = entry(140, sha256="")
    assert await selfupdate.fetch(app, "core", "src", fresh=True) is None  # 没有 sha256 不收
    site["platform=core&channel=src"] = entry(140, file="../etc/passwd{}")
    assert await selfupdate.fetch(app, "core", "src", fresh=True) is None
    assert await selfupdate.fetch(app, "../x", "src", fresh=True) is None


async def test_content_addressed_update_matches_manifest_digest(app, own):
    site, _ = own
    manifest_key = "platform=core&channel=src"
    archive_path = f"/v1/app/i/{SHA[:16]}/core-src.zip"
    site[manifest_key] = entry(150, url=archive_path)
    result = await selfupdate.fetch(app, "core", "src", fresh=True)
    assert result["url"] == "https://pub.example:8443" + archive_path
    site[manifest_key]["sha256"] = "b" * 64
    assert await selfupdate.fetch(app, "core", "src", fresh=True) is None


def test_manual_command_preserves_install_paths(app, tmp_path, monkeypatch):
    repository = tmp_path / "Owner's installation"
    monkeypatch.setattr(selfupdate, "REPO", repository)
    monkeypatch.setattr(app.cfg, "data_dir", tmp_path / "user data")
    assert shlex.split(selfupdate.manual_command(app)) == [
        "env", f"PAM_REPO_DIR={repository}", "bash", str(repository / "core/scripts/install_core.sh"),
        "--data-dir", str(app.cfg.data_dir), "--update",
    ]


async def test_apply_replays_install_args(app, own, monkeypatch):
    site, _ = own
    site["platform=core&channel=src"] = entry(150)
    with pytest.raises(ValueError, match="最新"):
        await selfupdate.apply(app)
    await selfupdate.check(app)
    with pytest.raises(ValueError, match="复制更新命令"):
        await selfupdate.apply(app)
    assert selfupdate.status(app)["command"] == selfupdate.manual_command(app)
    args = ["--data-dir", str(app.cfg.data_dir), "--node-id", "own-box", "--port", "18820", "--no-relay", "--extra-host", "192.168.1.5"]
    (app.cfg.data_dir / "install.json").write_text(json.dumps({"args": args, "env": {"PAM_UNIT": "pam-core-own.service", "HOME": "/x"}}))
    started = []
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    async def fake_start(argv, **kw):
        started.append((argv, kw))

    monkeypatch.setattr(selfupdate.subproc, "start", fake_start)
    st = await selfupdate.apply(app)
    assert st["state"] == "updating"
    (argv, kw), = started
    assert argv[:2] == ["bash", str(selfupdate.REPO / "core/scripts/install_core.sh")] and argv[2:] == [*args, "--update"]
    env = kw["env"]
    assert env["PAM_DIST_URL"] == "https://pub.example:8443/v1/app" and env["PAM_REPO_DIR"] == str(selfupdate.REPO)
    assert env["PAM_UNIT"] == "pam-core-own.service" and env.get("HOME") != "/x"  # 只认 PAM_ 开头的
    assert kw["detach"] and kw["outlive"]  # 脱离本进程，Core 重启它还活着
    assert (await selfupdate.apply(app))["state"] == "updating" and len(started) == 1  # 点两下不起两次
    selfupdate._log(app).write_text("STEP:start:install\nSTEP:fail:install:安装依赖失败：磁盘空间不够\n")
    st = selfupdate.status(app)
    assert st["state"] == "failed" and "磁盘空间不够" in st["reason"]
    monkeypatch.setattr(selfupdate, "current", lambda: ("0.3.9.36", 150))
    assert selfupdate.status(app)["state"] == "latest"  # 换上新版本：收掉


async def test_previous_fail_not_reported(app, own, monkeypatch):
    """上一次尝试留下的 STEP:fail 不串到这一次：每次尝试新开日志，旧的改名 .prev 留查（v2 15-datalife）。"""
    site, _ = own
    site["platform=core&channel=src"] = entry(150)
    await selfupdate.check(app)
    (app.cfg.data_dir / "install.json").write_text(json.dumps({"args": ["--data-dir", str(app.cfg.data_dir)], "env": {}}))
    log_file = selfupdate._log(app)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text("STEP:start:install\nSTEP:fail:install:旧的失败\n")
    monkeypatch.delenv("INVOCATION_ID", raising=False)

    async def fake_start(argv, **kw):
        return None

    monkeypatch.setattr(selfupdate.subproc, "start", fake_start)
    assert (await selfupdate.apply(app))["state"] == "updating"
    assert selfupdate.status(app)["state"] == "updating"
    assert "旧的失败" not in log_file.read_text(encoding="utf-8")
    assert "旧的失败" in log_file.with_name("self-update.prev.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("marker", ["abc:12", "1700000000:不是数字", ":", "1700000000"])
def test_bad_marker_no_raise(app, monkeypatch, marker):
    """KV_RUNNING 被手改坏：status 不抛，坏标记被清掉。"""
    monkeypatch.setattr(selfupdate, "why_off", lambda a: "")
    monkeypatch.setattr(selfupdate, "core_update_off", lambda lang: "")
    app.db.kv_set(selfupdate.KV_RUNNING, marker)
    assert selfupdate.status(app)["state"] in ("latest", "available")
    assert not app.db.kv_get(selfupdate.KV_RUNNING)


async def test_apply_under_systemd_uses_transient_unit(app, own, monkeypatch):
    site, _ = own
    site["platform=core&channel=src"] = entry(160)
    await selfupdate.check(app)
    (app.cfg.data_dir / "install.json").write_text(json.dumps({"args": ["--data-dir", str(app.cfg.data_dir)], "env": {}}))
    ran = []
    monkeypatch.setenv("INVOCATION_ID", "abc")
    monkeypatch.setattr(selfupdate.shutil, "which", lambda n: "/usr/bin/systemd-run")
    async def fake_run(argv, timeout, **kw):
        ran.append((argv, kw))
        return 0, b"", b"", None

    monkeypatch.setattr(selfupdate.subproc, "run", fake_run)
    await selfupdate.apply(app)
    (argv, kw), = ran
    assert argv[:4] == ["systemd-run", "--user", "--collect", "--quiet"]  # 重启 pam-core 不会连带杀掉更新进程
    assert "--setenv=PAM_DIST_URL=https://pub.example:8443/v1/app" in argv and argv[-1] == "--update"
    assert "INVOCATION_ID" not in kw["env"]


async def test_app_manifest_relays_public_site(client, app, own):  # noqa: F811
    site, _ = own
    assert (await client.get("/v1/app/manifest?platform=android&channel=cn")).status == 404
    ms_url = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fandroid-cn.apk"
    site["platform=android&channel=cn"] = entry(170, url=f"/v1/app/i/{SHA[:16]}/android-cn.apk", mirror=ms_url)
    selfupdate._cache.clear()
    r = await client.get("/v1/app/manifest?platform=android&channel=cn")
    body = await r.json()
    assert r.status == 200 and body["url"] == f"https://pub.example:8443/v1/app/i/{SHA[:16]}/android-cn.apk" and body["build"] == 170
    assert body["mirror"] == ms_url
    # 非法 mirror 在转发时被过滤，不透传给客户端
    site["platform=windows&channel=zh"] = entry(170, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe", mirror="https://evil.example/windows-zh.exe")
    r_win = await client.get("/v1/app/manifest?platform=windows&channel=zh")
    body_win = await r_win.json()
    assert r_win.status == 200 and "mirror" not in body_win
    # 合法 HTTPS 302 镜像在转发时保留
    cn_win = f"https://familiar.yoliyoli.uk/v1/app/cn/{SHA[:16]}/windows-zh.exe"
    site["platform=windows&channel=zh"] = entry(171, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe", mirror=cn_win)
    selfupdate._cache.clear()
    body_win2 = await (await client.get("/v1/app/manifest?platform=windows&channel=zh")).json()
    assert body_win2["mirror"] == cn_win
    # 畸形 mirror（坏端口 / 坏 IPv6）不抛 ValueError/500，正常回 200 并丢弃 mirror
    for broken_mirror in (
        "https://www.modelscope.cn:bad/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe",
        "https://[::1/v1/app/cn/" + SHA[:16] + "/windows-zh.exe",
    ):
        site["platform=windows&channel=zh"] = entry(172, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe", mirror=broken_mirror)
        selfupdate._cache.clear()
        r_bad = await client.get("/v1/app/manifest?platform=windows&channel=zh")
        assert r_bad.status == 200 and "mirror" not in await r_bad.json(), broken_mirror
    d = app.cfg.data_dir / "dist"
    d.mkdir()
    (d / "ota-manifest.json").write_text(json.dumps({"android-cn": {"version": "1+5", "build": 5, "file": "a.apk", "sha256": SHA, "size": 1}}))
    body = await (await client.get("/v1/app/manifest?platform=android&channel=cn")).json()
    assert body["url"] == "/v1/app/a.apk"  # 本机有清单：照旧用本机的
    assert (await client.get("/v1/app/manifest?platform=macos&channel=zh")).status == 404  # 发布方的服务器不转


async def test_fetch_concurrent_stale_response_does_not_downgrade_cache(app, own, monkeypatch):
    """并发查公开清单时，慢回来的旧 build 或失败结果不会覆盖已经落盘的更高 build 缓存。"""
    import asyncio

    gate = asyncio.Event()
    calls = 0

    async def raced_get(url, timeout):
        nonlocal calls
        if "bad.example" in url:
            raise OSError("down")
        calls += 1
        if calls == 1:
            await gate.wait()
            return entry(170, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe")
        if calls == 2:
            return entry(175, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe")
        await gate.wait()
        return None

    monkeypatch.setattr(selfupdate, "_get", raced_get)
    t_old = asyncio.create_task(selfupdate.fetch(app, "windows", "zh"))
    await asyncio.sleep(0)
    r_new = await selfupdate.fetch(app, "windows", "zh")
    assert r_new and r_new["build"] == 175
    gate.set()
    r_old = await t_old
    assert r_old and r_old["build"] == 175
    assert selfupdate._cache[("windows", "zh")][1]["build"] == 175
    # 同样：并发拿到 None 也不覆盖未过期的新缓存
    selfupdate._cache.clear()
    gate2 = asyncio.Event()
    step = 0

    async def raced_none(url, timeout):
        nonlocal step
        if "bad.example" in url:
            raise OSError("down")
        step += 1
        if step == 1:
            await gate2.wait()
            return None
        return entry(180, url=f"/v1/app/i/{SHA[:16]}/windows-zh.exe")

    monkeypatch.setattr(selfupdate, "_get", raced_none)
    t_fail = asyncio.create_task(selfupdate.fetch(app, "windows", "zh"))
    await asyncio.sleep(0)
    r_ok = await selfupdate.fetch(app, "windows", "zh")
    assert r_ok and r_ok["build"] == 180
    gate2.set()
    r_after = await t_fail
    assert r_after and r_after["build"] == 180
    assert selfupdate._cache[("windows", "zh")][1]["build"] == 180
    # 强制刷新（fresh=True，例如手动 check 与定时 check 并发）：后回来的旧 build 或 None 也不得覆盖刚落盘的新版与 KV_AVAILABLE
    selfupdate._cache.clear()
    monkeypatch.setattr(selfupdate, "current", lambda: ("0.3.9.35", 172))
    gate3 = asyncio.Event()
    step3 = 0

    async def raced_check(url, timeout):
        nonlocal step3
        if "bad.example" in url:
            raise OSError("down")
        step3 += 1
        if step3 == 1:
            await gate3.wait()
            return entry(170, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")
        return entry(175, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")

    monkeypatch.setattr(selfupdate, "_get", raced_check)
    t_slow_check = asyncio.create_task(selfupdate.check(app, "schedule"))
    await asyncio.sleep(0)
    r_fast = await selfupdate.check(app, "manual")
    assert r_fast["build"] == 175
    gate3.set()
    r_slow = await t_slow_check
    assert r_slow["build"] == 175
    assert selfupdate._cache[("core", "src")][1]["build"] == 175
    assert json.loads(app.db.kv_get(selfupdate.KV_AVAILABLE))["build"] == 175
    # LRU 淘汰风暴：慢请求在途期间被 65 个其他键挤出缓存再由快请求写回 175，代次绝不碰撞回绕
    gate4 = asyncio.Event()
    step4 = 0

    async def raced_evict(url, timeout):
        nonlocal step4
        if "bad.example" in url:
            raise OSError("down")
        step4 += 1
        if step4 == 1:
            await gate4.wait()
            return entry(170, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")
        return entry(176, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")

    monkeypatch.setattr(selfupdate, "_get", raced_evict)
    t_evict_slow = asyncio.create_task(selfupdate.check(app, "schedule"))
    await asyncio.sleep(0)
    for i in range(selfupdate.CACHE_MAX + 2):
        selfupdate._remember((f"p{i}", "c"), 9e12, None)
    assert ("core", "src") not in selfupdate._cache
    r_evict_fast = await selfupdate.check(app, "manual")
    assert r_evict_fast["build"] == 176
    gate4.set()
    r_evict_after = await t_evict_slow
    assert r_evict_after["build"] == 176
    assert selfupdate._cache[("core", "src")][1]["build"] == 176
    assert json.loads(app.db.kv_get(selfupdate.KV_AVAILABLE))["build"] == 176
    # 反向 LRU 淘汰时序：快请求先写 177 → 65 个其他键把 177 彻底挤出缓存 → 慢请求带 170 回来，仍绝不降级也不清空 KV_AVAILABLE
    gate5 = asyncio.Event()
    step5 = 0

    async def raced_write_then_evict(url, timeout):
        nonlocal step5
        if "bad.example" in url:
            raise OSError("down")
        step5 += 1
        if step5 == 1:
            await gate5.wait()
            return entry(170, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")
        return entry(177, url=f"/v1/app/i/{SHA[:16]}/core-src.zip")

    monkeypatch.setattr(selfupdate, "_get", raced_write_then_evict)
    t_slow2 = asyncio.create_task(selfupdate.check(app, "schedule"))
    await asyncio.sleep(0)
    r_fast2 = await selfupdate.check(app, "manual")
    assert r_fast2["build"] == 177
    for i in range(selfupdate.CACHE_MAX + 2):
        selfupdate._remember((f"q{i}", "c"), 9e12, None)
    assert ("core", "src") not in selfupdate._cache
    gate5.set()
    r_slow2 = await t_slow2
    assert r_slow2["build"] == 177
    assert json.loads(app.db.kv_get(selfupdate.KV_AVAILABLE))["build"] == 177
    assert selfupdate.status(app)["state"] == "available"
    assert selfupdate._inflight == {}  # 最后一条协程退出后立即清理，无内存泄漏
    # 极端非法 size=inf / 主地址坏端口不抛 OverflowError / ValueError
    site, _ = own
    monkeypatch.setattr(selfupdate, "_get", lambda url, timeout: _async_val(None if "bad.example" in url else site.get(url.split("?", 1)[1])))
    site["platform=core&channel=src"] = entry(190, size=float("inf"))
    assert await selfupdate.fetch(app, "core", "src", fresh=True) is None
    site["platform=core&channel=src"] = entry(190, url=f"https://pub.example:bad/v1/app/i/{SHA[:16]}/core-src.zip")
    assert await selfupdate.fetch(app, "core", "src", fresh=True) is None


async def _async_val(v):
    if v is None:
        raise OSError("down")
    return v


@pytest.mark.parametrize('channel,build,deb_file', [
    ('zh', 171, 'linux-zh-b171.deb'),
    ('en', 172, 'linux-en-b172.deb'),
])
async def test_app_manifest_relay_linux_deb_preserves_exact_query_without_cross_variant_fallback(client, app, own, channel, build, deb_file):
    """platform=linux-deb&channel=<ch> 原样转发到公开站点；只发 AppImage 时不能退回 platform=linux，只认 .deb 那一条键。"""
    site, asked = own
    exact = f'platform=linux-deb&channel={channel}'
    appimage_key = f'platform=linux&channel={channel}'
    site[appimage_key] = entry(170, file=f'linux-{channel}-b{{}}.AppImage')
    r = await client.get(f'/v1/app/manifest?{exact}')
    assert r.status == 404  # 没有 linux-deb 这一版：不跨 variant 回落到 AppImage
    assert asked and all(url.split('?', 1)[1] == exact for url in asked)
    assert not any(f'platform=linux&' in url for url in asked)
    selfupdate._cache.clear()
    site[exact] = entry(build, file=deb_file.replace(str(build), '{}'))
    asked.clear()
    r = await client.get(f'/v1/app/manifest?{exact}')
    body = await r.json()
    assert r.status == 200 and body['build'] == build
    assert body['url'] == 'https://pub.example:8443/v1/app/' + deb_file
    assert asked and all(url.split('?', 1)[1] == exact for url in asked)
    assert not any(f'platform=linux&' in url for url in asked)


async def test_rpc(client, app, own):  # noqa: F811
    from test_gateway import connect, login

    site, _ = own
    site["platform=core&channel=src"] = entry(180)
    w, _ = await connect(client, (await login(client, app))["access_token"])
    r = await w.req("update.core.check", {})
    assert r["result"]["state"] == "available" and r["result"]["command"].endswith("--update")
    r = await w.req("update.core.apply", {})
    assert r["error"]["code"] == "bad_request"  # 没有 install.json


def test_builtin_job(app):
    app.tasks.ensure_builtin()
    row = app.db.one("SELECT kind, schedule_key, is_heartbeat FROM tasks WHERE job_id='heartbeat-self-update'")
    assert row["kind"] == "self_update" and row["schedule_key"] == "daily@05:20" and row["is_heartbeat"] == 1
    assert all(t["job_id"] != "heartbeat-self-update" for t in app.tasks.visible())


@pytest.mark.skipif(shutil.which("bash") is None, reason="要有 bash（Windows 常没有）")
def test_install_script_has_update_mode():
    out = subprocess.run(["bash", str(INSTALL), "--help"], capture_output=True, text=True, timeout=30).stdout
    assert "--update" in out
    text = INSTALL.read_text()
    assert "install.json" in text and 'UPDATE" = 1' in text


def installed_profile(repo, profile, channel=None):
    core = repo / 'core'
    core.mkdir(exist_ok=True)
    info = {'profile_id': profile}
    if channel is not None:
        info['core_update_channel'] = channel
    (core / 'BUILD_INFO.json').write_text(json.dumps(info))


@pytest.mark.parametrize('channel', ['official-cn', 'official-global', 'official-zh', 'official-en'])
async def test_official_client_manifest_reaches_public_source(client, app, own, channel):
    site, asked = own
    site[f'platform=android&channel={channel}'] = entry(170, file='official-b{}.apk')
    response = await client.get(f'/v1/app/manifest?platform=android&channel={channel}')
    assert response.status == 200
    assert (await response.json())['build'] == 170
    assert asked and all(f'channel={channel}' in url for url in asked)


@pytest.mark.parametrize('profile', ['official-cn', 'official-global'])
async def test_core_update_stays_on_installed_profile(app, own, profile):
    site, asked = own
    installed_profile(selfupdate.REPO, profile, profile)
    site['platform=core&channel=src'] = entry(999)
    assert (await selfupdate.check(app))['latest']  # no cross-profile fallback
    assert asked and all(f'channel={profile}' in url for url in asked)
    site[f'platform=core&channel={profile}'] = entry(180)
    assert (await selfupdate.check(app))['build'] == 180
    (app.cfg.data_dir / 'install.json').write_text(json.dumps({'args': ['--data-dir', str(app.cfg.data_dir)], 'env': {}}))
    args, _ = selfupdate.command(app, 'https://dist.example/v1/app')
    assert args[-5:] == ['--profile', profile, '--core-channel', profile, '--update']
    assert shlex.split(selfupdate.manual_command(app))[-5:] == args[-5:]


@pytest.mark.parametrize('channel', [None, '', 'src', '../src'])
async def test_unconfigured_official_core_cannot_update_to_daily(app, own, channel):
    _, asked = own
    installed_profile(selfupdate.REPO, 'official-cn', channel)
    assert 'skipped' in await selfupdate.check(app)
    assert selfupdate.status(app)['state'] == 'off'
    with pytest.raises(ValueError, match='更新渠道'):
        await selfupdate.apply(app)
    assert asked == []


# ---- 设置 › 关于：「没有更新服务」不能报成「检查失败」（settings-structure §6.3）----
def test_no_service_reason_is_not_a_failed_check(app, tmp_path, monkeypatch):
    """自编译 / open 档（没有 .pam-dist、core_update_channel 是 src 或空）本来就没有官方更新源：
    关于页要说「不提供自动更新」，不能把「没有服务」显示成「检查失败，点击重试」。"""
    monkeypatch.setattr(selfupdate, "REPO", tmp_path)
    assert selfupdate.why_off_code(app) == "dev_build" and selfupdate.no_service_reason(app) == "dev_build"
    (tmp_path / ".pam-dist").write_text(SHA)  # 换成安装包装的 Core：有服务，能不能查到由站点决定
    assert selfupdate.why_off_code(app) == "" and selfupdate.no_service_reason(app) == ""
    (app.cfg.data_dir / "dist").mkdir(exist_ok=True)
    (app.cfg.data_dir / "dist" / "ota-manifest.json").write_text("{}")
    assert selfupdate.why_off_code(app) == "publisher" and selfupdate.no_service_reason(app) == ""  # 发布方：有清单，随发版走
    monkeypatch.setattr(selfupdate, "pol", lambda k, d=None: False if k == "enabled" else d)
    assert selfupdate.why_off_code(app) == "disabled" and selfupdate.no_service_reason(app) == "disabled"
    assert selfupdate.no_service_text("disabled") == "自动更新已关闭"
    assert selfupdate.no_service_text("dev_build") == "自编译版不提供自动更新"


async def test_manifest_tells_no_service_apart_from_a_failed_check(client, app, tmp_path, monkeypatch):
    """端上问 /v1/app/manifest：没有更新服务回 no_update_service + 原因；有渠道只是站点连不上还是 not_found（可重试）。"""
    monkeypatch.setattr(selfupdate, "REPO", tmp_path)
    r = await client.get("/v1/app/manifest?platform=macos&channel=zh")
    body = await r.json()
    assert r.status == 404 and body["error"]["code"] == "no_update_service" and body["error"]["reason"] == "dev_build"
    (tmp_path / ".pam-dist").write_text(SHA)  # 安装包装的 Core：有服务

    async def down(*a, **k):
        return None

    monkeypatch.setattr(selfupdate, "fetch", down)
    r = await client.get("/v1/app/manifest?platform=macos&channel=zh")
    assert r.status == 404 and (await r.json())["error"]["code"] == "not_found"
