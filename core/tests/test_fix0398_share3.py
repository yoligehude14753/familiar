# 干什么：0.3.9.28 共享算力复验（share3）修的几处——
#   分享的两种方式（按 token 三类 1:1 计且分开显示 / 不限量最多给机器名额一半的并发）；
#   D1 分享方回 owner_limit 时按原话说清是额度不够、用完还是正忙；D2 管线不把角色默认模型钉在第一位；D3 后台回合不改「正在使用」。
# 怎么跑：cd core && uv run pytest tests/test_fix0398_share3.py
import asyncio
import json

import httpx
import pytest

from pam.compute_share.forward import cached_of
from pam.compute_share.store import check_limits
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, share_scope
from pam.model.model_errors import explain, share_kind
from pam.jobs.pipeline import Workflow, obj
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)  # 测试 app 没配模型后端
    return app


async def run_req(app, sid, mid, rid="r1"):
    out: list[dict] = []

    async def send(f):
        out.append(f)

    await app.compute_share.forward.handle(rid, {"t": "req", "id": rid, "share_id": sid, "member_id": mid,
                                                 "body": {"messages": [{"role": "user", "content": "你好"}]}}, send)
    return out


# ---------- 不限量：并发 1 到机器名额的一半 ----------
def test_unlimited_concurrency_capped():
    assert check_limits({}, "unlimited", max_conc=2)["limits"]["concurrency"] == 2  # 不填给上限
    assert check_limits({"concurrency": 2}, "unlimited", max_conc=2)["limits"]["concurrency"] == 2
    with pytest.raises(ValueError, match="最多给 2 个并发"):
        check_limits({"concurrency": 3}, "unlimited", max_conc=2)
    with pytest.raises(ValueError, match="最多给 2 个并发"):  # 按 token 分也按本机名额算上限（N-D27-09）
        check_limits({"concurrency": 9}, "quota", max_conc=2)
    assert check_limits({}, "quota", max_conc=2)["limits"]["concurrency"] == 2


async def test_unlimited_cap_is_half_of_machine_slots(on, monkeypatch):
    svc = on.compute_share
    monkeypatch.setattr(svc, "machine_slots", lambda: 6)
    assert svc.unlimited_cap() == 3
    r = Rpc(on, background=lambda c: None)
    host = (await r.call("share.list", {}))["host"]
    assert host["machine_slots"] == 6 and host["unlimited_max_concurrency"] == 3
    with pytest.raises(RpcError) as e:
        await r.call("share.create", {"mode": "unlimited", "limits": {"concurrency": 4}})
    assert e.value.code == "bad_request"
    s = await r.call("share.create", {"mode": "unlimited", "limits": {"concurrency": 3}})
    monkeypatch.setattr(svc, "machine_slots", lambda: 2)  # 名额后来变小：改备注不拦，改并发才按新上限查
    await r.call("share.update", {"share_id": s["share_id"], "label": "改个备注"})
    with pytest.raises(RpcError):
        await r.call("share.update", {"share_id": s["share_id"], "limits": {"concurrency": 2}})
    monkeypatch.setattr(svc, "machine_slots", lambda: 1)
    assert svc.unlimited_cap() == 1  # 至少 1


def test_machine_slots_falls_back_to_provider_concurrency(on):
    svc = on.compute_share
    provs = on.cfg.providers_for(svc.model())
    assert provs
    assert svc.machine_slots() >= 1
    provs[0].concurrency = 6  # 模型门不在时按后端自己配的
    try:
        from pam.model import model_gate  # noqa: F401  模型门在时以它为准，这里不再断言具体数
    except ImportError:
        assert svc.machine_slots() == 6 and svc.unlimited_cap() == 3


