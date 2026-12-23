# 数据控制（F55）：data.export 不带密钥、/v1/exports 下载（Range）；data.import 校验格式版本、先备份再替换、往返恢复；
# data.reset 名字确认、先备份再删、保留登录与连接器；reports.create 存到 <data_dir>/reports/；自动备份列表 / 下载 / 删除。全部在临时目录（app 夹具），不碰 ~/.pam。
import hashlib
import io
import json
import zipfile

import pytest

import pam.datalife.data_controls as dc
from pam.base import oscompat
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from test_uploads import upload

pytestmark = pytest.mark.cfg(modules={"data_controls": True})  # 数据控制默认关
SECRET = "sk-live-SUPERSECRET-0123456789"


def seed(app):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_old','main','user',?,1)",
                  (f"我的猫叫团子，key 是 {SECRET}",))
        c.execute("INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES('gol_1','学吉他',1,1)")
    app.ws.write("USER.md", "称呼：小明\n")
    app.ws.write("memory/2026-10-30.md", f"今天聊了吉他。{SECRET}\n")
    app.ws.write("api.token", SECRET)
    app.ws.write("connectors/imap_mail/connector.yaml", "id: imap_mail\n")


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)  # 模块默认关（REGISTRY default=false）


@pytest.fixture
def secret(app, monkeypatch):
    monkeypatch.setattr(app.redactor, "values", lambda: [SECRET])
    return SECRET


async def rpc(client, app):  # noqa: F811
    app.modules.set("data_controls", True)  # 模块默认关（REGISTRY.toml）
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    return tok, w


def entries(z: zipfile.ZipFile) -> set[str]:
    return set(z.namelist())


async def test_export_has_data_no_secrets_and_downloads(client, app, secret):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    r = (await req_while_busy(w, "data.export", {}))["result"]
    assert r["url"] == f"/v1/exports/{r['export_id']}" and r["name"].startswith("Familiar-") and r["name"].endswith(".zip")
    assert r["counts"]["messages"] == 1 and r["counts"]["goals"] == 1
    assert (await client.get(r["url"])).status == 401
    g = await client.get(r["url"], headers={"Authorization": f"Bearer {tok}"})
    assert g.status == 200 and g.headers["Content-Type"] == "application/zip" and "attachment" in g.headers["Content-Disposition"]
    body = await g.read()
    assert len(body) == r["size"]
    part = await client.get(r["url"], headers={"Authorization": f"Bearer {tok}", "Range": "bytes=0-3"})
    assert part.status == 206 and await part.read() == body[:4]
    z = zipfile.ZipFile(io.BytesIO(body))
    m = json.loads(z.read("manifest.json"))
    assert m["format"] == "familiar-export" and m["version"] == 1
    # app 是线上实际版本：与 /v1/health 的 core_version 同源，不是 pyproject.toml 固定的 0.1.0（bugs-0.3.8 C3）
    assert m["app"] == (await (await client.get("/v1/health")).json())["core_version"]["version"] != "0.1.0" and m["app"]
    names = entries(z)
    assert "workspace/USER.md" in names and "workspace/memory/2026-10-30.md" in names
    assert not any(n.startswith(("workspace/.git/", "workspace/connectors", "workspace/skills")) for n in names)
    assert "workspace/api.token" not in names and "config.toml" not in names and "connectors.toml" not in names
    # 密钥值、口令哈希、登录令牌都不在包里（任何文件的任何字节）
    raw = b"".join(z.read(n) for n in names)
    assert SECRET.encode() not in raw
    db = app.cfg.data_dir / "x.db"
    db.write_bytes(z.read("pam.db"))
    import sqlite3

    c = sqlite3.connect(db)
    assert c.execute("SELECT count(*) FROM auth_tokens").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM kv WHERE key LIKE 'owner.%'").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    assert "团子" in c.execute("SELECT content FROM messages WHERE message_id='msg_old'").fetchone()[0]
    c.close()
    # 只留最新一份；自动备份 / 乱写的 id 不给下载
    r2 = (await req_while_busy(w, "data.export", {}))["result"]
    assert (await client.get(r["url"], headers={"Authorization": f"Bearer {tok}"})).status == 404
    assert (await client.get(r2["url"], headers={"Authorization": f"Bearer {tok}"})).status == 200
    assert (await client.get("/v1/exports/bak_000000000000", headers={"Authorization": f"Bearer {tok}"})).status == 404
    assert (await client.get("/v1/exports/..%2Fpam.db", headers={"Authorization": f"Bearer {tok}"})).status == 404


