# 重置和恢复的保留清单（one-core-p2 T-286）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   本机设置（功能开关、读图选择、共享算力中继）重置不删、恢复照包里换；隐私名单（不再记的话题、已忘人名单）重置不删、恢复取并集；
#   混合模式令牌不导出、恢复不覆盖；共享算力的分享重置不删，恢复时这台已有就留这台的，没有才按 shares 搬或不搬（DEC-103）；
#   这台自己的备份不问照常恢复；搬来的分享身份装成分享方身份，接收方身份（keys/share_ed25519.key，「我的共享 ID」）不动；恢复后分享表整张发给中继。
import sqlite3
import zipfile

import pytest

import pam.datalife.data_controls as dc
from pam.compute_share.link import host_key_file
from test_data_controls import req_while_busy, rpc, up
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


def hybrid(app, h="h1"):
    with app.db.write() as c:
        c.execute("CREATE TABLE IF NOT EXISTS hybrid_tokens (token_hash TEXT PRIMARY KEY,node_id TEXT NOT NULL,noise_pub TEXT NOT NULL,expires_at REAL NOT NULL)")
        c.execute("INSERT OR REPLACE INTO hybrid_tokens VALUES(?,?,?,?)", (h, "mac-1", "pub", 9e9))
    app.db.kv_set("hybrid.node", "mac-1")


RX_KEY = "keys/share_ed25519.key"  # 接收方身份


def share(app, sid, hint="ABCD1234"):
    with app.db.write() as c:
        c.execute("INSERT INTO share_shares(share_id, code_hash, code_hint, label, limits, created_at) VALUES(?,?,?,?,?,?)",
                  (sid, "hash_" + sid, hint, "给小宇", "{}", 1.0))
        c.execute("INSERT INTO share_members(member_id, share_id, device_id, joined_at) VALUES(?,?,?,?)", ("m_" + sid, sid, "abcdefghijklmnop", 1.0))


def privacy(app, term, person):
    app.forget.block([term])
    app.relationships.forget(names=[person])  # 已忘的人名进禁用表 forget_block


def blocked(app) -> set[str]:
    return set(app.forget.blocked()["terms"])


def col(app, sql) -> set:
    return {r[0] for r in app.db.conn.execute(sql).fetchall()}


async def test_reset_keeps_settings_privacy_shares_and_hybrid(client, app):  # noqa: F811
    tok, w = await rpc(client, app)
    hybrid(app)
    share(app, "sh_1")
    privacy(app, "前任", "安娜")
    app.db.kv_set("images.cloud", "allow")
    app.db.kv_set("share.relay_url", "https://relay.example")
    app.db.kv_set("coldstart.state", "{}")  # 用户内容：照删
    before = app.db.kv_get("modules.overrides")
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r.get("ok"), r
    assert app.db.kv_get("modules.overrides") == before and before  # 功能开关（data_controls 是开着的）
    assert app.db.kv_get("images.cloud") == "allow" and app.db.kv_get("share.relay_url") == "https://relay.example"
    assert app.db.kv_get("coldstart.state") is None
    assert blocked(app) == {"前任", "安娜"}
    assert col(app, "SELECT share_id FROM share_shares") == {"sh_1"} and col(app, "SELECT member_id FROM share_members") == {"m_sh_1"}
    assert col(app, "SELECT token_hash FROM hybrid_tokens") == {"h1"} and app.db.kv_get("hybrid.node") == "mac-1"


def test_export_has_no_hybrid_token_but_share_key_when_sharing(app, tmp_path):
    hybrid(app)
    out = tmp_path / "a.zip"
    dc.build_archive(app, out)
    with zipfile.ZipFile(out) as z:
        assert dc.PKG_SHARE_KEY not in z.namelist()  # 没有分享不带密钥
        (tmp_path / "a.db").write_bytes(z.read("pam.db"))
    import sqlite3

    c = sqlite3.connect(tmp_path / "a.db")
    assert c.execute("SELECT count(*) FROM hybrid_tokens").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM kv WHERE key LIKE 'hybrid.%'").fetchone()[0] == 0
    share(app, "sh_1")
    app.compute_share.identity  # 生成分享身份密钥
    dc.build_archive(app, out)
    with zipfile.ZipFile(out) as z:
        assert z.read(dc.PKG_SHARE_KEY) == host_key_file(app.cfg.data_dir).read_bytes()
    dc.validate(out)


