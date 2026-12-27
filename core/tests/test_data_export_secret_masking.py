# 备份、恢复、重置第二批第 5 块（one-core-p2 第 3 块）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   T-285 导出前所有文本（库里的、工作区和原始仓的文件、日记）过一遍密钥规则：粘贴的 key、私钥、credentials.json 里的密钥不进包。
import io
import json
import sqlite3
import time
import zipfile

import pytest

import pam.datalife.data_controls as dc

pytestmark = pytest.mark.cfg(modules={"data_controls": True})

PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n-----END OPENSSH PRIVATE KEY-----"
PASTED = "sk-proj-Abcdefghij0123456789xyz"
CLIENT = "GOCSPX-q1w2e3r4t5y6u7i8o9"


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


def export(app, tmp_path) -> zipfile.ZipFile:
    out = tmp_path / "exp.zip"
    dc.build_archive(app, out)
    return zipfile.ZipFile(out)


def test_export_masks_pasted_keys_private_keys_and_json_secrets(app, tmp_path):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1','main','user',?,1)",
                  (f"帮我看看这个 {PASTED} 能不能用",))
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m2','main','user',?,2)", (PEM,))
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m3','main','user','今天学了吉他',3)")
    app.ws.write("notes/id_rsa", PEM + "\n")
    app.ws.write("notes/credentials.json", json.dumps({"installed": {"client_id": "123.apps", "client_secret": CLIENT, "key": "modules.order"}}))
    app.ws.write("notes/吉他.md", "C 和弦\n")
    (app.ws.root / "notes" / "pic.bin").write_bytes(b"\x89PNG\0" + PASTED.encode())
    z = export(app, tmp_path)
    raw = b"".join(z.read(n) for n in z.namelist() if not n.endswith("pic.bin"))
    for s in (PASTED, CLIENT, "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ"):
        assert s.encode() not in raw
    db = tmp_path / "p.db"
    db.write_bytes(z.read("pam.db"))
    c = sqlite3.connect(db)
    assert c.execute("SELECT content FROM messages WHERE message_id='m3'").fetchone()[0] == "今天学了吉他"
    assert "帮我看看这个" in c.execute("SELECT content FROM messages WHERE message_id='m1'").fetchone()[0]
    c.close()
    cred = json.loads(z.read("workspace/notes/credentials.json"))["installed"]
    assert cred["client_id"] == "123.apps" and cred["key"] == "modules.order" and cred["client_secret"] != CLIENT
    assert z.read("workspace/notes/吉他.md").decode() == "C 和弦\n"
    assert z.read("workspace/notes/pic.bin") == b"\x89PNG\0" + PASTED.encode()  # 不是文本的原样带


def test_json_secret_regex_linear_on_unmatched_text(app):
    """导出 _Scrub 的 JSON 密钥正则在长无匹配串上不能指数回溯（曾锁死 Core 事件循环）。"""
    scrub = dc._Scrub(app)
    texts = ('"' + "a" * 500, '{"payload": "' + "a" * 5000 + '"}', '{"' + "a" * 5000 + '": "value"}')
    for text in texts:
        t0 = time.monotonic()
        assert scrub(text) == text
        assert time.monotonic() - t0 < 0.2


def test_json_secret_fields_masked_without_breaking_structure(app):
    """常见 JSON 密钥字段脱敏后仍保留引号与 JSON 结构；裸 key 不误伤。"""
    scrub = dc._Scrub(app)
    fields = {"api_key": "ak_1234567890", "access-token": "tok_1234567890",
              "client.secret": "sec_1234567890", "db_pwd": "pwd_1234567890",
              "secret": "bare_1234567890", "pwd": "barepwd123456"}
    text = json.dumps({**fields, "key": "plain-value"})
    out = scrub(text)
    data = json.loads(out)
    assert set(data) == set(fields) | {"key"}
    assert data["key"] == "plain-value"
    for k, v in fields.items():
        assert data[k] != v and v not in out