# ---------- 按 token 分：三类 1:1 计、分开显示 ----------
def test_cached_tokens_from_usage():
    assert cached_of({"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 60}}) == 60
    assert cached_of({"prompt_tokens": 100, "prompt_cache_hit_tokens": 40}) == 40  # DeepSeek
    assert cached_of({"prompt_tokens": 100}) == 0
    assert cached_of({"prompt_tokens_details": None}) == 0


async def test_usage_split_counts_cached_once(on, fake_llm, monkeypatch):
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 10_000})
    mid = svc.store.redeem(s["share_id"], "dev1")
    orig = fake_llm.chat

    async def chat(messages, **kw):
        res = await orig(messages, **kw)
        res.usage = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 70}}
        return res

    monkeypatch.setattr(fake_llm, "chat", chat)
    out = await run_req(on, s["share_id"], mid)
    assert out[-1]["usage"]["total_tokens"] == 120 and out[-1]["usage"]["prompt_tokens_details"]["cached_tokens"] == 70
    assert svc.store.used(s["share_id"]) == (120, 120)  # 命中缓存的也按 1:1 扣，但只算一次
    one = svc.summary(svc.store.get(s["share_id"]))
    assert one["tokens_split"] == {"prefill": 30, "cached": 70, "decode": 20} and sum(one["tokens_split"].values()) == one["total_tokens"]
    m = svc.usage(s["share_id"])["member_usage"][0]
    assert m["cached_tokens"] == 70 and m["total_tokens"] == 120


# ---------- D1：owner_limit 按分享方原话分开说 ----------
def _relay_err(msg: str, reason: str | None = None) -> str:
    return json.dumps({"error": {"code": "owner_limit", "message": msg, "type": "familiar_share", **({"reason": reason} if reason else {})}}, ensure_ascii=False)


def test_owner_limit_says_which_limit():
    short = _relay_err("剩余额度不够这次请求（还剩约 80 额度，这次约要 20676）", "owner_quota_short")
    assert share_kind(short) == "share_short"
    assert "额度剩得不多" in explain(short)["message"]
    assert share_kind(_relay_err("这个分享的总额度已用完（10000 额度）", "total_limit")) == "share_total"
    assert share_kind(_relay_err("今天的额度已用完（每天 500 额度），明天 0 点（北京时间）恢复", "daily_limit")) == "share_daily"
    busy = _relay_err("分享方的模型正忙（给分享方自己留了并发），请稍后再试")
    assert share_kind(busy) == "share_owner_busy"
    # 只认原因码：话说得再像额度，没有 reason 就是通用「正忙」
    assert share_kind(_relay_err("剩余额度不够这次请求")) == "share_owner_busy" and share_kind(_relay_err("今天的额度已用完")) == "share_owner_busy"
    nm = json.dumps({"error": {"code": "owner_error", "message": "分享方这台电脑没有能用的模型", "reason": "no_model", "type": "familiar_share"}}, ensure_ascii=False)
    assert share_kind(nm) == "share_owner_no_model"
    assert share_kind(nm.replace(', "reason": "no_model"', "")) == "share_owner_error"
    assert "额度" not in explain(busy)["message"]


# ---------- D2：管线不钉角色默认模型 ----------
async def test_pipeline_leaves_role_default_to_candidates(app, fake_llm, monkeypatch):
    seen: list[str | None] = []
    orig = fake_llm.chat

    async def chat(messages, **kw):
        seen.append(kw.get("model"))
        return await orig(messages, **kw)

    monkeypatch.setattr(fake_llm, "chat", chat)
    fake_llm.push('{"n": 1}')
    assert await Workflow(app, "t").model("s", role="chat", task="t", schema=obj({"n": {"type": "integer"}})) == {"n": 1}
    assert seen and seen[0] is None  # 不传 model：llm.candidates 按来源顺序排，后台的筛选 / 排序才生效


# ---------- D3：后台回合不改「正在使用」 ----------
async def test_background_turn_does_not_move_in_use(tmp_path):
    c = load_config(tmp_path)
    c.providers = [Provider("p", "http://p/v1", None, ["*"])]
    c.probe_ttl_s = 0
    body = ("data: " + json.dumps({"model": "m", "choices": [{"index": 0, "delta": {"content": "好"}, "finish_reason": "stop"}]}) + "\n\ndata: [DONE]\n\n").encode()
    client = LLMClient(c, transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})))

    async def turn(origin: str):
        share_scope(origin)
        return await client.chat([{"role": "user", "content": "hi"}], role="chat")

    await asyncio.ensure_future(turn("proactive"))
    assert "chat" not in client.served
    await asyncio.ensure_future(turn("chat"))
    assert client.served["chat"][1] == "p"
