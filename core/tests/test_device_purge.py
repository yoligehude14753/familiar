# 按设备删除它传来的数据（devices.purge_data，share-iso 第 5 块）：造两台设备的数据，只删朋友那台，用户自己那台一条不少；
# 来源混着两台的记忆条目、已整理进记忆的、用户在里面说过话的拉进来目标只列不删；先预览、confirm 才删、删前有备份、再删一遍是 0。
import json

import pytest

from pam.datalife import data_controls as dc
from pam.mem import history_loop as H
from pam.store.db import new_id, now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

F, ME = "mac-friend01", "mac-me000001"


def obs(app, oid, device, source="mac.chrome_history", raw=None, text="x"):
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, raw_ref, device_id, content_hash, created_at) VALUES(?,?,?,?,?,?,?,?)",
                  (oid, source, "k", now(), raw, device, new_id("h"), now()))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (oid, text))


def session(app, device, sid, cwd):
    st = {"sid": sid, "cwd": cwd, "title": sid, "turns": 2, "last_ts": now()}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (f"node:{device}:/home/{sid}.jsonl", "claude", "claude", 1, now(), 1, json.dumps(st), 1, now(), now()))


def item(app, iid, refs, consolidated=0):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, consolidated, source_ref) VALUES(?,?,?,?,?,?)",
                  (iid, f"条目 {iid}", "agent_runtime:agent.codex", now(), consolidated, ",".join(f"obs:{r}" for r in refs)))


def project(app, key, device=""):
    with app.db.write() as c:
        c.execute("INSERT INTO history_projects(project, name, updated_at, device) VALUES(?,?,?,?)", (key, key.rsplit("/", 1)[-1], now(), device))


def pulled(app, title, path, device):
    gid = app.goals.create(title, "还差", f"项目路径：{path}（这是你那份，我只读不改）")["goal_id"]
    app.loops.start(gid, done_when="x", origin=H.ORIGIN, first="7d", meta={"project": path, "device": device})
    return gid


def snapshot(app):
    """用户自己那台的数据：删除前后必须一模一样。"""
    q = lambda sql, *a: sorted(tuple(r.values()) for r in app.db.all(sql, a))
    return {
        "obs": q("SELECT id FROM observations WHERE device_id IS NOT ? OR device_id IS NULL", F),
        "files": sorted(tuple(r.values()) for r in app.agent_db.all("SELECT path FROM agent_ingest_files WHERE path NOT LIKE ?", (f"node:{F}:%",))),
        "items": q("SELECT item_id, consolidated FROM memory_items WHERE item_id NOT IN ('i_f')"),
        "claims": q("SELECT claim_id FROM memory_claims"),
        "projects": q("SELECT project FROM history_projects WHERE project NOT IN ('/Users/f/proj', ?)", f"node:{F}:/f2"),
        "cands": q("SELECT cand_id FROM history_candidates WHERE device<>?", F),
        "goals": q("SELECT goal_id FROM goals WHERE title<>'朋友的事'"),
    }


@pytest.fixture
def two(app, monkeypatch):
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    H.install(app)
    app.auth.upsert_device(F, "macos", "小周的MacBook Pro")
    app.auth.upsert_device(ME, "macos", "我的 Mac")
    app.auth.remove_device(F)
    raw = app.ingest.raw_root() / "mac.screenshots"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "f.jpg").write_bytes(b"f")
    (raw / "m.jpg").write_bytes(b"m")
    for i in range(3):
        obs(app, f"of{i}", F)
    obs(app, "ofimg", F, "mac.screenshots", "raw:mac.screenshots/f.jpg")
    for i in range(3):
        obs(app, f"om{i}", ME)
    obs(app, "omimg", ME, "mac.screenshots", "raw:mac.screenshots/m.jpg")
    obs(app, "onone", None)  # Core 本机采的，没有 device_id
    session(app, F, "fs1", "/Users/f/proj")
    session(app, F, "fs2", "/shared")
    session(app, ME, "ms1", "/Users/me/proj")
    session(app, ME, "ms2", "/shared")
    item(app, "i_f", ["of0", "of1"])                 # 全是朋友的、没整理：删
    item(app, "i_mix", ["of2", "om0"])               # 混着：只列
    item(app, "i_merged", ["of0"], consolidated=1)   # 已整理进记忆：只列
    item(app, "i_me", ["om1"])
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id, kind, text, created_at, source_ref) VALUES(?,?,?,?,?)", ("c_f", "fact", "朋友的说法", now(), "obs:of1"))
    project(app, "/Users/f/proj")        # 老数据没记设备：目录只在朋友的会话里出现过 → 删
    project(app, "/shared")              # 两台都有这个目录 → 不删
    project(app, "/Users/me/proj")
    project(app, f"node:{F}:/f2", F)
    t = {"title": "朋友那件", "missing": "m", "done_when": "d"}
    H.enqueue(app, F, "/Users/f/proj", "proj", t, {"tool": "Codex", "ts": now(), "sid": "fs1", "project": "", "device": F, "files": []}, now())
    H.enqueue(app, ME, "/Users/me/proj", "proj", {**t, "title": "我那件"}, {"tool": "Codex", "ts": now(), "sid": "ms1", "project": "", "device": ME, "files": []}, now())
    gf = pulled(app, "朋友的事", "/Users/f/proj", F)
    gk = pulled(app, "朋友的事但我聊过", "/Users/f/proj", F)
    app.session_store.add_message(app.goals.ensure_thread(gk), "user", "这个我要接着做")
    gm = pulled(app, "我的事", "/Users/me/proj", ME)
    mine = app.goals.create("我自己建的")["goal_id"]
    return app, {"gf": gf, "gk": gk, "gm": gm, "mine": mine}