def test_backup_keeps_pasted_text_for_rollback(app):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1','main','user',?,1)", (f"key 是 {PASTED}",))
    b = dc.make_backup(app, "test")
    with zipfile.ZipFile(app.cfg.data_dir / "backups" / f"{b['backup_id']}.zip") as z:
        assert PASTED.encode() in z.read("pam.db")


def test_stream_scrub_keeps_private_key_blocks_whole(app):
    scrub = dc._Scrub(app)
    text = ("普通的一行\n" * 50) + PEM + "\n" + (f"token={PASTED}\n" * 3) + "结尾没有换行"
    out = io.BytesIO()
    dc._stream_scrub(io.BytesIO(text.encode()), out, scrub, chunk=37)  # 小块读，私钥块必然跨块
    got = out.getvalue().decode()
    assert "PRIVATE KEY" not in got and PASTED not in got
    assert got.startswith("普通的一行\n") and got.endswith("结尾没有换行") and got.count("普通的一行") == 50
    blob = b"\0\1\2" + PASTED.encode()
    out = io.BytesIO()
    dc._stream_scrub(io.BytesIO(blob), out, scrub, chunk=2)
    assert out.getvalue() == blob


def test_export_scrubs_large_text_files_and_diary(app, tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "TEXT_MAX", 64)
    app.ws.write("big.log", ("x" * 30 + "\n") * 20 + f"api_key={PASTED}\n")
    diary = app.cfg.data_dir / "diary.db"
    d = sqlite3.connect(diary)
    d.execute("CREATE TABLE IF NOT EXISTS t(body TEXT)")
    d.execute("INSERT INTO t VALUES(?)", (f"bearer {PASTED}",))
    d.commit(), d.close()
    z = export(app, tmp_path)
    assert PASTED.encode() not in z.read("workspace/big.log") and z.read("workspace/big.log").startswith(b"x" * 30)
    assert PASTED.encode() not in z.read("diary.db")
    d = sqlite3.connect(diary)
    assert PASTED in d.execute("SELECT body FROM t").fetchone()[0]  # 本机原件不动
    d.close()


# ---------- T-290 重置：自动备份 30 天后过期或一起删，学到的技能一起清 ----------

from test_data_controls import req_while_busy, rpc  # noqa: E402
from test_gateway import client, connect, login  # noqa: E402,F401  （client 是夹具）


def learn(app, name="tidy-notes"):
    app.skills.publish({"name": name, "title": "整理笔记", "description": "学到的"}, "# 整理笔记\n", None, None, "run_1")
    mine = app.skills.root / "my-own"
    mine.mkdir(parents=True, exist_ok=True)
    (mine / "skill.yaml").write_text("name: my-own\n")
    (mine / "SKILL.md").write_text("# 我写的\n")


async def test_reset_expires_backups_and_drops_learned_skills(client, app):  # noqa: F811
    learn(app)
    old = dc.make_backup(app, "test")
    tok, w = await rpc(client, app)
    r = (await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}))["result"]
    assert r["backup"]["backup_id"]
    names = {s["dir"]: s for s in app.skills.list(include_retired=True)}
    assert "tidy-notes" not in names and "my-own" in names  # 学到的删掉，自己写的 / 装的留着
    assert not (app.cfg.data_dir / dc.TRASH).exists()
    bl = {b["backup_id"]: b for b in dc.list_backups(app)}
    assert set(bl) == {old["backup_id"], r["backup"]["backup_id"]}
    t30 = (dc.now() + dc.BACKUP_TTL_S) * 1000
    assert all(abs(b["expires_at"] - t30) < 60_000 for b in bl.values())
    # 过期的自动删：列表只过滤，新备份、Core 启动才清
    meta = app.cfg.data_dir / "backups" / f"{old['backup_id']}.json"
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "expires_at": 1}))
    assert old["backup_id"] not in {b["backup_id"] for b in dc.list_backups(app)}
    dc.prune_backups(app)
    assert not (app.cfg.data_dir / "backups" / f"{old['backup_id']}.zip").exists()


