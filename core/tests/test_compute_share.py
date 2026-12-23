# 共享算力·分享方（compute_share，proto/CONTRACT.md「共享算力 v1」）：口令格式与只存哈希、各项限额超限（每日 / 总 / 到期 / 人数 / 并发）、
# 一次性链接的默认值（人数 1、30 天到期、可显式 null 长期有效、share_url）、第 1 人退出 / 被踢后第 2 台设备不能复兑、
# 撤销与踢人即时生效（含正在跑的请求）、模块关着 RPC 不可用且数据不删；再用本机假 relay + 假上游跑一遍 create → 兑换 → 请求 → 429 → 撤销 401。
# 跑：uv run pytest tests/test_compute_share.py；不连网（假 relay、假上游都在 127.0.0.1）。
from __future__ import annotations

import asyncio
import json
import re

import aiohttp
import pytest
from aiohttp import web

from conftest import mk
from pam.compute_share import codes
from pam.compute_share.store import check_limits, effective_limits
from pam.conf.config import Provider
from pam.model.llm import LLMClient
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from share_fake_relay import FakeRelay


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture(autouse=True)
def tiny_reply(monkeypatch):
    """这里的额度都是几十 token（FakeLLM 每次 10+5），把"至少能回 256 token"放宽，额度预留另有专测。"""
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)  # 测试 app 没配模型后端；没模型时不让建分享另有专测
    monkeypatch.setattr(app.compute_share, "machine_slots", lambda: 8)  # 并发上限是名额的一半（两种方式一样）：给 4 个，够下面的用例
    return app


def req(sid, mid, text="你好", rid="r1", **body):
    return {"t": "req", "id": rid, "share_id": sid, "member_id": mid, "body": {"messages": [{"role": "user", "content": text}], **body}}


async def run_req(app, frame) -> list[dict]:
    out: list[dict] = []

    async def send(f):
        out.append(f)

    await app.compute_share.forward.handle(frame["id"], frame, send)
    return out


# ---------- 口令 ----------
def test_code_format_and_normalize():
    seen = set()
    for _ in range(200):
        c = codes.new_code()
        assert codes.CODE_RE.match(c), c
        seen.add(c)
        # 本体一律按 len(codes.PREFIX) 切：前缀长度是契约里的数据，写死位数（原来的 [4:]）一改前缀就切在前缀中间
        assert codes.norm(c.lower().replace("-", " ")) == c.replace("-", "")[len(codes.PREFIX):]
    assert len(seen) == 200
    assert codes.norm("familiar-7k2q-m9xd-4tab-rwoi") == "7K2QM9XD4TABRW01"  # O→0、I→1
    for bad in ("FAMILIAR-7K2Q-M9XD-4TAB", "FAMILIAR-7K2Q-M9XD-4TAB-RW3U", "hello"):
        with pytest.raises(ValueError):
            codes.norm(bad)


async def test_create_returns_code_once_and_stores_hash(on):
    r = rpc(on)
    s = await r.call("share.create", {"label": "给小王", "limits": {"daily_tokens": 1000}})
    assert codes.CODE_RE.match(s["code"]) and "has_password" not in s and s["limits"]["daily_tokens"] == 1000
    # 官方链接沿用端上 sharePageUrl 的拼法：<站点>/s#<口令>，口令只在 # 后面
    assert s["share_url"] == "https://familiar.yoliyoli.uk/s#" + s["code"]
    dump = json.dumps(on.db.all("SELECT * FROM share_shares"))
    assert codes.norm(s["code"]) not in dump
    lst = await r.call("share.list", {})
    assert "code" not in lst["shares"][0] and lst["shares"][0]["code_hint"].endswith(s["code"][-4:])
    assert "share_url" not in lst["shares"][0]  # 链接和口令一样只在建的时候给一次（库里只有哈希）
    assert not any(k.startswith("_") for k in lst["shares"][0])


async def test_old_password_share_treated_as_no_password(on):
    svc = on.compute_share
    s = svc.create("", {}, "unlimited")
    on.db.conn.execute("UPDATE share_shares SET pw=? WHERE share_id=?", ('{"alg":"pbkdf2-sha256","iter":100000,"salt":"AA==","hash":"AA=="}', s["share_id"]))
    assert svc.sync_frame()["shares"][0]["pw"] is None  # 旧版建的带密码分享：按无密码同步给 relay，数据不删
    assert on.db.one("SELECT pw FROM share_shares WHERE share_id=?", (s["share_id"],))["pw"]


async def test_create_validates_limits(on):
    r = rpc(on)
    for lim in ({"daily_tokens": 0}, {"daily_tokens": -5}, {"max_members": True}, {"expires_at": 1}, {"bogus": 1}):
        with pytest.raises(RpcError) as e:
            await r.call("share.create", {"limits": lim})
        assert e.value.code == "bad_request", lim
    with pytest.raises(RpcError):
        await r.call("share.create", {"password": "abcd", "mode": "unlimited"})  # 不设单独密码（用户 11-06 定）
    assert check_limits({}, "unlimited")["limits"]["daily_tokens"] is None


DEV_A, DEV_B, DEV_C = "a" * 16, "b" * 16, "c" * 16


def test_modes_scopes_and_units():
    lim = check_limits({"total_tokens": "10B", "daily_tokens": "500m"})["limits"]
    assert (lim["total_tokens"], lim["daily_tokens"]) == (10**10, 5 * 10**8)
    assert check_limits({"total_tokens": "1.5K"})["limits"]["total_tokens"] == 1500
    seat = check_limits({}, "seat")
    assert seat["limits"]["max_members"] == 1 and seat["limits"]["concurrency"] == 1
    assert check_limits({"max_members": 3}, "seat")["limits"]["concurrency"] == 3
    d = check_limits({"total_tokens": 100}, "quota", "direct", [DEV_A, DEV_B, DEV_A])
    assert d["allow"] == [DEV_A, DEV_B] and d["limits"]["max_members"] is None  # 指定的人：人数不存库，实际上限按名单算
    assert effective_limits({**d, "share_id": "x"})["max_members"] == 2
    assert check_limits({})["limits"]["total_tokens"] == 10_000_000  # 不填额度：默认 1000 万（界面预设的默认档）
    assert check_limits({"daily_tokens": "1M"})["limits"]["total_tokens"] is None  # 填了每天额度就不加默认总量
    for args in (({"total_tokens": 5}, "seat"), ({"daily_tokens": 5}, "unlimited"), ({"total_tokens": "ten"},),
                 ({}, "unlimited", "direct"), ({}, "unlimited", "direct", ["Not-A-Device"]), ({}, "unlimited", "public", [DEV_A]),
                 ({}, "bogus"), ({}, "unlimited", "friends")):
        with pytest.raises(ValueError):
            check_limits(*args)


async def test_seat_is_unmetered_one_request_per_member(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"max_members": 2}, "seat")
    a, b = svc.store.redeem(s["share_id"], "devA"), svc.store.redeem(s["share_id"], "devB")
    assert (await svc.on_redeem({"id": "x", "share_id": s["share_id"], "device_id": "devC"}))["status"] == 429
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    first = asyncio.ensure_future(run_req(on, req(s["share_id"], a, rid="a1")))
    await asyncio.sleep(0.05)
    assert "席位已经有一个请求" in (await run_req(on, req(s["share_id"], a, rid="a2")))[0]["error"]
    other = asyncio.ensure_future(run_req(on, req(s["share_id"], b, rid="b1")))  # 另一个席位照常
    await asyncio.sleep(0.05)
    gate.set()
    assert (await first)[-1]["t"] == "end" and (await other)[-1]["t"] == "end"
    assert svc.store.room(svc.store.get(s["share_id"])) is None


