"""T-130：访客只读链接（tok 能力凭据）的 TTL / 撤销 / 换地址 / 命中计数。

验收口径对齐 §4.2 T-130 与 §5.3「访客越权」：
- 默认 7 天（D-07）；过期与撤销都让 `resolve` 返回 None（入口层据此 404，不区分原因）；
- 撤销即时生效；换地址（rotate）之后旧 tok 当场失效、新 tok 当场可用；
- 库里只存 sha256(tok)：拿到库文件也换不回链接；
- 命中计数 `hit()` 累加，无效 tok 返回 0 且不建行。

用 sqlite3 内存库自建最小表（列集合与 `team/store.py:_GROUP_DDL` 的 share_links 一致：建表属主是 team，
本模块不建表；命中计数存在 scope_json 的 `_hits` 里，所以不多一列）。

跑：cd core && .venv/bin/python -m pytest tests/group/test_share_links.py -q
"""
from __future__ import annotations

import sqlite3
import time

import pytest

from pam.share_sync import create_link, hit, resolve, revoke, rotate
from pam.share_sync.links import (LINK_TTL_S, URL_PREFIX, exactly_one, list_links, revoke_link, revoke_project,
                                  token_sha)

MINIMAL_DDL = """
CREATE TABLE IF NOT EXISTS share_links (
  link_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, token_sha TEXT NOT NULL,
  scope_json TEXT NOT NULL DEFAULT '{}', created_by TEXT, created_at REAL NOT NULL,
  expires_at REAL, revoked_at REAL, last_seen_at REAL);
"""


@pytest.fixture()
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(MINIMAL_DDL)
    yield conn
    conn.close()


def test_create_link_returns_token_and_url_and_stores_only_the_hash(db) -> None:
    link = create_link(db, "prj_7f3c1a", scope="project", created_by="mem_owner")
    assert link["url"] == URL_PREFIX + link["tok"]
    assert link["url"].startswith("/v1/shared/")
    assert link["project_id"] == "prj_7f3c1a" and link["scope"] == {"kind": "project"}
    row = db.execute("SELECT token_sha FROM share_links").fetchone()
    assert row[0] == token_sha(link["tok"])
    assert link["tok"] not in str(db.execute("SELECT * FROM share_links").fetchone())


def test_link_defaults_to_seven_days(db) -> None:
    link = create_link(db, "prj_7f3c1a", created_by="mem_owner")
    assert link["ttl_s"] == LINK_TTL_S
    assert abs(link["expires_ts"] - (time.time() + LINK_TTL_S)) < 5   # 7 天后到期
    assert link["expires_at"].endswith("+00:00")


def test_ttl_none_never_expires(db) -> None:
    link = create_link(db, "prj_7f3c1a", scope="timeline", ttl_s=None)
    assert link["expires_at"] is None
    assert resolve(db, link["tok"]) is not None


def test_expired_link_resolves_to_none(db) -> None:
    link = create_link(db, "prj_7f3c1a", ttl_s=0)  # 0 = 立刻到期
    assert resolve(db, link["tok"]) is None
    assert hit(db, link["tok"]) == 0


def test_resolve_returns_scope_and_identity(db) -> None:
    link = create_link(db, "prj_7f3c1a", scope={"kind": "iteration", "it_id": "it_0007"}, created_by="mem_zhangsan")
    found = resolve(db, link["tok"])
    assert found["project_id"] == "prj_7f3c1a"
    assert found["scope"] == {"kind": "iteration", "it_id": "it_0007"}
    assert found["created_by"] == "mem_zhangsan" and found["hits"] == 0
    assert found["token_sha"] == token_sha(link["tok"])


def test_unknown_or_tampered_token_resolves_to_none(db) -> None:
    link = create_link(db, "prj_7f3c1a")
    assert resolve(db, "nope") is None
    assert resolve(db, "") is None
    tampered = link["tok"][:-1] + ("A" if link["tok"][-1] != "A" else "B")
    assert resolve(db, tampered) is None


