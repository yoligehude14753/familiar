# 客户端下发配置（pam.client_config，policies/client.toml，docs/design/hotcfg.md §2）：包内不写值（端上用自己的默认值）、
# 覆盖文件写了的键才下发、类型不对 / 没登记的不发；hello_ok.client_config 带整份；覆盖文件一改就推 config.updated（不进事件表）。
from __future__ import annotations

import os
from pathlib import Path

import pytest

from pam.chat import avatar
from pam.conf import client_config
from pam.base import design
from pam.mesh.tunnel import DENY

TUN = {"tunnel": {"deny": list(DENY)}, "edition": {"unrestricted": True}, "orchestration": {"unlimited": True}}  # 永远随下发：tunnel.DENY、无限模式（夹具打开，edition 与 orchestration 是同一个开关）
from pam.store.events import CONFIG_UPDATED
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


BULK = {"bulk_min_mb": 8, "bulk_parallel": 2}  # 包内默认（policies/client.toml [media]）：大文件直连阈值与并行数


def _write(app, text: str) -> Path:
    p = app.cfg.data_dir / "design" / "policies" / "client.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))  # 同一纳秒内写两次也认得出是新的
    return p


def test_package_sends_nothing(app):
    snap = client_config.snapshot()
    assert snap["values"] == {**TUN, "media": BULK} and len(snap["rev"]) == 12  # 其余端上用自己的默认值；大文件直连阈值默认 8 MB、并行 2
    assert design.where("client.policy")["effective"] == "default"


def test_override_only_typed_keys(app):
    _write(app, '''
[links]
download = "https://example.com/dl"
mirror = "https://example.com/x"
[route]
switch_down_max_ratio = 5
switch_down_max_cost_ms = "1000"
[text.zh]
"share.gift_sub" = "来试试 Familiar"
"share.foot" = ""
[text.fr]
"share.foot" = "non"
''')
    v = client_config.snapshot()["values"]
    assert v == {**TUN, "links": {"download": "https://example.com/dl"}, "route": {"switch_down_max_ratio": 5}, "media": BULK,
                 "text": {"zh": {"share.gift_sub": "来试试 Familiar"}}}
    _write(app, '[links]\ndownload = "javascript:alert(1)"\n[route]\nswitch_down_max_ratio = 0\n')
    assert client_config.snapshot()["values"] == {**TUN, "media": BULK}  # 不是链接、阈值不合理：不发


def test_media_keys_typed(app):
    """media 段（产物预取，docs/design/media-fetch.md）：prefetch_max_mb 要大于 0、prefetch_off 要是布尔；false / 0 = 端上默认，不发"""
    _write(app, "[media]\nprefetch_max_mb = 80\nprefetch_off = true\n")
    assert client_config.snapshot()["values"] == {**TUN, "media": {"prefetch_max_mb": 80, "prefetch_off": True, **BULK}}
    _write(app, '[media]\nprefetch_max_mb = -3\nprefetch_off = "yes"\n')
    assert client_config.snapshot()["values"] == {**TUN, "media": BULK}
    _write(app, "[media]\nprefetch_max_mb = 0\nprefetch_off = false\n")
    assert client_config.snapshot()["values"] == {**TUN, "media": BULK}
    _write(app, "[media]\nbulk_min_mb = 32\nbulk_parallel = 4\n")  # 阈值可配；没有「0 = 关」的特殊值（0 就是用端上默认）
    assert client_config.snapshot()["values"] == {**TUN, "media": {"bulk_min_mb": 32, "bulk_parallel": 4}}
    _write(app, '[media]\nbulk_min_mb = "big"\nbulk_parallel = 1.5\n')
    assert client_config.snapshot()["values"] == TUN  # 覆盖写错的两个键都不发（端上自己的默认同样是 8 / 2）


def test_broken_override_falls_back(app):
    _write(app, "[links\ndownload = ")
    assert client_config.snapshot()["values"] == {**TUN, "media": BULK}


def test_watch_pushes_config_updated(app):
    seen = []
    app.bus.observe(lambda ev: seen.append(ev) if ev["event"] == CONFIG_UPDATED else None)
    w = avatar.PolicyWatch(app)
    assert w.check() == []  # 第一次只记下 rev
    _write(app, '[links]\ndownload = "https://example.com/dl"\n')
    assert w.check() == ["client"]
    assert seen[-1]["payload"] == client_config.snapshot() and seen[-1]["seq"] is None  # 整份推，不进事件表
    assert not [e for e in app.bus.since(0, limit=5000) if e["event"] == CONFIG_UPDATED]
    assert w.check() == []  # 没变不重发
    _write(app, "")
    assert w.check() == ["client"] and seen[-1]["payload"]["values"] == {**TUN, "media": BULK}  # 删掉覆盖：回到端上默认


async def test_hello_ok_carries_client_config(client, app):
    _write(app, '[text.en]\n"share.foot" = "Familiar"\n')
    tok = await login(client, app)
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok"
    assert ok["client_config"] == client_config.snapshot() and ok["client_config"]["values"] == {**TUN, "media": BULK, "text": {"en": {"share.foot": "Familiar"}}}
    await w.ws.close()


def test_tunnel_deny_is_core_deny_and_override_ignored(app):
    """握手 / config.updated 里的 tunnel.deny == tunnel.DENY；覆盖文件里写 tunnel 段也不认；三个端据此分流，各自不留名单"""
    assert client_config.snapshot()["values"]["tunnel"]["deny"] == list(DENY)
    assert "/v1/health" in DENY and "/v1/ha/" not in DENY and "/v1/replicate" not in DENY
    _write(app, '[tunnel]\ndeny = ["/v1/files"]\n')
    assert client_config.snapshot()["values"] == {**TUN, "media": BULK}


@pytest.mark.real_edition
def test_orchestration_always_downlinked_and_follows_single_switch(app):
    """orchestration.unlimited 永远下发，与 edition.unrestricted 是同一个开关；client.toml / orchestration.toml 都不影响它。"""
    from pam.conf import edition

    _write(app, '[orchestration]\nunlimited = true\n[edition]\nunrestricted = false\n')
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": False}
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": False}
    edition.set_unrestricted(True)
    assert client_config.snapshot()["values"]["edition"] == {"unrestricted": True}
    assert client_config.snapshot()["values"]["orchestration"] == {"unlimited": True}
    edition.set_orchestration_unlimited(False)
    snap = client_config.snapshot()["values"]
    assert snap["orchestration"] == {"unlimited": False} and snap["edition"] == {"unrestricted": False}
    edition.set_orchestration_unlimited(True)
    snap = client_config.snapshot()["values"]
    assert snap["orchestration"] == {"unlimited": True} and snap["edition"] == {"unrestricted": True}