async def test_export_skips_cache_and_dependency_dirs(client, app):  # noqa: F811
    """冒烟 bug：导出包 342 MB，九成是 workspace/.local、.cache、.npm。缓存 / 依赖目录在任意层级都不进包，用户文件照旧都在。"""
    seed(app)
    junk = [f"{d}/pkg/f.txt" for d in dc.EXPORT_SKIP_DIRS] + [
        "projects/site/node_modules/react/index.js", "projects/tool/__pycache__/m.cpython-312.pyc",
        "projects/tool/.venv/bin/python", "scripts/m.pyc", ".DS_Store"]
    keep = ["USER.md", "memory/2026-10-30.md", "projects/site/index.html", "projects/tool/m.py",
            "notes/cache/读书笔记.md", "notes/local.md", "docs/npm 心得.md"]
    for f in junk:
        app.ws.write(f, "x")
    for f in keep:
        app.ws.write(f, "用户内容")
    _, w = await rpc(client, app)
    r = (await req_while_busy(w, "data.export", {}))["result"]
    names = entries(zipfile.ZipFile(dc.export_path(app, r["export_id"])))
    ws = {n.removeprefix("workspace/") for n in names if n.startswith("workspace/")}
    assert all(f in ws for f in keep), set(keep) - ws
    assert not any(set(n.split("/")) & set(dc.EXPORT_SKIP_DIRS) for n in ws), sorted(ws)
    assert not any(n.endswith((".pyc", ".DS_Store")) for n in ws)