async def test_purge_only_that_device_and_keeps_mixed(two):
    app, g = two
    rpc = Rpc(app, background=lambda c: None)
    before = snapshot(app)
    pv = (await rpc.call("devices.purge_data", {"node_id": F}))["preview"]
    d = {k: v["count"] for k, v in pv["delete"].items()}
    assert d == {"observations": 4, "raw_files": 1, "agent_ingest_files": 2, "agent_aggregate": 0, "memory_items": 1, "history_projects": 2, "history_candidates": 1, "goals": 1}
    k = {k: v["count"] for k, v in pv["keep"].items()}
    assert k == {"memory_items_mixed": 1, "memory_items_merged": 1, "memory_claims_listed": 1, "goals_kept": 1}
    assert pv["observations_by_source"] == {"mac.chrome_history": 3, "mac.screenshots": 1}
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE device_id=?", (F,))["n"] == 4  # 预览不删

    with pytest.raises(RpcError) as e:  # 预览之后数据变了：不删
        await rpc.call("devices.purge_data", {"node_id": F, "confirm": True, "expect": {**d, "observations": 3}})
    assert e.value.code == "changed" and app.db.one("SELECT COUNT(*) AS n FROM observations WHERE device_id=?", (F,))["n"] == 4

    n_bak = len(dc.list_backups(app))
    out = await rpc.call("devices.purge_data", {"node_id": F, "confirm": True, "expect": d})
    assert out["deleted"] == d and out["backup"]["backup_id"] and len(dc.list_backups(app)) == n_bak + 1
    assert snapshot(app) == before  # 用户自己那台一条不少
    assert not app.db.one("SELECT 1 AS x FROM observations WHERE device_id=?", (F,))
    raw = app.ingest.raw_root() / "mac.screenshots"
    assert not (raw / "f.jpg").exists() and (raw / "m.jpg").exists()
    assert {r["item_id"] for r in app.db.all("SELECT item_id FROM memory_items")} == {"i_mix", "i_merged", "i_me"}
    assert app.db.one("SELECT 1 AS x FROM memory_claims WHERE claim_id='c_f'")  # 只列不删
    assert {r["project"] for r in app.db.all("SELECT project FROM history_projects")} == {"/shared", "/Users/me/proj"}
    assert not app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (g["gf"],))
    assert all(app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (x,)) for x in (g["gk"], g["gm"], g["mine"]))
    assert app.db.one("SELECT removed_at FROM devices WHERE node_id=?", (F,))["removed_at"]  # 设备行本身照旧留着（已移除）

    again = await rpc.call("devices.purge_data", {"node_id": F, "confirm": True})  # 幂等：没什么可删，也不再做备份
    assert again["deleted"] == {k: 0 for k in d} and again["backup"] is None and len(dc.list_backups(app)) == n_bak + 1
    assert snapshot(app) == before


async def test_removed_lists_only_removed_devices_with_data(two):
    app, _ = two
    rpc = Rpc(app, background=lambda c: None)
    ds = (await rpc.call("devices.removed", {}))["devices"]
    assert [(d["node_id"], d["name"], d["observations"], d["sessions"]) for d in ds] == [(F, "小周的MacBook Pro", 4, 2)]
    await rpc.call("devices.purge_data", {"node_id": F, "confirm": True})
    assert (await rpc.call("devices.removed", {}))["devices"] == []


async def test_purge_refuses_unknown_device(two):
    app, _ = two
    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError) as e:
        await rpc.call("devices.purge_data", {"node_id": "mac-nobody"})
    assert e.value.code == "not_found"


async def test_purge_needs_disk_for_backup(two, monkeypatch):
    app, _ = two
    import shutil
    from collections import namedtuple

    monkeypatch.setattr(shutil, "disk_usage", lambda p: namedtuple("U", "total used free")(1, 1, 10))
    with pytest.raises(RpcError) as e:
        await Rpc(app, background=lambda c: None).call("devices.purge_data", {"node_id": F, "confirm": True})
    assert e.value.code == "no_space" and app.db.one("SELECT COUNT(*) AS n FROM observations WHERE device_id=?", (F,))["n"] == 4


@pytest.mark.parametrize("lang", ["zh", "en"])
async def test_purge_maps_backup_failures_without_deleting(two, monkeypatch, caplog, lang):
    """备份空间不够（NoSpace，不是 OSError）按「空间不够」回；备份读不回来按「备份没做好」回；两种都一条数据没删。"""
    app, _ = two
    import pam.datalife.data_controls as dc2

    app.cfg.language = lang
    for exc, code in ((dc2.NoSpace("磁盘空间不够先做自动备份"), "no_space"), (dc2.BackupBad("private-backup-detail"), "backup_failed")):
        def fail(a, reason, _e=exc):
            raise _e

        monkeypatch.setattr(dc2, "make_backup", fail)
        with pytest.raises(RpcError) as e:
            await Rpc(app, background=lambda c: None).call("devices.purge_data", {"node_id": F, "confirm": True})
        assert e.value.code == code
        if code == "backup_failed":
            assert "private-backup-detail" in caplog.text and "private-backup-detail" not in str(e.value)
            assert str(e.value) == ("Automatic backup failed. No data was deleted." if lang == "en" else "自动备份失败，未删除任何数据。")
        assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE device_id=?", (F,))["n"] == 4