async def test_direct_scope_only_allowed_devices(on):
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {"mode": "unlimited", "scope": "direct", "allow": [DEV_A, DEV_B]})
    assert "require_approval" not in s and not rpc(on).has("share.decide")  # 兑换不需要分享方审批（用户 11-06 定）
    ok = await svc.on_redeem({"id": "n", "share_id": s["share_id"], "device_id": DEV_B, "name": "带了名字也不存"})
    assert ok["t"] == "redeem.ok"
    assert s["scope"] == "direct" and s["limits"]["max_members"] == 2
    bad = await svc.on_redeem({"id": "x", "share_id": s["share_id"], "device_id": DEV_C})
    assert bad["status"] == 403 and bad["error"] == "算力链接不对"
    a = (await svc.on_redeem({"id": "y", "share_id": s["share_id"], "device_id": DEV_A}))["member_id"]
    assert not on.db.all("SELECT 1 FROM messages WHERE content LIKE '%共享算力%'")  # 不发提醒
    assert svc.sync_frame()["shares"][0]["allow"] == [DEV_A, DEV_B]
    u = await r.call("share.update", {"share_id": s["share_id"], "allow": [DEV_B, DEV_C]})  # 去掉 A：A 立即移出
    assert u["allow"] == [DEV_B, DEV_C]
    assert (await run_req(on, req(s["share_id"], a)))[0]["status"] == 403  # 403：朋友那边说「已被移出」
    assert (await svc.on_redeem({"id": "z", "share_id": s["share_id"], "device_id": DEV_C}))["t"] == "redeem.ok"
    rows = (await r.call("share.usage", {"share_id": s["share_id"]}))["member_usage"]
    row = rows[0]
    assert "_device_id" not in row and row["name"] == "" and row["active"] is False  # 设备名（name）不存；称呼（user）才显示
    assert [x["member_id"] for x in rows][-1] == a and rows[-1]["kicked_at"]  # 移出的人留着记录，排在最后（S15）


async def test_direct_cap_follows_list_and_is_not_persisted(on):
    """指定的人：人数上限 = 当前名单人数，不存库；名单加人后新人能兑换（v2 10-sources），中继收到的也是新人数。"""
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {"mode": "unlimited", "scope": "direct", "allow": [DEV_A]})
    stored = json.loads(on.db.one("SELECT limits FROM share_shares WHERE share_id=?", (s["share_id"],))["limits"])
    assert stored["max_members"] is None and s["limits"]["max_members"] == 1
    assert (await svc.on_redeem({"id": "a", "share_id": s["share_id"], "device_id": DEV_A}))["t"] == "redeem.ok"
    sent: list[dict] = []
    svc.link.push = sent.append
    u = await r.call("share.update", {"share_id": s["share_id"], "allow": [DEV_A, DEV_B]})
    assert u["limits"]["max_members"] == 2
    assert [f for f in sent if f["t"] == "share.put"][-1]["share"]["limits"]["max_members"] == 2
    assert (await svc.on_redeem({"id": "b", "share_id": s["share_id"], "device_id": DEV_B}))["t"] == "redeem.ok"


async def test_old_stored_direct_cap_migrated_on_start(on):
    """升级前存进库的派生人数：Store 起来时一次性清成 null，之后按名单算。"""
    from pam.compute_share.store import Store

    svc = on.compute_share
    s = svc.create("", {}, "unlimited", "direct", [DEV_A])
    on.db.conn.execute("UPDATE share_shares SET limits=json_set(limits, '$.max_members', 1) WHERE share_id=?", (s["share_id"],))
    Store(on)
    stored = json.loads(on.db.one("SELECT limits FROM share_shares WHERE share_id=?", (s["share_id"],))["limits"])
    assert stored["max_members"] is None


def test_fractional_people_and_concurrency_rejected():
    """0.9 人、2.7 个并发：报错，不截断（截成 0 谁都用不了）；token 额度换算后向下取整、至少 1。"""
    for lim in ({"max_members": 0.9}, {"max_members": 2.5}, {"concurrency": 2.7}):
        with pytest.raises(ValueError):
            check_limits(lim)
    assert check_limits({"max_members": 3.0})["limits"]["max_members"] == 3
    assert check_limits({"total_tokens": 10.9})["limits"]["total_tokens"] == 10
    with pytest.raises(ValueError):
        check_limits({"total_tokens": 0.5})


async def test_member_shows_receiver_call_name(on):
    """S15：兑换方带来自己的称呼（USER.md「称呼：」），接收方列表显示它；再兑换时更新"""
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {"mode": "unlimited"})
    await svc.on_redeem({"id": "a", "share_id": s["share_id"], "device_id": DEV_A, "user": " 老王<b>\n "})
    assert (await r.call("share.usage", {"share_id": s["share_id"]}))["member_usage"][0]["name"] == "老王b"
    await svc.on_redeem({"id": "b", "share_id": s["share_id"], "device_id": DEV_A, "user": "王哥"})
    assert (await r.call("share.usage", {"share_id": s["share_id"]}))["member_usage"][0]["name"] == "王哥"


async def test_display_name_sent_label_kept_private(on):
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {"label": "给小王的私人备注", "display_name": " 小宇 ", "mode": "unlimited"})
    assert s["display_name"] == "小宇" and s["label"] == "给小王的私人备注"
    frame = svc.sync_frame()["shares"][0]
    assert frame["label"] == "小宇" and "私人备注" not in json.dumps(frame, ensure_ascii=False)
    u = await r.call("share.update", {"share_id": s["share_id"], "display_name": "Yu"})
    assert u["display_name"] == "Yu" and u["label"] == "给小王的私人备注"
    with pytest.raises(RpcError):
        await r.call("share.create", {"display_name": "长" * 21, "mode": "unlimited"})


async def test_update_only_changes_given_limits(on):
    """S3：share.update 只带部分限额时，没带的项保持原值（人数、并发不被悄悄清成不限）；显式 null 才清成不限；发给中继的 share.put 也是合并后的"""
    r = rpc(on)
    s = await r.call("share.create", {"limits": {"total_tokens": 1_000_000, "max_members": 3, "concurrency": 2}})
    sent: list[dict] = []
    on.compute_share.link.push = sent.append
    u = await r.call("share.update", {"share_id": s["share_id"], "limits": {"total_tokens": 50_000}})
    assert u["limits"]["total_tokens"] == 50_000 and u["limits"]["max_members"] == 3 and u["limits"]["concurrency"] == 2
    put = [f for f in sent if f["t"] == "share.put"][-1]
    assert put["share"]["limits"]["max_members"] == 3 and put["share"]["limits"]["concurrency"] == 2
    u = await r.call("share.update", {"share_id": s["share_id"], "label": "只改备注"})
    assert u["limits"]["total_tokens"] == 50_000 and u["limits"]["concurrency"] == 2
    u = await r.call("share.update", {"share_id": s["share_id"], "limits": {"concurrency": None}})
    assert u["limits"]["concurrency"] == 4 and u["limits"]["max_members"] == 3  # 并发没有「不限」：清掉就是这台机器的上限（名额的一半，N-D27-09）
    with pytest.raises(RpcError):
        await r.call("share.update", {"share_id": s["share_id"], "limits": {"max_members": 0}})
    assert (await r.call("share.usage", {"share_id": s["share_id"]}))["limits"]["max_members"] == 3  # 不合法的改动整条不生效