async def test_restore_unions_privacy_and_keeps_local_hybrid(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    privacy(app, "旧话题", "老王")
    hybrid(app, "h_old")
    pkg = tmp_path / "pkg.zip"
    dc.build_archive(app, pkg)
    app.forget.unblock(["旧话题", "老王"])  # 打包之后：解除了旧话题、又忘了新的；换了混合模式令牌
    with app.db.write() as c:
        c.execute("DELETE FROM kv WHERE key='forget.blocked_topics'")
        c.execute("DELETE FROM hybrid_tokens")
    privacy(app, "新话题", "小张")
    hybrid(app, "h_new")
    fid = await up(client, tok, pkg.read_bytes())
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r.get("ok"), r
    assert blocked(app) == {"旧话题", "新话题", "老王", "小张"}
    assert col(app, "SELECT token_hash FROM hybrid_tokens") == {"h_new"}


def drop_shares(app) -> None:
    """把分享相关的表清空（当成另一台机器 / 后来把分享删了）。
    dc.SHARE_TABLES 是**登记表**，不是「这个库里现在有的表」：团队域那几张（iterations / checkpoints / reviews /
    bundles …）的 DDL 由 team.store.ensure_schema 建，而这个核还没走过任何团队 RPC，所以库里根本没有它们
    （data_controls.restore / wipe 自己也是按 sqlite_master 过滤的，不会碰不存在的表）。按登记表直接 DELETE 会撞
    「no such table」，所以在库里的才删。"""
    with app.db.write() as c:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in dc.SHARE_TABLES:
            if t in have:
                c.execute(f"DELETE FROM {t}")


async def pkg_with_share(app, tmp_path):
    share(app, "sh_old", "OLDC0DE9")
    app.compute_share.identity
    old_key = host_key_file(app.cfg.data_dir).read_bytes()
    pkg = tmp_path / "pkg.zip"
    dc.build_archive(app, pkg)
    drop_shares(app)  # 当成另一台：没有分享、分享身份是新的
    (app.cfg.data_dir / RX_KEY).unlink()
    app.compute_share._identity = None
    app.compute_share.identity
    return pkg, old_key


async def test_restore_shares_leave_lists_them_and_move_brings_key(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    pkg, old_key = await pkg_with_share(app, tmp_path)
    fid = await up(client, tok, pkg.read_bytes())
    p = (await w.req("data.import.preview", {"file_id": fid}))["result"]
    assert p["shares"] == 1 and p["local_shares"] == 0 and p["same_host"] is False
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})  # 不带 shares = 不搬
    assert r.get("ok"), r
    assert r["result"]["shares"] == {"left": 1}
    assert col(app, "SELECT share_id FROM share_shares") == set()
    assert host_key_file(app.cfg.data_dir).read_bytes() != old_key
    lst = (await w.req("share.list", {}))["result"]
    assert [x["share_id"] for x in lst["left_behind"]] == ["sh_old"] and lst["left_behind"][0]["code_hint"] == "OLDC0DE9"

    fid = await up(client, tok, pkg.read_bytes())
    assert (await w.req("data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True, "shares": "bogus"}))["error"]["code"] == "bad_request"
    rx = (app.cfg.data_dir / RX_KEY).read_bytes()
    app.compute_share.link._pending.clear()
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True, "shares": "move"})
    assert r.get("ok"), r
    assert r["result"]["shares"] == {"moved": 1}
    assert app.compute_share.link._pending[-1] == app.compute_share.sync_frame()  # 连上中继先发整张分享表
    assert (app.cfg.data_dir / RX_KEY).read_bytes() == rx  # 接收方身份没换：朋友分享给这台的照常能用
    assert col(app, "SELECT share_id FROM share_shares") == {"sh_old"} and col(app, "SELECT member_id FROM share_members") == {"m_sh_old"}
    assert (app.cfg.data_dir / dc.SHARE_KEY).read_bytes() == old_key
    assert app.compute_share.identity.priv.private_bytes_raw() == old_key
    assert (await w.req("share.list", {}))["result"]["left_behind"] == []