async def test_export_survives_old_mtime_and_skips_links(client, app, tmp_path):  # noqa: F811
    """1970 时间戳的文件不让导出 ValueError（钳到 1980）；软链、硬链接（可能指向 secrets/）不进包、记进 manifest；包本身 0600。"""
    import os

    seed(app)
    app.ws.write("old/epoch.txt", "很老的文件")
    os.utime(app.ws.path("old/epoch.txt"), (0, 0))
    app.ws.write("big.bin", "")
    app.ws.path("big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("不该被导出")
    os.symlink(outside, app.ws.path("link.txt"))
    os.symlink(tmp_path, app.ws.path("linkdir"))
    os.link(outside, app.ws.path("hard.txt"))
    _, w = await rpc(client, app)
    r = (await req_while_busy(w, "data.export", {}))["result"]
    p = dc.export_path(app, r["export_id"])
    assert oscompat.WINDOWS or os.stat(p).st_mode & 0o777 == 0o600
    z = zipfile.ZipFile(p)
    names = entries(z)
    assert z.read("workspace/old/epoch.txt").decode() == "很老的文件" and z.getinfo("workspace/old/epoch.txt").date_time[0] == 1980
    assert z.read("workspace/big.bin") == app.ws.path("big.bin").read_bytes()
    assert not {"workspace/link.txt", "workspace/hard.txt"} & names and not any(n.startswith("workspace/linkdir") for n in names)
    assert b"\xe4\xb8\x8d\xe8\xaf\xa5" not in b"".join(z.read(n) for n in names)  # 「不该」
    assert "hard.txt" in json.loads(z.read("manifest.json"))["skipped"]


def make_zip(manifest: dict | None, extra: dict | None = None) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        if manifest is not None:
            z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("pam.db", b"")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return b.getvalue()


async def up(client, tok, data: bytes, name="Familiar.zip"):  # noqa: F811
    r = await upload(client, tok, (name, data, "application/zip"))
    return (await r.json())["files"][0]["file_id"]


async def test_import_rejects_bad_archives_without_touching_data(client, app):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    fid = await up(client, tok, make_zip({"format": "familiar-export", "version": 1}))
    assert (await w.req("data.import", {"verify": {"device": True}, "file_id": fid}))["error"]["code"] == "bad_request"  # 没 confirm
    assert (await w.req("data.import", {"verify": {"device": True}, "file_id": "upl_nope", "confirm": True}))["error"]["code"] == "not_found"
    bad = [
        make_zip({"format": "familiar-export", "version": 2}),
        make_zip({"format": "other", "version": 1}),
        make_zip(None),
        make_zip({"format": "familiar-export", "version": 1}, {"../evil.txt": "x"}),
        make_zip({"format": "familiar-export", "version": 1}, {"config.toml": "x"}),
        make_zip({"format": "familiar-export", "version": 1}),  # 格式对、pam.db 是空的：拒绝，不能把数据清空
        b"not a zip",
    ]
    for data in bad:
        fid = await up(client, tok, data)
        r = await w.req("data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
        assert r["error"]["code"] == "unsupported_archive", data[:40]
    assert not list((app.cfg.data_dir / "backups").glob("*.zip"))  # 校验没过：不做备份
    assert app.db.one("SELECT content FROM messages WHERE message_id='msg_old'")
    assert "小明" in app.ws.read("USER.md")
    assert not (app.cfg.data_dir / "evil.txt").exists() and not (app.cfg.data_dir.parent / "evil.txt").exists()


async def test_import_backs_up_before_replacing(client, app, monkeypatch):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    ex = dc.make_export(app)
    fid = await up(client, tok, (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes())
    seen = {}

    def boom(a, z, **_):
        seen["backups"] = sorted((app.cfg.data_dir / "backups").glob("bak_*.zip"))
        raise RuntimeError("apply failed")

    monkeypatch.setattr(dc, "apply_archive", boom)
    r = await w.req("data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert "error" in r
    assert len(seen["backups"]) == 1  # 备份在替换之前就已写好
    with zipfile.ZipFile(seen["backups"][0]) as z:
        assert json.loads(z.read("manifest.json"))["format"] == "familiar-export" and "workspace/USER.md" in z.namelist()


async def test_import_roundtrip_restores_and_keeps_login(client, app):  # noqa: F811
    app.modules.set("search", True)  # 末尾要搜导入回来的消息；search 默认关
    seed(app)
    tok, w = await rpc(client, app)
    epoch0 = app.epoch
    ex = (await req_while_busy(w, "data.export", {}))["result"]
    data = await (await client.get(ex["url"], headers={"Authorization": f"Bearer {tok}"})).read()
    # 导出之后又改了：多一条消息、改 USER.md、删目标
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_new','main','user','新消息',2)")
        c.execute("DELETE FROM goals")
    app.ws.write("USER.md", "称呼：别人\n")
    app.ws.write("memory/later.md", "后来的\n")
    tokens = app.db.one("SELECT count(*) AS n FROM auth_tokens")["n"]
    fid = await up(client, tok, data)
    r = await w.req("data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True}, timeout=30)
    res = r["result"]
    assert res["backup"]["backup_id"].startswith("bak_") and res["epoch"] != epoch0 and res["counts"]["messages"] == 1
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'") and not app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_new'")
    assert app.db.one("SELECT title FROM goals WHERE goal_id='gol_1'")["title"] == "学吉他"
    assert "小明" in app.ws.read("USER.md") and not app.ws.path("memory/later.md").exists()
    assert app.ws.path("connectors/imap_mail/connector.yaml").exists()  # 连接器不动
    assert app.db.one("SELECT count(*) AS n FROM auth_tokens")["n"] == tokens  # 登录不动
    assert not app.uploads.get(fid)  # 上传的导入包不留
    # 搜索索引重建：导入回来的消息能搜到
    s = await w.req("search", {"query": "团子"})
    assert "团子" in json.dumps(s["result"], ensure_ascii=False)
    # 备份里是导入前的状态（有 msg_new）
    bak = app.cfg.data_dir / "backups" / f"{res['backup']['backup_id']}.zip"
    with zipfile.ZipFile(bak) as z:
        assert "别人" in z.read("workspace/USER.md").decode()


async def test_reset_needs_exact_name_and_backs_up_first(client, app, monkeypatch):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    name = (await w.req("data.reset_info", {}))["result"]["name"]
    assert name == dc.agent_name(app) and name
    for wrong in ("", name.lower() + "x", " " + name):
        assert (await w.req("data.reset", {"verify": {"device": True}, "confirm_name": wrong}))["error"]["code"] == "confirm_mismatch"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    seen = {}

    def boom(a, **_):
        seen["backups"] = sorted((app.cfg.data_dir / "backups").glob("bak_*.zip"))
        raise RuntimeError("wipe failed")

    real = dc.wipe
    monkeypatch.setattr(dc, "wipe", boom)
    assert "error" in await w.req("data.reset", {"verify": {"device": True}, "confirm_name": name})
    assert len(seen["backups"]) == 1
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 没删
    monkeypatch.setattr(dc, "wipe", real)


async def req_while_busy(w, method, params):
    """数据操作的请求：服务端还拿着数据锁（备份、清数据、重建版本库都在做）就一直等，不按真实时钟判超时；
    锁放开以后才给普通请求的 5 s 等回包。负载高时整套重置可以要好几秒，固定 5 s 会误报。"""
    w.n += 1
    rid = f"r{w.n}"
    await w.send({"type": "req", "id": rid, "method": method, "params": params})
    drained = False  # 锁放开的那一刻回包可能还在路上（5 s 的等待刚好在锁放开前到点）：锁已放开后再给一个完整的等待，这一轮还没有才算真的没回
    while True:
        try:
            return await w.until(lambda f: f.get("type") == "res" and f.get("id") == rid, 5.0)
        except (TimeoutError, AssertionError):
            if not dc._lock.locked():
                if drained:
                    raise
                drained = True


async def test_reset_wipes_user_data_keeps_login_connectors(client, app):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    dc.make_export(app)
    (app.cfg.data_dir / "work" / "out").mkdir(parents=True)
    (app.cfg.data_dir / "work" / "out" / "proc_x.log").write_text("命令输出里的私人内容")
    epoch0 = app.epoch
    tokens = app.db.one("SELECT count(*) AS n FROM auth_tokens")["n"]
    r = (await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}))["result"]
    assert r["backup"]["backup_id"].startswith("bak_") and r["epoch"] != epoch0
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    # 系统预设目标（source='system'，如「持续完善用户画像」）不是用户的数据：调度器的下一拍会按全新安装的样子重新建它，不算没清干净
    assert not (left := app.db.all("SELECT goal_id, title, source FROM goals WHERE source!='system'")), left
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id='main'")  # 主会话重建
    assert "小明" not in app.ws.read("USER.md") and app.ws.path("USER.md").exists()  # 回到默认模板
    assert not app.ws.path("memory/2026-10-30.md").exists()
    assert app.ws.path("connectors/imap_mail/connector.yaml").exists()
    assert app.ws.log(50) and all("小明" not in x for x in app.ws.log(50))  # 版本库重建，旧版本不留
    assert "小明" not in app.ws._git("log", "-p", "--all").stdout
    assert app.db.one("SELECT count(*) AS n FROM auth_tokens")["n"] == tokens  # 登录不动（口令已删，不再有「配没配口令」这一问）
    assert not list((app.cfg.data_dir / "exports").glob("*.zip"))  # 旧导出包也删
    assert not list((app.cfg.data_dir / "work").rglob("*.log"))  # 后台命令的输出文件也清
    bak = app.cfg.data_dir / "backups" / f"{r['backup']['backup_id']}.zip"
    with zipfile.ZipFile(bak) as z:  # 自动备份留着，里面是重置前的数据
        assert "小明" in z.read("workspace/USER.md").decode()
    # 备份保留最近 5 份
    for _ in range(6):
        dc.make_backup(app, "test")
    assert len(list((app.cfg.data_dir / "backups").glob("bak_*.zip"))) == dc.BACKUPS_KEPT


async def test_reset_rebuild_does_not_block_other_connections(client, app, monkeypatch):  # noqa: F811
    """重置时重建工作区版本库（git 子进程）不能卡住事件循环：卡在重建中间时，另一条连接照样收到回包。
    用线程事件把重建停住，不靠计时；重建如果在事件循环线程里跑，这里会直接死等，所以先断言不在主线程。"""
    import asyncio
    import threading

    seed(app)
    tok, w = await rpc(client, app)
    other, _ = await connect(client, tok, node_id="other")
    entered, release = threading.Event(), threading.Event()
    real = dc._rebuild_ws

    def held(a, msg):
        assert threading.current_thread() is not threading.main_thread(), "工作区重建在事件循环线程里跑"
        entered.set()
        release.wait()
        return real(a, msg)
    monkeypatch.setattr(dc, "_rebuild_ws", held)
    reset = asyncio.ensure_future(req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}))
    await asyncio.to_thread(entered.wait)
    assert (await other.req("sessions.list"))["ok"]  # 重建停在半路，别的连接照常
    release.set()
    assert (await reset)["ok"]


async def test_report_saved_on_core(client, app, secret):  # noqa: F811
    tok, w = await rpc(client, app)
    assert (await w.req("reports.create", {"description": "  "}))["error"]["code"] == "bad_request"
    assert (await w.req("reports.create", {"description": "x", "file_ids": ["upl_nope"]}))["error"]["code"] == "not_found"
    r = await upload(client, tok, ("截图.png", b"\x89PNG....", "image/png"))
    fid = (await r.json())["files"][0]["file_id"]
    import logging

    logging.getLogger("pam.test").warning("出错了 token=%s", SECRET)
    res = (await w.req("reports.create", {"description": "发送按钮没反应", "file_ids": [fid], "include_logs": True,
                                          "client": {"platform": "web", "app_version": "0.1.0", "token": "nope"}}))["result"]
    assert res["report_id"].startswith("rep_") and res["saved_to"] == f"reports/{res['report_id']}"
    d = app.cfg.data_dir / res["saved_to"]
    rep = json.loads((d / "report.json").read_text())
    assert rep["description"] == "发送按钮没反应" and rep["include_logs"] and rep["client"] == {"platform": "web", "app_version": "0.1.0"}
    assert (d / rep["attachments"][0]["file"]).read_bytes() == b"\x89PNG...."
    logs = (d / "logs.txt").read_text()
    assert "出错了" in logs and SECRET not in logs
    res2 = (await w.req("reports.create", {"description": "没勾日志"}))["result"]
    assert not (app.cfg.data_dir / res2["saved_to"] / "logs.txt").exists()


# ---- D8：问题报告上传（阿里云 FC 换 60 s 预签名 → OSS PUT）+ D11 / 契约 3：空白新库（is_empty） ----
@pytest.fixture
def presign(app, monkeypatch):
    """配上上传入口，并把出站 HTTP 换成本地记录：真发的仍是 ship_report 的调用方，用例只看元信息与包里的字节。"""
    from pam.conf import familiar_env

    familiar_env.update(app.cfg.data_dir, {"PAM_REPORT_UPLOAD_URL": "https://fc.example/report-intake/"})
    box: dict = {"calls": [], "fail": None}

    def fake(a, meta, zpath):
        box["calls"].append({"meta": meta, "zip": zpath.read_bytes()})
        if box["fail"]:
            raise dc.ReportUploadError(box["fail"])
        return {"object_key": f"reports/2026/12/16/{meta['report_id']}.zip", "size_bytes": meta["size_bytes"]}

    monkeypatch.setattr(dc, "ship_report", fake)
    return box


async def test_report_zip_masked_then_uploaded_and_retry(client, app, secret, presign):  # noqa: F811
    tok, w = await rpc(client, app)
    assert (await w.req("reports.config", {}))["result"] == {"upload_configured": True}
    r = await upload(client, tok, ("截图.png", b"\x89PNG\x00\xff" + secret.encode(), "image/png"))
    fid = (await r.json())["files"][0]["file_id"]
    res = (await w.req("reports.create", {"description": f"发送按钮没反应 key={secret}", "file_ids": [fid],
                                          "client": {"platform": "web"}}, timeout=30))["result"]
    assert res["upload_configured"] is True and res["upload_status"] == "uploaded" and res["error"] is None
    d = app.cfg.data_dir / res["saved_to"]
    assert (d / "report.json").is_file() and (d / "report.zip").is_file()  # 本地留档：目录 + 脱敏包
    assert secret in json.loads((d / "report.json").read_text())["description"]  # 留档是他自己那份，不遮
    call = presign["calls"][-1]
    assert call["meta"]["report_id"] == res["report_id"] and call["meta"]["platform"] == "web" and call["meta"]["app_version"]
    assert call["meta"]["sha256"] == hashlib.sha256(call["zip"]).hexdigest() and call["meta"]["size_bytes"] == len(call["zip"])
    assert call["meta"]["size_bytes"] <= dc.REPORT_MAX_BYTES
    with zipfile.ZipFile(io.BytesIO(call["zip"])) as z:  # 包里每一份都过 mask_text：密钥不出门
        names = z.namelist()
        assert "report.json" in names and any(x.startswith("attachments/") for x in names)
        assert secret.encode() not in b"".join(z.read(x) for x in names)
        assert b"\x89PNG" in z.read([x for x in names if x.startswith("attachments/")][0])  # 截图字节没被遮坏
    assert json.loads((d / "report.json").read_text())["upload"]["upload_status"] == "uploaded"
    # 上传失败只回状态：留档还在，错误里不留密钥；再点一次重试就成功（W07 / A05 的「重试上传」）
    presign["fail"] = f"网关 502 token={secret}"
    retry = (await w.req("reports.upload", {"report_id": res["report_id"]}, timeout=30))["result"]
    assert retry["upload_status"] == "failed" and "502" in retry["error"] and secret not in retry["error"]
    assert (d / "report.zip").is_file() and json.loads((d / "report.json").read_text())["upload"]["upload_status"] == "failed"
    presign["fail"] = None
    assert (await w.req("reports.upload", {"report_id": res["report_id"]}, timeout=30))["result"]["upload_status"] == "uploaded"
    assert (await w.req("reports.upload", {"report_id": "rep_000000000000"}))["error"]["code"] == "not_found"
    assert (await w.req("reports.upload", {}))["error"]["code"] == "bad_request"  # 参数契约：report_id 必填


async def test_report_upload_not_configured_stays_local(client, app):  # noqa: F811
    tok, w = await rpc(client, app)
    assert dc.report_upload_url(app) == "" and (await w.req("reports.config", {}))["result"] == {"upload_configured": False}
    res = (await w.req("reports.create", {"description": "没配上传入口"}, timeout=30))["result"]
    # 没配入口：upload_status 与「端上不勾」同为 skipped（三值闭集），靠 upload_configured 分清是哪种
    assert res["upload_configured"] is False and res["upload_status"] == "skipped" and res["error"] is None
    d = app.cfg.data_dir / res["saved_to"]
    assert (d / "report.json").is_file() and (d / "report.zip").is_file()
    assert "upload" not in json.loads((d / "report.json").read_text())  # 没配就没什么可记的
    skipped = (await w.req("reports.create", {"description": "库我不勾", "upload": False}, timeout=30))["result"]
    assert skipped["upload_status"] == "skipped" and skipped["upload_configured"] is False
    assert (app.cfg.data_dir / skipped["saved_to"] / "report.zip").is_file()
    again = (await w.req("reports.upload", {"report_id": res["report_id"]}))["result"]
    assert again["upload_configured"] is False and again["upload_status"] == "skipped" and again["error"] is None


async def test_report_upload_real_wire_flow_against_local_gateway(client, app, secret):  # noqa: F811
    """真发一次，不打桩：POST <FC>/presign 换 upload_url，再 PUT 上去。验线上那套请求形状（本地假网关，不出网）。"""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from pam.conf import familiar_env

    seen: dict = {"presign": None, "put": None}

    async def presign(req):
        seen["presign"] = await req.json()
        name = seen["presign"]["report_id"]
        return web.json_response({"upload_url": f"http://{srv.host}:{srv.port}/oss/{name}.zip", "expires_in": 60,
                                  "object_key": f"reports/2026/12/16/{name}.zip"})

    async def put(req):
        seen["put"] = {"body": await req.read(), "type": req.headers.get("Content-Type")}
        return web.Response(status=200)

    wa = web.Application()
    wa.router.add_post("/report-intake/presign", presign)
    wa.router.add_put("/oss/{name}", put)
    srv = TestServer(wa)
    await srv.start_server()
    try:
        familiar_env.update(app.cfg.data_dir, {"PAM_REPORT_UPLOAD_URL": f"http://{srv.host}:{srv.port}/report-intake/"})
        tok, w = await rpc(client, app)
        res = (await w.req("reports.create", {"description": f"真发一次 {secret}", "include_logs": True}, timeout=60))["result"]
        assert res["upload_status"] == "uploaded" and res["error"] is None
        meta = seen["presign"]
        assert meta["report_id"] == res["report_id"] and meta["platform"] == "core"  # 端上没带 client 就记 core
        assert len(meta["sha256"]) == 64 and 0 < meta["size_bytes"] == len(seen["put"]["body"])
        assert seen["put"]["type"] == "application/zip"
        assert secret.encode() not in seen["put"]["body"]  # 传上去的是脱敏包
    finally:
        await srv.close()


async def test_report_zip_cap_drops_attachments(client, app, monkeypatch):  # noqa: F811
    tok, w = await rpc(client, app)
    r = await upload(client, tok, ("大日志.txt", b"x" * 20000, "text/plain"))
    fid = (await r.json())["files"][0]["file_id"]
    monkeypatch.setattr(dc, "REPORT_MAX_BYTES", 4096)  # 不用真造 20 MB：预算算法对任何上限都一样
    res = (await w.req("reports.create", {"description": "带一份很大的日志", "file_ids": [fid], "upload": False}, timeout=30))["result"]
    z_path = app.cfg.data_dir / res["saved_to"] / "report.zip"
    assert z_path.stat().st_size <= 4096
    with zipfile.ZipFile(z_path) as z:
        assert not any(x.startswith("attachments/") for x in z.namelist())
        body = json.loads(z.read("report.json"))
        assert body["attachments_dropped"] == ["大日志.txt"] and body["redacted"] is True


async def test_feedback_tool_keeps_report_local_only(app, monkeypatch):
    """助理自己存的报告（feedback.send）没有界面上的上传勾选：一律 upload=False，只落本地。"""
    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.tools import feedback as fb

    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_fb','main','user','发图片没反应',1)")
    ctx = ToolContext(session_id="main", audience="chat", origin="chat", turn_id="tn_fb", allow=ALLOW_ALL, turn={"input_id": "msg_fb"})
    seen: dict = {}

    def fake(a, p):
        seen.update(p)
        return {"report_id": "rep_000000000000", "created_at": 0, "saved_to": "reports/rep_000000000000",
                "upload_configured": True, "upload_status": "skipped", "error": None}

    monkeypatch.setattr(dc, "create_report", fake)
    out = await fb._feedback_send(app, ctx, {"text": "发图片没反应"})
    assert seen["upload"] is False and out["sent"] is False and out["upload_status"] == "skipped"


async def test_blank_core_is_empty_and_import_skips_destructive_verify(client, app):  # noqa: F811
    from pam.entry.status_rpc import prime_relay

    prime_relay(app, True)  # 不去探真的模型 provider
    tok, w = await rpc(client, app)
    prime_relay(app, True)
    assert dc.is_empty(app) is True and (await w.req("core.status", {}))["result"]["is_empty"] is True
    # 空白新库只免「导入」这一步：重置照样要验证，导入也照样要 confirm: true
    assert (await w.req("data.reset", {"confirm_name": dc.agent_name(app)}))["error"]["code"] == "verify_required"
    data = (app.cfg.data_dir / "exports" / f"{dc.make_export(app)['export_id']}.zip").read_bytes()
    fid = await up(client, tok, data)
    assert (await w.req("data.import", {"file_id": fid}))["error"]["code"] == "bad_request"
    assert (await req_while_busy(w, "data.import", {"file_id": fid, "confirm": True}))["ok"]  # 没带 verify：空白新库免这一步
    with app.db.write() as c:  # 库里有他的消息了：免校验到此为止
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_1','main','user','你好',1)")
    assert dc.is_empty(app) is False and (await w.req("core.status", {}))["result"]["is_empty"] is False
    fid2 = await up(client, tok, data)
    assert (await w.req("data.import", {"file_id": fid2, "confirm": True}))["error"]["code"] == "verify_required"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_1'")  # 一点数据都没动


async def test_is_empty_counts_memory_claims_and_non_empty_cannot_bypass(client, app):  # noqa: F811
    from pam.entry.status_rpc import prime_relay

    prime_relay(app, True)
    tok, w = await rpc(client, app)
    assert dc.is_empty(app) is True
    with app.db.write() as c:  # 只记下了事、一条也没聊：不算空白新库
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('clm_1','fact','他养了一只橘猫','kept',1)")
    assert dc.is_empty(app) is False and (await w.req("core.status", {}))["result"]["is_empty"] is False
    fid = await up(client, tok, (app.cfg.data_dir / "exports" / f"{dc.make_export(app)['export_id']}.zip").read_bytes())
    assert (await w.req("data.import", {"file_id": fid, "confirm": True}))["error"]["code"] == "verify_required"


def test_ws_files_without_workspace_dir(tmp_path):
    assert list(dc._ws_files(tmp_path / "missing")) == []


# ---- 自动备份列表：data.backups.list / delete、GET /v1/exports/bak_*（原 test_data_imports.py；别家 AI 记忆搬家的用例在 test_ingest_imports.py）----
async def test_backups_list_download_delete(client, app):  # noqa: F811
    tok, w = await rpc(client, app)
    assert (await w.req("data.backups.list", {}))["result"]["backups"] == []
    b = dc.make_backup(app, "reset")
    lst = (await w.req("data.backups.list", {}))["result"]["backups"]
    assert [x["backup_id"] for x in lst] == [b["backup_id"]] and lst[0]["reason"] == "reset" and lst[0]["url"] == f"/v1/exports/{b['backup_id']}"
    assert (await client.get(lst[0]["url"])).status == 401
    g = await client.get(lst[0]["url"], headers={"Authorization": f"Bearer {tok}"})  # 旧端直接 GET：现做全面遮过密钥的副本，不是备份原件
    body = await g.read()
    copy = (await w.req("data.backups.download", {"backup_id": b["backup_id"]}))["result"]  # 列表 size 是备份原件的；下载副本的大小以这里为准
    assert g.status == 200 and g.headers["Content-Type"] == "application/zip" and copy["url"] == lst[0]["url"] and len(body) == copy["size"]
    assert (await w.req("data.backups.delete", {"backup_id": "exp_000000000000"}))["error"]["code"] == "not_found"
    assert (await w.req("data.backups.delete", {"backup_id": b["backup_id"]}))["result"]["backup_id"] == b["backup_id"]
    assert (await w.req("data.backups.list", {}))["result"]["backups"] == []
    assert (await client.get(lst[0]["url"], headers={"Authorization": f"Bearer {tok}"})).status == 404


# ---- 长非 DB 任务走自己的登记线程，不占 db_write / 不饿死调度心跳（swarm-relief） ----
async def test_two_long_report_uploads_use_data_controls_and_do_not_starve_heartbeat(app, monkeypatch):
    """两路真实 reports.upload（ship_report 阻塞）同时进行时：占 data_controls 名额、不占 db_write；
    调度心跳与普通控制面写能在短时限内完成；取消只等真实线程 settle（副作用做完），不提前还票。"""
    import asyncio
    import threading
    import time

    from pam.store.db import write_off_loop
    from pam.tasking.tasks import Scheduler

    rids = [dc.create_report(app, {"description": f"长上传 {i}", "upload": False})["report_id"] for i in range(2)]
    monkeypatch.setattr(dc, "report_upload_url", lambda _app: "http://127.0.0.1:9")
    entered, release, lock, count = threading.Event(), threading.Event(), threading.Lock(), [0]

    def blocking_ship_report(_app, meta, _zpath):
        with lock:
            count[0] += 1
            if count[0] >= 2:
                entered.set()
        assert release.wait(10)
        return {"object_key": "reports/synthetic.zip", "size_bytes": meta.get("size_bytes", 0)}

    monkeypatch.setattr(dc, "ship_report", blocking_ship_report)
    routes = {r.name: r.fn for r in dc.routes(app)}
    t1 = asyncio.create_task(routes["reports.upload"]({"report_id": rids[0]}, None))
    t2 = asyncio.create_task(routes["reports.upload"]({"report_id": rids[1]}, None))
    try:
        for _ in range(300):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set(), "两路上传没有都进入 ship_report"
        quota = app.job_manager.resources
        assert quota.usage("data_controls").occupied == 2
        assert quota.usage("db_write").occupied == 0
        rows = [r for r in app.job_manager.bg.status()["threads"] if r["name"] == "reports.upload"]
        assert sorted((r["thread_kind"], r["state"]) for r in rows) == [("data_controls", "running")] * 2, rows

        sched = Scheduler(app, app.db, app.cfg)

        async def _noop_tick(*_a, **_kw):
            return 0

        monkeypatch.setattr(sched, "tick", _noop_tick)
        t0 = time.monotonic()
        await asyncio.wait_for(sched.beat_once(), 1.0)
        assert time.monotonic() - t0 < 0.5, "两路上传占着名额时调度心跳被饿住"
        await asyncio.wait_for(write_off_loop(app.db.kv_set, "control.probe", "ok"), 1.0)

        t1.cancel()
        await asyncio.sleep(0.05)
        assert not t1.done(), "有副作用的上传线程应按 settle 契约结算后才返回取消"
        assert quota.usage("db_write").occupied == 0
        assert quota.usage("data_controls").occupied == 2
    finally:
        release.set()
    results = await asyncio.gather(t1, t2, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError) and results[1]["upload_status"] == "uploaded"
    for rid in rids:
        saved = json.loads((app.cfg.data_dir / "reports" / rid / "report.json").read_text(encoding="utf-8"))
        assert saved["upload"]["upload_status"] == "uploaded"
    assert quota.usage("data_controls").occupied == 0 and quota.usage("db_write").occupied == 0