async def test_reset_can_delete_all_backups(client, app):  # noqa: F811
    dc.make_backup(app, "test")
    tok, w = await rpc(client, app)
    r = (await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app), "delete_backups": True}))["result"]
    assert r["backup"] is None and dc.list_backups(app) == []
    assert not list((app.cfg.data_dir / "backups").glob("bak_*"))


async def test_reset_rollback_brings_learned_skills_back(client, app, monkeypatch):  # noqa: F811
    learn(app)
    tok, w = await rpc(client, app)
    real = dc._clear_logs

    def boom(a):
        real(a)
        raise RuntimeError("wipe failed")

    monkeypatch.setattr(dc, "_clear_logs", boom)
    res = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert res["error"]["code"] == "rolled_back"
    assert "tidy-notes" in {s["dir"] for s in app.skills.list(include_retired=True)}
    assert all("expires_at" not in b for b in dc.list_backups(app))  # 没重置成功：备份不标过期


# ---------- T-295 重置：已连着的来源「从头再读 / 只读以后的」 ----------

def sources(app):
    t = dc.now()
    with app.db.write() as c:
        c.execute("INSERT INTO ingest_sources(source,platform,origin,cursor,items_count,created_at,updated_at) VALUES('android.sms','android','device','c-42',7,?,?)", (t, t))
        c.execute("INSERT INTO ingest_sources(source,platform,origin,cursor,items_count,created_at,updated_at) VALUES('import.chatgpt.1','import','import','x',3,?,?)", (t, t))
    app.db.kv_set("device_data.seq:phone1:sms", json.dumps({"queue": "q1", "seq": 99}))


async def test_reset_keep_sources_keeps_read_progress(client, app):  # noqa: F811
    sources(app)
    tok, w = await rpc(client, app)
    info = (await w.req("data.reset_info", {}))["result"]
    assert info["sources"] == 1  # 导入批次不算已连着的来源
    assert (await w.req("data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app), "sources": "bogus"}))["error"]["code"] == "bad_request"
    await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app), "sources": "keep"})
    rows = app.db.all("SELECT source, cursor, items_count FROM ingest_sources")
    assert [(r["source"], r["cursor"], r["items_count"]) for r in rows] == [("android.sms", "c-42", 0)]
    assert json.loads(app.db.kv_get("device_data.seq:phone1:sms"))["seq"] == 99


async def test_reset_reread_clears_read_progress(client, app):  # noqa: F811
    sources(app)
    tok, w = await rpc(client, app)
    await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert not app.db.all("SELECT * FROM ingest_sources")
    assert app.db.kv_get("device_data.seq:phone1:sms") is None


# ---------- T-289 恢复 / 重置前验证身份；内部登录不能导出、下载备份、恢复、重置 ----------

async def test_reset_and_restore_need_verification(client, app):  # noqa: F811
    tok, w = await rpc(client, app)  # macOS 壳的连接
    name = dc.agent_name(app)
    assert (await w.req("data.reset", {"confirm_name": name}))["error"]["code"] == "verify_required"
    b = dc.make_backup(app, "test")
    assert (await w.req("data.backups.restore", {"backup_id": b["backup_id"], "confirm": True}))["error"]["code"] == "verify_required"
    assert (await w.req("data.reset_info", {}))["result"]["verify"] == "confirm"  # 口令这一层删掉了：只剩 confirm
    # 网页：系统验证不算（只认 Mac / Android 壳），口令那条路也已经删掉——网页只能走 data.confirm.*
    wtok = (await login(client, app, node_id="web1", platform="web"))["access_token"]
    ww, _ = await connect(client, wtok, node_id="web1")
    assert (await ww.req("data.reset", {"confirm_name": name, "verify": {"device": True}}))["error"]["code"] == "verify_required"
    assert (await ww.req("data.reset", {"confirm_name": name, "verify": {"passphrase": "whatever"}}))["error"]["code"] == "verify_required"
    r = await req_while_busy(w, "data.reset", {"confirm_name": name, "verify": {"device": True}})
    assert r["result"]["epoch"]