async def test_restore_keeps_local_shares_when_this_core_has_some(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    pkg, _ = await pkg_with_share(app, tmp_path)
    share(app, "sh_here", "HERE0001")
    here_key = host_key_file(app.cfg.data_dir).read_bytes()
    fid = await up(client, tok, pkg.read_bytes())
    assert (await w.req("data.import.preview", {"file_id": fid}))["result"]["local_shares"] == 1
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True, "shares": "move"})
    assert r.get("ok"), r
    assert r["result"]["shares"] == {"kept_local": 1, "skipped": 1}
    assert col(app, "SELECT share_id FROM share_shares") == {"sh_here"}
    assert host_key_file(app.cfg.data_dir).read_bytes() == here_key and not (app.cfg.data_dir / dc.SHARE_KEY).exists()


async def test_own_backup_restores_shares_without_asking(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    share(app, "sh_mine", "MINE0001")
    key = app.compute_share.identity.priv.private_bytes_raw()
    pkg = tmp_path / "pkg.zip"
    dc.build_archive(app, pkg)
    drop_shares(app)  # 同一台：后来把分享删了，再用自己的备份恢复
    fid = await up(client, tok, pkg.read_bytes())
    assert (await w.req("data.import.preview", {"file_id": fid}))["result"]["same_host"] is True
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r.get("ok"), r
    assert r["result"]["shares"] == {"moved": 1}
    assert col(app, "SELECT share_id FROM share_shares") == {"sh_mine"}
    assert app.compute_share.identity.priv.private_bytes_raw() == key


def test_gone_share_request_fails_fast(app):
    from pam.compute_share.store import Denied
    with pytest.raises(Denied) as e:  # 分享方恢复时没搬、或换了电脑：朋友的请求立即回原因，不干等超时
        app.compute_share.store.check("sh_gone", "m_x")
    assert e.value.status == 401 and "请对方重新分享" in str(e.value)


def test_rollback_puts_shares_back_exactly(app, tmp_path):
    share(app, "sh_1")
    bak = dc.make_backup(app, "import")
    with app.db.write() as c:
        c.execute("DELETE FROM share_shares")
    dc._roll_back(app, "import", bak["backup_id"])
    assert col(app, "SELECT share_id FROM share_shares") == {"sh_1"}


# ---------- T-368 重置、恢复都留着本机核自助中继的登记（N-D28-04） ----------

def test_reset_and_import_keep_self_relay_registration(app, tmp_path):
    from pam.mesh.self_relay import KV_TOKEN_FOR, KV_URL

    app.db.kv_set(KV_URL, "https://relay.example")
    app.db.kv_set(KV_TOKEN_FOR, "https://relay.example")
    pkg = tmp_path / "pkg.zip"
    dc.build_archive(app, pkg)
    with zipfile.ZipFile(pkg) as z:
        p = tmp_path / "p.db"
        p.write_bytes(z.read("pam.db"))
    c = sqlite3.connect(p)
    assert not c.execute("SELECT 1 FROM kv WHERE key LIKE 'relay.%'").fetchall()  # 不导出
    c.close()
    app.db.kv_set(KV_URL, "https://relay.mine")
    dc.apply_archive(app, pkg)
    assert app.db.kv_get(KV_URL) == "https://relay.mine"  # 导入不覆盖
    dc.wipe(app)
    assert app.db.kv_get(KV_URL) == "https://relay.mine" and app.db.kv_get(KV_TOKEN_FOR) == "https://relay.example"