def test_revoke_takes_effect_immediately(db) -> None:
    link = create_link(db, "prj_7f3c1a")
    out = revoke(db, link["tok"])
    assert out["revoked"] is True and out["project_id"] == "prj_7f3c1a"
    assert resolve(db, link["tok"]) is None
    again = revoke(db, link["tok"])
    assert again["revoked"] is False and again["reason"] == "already_revoked"


def test_revoke_unknown_token_is_a_noop(db) -> None:
    out = revoke(db, "nope")
    assert out["revoked"] is False and out["reason"] == "not_found"


def test_rotate_swaps_the_address_and_kills_the_old_token(db) -> None:
    old = create_link(db, "prj_7f3c1a", scope={"kind": "project"}, created_by="mem_owner")
    new = rotate(db, "prj_7f3c1a")
    assert new["rotated"] == 1
    assert resolve(db, old["tok"]) is None          # 旧地址当场失效
    assert resolve(db, new["tok"]) is not None      # 新地址当场可用
    assert new["tok"] != old["tok"]
    assert new["scope"] == {"kind": "project"} and new["created_by"] == "mem_owner"


def test_rotate_only_touches_its_own_project(db) -> None:
    keep = create_link(db, "prj_other")
    rotate(db, "prj_7f3c1a")
    assert resolve(db, keep["tok"]) is not None


def test_hit_counts_and_updates_last_seen(db) -> None:
    link = create_link(db, "prj_7f3c1a")
    assert hit(db, link["tok"]) == 1
    assert hit(db, link["tok"]) == 2
    assert resolve(db, link["tok"])["hits"] == 2
    assert db.execute("SELECT last_seen_at FROM share_links").fetchone()[0] is not None


def test_revoke_project_then_listing_is_empty(db) -> None:
    create_link(db, "prj_7f3c1a")
    create_link(db, "prj_7f3c1a", scope="timeline")
    assert len(list_links(db, "prj_7f3c1a")) == 2
    assert revoke_project(db, "prj_7f3c1a") == 2
    assert list_links(db, "prj_7f3c1a") == []


def test_revoke_link_takes_exactly_one_identifier_by_value(db) -> None:
    """`link_id` 与 `tok` 二选一按「去空白后的值」判（不是按「键在不在」）：空串与缺键等价，
    两边都给 / 都不给都不合格。规范化也留在这一层，调用方不必先 strip。"""
    link = create_link(db, "prj_7f3c1a", created_by="mem_owner")
    other = create_link(db, "prj_7f3c1a", created_by="mem_owner")
    for bad in (dict(link_id=link["link_id"], tok=other["tok"]),  # 两个都给
                dict(),  # 都不给
                dict(link_id="   ", tok="\n")):  # 两个只有空白
        with pytest.raises(ValueError):
            revoke_link(db, "prj_7f3c1a", **bad)
    with pytest.raises(ValueError):
        revoke_link(db, "  ", link_id=link["link_id"])  # 项目同时是必填的
    assert resolve(db, link["tok"]) is not None and resolve(db, other["tok"]) is not None  # 拒掉的调用没动库
    # 空 tok 与缺 tok 是同一件事；值两边的空白本层吃掉
    assert revoke_link(db, "prj_7f3c1a", link_id=f"  {link['link_id']}  ", tok="   ")["revoked"] is True
    assert resolve(db, link["tok"]) is None
    assert revoke_link(db, "prj_7f3c1a", tok=other["tok"])["revoked"] is True
    assert exactly_one("lnk_1", "") and not exactly_one("", "  ") and not exactly_one("a", "b")


def test_missing_table_points_at_the_owner_module() -> None:
    bare = sqlite3.connect(":memory:")
    with pytest.raises(RuntimeError) as caught:
        create_link(bare, "prj_7f3c1a")
    assert "team.store.ensure_schema" in str(caught.value)
    bare.close()


def test_unknown_scope_kind_is_rejected(db) -> None:
    with pytest.raises(ValueError):
        create_link(db, "prj_7f3c1a", scope="everything")