async def test_update_limits_and_host_shared_cap(on, fake_llm):
    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {"limits": {"total_tokens": "1K"}})
    mid = svc.store.redeem(s["share_id"], "dev1")
    await run_req(on, req(s["share_id"], mid))
    u = await r.call("share.update", {"share_id": s["share_id"], "limits": {"total_tokens": 10}, "label": "改小"})  # 改到低于已用量：之后直接 429
    assert u["label"] == "改小" and u["limits"]["total_tokens"] == 10 and u["mode"] == "quota"
    assert (await run_req(on, req(s["share_id"], mid, rid="r2")))[0]["status"] == 429
    u = await r.call("share.update", {"share_id": s["share_id"], "limits": {}})  # 什么都没带：不变
    assert u["limits"]["total_tokens"] == 10
    u = await r.call("share.update", {"share_id": s["share_id"], "limits": {"total_tokens": None}})  # 显式清空额度 = 回到默认 1000 万
    assert u["limits"]["total_tokens"] == 10_000_000
    await r.call("share.update", {"share_id": s["share_id"], "limits": {"total_tokens": 10}})
    assert svc.sync_frame()["host"] == {"max_shared_concurrency": 4}  # 默认：这台机器的模型同时处理几个的一半（on 里定成 8 个，pam.concurrency）
    svc.shared_cap = 1  # 这台分享方所有分享合计只给 1 个
    s2 = svc.create("", {}, "unlimited")
    m2 = svc.store.redeem(s2["share_id"], "dev2")
    s3 = svc.create("", {}, "unlimited")
    m3 = svc.store.redeem(s3["share_id"], "dev3")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    first = asyncio.ensure_future(run_req(on, req(s2["share_id"], m2, rid="h1")))
    await asyncio.sleep(0.05)
    second = asyncio.ensure_future(run_req(on, req(s3["share_id"], m3, rid="h2")))  # 本机分出去的满了：排队等，不回正忙（G-D27-42）
    await asyncio.sleep(0.1)
    assert not second.done()
    gate.set()
    await first
    queued = await second
    assert queued[0]["t"] == "chunk" and queued[0]["data"]["pam_notice"] == "分享方那边正忙，你排在下一个，稍等…" and queued[-1]["t"] == "end"
    host = (await r.call("share.list", {}))["host"]
    assert host["max_shared_concurrency"] == 1 and host["active_requests"] == 0
    await r.call("share.revoke", {"share_id": s2["share_id"]})
    with pytest.raises(RpcError):
        await r.call("share.update", {"share_id": s2["share_id"], "label": "x"})


# ---------- 限额 ----------
async def test_daily_and_total_limits(on):
    svc = on.compute_share
    s = svc.create("", {"daily_tokens": 30, "total_tokens": 50})
    mid = svc.store.redeem(s["share_id"], "dev1")
    out = await run_req(on, req(s["share_id"], mid))  # FakeLLM usage 10+5
    assert out[-1]["t"] == "end" and out[-1]["usage"]["total_tokens"] == 15
    await run_req(on, req(s["share_id"], mid, rid="r2"))
    out = await run_req(on, req(s["share_id"], mid, rid="r3"))
    assert out == [{"t": "err", "id": "r3", "status": 429, "error": out[0]["error"], "code": "daily_limit"}] and "今天的额度已用完" in out[0]["error"]
    svc.store.db.conn.execute("UPDATE share_usage SET day='2000-01-01'")  # 换一天：每日额度恢复，总额度 30/50 还剩 20
    out = await run_req(on, req(s["share_id"], mid, rid="r4"))
    assert out[-1]["t"] == "end"
    out = await run_req(on, req(s["share_id"], mid, rid="r5"))  # 还剩 5：不够这次的提示词
    assert out[0]["status"] == 429 and "剩余额度不够" in out[0]["error"] and out[0]["code"] == "owner_quota_short"
    svc.store.add_usage(mid, 5, 0)
    out = await run_req(on, req(s["share_id"], mid, rid="r6"))
    assert out[0]["status"] == 429 and "总额度已用完" in out[0]["error"] and out[0]["code"] == "total_limit"


async def test_max_tokens_clamped_to_room(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 100})
    mid = svc.store.redeem(s["share_id"], "dev1")
    await run_req(on, req(s["share_id"], mid, max_tokens=5000))
    assert fake_llm.calls[-1]["role"] == "share" and fake_llm.calls[-1]["fallback"] is False
    out = await run_req(on, req(s["share_id"], mid, "长" * 120, rid="r2"))
    assert out[0]["status"] == 429 and "剩余额度不够" in out[0]["error"]


async def test_hard_cap_counts_tools_and_reserves_inflight(on, fake_llm, monkeypatch):
    """S11：工具定义算进输入；在跑的请求按预留占额度，并发的不会一起冲穿上限；上游报的用量超出预留也按预留记。"""
    from pam.compute_share import forward as fw
    monkeypatch.setattr(fw, "MIN_REPLY", 256)
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 2000, "concurrency": 4})
    mid = svc.store.redeem(s["share_id"], "dev1")
    big_tool = {"type": "function", "function": {"name": "t", "description": "工具说明" * 1000, "parameters": {"type": "object"}}}
    out = await run_req(on, req(s["share_id"], mid, tools=[big_tool]))
    assert out[0]["status"] == 429 and "剩余额度不够" in out[0]["error"] and not fake_llm.calls  # 消息很短，但工具定义就超了

    gate = asyncio.Event()
    orig = fake_llm.chat

    async def slow(*a, **k):
        await gate.wait()
        return await orig(*a, **k)
    monkeypatch.setattr(fake_llm, "chat", slow)
    first = asyncio.create_task(run_req(on, req(s["share_id"], mid, max_tokens=1900)))
    await asyncio.sleep(0.05)
    assert svc.forward.reserved[s["share_id"]] > 1900
    out = await run_req(on, req(s["share_id"], mid, rid="r2"))  # 第一个还在跑：剩下的不够第二个
    assert out[0]["status"] == 429 and "剩余额度不够" in out[0]["error"]
    gate.set()
    assert (await first)[-1]["t"] == "end"
    assert svc.forward.reserved[s["share_id"]] == 0


async def test_usage_clamped_to_reservation(on, fake_llm, monkeypatch):
    from pam.model.llm import LLMResult
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 40})
    mid = svc.store.redeem(s["share_id"], "dev1")

    async def greedy(*a, **k):  # 上游不守 max_tokens、报了远超预留的用量
        return LLMResult(text="很长的回复", tool_calls=[], model="fake-model", usage={"prompt_tokens": 10, "completion_tokens": 900})
    monkeypatch.setattr(fake_llm, "chat", greedy)
    out = await run_req(on, req(s["share_id"], mid))
    assert out[-1]["t"] == "end" and out[-1]["usage"]["total_tokens"] <= 40
    assert svc.store.used(s["share_id"])[1] <= 40