async def test_internal_login_cannot_export_download_restore_or_reset(client, app):  # noqa: F811
    tok, w = await rpc(client, app)
    exp = (await w.req("data.export", {}))["result"]
    b = dc.make_backup(app, "test")
    itok = app.auth._issue("vnc-viewer", "web", "VNC", internal=True)["access_token"]
    iw, _ = await connect(client, itok, node_id="vnc-viewer")
    assert (await iw.req("data.export", {}))["error"]["code"] == "forbidden"
    assert (await iw.req("data.reset", {"confirm_name": dc.agent_name(app), "verify": {"device": True}}))["error"]["code"] == "forbidden"
    assert (await iw.req("data.backups.restore", {"backup_id": b["backup_id"], "confirm": True, "verify": {"device": True}}))["error"]["code"] == "forbidden"
    for url in (exp["url"], f"/v1/exports/{b['backup_id']}"):
        assert (await client.get(url, headers={"Authorization": f"Bearer {itok}"})).status == 403
        assert (await client.get(url, headers={"Authorization": f"Bearer {tok}"})).status == 200  # 本人的设备点了就下


async def test_reset_info_is_always_confirm_and_reset_still_needs_confirm(client, app):  # noqa: F811
    tok, w = await rpc(client, app)
    assert (await w.req("data.reset_info", {}))["result"]["verify"] == "confirm"  # 网页走 data.confirm.*（test_data_backup_masking_confirm.py）
    assert (await w.req("data.reset", {"confirm_name": dc.agent_name(app)}))["error"]["code"] == "verify_required"


async def test_data_ops_report_disk_full(client, app, monkeypatch):  # noqa: F811
    from collections import namedtuple

    tok, w = await rpc(client, app)
    du = namedtuple("du", "total used free")
    monkeypatch.setattr(dc.shutil, "disk_usage", lambda _: du(10, 10, 1024))
    e = (await w.req("data.export", {}))["error"]
    assert e["code"] == "disk_full" and "只剩" in e["message"]
    e = (await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}))["error"]
    assert e["code"] == "disk_full"
    assert not app.freeze.on() and not (app.cfg.data_dir / dc.MARK).exists()


def test_backup_zip_and_dir_are_private(app):
    """C16-18：备份 zip 里留着粘贴过的密钥原文（回退要用），所以文件只给本用户读，所在目录也不开放给同机其他用户。"""
    import os
    import stat

    app.session_store.main_session_id()
    b = dc.make_backup(app, "test")
    z = app.cfg.data_dir / "backups" / f"{b['backup_id']}.zip"
    assert stat.S_IMODE(os.stat(z).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(z.parent).st_mode) & 0o077 == 0


def test_json_secret_regex_no_redos_on_sha256_meta():
    """messages.meta stores 64-char SHA-256 hex digests alongside keys containing 'token'/'key':
    _JSON_SECRET must run in linear O(N) time (< 0.1s) while masking real JSON secrets."""
    import time
    from pam.datalife import data_controls as dc

    meta_blob = (
        '{"system_prefix_sha256": "716bc573935607bd7bb00490fd8fe2267f34a4634363569f281434d20e01d5f2", '
        '"other_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", '
        '"key": "not_a_secret_value_1234", '
        '"client_secret": "real_secret_value_9999", '
        '"api_key": "apikey_real_value_8888", '
        '"my-access.token": "tok_real_value_7777"}'
    )
    t0 = time.monotonic()
    out = dc._JSON_SECRET.sub(
        lambda m: m.group(0) if m.group(3).startswith("SECRET_") else m.group(1) + m.group(2) + "[MASK]" + m.group(4),
        meta_blob,
    )
    dt = time.monotonic() - t0
    assert dt < 0.1, f"_JSON_SECRET took {dt:.3f}s (possible ReDoS)"
    assert "716bc573935607bd7bb00490fd8fe2267f34a4634363569f281434d20e01d5f2" in out
    assert '"key": "not_a_secret_value_1234"' in out
    assert "real_secret_value_9999" not in out
    assert "apikey_real_value_8888" not in out
    assert "tok_real_value_7777" not in out
