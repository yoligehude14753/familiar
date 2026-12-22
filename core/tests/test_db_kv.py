# 键值存取接口（X18）：kv_get / kv_set / kv_del / kv_del_prefix / kv_scan / kv_incr；直写改走接口后的几处行为；旧键打开库时清掉。
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from pam.identity.auth import AuthError
from pam.store.db import DB
from pam.hybrid import identity as hid


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    yield d
    d.close()


def keys(db) -> set[str]:
    return {r["key"] for r in db.all("SELECT key FROM kv") if not r["key"].startswith("storage.")}  # 新库自己带的 storage.* 不算


def test_del_prefix_and_scan_treat_percent_and_underscore_literally(db):
    for k in ("a_b:1", "a_b:2", "axb:1", "a%:1", "azz:1", "A_b:1"):
        db.kv_set(k, "v")
    assert [k for k, _ in db.kv_scan("a_b:")] == ["a_b:1", "a_b:2"]  # _ 不是通配；大小写也分
    assert [k for k, _ in db.kv_scan("a%")] == ["a%:1"]  # % 不是通配
    assert db.kv_del_prefix("a_b:") == 2
    assert keys(db) == {"axb:1", "a%:1", "azz:1", "A_b:1"}
    assert db.kv_del_prefix("a%") == 1
    assert keys(db) == {"axb:1", "azz:1", "A_b:1"}
    assert db.kv_del_prefix("nothing:") == 0


def test_scan_returns_pairs_in_key_order(db):
    db.kv_set("p:b", "2")
    db.kv_set("p:a", "1")
    db.kv_set("q:a", "x")
    assert db.kv_scan("p:") == [("p:a", "1"), ("p:b", "2")]


def test_del_missing_key_is_fine_and_set_none_means_del(db):
    db.kv_del("never.there")
    db.kv_set("k", "1")
    db.kv_set("k", None)
    assert db.kv_get("k") is None
    db.kv_set("k", "2")
    db.kv_del("k")
    assert db.kv_get("k", "dflt") == "dflt"


def test_interfaces_join_the_outer_transaction_and_roll_back_with_it(db):
    db.kv_set("keep", "1")
    db.kv_set("gone:1", "x")
    with pytest.raises(RuntimeError):
        with db.write():
            db.kv_set("new", "1")
            db.kv_del("keep")
            db.kv_del_prefix("gone:")
            db.kv_incr("counter")
            raise RuntimeError("回滚")
    assert db.kv_get("keep") == "1" and db.kv_get("gone:1") == "x"
    assert db.kv_get("new") is None and db.kv_get("counter") is None


def test_incr_starts_at_zero_and_counts(db):
    assert db.kv_incr("n") == 1
    assert db.kv_incr("n", 5) == 6
    db.kv_set("n", "oops")
    assert db.kv_incr("n") == 1  # 不是整数按 0 起算


def test_incr_from_two_threads_loses_nothing(db):
    n = 200
    go = threading.Event()

    def work():
        go.wait()
        for _ in range(n):
            db.kv_incr("gen")

    ts = [threading.Thread(target=work) for _ in range(2)]
    for t in ts:
        t.start()
    go.set()
    for t in ts:
        t.join()
    assert db.kv_get("gen") == str(2 * n)


def test_hybrid_nonce_is_single_use_and_expired_ones_are_swept(app, monkeypatch):
    monkeypatch.setattr(app.modules, "enabled", lambda name: True)
    node, nonce = "node-a", "a" * 32
    key = bytes(range(32))
    d = app.cfg.data_dir / "hybrid-keys"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{node}.key").write_text(key.hex())
    remote = b"r" * 32

    def hello(nc):
        body = {"node_id": node, "ts": int(time.time()), "nonce": nc, "client_pub": hid.b64(remote), "server_pub": app.keys.pub_b64}
        return {**body, "signature": hid.sign(key, body)}

    app.db.kv_set(hid.NONCE_KV + "node-a." + "b" * 32, str(time.time() - 1))  # 已过期的旧 nonce
    ident = hid.Identity(app)
    ident.accept(hello(nonce), remote)
    with pytest.raises(AuthError):
        ident.accept(hello(nonce), remote)  # 同一个 nonce 第二次被拒
    assert app.db.kv_get(hid.NONCE_KV + "node-a." + "b" * 32) is None  # 过期的顺手清了
    assert app.db.kv_get(hid.NONCE_KV + f"{node}.{nonce}") is not None


def test_opening_a_db_clears_old_keys_and_leaves_the_rest(tmp_path):
    p = tmp_path / "pam.db"
    DB(p).close()
    c = sqlite3.connect(p)
    old = ["usage.sources:2026-01-01", "usage.sources:2026-01-02", "proactive.cooldowns", "proactive.event.declined",
           "proactive.work_cooldowns", "proactive.work_silence", "proactive.work_off"]
    stay = ["usage.sourcesX", "proactive.dont", "proactive.cooldowns2", "nav.bar"]
    for k in old + stay:
        c.execute("INSERT INTO kv(key,value) VALUES(?,?)", (k, "1"))
    c.commit()
    c.close()
    db = DB(p)
    assert keys(db) >= set(stay) and not (keys(db) & set(old))
    db.close()
    db = DB(p)  # 再开一次什么都不变
    assert set(stay) <= keys(db)
    db.close()