async def test_scope_model_only(on, fake_llm, monkeypatch):
    """口令只能用模型：请求里的 tools 只交给模型、Core 不执行；网址图片 / 文件 / 音频拒绝；relay 别的帧类型不处理。"""
    svc = on.compute_share
    s = svc.create("", {}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    ran: list = []
    monkeypatch.setattr(on.tools, "resolve", lambda *a, **k: ran.append(a) or (None, ""))  # Core 的工具一个都不该被找
    tool = {"type": "function", "function": {"name": "memory", "parameters": {"type": "object"}}}
    fake_llm.push({"text": "", "tool_calls": [("memory", {"action": "read"})]})
    out = await run_req(on, req(s["share_id"], mid, tools=[tool]))
    assert fake_llm.calls[-1]["tools"] == [tool] and fake_llm.calls[-1]["role"] == "share"
    assert any("tool_calls" in f["data"]["choices"][0]["delta"] for f in out if f["t"] == "chunk")  # 工具调用原样回给兑换方
    assert out[-1]["t"] == "end" and not ran  # Core 自己什么都没执行

    data_img = {"role": "user", "content": [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    f = {"t": "req", "id": "ok-img", "share_id": s["share_id"], "member_id": mid, "body": {"messages": [data_img]}}
    assert (await run_req(on, f))[-1]["t"] == "end"
    n = len(fake_llm.calls)
    for bad in ([{"type": "image_url", "image_url": {"url": "http://127.0.0.1:18810/v1/files/x"}}],
                [{"type": "image_url", "image_url": {"url": "file:///etc/passwd"}}],
                [{"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}}],
                [{"type": "file", "file": {"file_id": "f1"}}],
                {"text": "不是数组"}):
        f = {"t": "req", "id": "bad", "share_id": s["share_id"], "member_id": mid, "body": {"messages": [{"role": "user", "content": bad}]}}
        o = await run_req(on, f)
        assert o == [{"t": "err", "id": "bad", "status": 400, "error": o[0]["error"]}], bad
    assert len(fake_llm.calls) == n  # 拒绝的请求没到模型

    sent: list = []

    class WS:
        async def __aiter__(self):
            for t in ("rpc", "http", "tools.call", "file"):
                yield type("M", (), {"type": aiohttp.WSMsgType.TEXT, "data": json.dumps({"t": t, "id": "x", "method": "memory.read"})})()

    async def send(fr):
        sent.append(fr)

    monkeypatch.setattr(svc.link, "send", send)
    await svc.link._loop(WS())
    assert sent == [] and len(fake_llm.calls) == n  # 不认识的帧一律忽略


async def test_expired_and_member_cap(on):
    svc = on.compute_share
    s = svc.create("", {"max_members": 1, "expires_at": 9e12}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    assert svc.store.redeem(s["share_id"], "dev1") == mid  # 同一设备再兑换拿回原来的
    r = await svc.on_redeem({"id": "x", "share_id": s["share_id"], "device_id": "dev2"})
    assert r["t"] == "redeem.err" and r["status"] == 429 and "只给一台设备" in r["error"]  # 一次性：第 2 台设备一律拒
    svc.store.db.conn.execute("UPDATE share_shares SET limits=? WHERE share_id=?", (json.dumps({**s["limits"], "expires_at": 1}), s["share_id"]))
    out = await run_req(on, req(s["share_id"], mid))
    assert out[0]["status"] == 410 and "过期" in out[0]["error"]
    shares = svc.sync_frame()["shares"]  # 过期的照样同步：中继按 expires_at 回「已过期」，不当成撤销说「已停止」（G-D27-40）
    assert [x["share_id"] for x in shares] == [s["share_id"]] and shares[0]["limits"]["expires_at"] == 1


# ---------- 一次性算力链接：默认人数 1、默认 30 天、share_url ----------
async def test_create_defaults_one_shot_and_thirty_days(on):
    """share.create 收口：不传人数 = 1（严格一次性兑换）、不传到期 = 30 天后，并返回官方链接 share_url。"""
    import time

    r = rpc(on)
    s = await r.call("share.create", {"label": "给小王"})
    assert codes.CODE_RE.match(s["code"]) and s["status"] == "active"
    assert s["mode"] == "quota" and s["scope"] == "public" and s["limits"]["max_members"] == 1
    assert abs(s["limits"]["expires_at"] - (time.time() + 30 * 86400)) < 60
    assert s["share_url"] == "https://familiar.yoliyoli.uk/s#" + s["code"]
    stored = json.loads(on.db.one("SELECT limits FROM share_shares WHERE share_id=?", (s["share_id"],))["limits"])
    assert stored["max_members"] == 1 and stored["expires_at"] == s["limits"]["expires_at"]  # 默认值真落库
    assert (await r.call("share.list", {}))["shares"][0]["limits"]["max_members"] == 1
    assert on.compute_share.sync_frame()["shares"][0]["limits"]["max_members"] == 1  # 中继那边也按一次性拦


async def test_create_null_expires_at_is_long_lived(on):
    """显式 expires_at: null = 长期有效（时间怎么走都不过期）；显式人数照传，不被默认值覆盖。"""
    import pam.compute_share.store as st

    r = rpc(on)
    s = await r.call("share.create", {"limits": {"expires_at": None, "max_members": 2}})
    assert s["limits"]["expires_at"] is None and s["limits"]["max_members"] == 2
    short = await r.call("share.create", {})
    exp = short["limits"]["expires_at"]
    monkeypatch_now = exp + 1
    orig = st.now
    st.now = lambda: monkeypatch_now
    try:
        assert on.compute_share.store.get(s["share_id"])["status"] == "active"  # 长期有效
        assert on.compute_share.store.get(short["share_id"])["status"] == "expired"  # 默认 30 天到期
    finally:
        st.now = orig


async def test_share_url_follows_site_setting(on):
    """链接的站点取 familiar.env 的 PAM_SITE_URL（配置表默认 familiar.yoliyoli.uk）：自己换了站点，链接跟着换。"""
    from pam.conf import familiar_env

    r = rpc(on)
    familiar_env.update(on.cfg.data_dir, {"PAM_SITE_URL": "https://mine.example/"})
    s = await r.call("share.create", {})
    assert s["share_url"] == "https://mine.example/s#" + s["code"]


async def test_one_shot_link_refuses_second_device_after_first_leaves_or_is_kicked(on):
    """join() 漏洞回归（cap == 1 时查 share_members 里有没有别的设备，含已退出 / 已移出的）：
    第 1 人退出、被踢之后，第 2 台设备都不能拿同一条链接复兑；原来那台自己回来照旧能回来。"""
    svc = on.compute_share
    s = await rpc(on).call("share.create", {})
    sid = s["share_id"]
    first = (await svc.on_redeem({"id": "a", "share_id": sid, "device_id": "deva"}))["member_id"]
    assert (await svc.on_redeem({"id": "b", "share_id": sid, "device_id": "devb"}))["status"] == 429
    svc.store.leave(sid, first)  # 第 1 人删掉了共享来源：座位空了，但链接已经用掉
    again = await svc.on_redeem({"id": "c", "share_id": sid, "device_id": "devb"})
    assert again["t"] == "redeem.err" and again["status"] == 429 and "只给一台设备" in again["error"]
    assert svc.store.join(sid, "deva") == (first, "back")  # 原来的设备回来照旧（不算复兑给第二台）
    svc.kick(sid, first)  # 分享方踢掉第 1 人
    assert (await svc.on_redeem({"id": "d", "share_id": sid, "device_id": "devb"}))["status"] == 429
    assert (await svc.on_redeem({"id": "e", "share_id": sid, "device_id": "deva"}))["status"] == 403  # 被踢的那台也进不来
    assert on.db.one("SELECT COUNT(*) AS n FROM share_members WHERE share_id=?", (sid,))["n"] == 1  # 没多出成员


async def test_same_device_redeem_stays_one_member(on):
    """同一台设备重复兑换（App 重装、两处同时兑）：还是同一个成员，不占第二个名额、不多一条用量行。"""
    svc = on.compute_share
    s = await rpc(on).call("share.create", {})
    first = await svc.on_redeem({"id": "a", "share_id": s["share_id"], "device_id": "deva", "user": "小王"})
    again = await svc.on_redeem({"id": "b", "share_id": s["share_id"], "device_id": "deva", "user": "王哥"})
    assert again["t"] == "redeem.ok" and again["member_id"] == first["member_id"]
    rows = svc.store.usage(s["share_id"])
    assert len(rows) == 1 and rows[0]["name"] == "王哥" and svc.store.seated(s["share_id"]) == 1
    assert svc.store.join(s["share_id"], "deva")[1] == "same"  # 幂等：不是新建，也不是「退出后回来」


async def test_concurrency_limit(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"concurrency": 1}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    first = asyncio.ensure_future(run_req(on, req(s["share_id"], mid, rid="a")))
    await asyncio.sleep(0.05)
    second = asyncio.ensure_future(run_req(on, req(s["share_id"], mid, rid="b")))  # 这份分享的并发满了：排队，不回正忙
    await asyncio.sleep(0.1)
    assert not second.done() and svc.forward.waiting == ["b"]
    gate.set()
    assert (await first)[-1]["t"] == "end"
    out = await second
    assert out[0]["data"]["pam_notice"] == "分享方那边正忙，你排在下一个，稍等…" and out[-1]["t"] == "end"
    assert svc.forward.active[s["share_id"]] == 0 and svc.forward.waiting == []


async def test_single_slot_host_keeps_it_for_itself(on, fake_llm, monkeypatch):
    """分享出去的模型同时只能处理 1 个（设置 › 模型 里设成 1）：朋友的请求马上回正忙并说清原因，不排队、不调模型。"""
    from pam.compute_share.forward import HOST_SOLO

    svc = on.compute_share
    monkeypatch.setattr(svc, "machine_slots", lambda: 1)
    s = svc.create("", {}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    out = await asyncio.wait_for(run_req(on, req(s["share_id"], mid)), 2)
    assert out[0]["status"] == 429 and out[0]["error"] == HOST_SOLO and not fake_llm.calls


async def test_queue_gives_position_and_gives_up_after_a_while(on, fake_llm, monkeypatch):
    monkeypatch.setattr("pam.compute_share.forward.QUEUE_S", 0.5)
    svc = on.compute_share
    s = svc.create("", {"concurrency": 1}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    first = asyncio.ensure_future(run_req(on, req(s["share_id"], mid, rid="a")))
    await asyncio.sleep(0.05)
    b = asyncio.ensure_future(run_req(on, req(s["share_id"], mid, rid="b")))
    await asyncio.sleep(0.05)
    c = await run_req(on, req(s["share_id"], mid, rid="c"))  # 排在 b 后面，等不到就回 429
    assert c[0]["data"]["pam_notice"] == "分享方那边正忙，前面还有 1 个请求，稍等…"
    assert c[-1]["t"] == "err" and c[-1]["status"] == 429 and "排了一分钟" in c[-1]["error"]
    gate.set()
    await first
    await b


async def test_two_members_one_code_cannot_see_each_other(on, fake_llm):
    """MVP 核心集 A1：两个接收方兑换同一个口令，经假 relay 同时发请求。各自只收到自己那条的回复，模型输入里没有对方的话；
    分享方的库和工作区里不留任何一方的内容（聊天、文件、记忆都不落在分享方），带文件的请求直接拒；用量按人分开记。"""
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    secrets_ = {"A": "甲的私事：体检报告在抽屉第二层", "B": "乙的私事：下周三去面试"}
    gate = asyncio.Event()

    async def hook(messages):
        if any(secrets_["A"] in str(m.get("content")) for m in messages):
            await gate.wait()  # 甲的请求先卡住，乙的在这期间跑完

    def echo(messages, role, tools):
        return "我看到：" + " / ".join(str(m["content"]) for m in messages if m["role"] == "user")

    fake_llm.hook, fake_llm.responder = hook, echo

    async def ask(h, tok, text):
        r = await h.post(f"{url}/share/v1/chat/completions", json={"messages": [{"role": "user", "content": text}], "stream": True},
                         headers={"Authorization": f"Bearer {tok}"})
        raw = await r.text()
        return r.status, "".join(c["choices"][0]["delta"].get("content", "") for c in
                                 (json.loads(x[5:]) for x in raw.split("\n") if x.startswith("data: {")) if c.get("choices"))

    try:
        svc.machine_slots = lambda: 4  # 不限量最多给名额的一半：两人同时用要 4 个名额
        s = await rpc(on).call("share.create", {"mode": "unlimited", "limits": {"max_members": 2}})
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        async with aiohttp.ClientSession() as h:
            toks = {}
            for who, dev in (("A", "dev-recv-a"), ("B", "dev-recv-b")):
                r = await h.post(f"{url}/share/redeem", json={"code": s["code"], "device_id": dev})
                assert r.status == 200
                toks[who] = (await r.json())["token"]
            assert len({relay.tokens[t][1] for t in toks.values()}) == 2  # 同一个口令，两个成员
            ta = asyncio.ensure_future(ask(h, toks["A"], secrets_["A"]))
            await asyncio.sleep(0.1)
            assert (await asyncio.wait_for(ask(h, toks["B"], secrets_["B"]), 5)) == (200, "我看到：" + secrets_["B"])
            gate.set()
            assert (await asyncio.wait_for(ta, 5)) == (200, "我看到：" + secrets_["A"])
            r = await h.post(f"{url}/share/v1/chat/completions", headers={"Authorization": f"Bearer {toks['B']}"},
                             json={"messages": [{"role": "user", "content": [{"type": "file", "file": {"file_id": "upl_a"}}]}]})
            assert r.status == 400  # 文件不进分享方
        seen = [json.dumps(c["messages"], ensure_ascii=False) for c in fake_llm.calls]
        assert len(seen) == 2 and sum(secrets_["A"] in x for x in seen) == 1 and not any(secrets_["A"] in x and secrets_["B"] in x for x in seen)
        dump = json.dumps({t["name"]: on.db.all(f'SELECT * FROM "{t["name"]}"') for t in on.db.all("SELECT name FROM sqlite_master WHERE type='table'")},
                          ensure_ascii=False, default=str)
        assert not any(x in dump for x in secrets_.values())
        ws_text = "".join(p.read_text(errors="ignore") for p in on.cfg.workspace.rglob("*") if p.is_file() and ".git" not in p.parts)
        assert not any(x in ws_text for x in secrets_.values())
        u = await rpc(on).call("share.usage", {"share_id": s["share_id"]})
        assert u["members"] == 2 and all(m["total_tokens"] > 0 for m in u["member_usage"])
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


# ---------- 撤销 / 踢人 ----------
async def test_revoke_and_kick_take_effect_immediately(on, fake_llm):
    svc, r = on.compute_share, rpc(on)
    s = svc.create("", {"max_members": 2}, "unlimited")  # 老式的多人分享：这里验的是踢人 / 撤销，不是一次性
    a, b = svc.store.redeem(s["share_id"], "devA"), svc.store.redeem(s["share_id"], "devB")
    await r.call("share.kick", {"share_id": s["share_id"], "member_id": a})
    assert (await run_req(on, req(s["share_id"], a)))[0]["status"] == 403
    assert (await svc.on_redeem({"id": "x", "share_id": s["share_id"], "device_id": "devA"}))["status"] == 403  # 被踢的设备不能再兑换
    assert (await run_req(on, req(s["share_id"], b)))[-1]["t"] == "end"
    u = await r.call("share.usage", {"share_id": s["share_id"]})
    assert {m["member_id"]: m["total_tokens"] for m in u["member_usage"]} == {a: 0, b: 15} and u["members"] == 1
    # share.* 的时间是 unix 秒（CONTRACT「分享方 RPC」注明的例外，已发客户端按秒用），不是通用的 epoch 毫秒（bugs-0.3.8 C7）
    import time
    lst = await r.call("share.list", {})
    stamps = [lst["now"], lst["shares"][0]["created_at"], u["created_at"], *(m["joined_at"] for m in u["member_usage"]),
              next(m for m in u["member_usage"] if m["member_id"] == a)["kicked_at"], next(m for m in u["member_usage"] if m["member_id"] == b)["last_at"]]
    assert all(abs(t - time.time()) < 60 for t in stamps)

    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    sent: list[dict] = []

    async def send(f):
        sent.append(f)

    svc.forward.start(req(s["share_id"], b, rid="live"), send)  # 正在跑的请求：撤销时立刻停掉并回 401
    await asyncio.sleep(0.05)
    await r.call("share.revoke", {"share_id": s["share_id"]})
    await asyncio.sleep(0.05)
    assert sent[-1] == {"t": "err", "id": "live", "status": 401, "error": "分享方已停止这个分享"}
    assert (await run_req(on, req(s["share_id"], b, rid="after")))[0]["status"] == 401
    assert (await r.call("share.list", {}))["shares"][0]["status"] == "revoked"


async def test_delete_only_stopped_shares_and_drops_records(on, fake_llm):
    # MC8：已停止 / 已过期的分享能从列表删掉（连接收方和用量）；进行中的要先停止
    svc, r = on.compute_share, rpc(on)
    s = svc.create("", {}, "unlimited")
    a = svc.store.redeem(s["share_id"], "devA")
    assert (await run_req(on, req(s["share_id"], a)))[-1]["t"] == "end"
    with pytest.raises(RpcError) as e:
        await r.call("share.delete", {"share_id": s["share_id"]})
    assert e.value.code == "bad_request"
    await r.call("share.revoke", {"share_id": s["share_id"]})
    keep = svc.create("", {}, "unlimited")
    assert await r.call("share.delete", {"share_id": s["share_id"]}) == {"share_id": s["share_id"], "deleted": True}
    assert [x["share_id"] for x in (await r.call("share.list", {}))["shares"]] == [keep["share_id"]]
    assert not on.db.all("SELECT 1 FROM share_members WHERE share_id=?", (s["share_id"],))
    assert not on.db.all("SELECT 1 FROM share_usage WHERE member_id=?", (a,))
    with pytest.raises(RpcError) as e:
        await r.call("share.delete", {"share_id": s["share_id"]})
    assert e.value.code == "not_found"


# ---------- 模块开关 ----------
async def test_module_off_blocks_rpc_keeps_data(app):
    r = rpc(app)
    app.modules.set("compute_share", False)  # 默认开（MVP V0.1）；这里测关着时
    with pytest.raises(RpcError) as e:
        await r.call("share.list", {})
    assert e.value.code == "module_disabled"
    app.modules.set("compute_share", True)
    s = await r.call("share.create", {"mode": "unlimited"})
    mid = app.compute_share.store.redeem(s["share_id"], "dev1")
    app.modules.set("compute_share", False)
    for m in ("share.create", "share.update", "share.list", "share.usage", "share.revoke", "share.kick"):
        with pytest.raises(RpcError) as e:
            await r.call(m, {"share_id": s["share_id"], "member_id": mid})
        assert e.value.code == "module_disabled", m
    assert (await run_req(app, req(s["share_id"], mid)))[0]["status"] == 503  # relay 转来的也不接
    assert (await app.compute_share.on_redeem({"id": "x", "share_id": s["share_id"], "device_id": "d2"}))["status"] == 503
    assert app.db.one("SELECT COUNT(*) AS n FROM share_shares")["n"] == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM share_members")["n"] == 1
    app.modules.set("compute_share", True)
    assert (await r.call("share.list", {}))["shares"][0]["share_id"] == s["share_id"]


async def test_stream_chunks_merged_every_50ms(on, fake_llm, monkeypatch):
    """FakeLLM 每 8 字一个增量、几乎同时到：50 ms 内的合成一帧，正文一字不少。"""
    from pam.compute_share import forward
    svc = on.compute_share
    s = svc.create("", {}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    text = "共享算力流式合并测试。" * 20
    fake_llm.push(text)
    out = await run_req(on, req(s["share_id"], mid))
    bodies = [f["data"]["choices"][0]["delta"].get("content") for f in out if f["t"] == "chunk"]
    content = [b for b in bodies if b]
    assert "".join(content) == text and len(content) < len(text) // 8  # 原来每 8 字一帧
    monkeypatch.setattr(forward, "FLUSH_S", 0.0)  # 不合并时：每个增量一帧
    fake_llm.push(text)
    out = await run_req(on, req(s["share_id"], mid, rid="r2"))
    assert len([f for f in out if f["t"] == "chunk" and f["data"]["choices"][0]["delta"].get("content")]) == -(-len(text) // 8)


def test_relay_url_list_and_failover(app, monkeypatch):
    from pam.conf import familiar_env
    from pam.compute_share import ComputeShare
    familiar_env.update(app.cfg.data_dir, {"PAM_SHARE_RELAY_URL": "https://a.example/ https://b.example"})
    svc = mk(app, ComputeShare)
    assert svc.relays == ["https://a.example", "https://b.example"] and svc.relay_url() == "https://a.example"
    svc.next_relay()
    assert svc.relay_url() == "https://b.example"
    svc.next_relay()
    assert svc.relay_url() == "https://a.example"
    monkeypatch.setenv("PAM_SHARE_RELAY_URL", "http://127.0.0.1:9")  # 进程环境变量不是来源：文件里写的才算
    assert mk(app, ComputeShare).relays == ["https://a.example", "https://b.example"]
    familiar_env.update(app.cfg.data_dir, {"PAM_SHARE_RELAY_URL": "http://127.0.0.1:9"})  # 用户改了文件：下一轮连接用新地址
    assert svc.relay_url() == "http://127.0.0.1:9" and svc.relays == ["http://127.0.0.1:9"]


async def test_link_connects_only_while_sharing(on, monkeypatch):
    """模块开着、中继也配了，但一份分享都没有（新装的本机核）：不以分享方身份连中继；建了就连，最后一份停了就断。"""
    import pam.compute_share.link as lk

    monkeypatch.setattr(lk, "PING_S", 0.1)
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))

    async def until(want: bool) -> bool:
        for _ in range(100):
            if svc.link.connected == want:
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        await asyncio.sleep(1.5)
        assert not svc.link.connected and svc._identity is None  # 没连过：连分享身份的密钥都不生成
        s = await rpc(on).call("share.create", {"mode": "unlimited"})
        assert await until(True)
        await rpc(on).call("share.revoke", {"share_id": s["share_id"]})
        assert await until(False)
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


async def test_share_link_emits_share_updated_on_connect_and_disconnect(on):
    """分享中继连接态真翻转时各发一次 share.updated：断开→连着（此刻 state=active）、连着→断开（分享还在，state=offline）。
    前端 ShareCompute 打开在 1–5 s 重连退避期里时不用轮询也能翻状态；ping / pong 与反复重连失败不触发（P1-5）。"""
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    flips: list[tuple[bool, str]] = []

    def watch(ev: dict) -> None:
        p = ev.get("payload") or {}
        if ev.get("event") == "share.updated" and "relay_connected" in p:  # 建 / 撤分享发的 share.updated 不带这个键
            flips.append((p["relay_connected"], svc.listing()["status"]["state"]))

    on.bus.observe(watch)
    svc.relays, svc.relay = [url], url
    svc.create("", {"total_tokens": 1000})  # 有进行中的分享才连中继
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))

    async def until(want: bool) -> bool:
        for _ in range(100):
            if svc.link.connected == want:
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        assert await until(True)
        for _ in range(40):  # 事件在连上那一拍里发，等它落进观察者
            if flips:
                break
            await asyncio.sleep(0.05)
        assert flips == [(True, "active")], flips
        await relay.stop()  # 中继掉线：分享仍是进行中，连接态翻回断开
        assert await until(False)
        for _ in range(40):
            if len(flips) >= 2:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # 之后每次重连失败（一直 False）都不该再发：只在真翻转时发
        assert flips == [(True, "active"), (False, "offline")], flips
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)


async def test_link_tunes_socket_after_connect(on, monkeypatch):
    """共享算力 relay 长连接和中继同属国内到 Cloudflare 的长线：连上后也要设「无 ACK 就断」内核选项。"""
    import pam.compute_share.link as lk

    seen = []
    monkeypatch.setattr(lk, "tune_socket", lambda ws: seen.append(ws) or ["x"])
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        await rpc(on).call("share.create", {"mode": "unlimited"})
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.05)
        assert len(seen) >= 1
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


async def test_link_moves_to_next_relay_when_first_is_down(on):
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = ["http://127.0.0.1:9", url], "http://127.0.0.1:9"  # 第一个连不上
    svc.create("", {"total_tokens": 1000})  # 有分享才连中继
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        assert svc.link.connected and svc.relay_url() == url
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()



async def test_link_follows_egress_proxy_and_falls_back_to_direct(on, monkeypatch):
    """分享方连共享算力中继和 Core 连中继同一套出口：先走 [llm] egress_proxy，出口不通连续 FALLBACK_AFTER 次后改直连，照样连上。"""
    import pam.compute_share.link as lk

    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url
    on.cfg.egress_proxy, on.cfg.relay_proxy = "socks5h://127.0.0.1:9", ""  # 9 口没人听：出口代理连不上
    used = []
    orig = aiohttp.ClientSession.ws_connect

    def spy(self, *a, **k):
        used.append("proxy" if type(self.connector).__name__ == "ProxyConnector" else "direct")
        return orig(self, *a, **k)

    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", spy)
    monkeypatch.setattr(lk, "BACKOFF_START", 0.01)  # 不等退避
    monkeypatch.setattr(lk, "MAX_BACKOFF", 0.02)
    svc.create("", {"total_tokens": 1000})  # 有分享才连中继
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        for _ in range(200):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        assert svc.link.connected
        assert used[:lk.FALLBACK_AFTER + 1] == ["proxy"] * lk.FALLBACK_AFTER + ["direct"]
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


def test_link_direct_mode_skips_egress(on):
    from pam.mesh.relay_link import relay_routes

    on.cfg.egress_proxy, on.cfg.relay_proxy = "socks5h://127.0.0.1:18830", "direct"
    assert relay_routes(on.cfg) == [None]
    on.cfg.relay_proxy = ""
    assert relay_routes(on.cfg) == ["socks5h://127.0.0.1:18830", None]

# ---------- 端到端：假 relay + 假上游（真 LLMClient） ----------
async def test_new_share_redeemable_after_reconnect(on):
    """重连窗口期创建的口令，relay 重连后 sync_frame 覆盖，立刻可兑换。（W7 回归）"""
    relay = FakeRelay()
    url = await relay.start()
    svc = on.compute_share
    svc.relays, svc.relay = [url], url

    # 先不连 relay，在断线窗口期创建口令
    assert not svc.link.connected
    s = await rpc(on).call("share.create", {"mode": "unlimited"})
    # push() 连不上：帧存入 _pending，还没发给 relay
    assert any(f.get("t") == "share.put" for f in svc.link._pending)

    # 现在连上 relay
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        assert svc.link.connected
        await asyncio.sleep(0.05)  # sync_frame 发完

        # _pending 被清空（sync_frame 已覆盖）
        assert svc.link._pending == []

        # relay 已知道这个口令，可以兑换
        import aiohttp as _h
        async with _h.ClientSession() as h:
            r = await h.post(f"{url}/share/redeem", json={"code": s["code"], "device_id": "dev-test-1"})
            assert r.status == 200, f"兑换失败 {r.status}: {await r.text()}"
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()


async def _fake_upstream():
    async def chat(req: web.Request):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        for t in ("你好", "，我是分享方的模型"):
            await resp.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': t}}]}, ensure_ascii=False)}\n\n".encode())
        await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":20}}\n\ndata: [DONE]\n\n')
        await resp.write_eof()
        return resp

    a = web.Application()
    a.router.add_post("/v1/chat/completions", chat)
    async def models(_r):
        return web.json_response({"data": []})

    a.router.add_get("/v1/models", models)
    runner = web.AppRunner(a)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"


async def share_e2e(app, log=lambda *_: None) -> list[tuple]:
    """create → 兑换 → 请求 → 超限 429 → revoke 后 401；返回 [(步骤, HTTP 状态, 摘要)]。scripts 和测试共用。"""
    up, base = await _fake_upstream()
    app.cfg.providers = [Provider(name="strata-local", base_url=base, models=["*"])]
    app.cfg.probe_ttl_s = 0
    app.llm = LLMClient(app.cfg)
    relay = FakeRelay()
    url = await relay.start()
    svc = app.compute_share
    svc.relay = url
    app.modules.set("compute_share", True)
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    steps: list[tuple] = []
    try:
        s = await rpc(app).call("share.create", {"label": "e2e", "limits": {"daily_tokens": 100, "max_members": 2}})
        steps.append(("share.create", 200, s["code"]))
        for _ in range(100):
            if svc.link.connected:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        async with aiohttp.ClientSession() as h:
            r = await h.post(f"{url}/share/redeem", json={"code": "FAMILIAR-0000-0000-0000-0000", "device_id": "dev-recv-1"})
            steps.append(("redeem 错口令", r.status, (await r.json())["error"]["message"]))
            r = await h.post(f"{url}/share/redeem", json={"code": s["code"].lower(), "device_id": "dev-recv-1"})
            tok = (await r.json())["token"]
            steps.append(("redeem", r.status, "拿到会话 token"))
            hdr = {"Authorization": f"Bearer {tok}"}
            body = {"messages": [{"role": "user", "content": "你好"}], "stream": True}
            for i in (1, 2, 3):
                r = await h.post(f"{url}/share/v1/chat/completions", json=body, headers=hdr)
                raw = await r.text()
                if r.status == 200:
                    text = "".join(c["choices"][0]["delta"].get("content", "") for c in
                                   (json.loads(x[5:]) for x in raw.split("\n") if x.startswith("data: {")) if c.get("choices"))
                    usage = [json.loads(x[5:])["usage"] for x in raw.split("\n") if '"usage"' in x][0]
                    steps.append((f"请求 {i}", 200, f"{text} | usage {usage['total_tokens']}"))
                else:
                    steps.append((f"请求 {i}", r.status, json.loads(raw)["error"]["message"]))
            await rpc(app).call("share.revoke", {"share_id": s["share_id"]})
            await asyncio.sleep(0.1)
            r = await h.post(f"{url}/share/v1/chat/completions", json=body, headers=hdr)
            steps.append(("revoke 后请求", r.status, (await r.json())["error"]["message"]))
        u = await rpc(app).call("share.usage", {"share_id": s["share_id"]})
        steps.append(("share.usage", 200, f"status={u['status']} today={u['today_tokens']} members={u['members']}"))
        for st in steps:
            log(*st)
        return steps
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()
        await up.cleanup()
        await app.llm.aclose()


async def test_e2e_fake_relay(app):
    steps = await share_e2e(app)
    st = {name: (code, msg) for name, code, msg in steps}
    assert re.match(codes.CODE_RE, st["share.create"][1])
    assert st["redeem 错口令"][0] == 401 and st["redeem"][0] == 200
    assert st["请求 1"] == (200, "你好，我是分享方的模型 | usage 50") and st["请求 2"][0] == 200
    assert st["请求 3"][0] == 429 and "今天的额度已用完" in st["请求 3"][1]
    assert st["revoke 后请求"][0] == 401
    assert "status=revoked today=100" in st["share.usage"][1]


async def _friend_tiers(on, fake_llm, tiers) -> list[int]:
    from pam.model import model_gate

    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {})
    mid = svc.store.redeem(s["share_id"], "dev1")
    seen = []

    async def hook(_m):
        seen.append(model_gate.priority())

    fake_llm.hook = hook
    for i, tier in enumerate(tiers):
        out = await run_req(on, req(s["share_id"], mid, rid=f"t{i}", **({"pam_tier": tier} if tier else {})))
        assert out[-1]["t"] == "end", out
    return seen


async def test_friend_request_takes_tier_from_receiver(on, fake_llm, monkeypatch):
    """朋友经中继来的请求带接收方那边的档位（pam_tier）：分享方的模型门按它和自己的请求同档排；不带 / 认不出的按交办。
    任务准入闸门（R-07）之后默认给朋友的档位封顶在第 3 档（见下一个用例）；这一条是 model.share_max_tier = "user"（不封顶）时的旧行为，断言原样保留。"""
    from pam.model import model_gate

    real = model_gate.pol
    monkeypatch.setattr(model_gate, "pol", lambda k, d: "user" if k == "share_max_tier" else real(k, d))
    seen = await _friend_tiers(on, fake_llm, ("user", "background", None, "root"))
    assert seen == [model_gate.USER, model_gate.IDLE, model_gate.DELEGATED, model_gate.DELEGATED]


async def test_friend_request_tier_is_capped_at_third_tier_by_default(on, fake_llm):
    """R-07：朋友自报的 pam_tier 在分享方这边最高按第 3 档（定时 / 主动）排，不能挤占分享方本机用户的当面（1）和交办（2）；更靠后的照旧。"""
    from pam.model import model_gate

    seen = await _friend_tiers(on, fake_llm, ("user", "delegated", "event", "background", None, "root"))
    assert seen == [model_gate.SCHEDULED, model_gate.SCHEDULED, model_gate.EVENT, model_gate.IDLE, model_gate.SCHEDULED, model_gate.SCHEDULED]
    assert min(seen) == model_gate.SCHEDULED > model_gate.DELEGATED > model_gate.USER


async def test_preempted_friend_request_tells_friend_owner_is_busy(on, fake_llm):
    """朋友的请求被分享方当面说话撤下、排回去重做：朋友那端收到一帧「分享方正忙，稍后继续」（chunk 顶层 pam_notice，不进正文），之后照常出字。"""
    from pam.model import model_gate
    from pam.compute_share.forward import BUSY_NOTICE

    svc, r = on.compute_share, rpc(on)
    s = await r.call("share.create", {})
    mid = svc.store.redeem(s["share_id"], "dev1")

    async def hook(_m):
        await model_gate.preempt_cb()()  # 门里撤下时就是这样叫的

    fake_llm.hook = hook
    out = await run_req(on, req(s["share_id"], mid, rid="p1", pam_tier="background"))
    notes = [f["data"] for f in out if f["t"] == "chunk" and "pam_notice" in f["data"]]
    assert [n["pam_notice"] for n in notes] == [BUSY_NOTICE] and notes[0]["choices"][0]["delta"] == {}
    assert out[-1]["t"] == "end"
    assert model_gate.preempt_cb() is None


# ---------- 满池反例：连接 / 保活判定走有界读通道 ----------
async def test_share_link_full_read_pool_keeps_pending_and_retries_without_hot_loop(on, monkeypatch):
    """模块缓存过期 + 读槽全部被占：_beat 的授权/分享判定经 control_read 失败时不能把 ControlReadBusy
    抛给 every_s=0 的拍循环（每拍立即重试），也不能清掉待发队列；读槽归还后照常连上并清空队列。"""
    import time

    import pam.compute_share.link as lk
    from pam.store.db import READ_POOL

    monkeypatch.setattr("pam.store.db.CONTROL_READ_SECONDS", 0.05)
    monkeypatch.setattr(lk, "IDLE_S", 0.05)
    relay = FakeRelay()
    url = await relay.start()
    svc, db = on.compute_share, on.db
    svc.relays, svc.relay = [url], url
    svc.create("", {"total_tokens": 1000})
    pending_before = list(svc.link._pending)
    assert pending_before and any(f.get("t") == "share.put" for f in pending_before)  # 还没连上，share.put 留在待发队列
    on.modules._cache = (0.0, {})
    on.modules._choice_epoch_cache = (0.0, {})

    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    reserve = db._loop_reader.get_nowait()
    stop = asyncio.Event()
    task = asyncio.ensure_future(svc.link.run(stop))
    try:
        await asyncio.sleep(0.3)
        beats = next((row["beats"] for row in on.job_manager.bg.status()["loops"] if row["name"] == "share_link"), 0)
        assert 1 <= beats <= 10, f"读忙时拍循环应立即重试成热循环（{beats} 拍 / 0.3 s）"
        failures = [f for f in on.job_manager.bg.status()["failures"] if f["name"] == "share_link"]
        assert failures == []  # ControlReadBusy 被 _beat 收口，不进后台失败账
        assert not svc.link.connected and svc.link._pending  # 队列原地保留，没有丢待发帧
        assert any(f.get("t") == "share.put" for f in svc.link._pending)

        for reader in readers:
            db._readers.put_nowait(reader)
        db._loop_reader.put_nowait(reserve)
        readers.clear()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not (svc.link.connected and not svc.link._pending):
            await asyncio.sleep(0.05)
        assert svc.link.connected and svc.link._pending == []  # 读槽恢复后连上，sync 覆盖待发队列
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)
        if readers:
            for reader in readers:
                db._readers.put_nowait(reader)
            db._loop_reader.put_nowait(reserve)
        await relay.stop()


async def test_share_link_keepalive_unconfirmed_auth_closes_instead_of_sharing(on, monkeypatch):
    """已连上后授权读不确认（ControlReadBusy）：不能当成还开着继续挂在中继上，立即断开并保留待发队列。"""
    import pam.compute_share.link as lk
    from pam.store.db import ControlReadBusy

    svc = on.compute_share
    svc.relays, svc.relay = ["http://127.0.0.1:9"], "http://127.0.0.1:9"
    svc.create("", {"total_tokens": 1000})
    pending_before = list(svc.link._pending)
    assert pending_before

    class WS:
        closed = False
        closes = 0

        async def close(self):
            self.closes += 1
            self.closed = True

    ws = WS()
    svc.link.ws = ws

    async def busy(*args, **kwargs):
        raise ControlReadBusy("pool saturated")

    monkeypatch.setattr(on.db, "control_read", busy)
    monkeypatch.setattr(lk, "PING_S", 0.01)
    await asyncio.wait_for(svc.link._keepalive(ws, svc.relay_url()), 3)
    assert ws.closed and ws.closes == 1 and not svc.link.connected
    assert svc.link._pending == pending_before  # 待发队列不动，等下一轮重连 sync 覆盖 / 补发


async def test_share_link_gate_prefetches_modules_off_loop_and_keeps_edition_on_main(on, monkeypatch):
    """判定用的 modules 缓存经 control_read 在受控线程读；edition 的判定/结算副作用仍发生在主线程。"""
    import threading

    import pam.compute_share.link as lk
    from pam.conf import edition

    svc = on.compute_share
    monkeypatch.setattr(svc, "relay_url", lambda: "")
    svc.link._pending.append({"t": "share.put", "share": {}})
    on.modules._cache = (0.0, {})
    on.modules._choice_epoch_cache = (0.0, {})
    on.modules._edition_seen = None
    main = threading.get_ident()
    reads, edition_calls = [], []
    real_kv, real_unrestricted = on.db.kv_get, edition.unrestricted

    def track_kv(key, default=None):
        if key in ("modules.overrides", "modules.choice_epochs", "modules.edition_seen"):
            reads.append((key, threading.get_ident()))
        return real_kv(key, default)

    def track_unrestricted():
        edition_calls.append(threading.get_ident())
        return real_unrestricted()

    monkeypatch.setattr(on.db, "kv_get", track_kv)
    monkeypatch.setattr(edition, "unrestricted", track_unrestricted)
    monkeypatch.setattr(lk, "IDLE_S", 0.01)
    svc.link._st = {"delay": lk.BACKOFF_START, "idx": 0, "fails": 0}
    assert await asyncio.wait_for(svc.link._beat(asyncio.Event(), [None], {}), 2) == 0.0
    assert all(tid != main for k, tid in reads if k in ("modules.overrides", "modules.choice_epochs"))
    assert any(k in ("modules.overrides", "modules.choice_epochs") for k, _ in reads)
    assert edition_calls and all(tid == main for tid in edition_calls)
