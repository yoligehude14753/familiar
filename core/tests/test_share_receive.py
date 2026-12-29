# 共享算力·接收方（model_sources type=share，share_receive.py）：本机起一个假中继（按 CONTRACT「共享算力 v1」验设备签名），
# 覆盖兑换先预览再加入、token 只存密文、请求带签名、额度用完冷却并切下一个来源、被踢后标出来要重新输口令、模块关着不可用。
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time

import pytest
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from pam.conf import familiar_env
from pam.app import App
from pam.conf.config import PLATFORM, Provider, load_config
from pam.model.llm import LLMClient, LLMError
import pam.model.model_sources  # noqa: F401  预热：先加载 model_sources，避免 share_receive↔share_relay 的收集期循环导入
from pam.model.share_receive import norm_code, pretty_code

CODE = "FAMILIAR-7KQ2-M9XD-4HTP-R3WB"
TOKEN = "pst_owner_" + "ab" * 32


def _b64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeRelay:
    def __init__(self):
        self.mode = "ok"  # ok / daily_limit / kicked
        self.chats: list[dict] = []
        self.redeems: list[dict] = []
        self.left = 0
        self.sig_paths: list[str] = []
        self.token = TOKEN
        self.chat_hook = None

    async def flaky_gate(self) -> web.Response | None:
        """前 self.flaky 次请求：504 owner_timeout 或卡住不回（触发客户端读超时）"""
        if getattr(self, "flaky", 0) > 0:
            self.flaky -= 1
            if getattr(self, "flaky_kind", "504") == "hang":
                await asyncio.sleep(5)
            return self.err(504, "owner_timeout", "分享方 30 秒没回")
        return None

    async def verify(self, req: web.Request, body: bytes) -> None:
        h = req.headers
        self.nonces = getattr(self, "nonces", []) + [h["X-Familiar-Nonce"]]
        pub = _b64u(h["X-Familiar-Pub"])
        assert h["X-Familiar-Device"] == base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower()
        assert abs(int(h["X-Familiar-Ts"]) - time.time()) <= 300
        msg = f"familiar-share-v1\n{req.method}\n{req.path}\n{h['X-Familiar-Ts']}\n{h['X-Familiar-Nonce']}\n{hashlib.sha256(body).hexdigest()}"
        Ed25519PublicKey.from_public_bytes(pub).verify(_b64u(h["X-Familiar-Sig"]), msg.encode())  # 签错抛 InvalidSignature → 500
        self.sig_paths.append(req.path)

    def err(self, status: int, code: str, message: str, reason: str | None = None) -> web.Response:
        return web.json_response({"error": {"code": code, "message": message, "type": "familiar_share", **({"reason": reason} if reason else {})}}, status=status)

    def authed(self, req) -> bool:
        return req.headers.get("Authorization") == f"Bearer {self.token}"

    async def redeem(self, req):
        raw = await req.read()
        await self.verify(req, raw)
        p = json.loads(raw)
        self.last_redeem = p
        if (g := await self.flaky_gate()) is not None:
            return g
        self.redeems.append(p)
        self.devices = getattr(self, "devices", []) + [req.headers["X-Familiar-Device"]]
        if getattr(self, "full", False):
            return self.err(429, "redeemers_full", "这个共享的人数满了")
        if self.mode == "approval":  # 分享方开了「要我同意」：前两次 202，之后同意
            if len(self.redeems) <= 2:
                return web.json_response({"error": {"code": "pending", "message": "已发给对方确认，同意后自动生效", "type": "familiar_share"},
                                          "expires_at": int(time.time() * 1000) + 600_000}, status=202)
        if p.get("code") != CODE:
            return self.err(403, "wrong_code", "口令不对")
        return web.json_response({"token": self.token, "share_id": "sh_0123456789ab", "label": "老王", "models": ["qwen3-235b"],
                                  "limits": {"daily_tokens": 200000, "expires_at": int(time.time()) + 7 * 86400, "concurrency": 2},
                                  "usage": {"today": 1000, "total": 5000}, "owner_online": True})

    async def peek(self, req):
        """兑换前确认：只回分享信息，不建成员、不发 token。peek_on=False 时当旧中继（没有这个接口）。"""
        raw = await req.read()
        if not getattr(self, "peek_on", False):
            return self.err(404, "not_found", "没有这个地址")
        await self.verify(req, raw)
        self.peeks = getattr(self, "peeks", 0) + 1
        if json.loads(raw).get("code") != CODE:
            return self.err(403, "wrong_code", "口令不对")
        return web.json_response({"share_id": "sh_0123456789ab", "label": "老王", "mode": "quota",
                                  "limits": {"daily_tokens": 200000, "expires_at": int(time.time()) + 7 * 86400, "concurrency": 2},
                                  "usage": {"today": 1000, "total": 5000}, "owner_online": True, "joined": False})

    async def chat(self, req):
        raw = await req.read()
        await self.verify(req, raw)
        if self.chat_hook is not None:
            hooked = await self.chat_hook(self, req, raw)
            if hooked is not None:
                return hooked
        if not self.authed(req):
            return self.err(401, "invalid_token", "共享已失效，请重新输入口令")
        if (g := await self.flaky_gate()) is not None:
            return g
        if self.mode == "daily_limit":
            return self.err(429, "daily_limit", "今天的共享额度用完了，明天 0 点恢复")
        if self.mode == "owner_limit":
            return self.err(429, "owner_limit", "剩余额度不够这次请求（还剩约 300 额度）", "owner_quota_short")
        if self.mode == "owner_limit_text_only":  # 旧版分享方 / 通道：只有原话、没有原因码——不再按话猜
            return self.err(429, "owner_limit", "剩余额度不够这次请求（还剩约 300 token）")
        if self.mode == "kicked":
            return self.err(401, "kicked", "分享方已把你移出这个共享")
        if self.mode == "owner_daily":  # 分享方 Core 自己判的今日额度用完（中继原样带它的原话）
            return self.err(429, "owner_limit", "今天的额度已用完（每天 500 额度），明天 0 点（北京时间）恢复", "daily_limit")
        if self.mode == "relay_down":  # 中继整体用不了（CF 额度用完）：不是中继的错误格式
            return web.Response(status=503, text="<html>error code: 1027</html>", content_type="text/html")
        if self.mode == "notice":  # 分享方本机满在排队：先来一块带 pam_notice 的空块，再出字
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            await resp.write('data: {"choices":[{"index":0,"delta":{}}],"pam_notice":"分享方那边正忙，你排在下一个，稍等…"}\n\n'.encode())
            self.notice_sent = True
            await asyncio.sleep(0.2)
            await resp.write('data: {"choices":[{"index":0,"delta":{"content":"来自老王"}}]}\n\ndata: [DONE]\n\n'.encode())
            await resp.write_eof()
            return resp
        if self.mode in ("total_limit", "owner_offline", "revoked"):
            st = {"total_limit": 429, "owner_offline": 503, "revoked": 401}[self.mode]
            return self.err(st, self.mode, {"total_limit": "共享额度已用完", "owner_offline": "分享方现在不在线", "revoked": "分享方已停止这个共享"}[self.mode])
        self.queue_tickets = getattr(self, "queue_tickets", []) + [req.headers.get("X-Familiar-Queue")]
        if getattr(self, "busy_n", 0) > 0:  # 并发满：前 busy_n 次 429 busy（带 Retry-After 和排位）
            self.busy_n -= 1
            e = {"code": "busy", "message": "同时请求太多，请稍后再试", "type": "familiar_share"}
            if getattr(self, "ahead", None) is not None:
                e["ahead"] = self.ahead
            return web.json_response({"error": e}, status=429, headers={"Retry-After": "0"})
        if self.mode == "stream_kicked":  # 出到一半被踢：流里发 {"error":…} 后结束
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            await resp.write(b'data: {"choices":[{"index":0,"delta":{"content":"\xe5\x86\x99"}}]}\n\n')
            await resp.write('data: {"error":{"code":"kicked","message":"分享方已把你移出这个共享","type":"familiar_share"}}\n\n'.encode())
            await resp.write_eof()
            return resp
        body = json.loads(raw)
        self.req_ids = getattr(self, "req_ids", []) + [req.headers.get("X-Familiar-Req")]
        if getattr(self, "stall_n", 0) > 0:  # 请求卡在路上：头 stall_n 个请求一块数据都不回（接收方放弃时连接断开，处理器随之取消）
            self.stall_n -= 1
            await asyncio.sleep(60)
        if getattr(self, "slow", 0):  # 分享方很久才回第一块（中继要等它回才给响应头）
            await asyncio.sleep(self.slow)
        self.chats.append(body)
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "来自老王"}, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    async def quota(self, req):
        await self.verify(req, b"")
        if not self.authed(req):
            return self.err(401, "invalid_token", "共享已失效")
        return web.json_response({"share_id": "sh_0123456789ab", "label": "老王", "limits": {"daily_tokens": 200000},
                                  "usage": {"today": 18000, "total": 90000}, "device_usage": {"today": 18000, "total": 18000},
                                  "owner_online": getattr(self, "online", True), "revoked": False})

    async def leave(self, req):
        await self.verify(req, await req.read())
        self.left += 1
        return web.json_response({})

    async def cancel(self, req):
        await self.verify(req, await req.read())
        assert self.authed(req)
        self.canceled = getattr(self, "canceled", []) + [req.headers.get("X-Familiar-Req")]
        return web.json_response({})


class FakeOpenAI:
    async def chat(self, req):
        body = await req.json()
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "来自 DeepSeek"},
                                                                       "finish_reason": "stop"}]})

    async def models(self, req):
        return web.json_response({"data": []})


@pytest.fixture
async def relay():
    fr, fo = FakeRelay(), FakeOpenAI()
    wa = web.Application()
    wa.router.add_post("/share/redeem", fr.redeem)
    wa.router.add_post("/share/peek", fr.peek)
    wa.router.add_post("/share/v1/chat/completions", fr.chat)
    wa.router.add_get("/share/v1/quota", fr.quota)
    wa.router.add_post("/share/leave", fr.leave)
    wa.router.add_post("/share/v1/cancel", fr.cancel)
    wa.router.add_post("/ds/v1/chat/completions", fo.chat)
    wa.router.add_get("/ds/v1/models", fo.models)
    runner = web.AppRunner(wa, handler_cancellation=True)  # 接收方断开时取消处理器（stall_n 的注释所说），收尾不必等满卡住的 60 s
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fr.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fr
    await runner.cleanup()


@pytest.fixture
async def mapp(tmp_path, relay, monkeypatch):
    cfg = load_config(tmp_path / "pam")
    familiar_env.update(cfg.data_dir, {"PAM_SHARE_RELAY_URL": relay.url})  # 通道地址写在 familiar.env 里
    cfg.probe_ttl_s = 0
    cfg.max_retries = 0
    a = App(cfg, llm_factory=LLMClient)
    a.db.ensure_epoch()  # 不跑整套 init：只补启动时 core.epoch 服务做的这步，stream v2 开流要 epoch
    a.modules.set("share_receive", True)

    async def call(method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(a, "_test_rpc"):
            a._test_rpc = Rpc(a, background=lambda c: None)
        return await a._test_rpc.call(method, params)

    a.call = call
    yield a
    await a.llm.aclose()
    await a.close()


async def redeem_and_add(a) -> str:
    r = await a.call("models.share_redeem", {"code": "familiar 7kq2-m9xd-4htp-r3wb", "name": "我的 Mac"})
    assert r["ok"] and r["label"] == "老王" and r["models"] == ["qwen3-235b"] and r["today_left"] == 199000
    v = await a.call("models.share_add", {"pending_id": r["pending_id"]})
    return v["id"]


def test_code_normalize():
    assert norm_code("familiar 7kq2-m9xd-4htp-r3wb") == "7KQ2M9XD4HTPR3WB"
    assert norm_code("FAMILIAR-0O1I-LLLL-0000-AAAA") == "001111110000AAAA"
    assert norm_code("FAMILIAR-XXXX") is None and norm_code("FAMILIAR-UUUU-UUUU-UUUU-UUUU") is None  # U 不在 Crockford 里
    assert pretty_code("7kq2m9xd4htpr3wb") == CODE


def test_find_code_reads_share_url_and_plain_code():
    """分享方给的是整条一次性链接（share.create 的 share_url）：Core 这边整条粘进来就能兑换，不用用户自己剪口令。"""
    from pam.model.share_receive import find_code

    for text in (CODE, CODE.lower(), f"  {CODE}  ",
                 f"https://familiar.yoliyoli.uk/s#{CODE}",
                 f"https://familiar.yoliyoli.uk/s?channel=official-cn#{CODE}",
                 f"https://familiar.yoliyoli.uk/s#{CODE}&from=%E5%B0%8F%E5%AE%87&amt=10M",
                 f"familiar://share?code={CODE}",
                 f"https://familiar.yoliyoli.uk/s#{CODE.replace('-', '%2D')}",  # 旧链接 / 被 URL 编码过
                 f"老王送你 10M 算力：https://familiar.yoliyoli.uk/s#{CODE} ，在 Familiar 里打开就行"):
        assert find_code(text) == CODE, text
    assert find_code("https://familiar.yoliyoli.uk/s#FAMILIAR-0000-0000-0000-0000") == "FAMILIAR-0000-0000-0000-0000"
    for bad in ("", "   ", None, "hello", "https://familiar.yoliyoli.uk/s", "FAMILIAR-XXXX"):
        assert find_code(bad) is None, bad



def test_find_code_accepts_hyphen_variants_and_historic_prefix():
    """屏幕 / 转发文本里的连字符常常不是 ASCII：U+2010…U+2013、U+2212、U+FF0D（全角 －）都当连字符，
    其中 U+2011 是旧版网页 keepCodeText 的产物（实际踩坑的就是它）；历史前缀（身份表的 share_code_prefixes）也认，输出一律规范化成 FAMILIAR-…。
    em dash（U+2014，破折号不是连字符）与全角斜杠（U+FF0F）不折：折了就是把非法口令猜成合法。"""
    from pam.compute_share.codes import HISTORIC_PREFIXES
    from pam.model.share_receive import find_code

    # 历史前缀不在这里写死：唯一真源是 core/src/pam/data/pre_rename_identity.json（改名再发生时测试跟着数据表走）
    old = HISTORIC_PREFIXES[0]
    assert old, "身份表的 share_code_prefixes 是空的：旧口令就没人认了"
    invite = "老王送了你 10M 的算力：FAMILIAR\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6 ，打开 Familiar 粘贴就能用"
    assert find_code(invite) == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    assert find_code("FAMILIAR\uff0dE8NV\uff0dPH5G\uff0dR4XP\uff0d2HH6") == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    assert find_code("FAMILIAR\u2010E8NV\u2012PH5G\u2013R4XP\u22122HH6") == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    # 历史前缀：光口令 / 夹在整段中文邀请里 / 深链（%E2%80%91 = U+2011）都认，输出规范化成当前前缀
    assert find_code(f"{old}-E8NV-PH5G-R4XP-2HH6") == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    assert find_code(f"Hi，我送了你 10M 的额度：{old}\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6 快点在 Familiar 里用吧") == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    assert find_code(f"familiar://share?code={old}%E2%80%91E8NV%E2%80%91PH5G%E2%80%91R4XP%E2%80%912HH6") == "FAMILIAR-E8NV-PH5G-R4XP-2HH6"
    # 前缀宽容不等于本体宽容
    assert find_code(f"{old}-E8NV-PH5G-R4XP") is None
    # 不折的两条
    assert find_code("FAMILIAR\u2014E8NV\u2014PH5G\u2014R4XP\u20142HH6") is None
    assert find_code("FAMILIAR\uff0fE8NV\uff0fPH5G\uff0fR4XP\uff0f2HH6") is None


def test_find_code_shape_scan_takes_hyphen_groups_not_spaces():
    """按形状扫（最后那一招）的组间分隔只能是连字符变体，不能是空白：真实口令的分组永远用连字符，
    一句话里的四个英文单词不是口令。空白手打的形态（familiar x524 0mva c7w1 e2qa）不靠形状扫描 ——
    find_code 第一行的 norm_code 就把空白全去掉命中了；那条路和一句英文分不开，所以另按内容判一次
    （_space_form_is_code_like：带空白的形态**必须有数字**才认）。审查 12-15。"""
    from pam.model.share_receive import find_code

    want = "FAMILIAR-X524-0MVA-C7W1-E2QA"
    for text in (
        # 整段中文邀请：口令前后是汉字 / 标点
        f"老王送你 10M 算力：{want}，在 Familiar 里粘贴就能用",
        f"{want}请收好",
        # 连字符变体：U+2011（旧版网页 keepCodeText 的产物）、U+2010…U+2013 / U+2212、全角 －
        "FAMILIAR\u2011X524\u20110MVA\u2011C7W1\u2011E2QA",
        "FAMILIAR\u2010X524\u20120MVA\u2011C7W1\u2013E2QA",
        "FAMILIAR\uff0dX524\uff0d0MVA\uff0dC7W1\uff0dE2QA",
        # 没有分隔符
        "FAMILIARX5240MVAC7W1E2QA",
        # 空白手打（大小写都行）：norm_code 去掉空白走更早那条路
        "familiar x524 0mva c7w1 e2qa",
        "FAMILIAR X524 0MVA C7W1 E2QA",
        # 链接（口令页 /s#…，后面还跟着 &amt=）
        "https://familiar.yoliyoli.uk/s#FAMILIAR-X524-0MVA-C7W1-E2QA&amt=10M",
    ):
        assert find_code(text) == want, text
    # 一位数字都没有的手打空格形态：Core 侧现在不认（审查 12-15 收紧）。
    # 理由：这类串和一句全大写英文在归一化层完全同形，Core 兜不住；手输由 Web 输入框的 findCode 负责（它按形状扫、不做内容判定）。
    assert find_code("FAMILIAR HKWQ PTHM RJXV BGSN") is None
    # 反证（基线返回 None）：英文散文里的四个单词 / 一副「正好 16 位、一位 O/I/L 都不用折」的空格串都不许被当成口令
    for prose in ("Familiar will work fine when used", "FAMILIAR will work fine when", "Familiar work fine when used",
                  "Familiar apps keep data safe", "APPS KEEP DATA SAFE"):
        assert find_code(prose) is None, prose
    # 带空白的「有数字」形态照认（正常手打口令不受影响）
    assert find_code("FAMILIAR X524 0MVA C7W1 E2QA") == want
    # 前缀前面紧贴字母数字的不是口令（拼在别的词里）
    assert find_code("XFAMILIAR-X524-0MVA-C7W1-E2QA") is None



async def test_redeem_preview_then_add_and_chat(mapp, relay):
    # 兑换只预览，不进顺序
    r = await mapp.call("models.share_redeem", {"code": CODE, "name": "我的 Mac"})
    assert r["ok"] and not any(s["kind"] == "share" for s in (await mapp.call("models.list", {}))["sources"])
    assert relay.redeems[0] == {"code": CODE, "name": "我的 Mac"}
    v = await mapp.call("models.share_add", {"pending_id": r["pending_id"]})
    sid = v["id"]
    assert v["sources"][0]["id"] == sid and v["sources"][0]["kind"] == "share"  # 排第一
    row = v["sources"][0]
    assert row["name"] == "老王" and row["model"] == "qwen3-235b" and row["today_cap"] == 200000 and row["in_use"]
    # token 不出现在 RPC 返回、kv 明文里；只在 0600 文件
    for blob in (json.dumps(v), mapp.db.kv_get("models.sources")):
        assert TOKEN not in blob
    assert mapp.model_sources.key_file(sid).read_text() == TOKEN
    # 真实请求：签名路径是中继上的 /share/v1/chat/completions，上游模型名是分享的模型
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自老王" and res.provider.startswith("share:")
    assert relay.chats[-1]["model"] == "qwen3-235b" and "/share/v1/chat/completions" in relay.sig_paths
    assert relay.chats[-1]["pam_tier"] == "delegated"  # 没设档位的对话类调用按交办；分享方按这一档排（docs/design/run-center.md）
    from pam.model import model_gate

    with model_gate.level(model_gate.USER):
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert relay.chats[-1]["pam_tier"] == "user"
    # pending 只能用一次
    with pytest.raises(Exception):
        await mapp.call("models.share_add", {"pending_id": r["pending_id"]})


async def test_redeem_accepts_the_link_the_sharer_copied(mapp, relay):
    """分享方 Core 的 share.create 给的是整条一次性链接 https://<站点>/s#<口令>：接收方整条粘进来就能预览 / 兑换，
    发到中继的是规范口令（不是整条链接），换回来的来源照常聊天；链接里带的 &from= / &amt= 不影响取口令。"""
    relay.peek_on = True
    link = f"https://familiar.yoliyoli.uk/s#{CODE}&from=%E8%80%81%E7%8E%8B&amt=10M"
    r = await mapp.call("models.share_redeem", {"code": link, "name": "我的 Mac"})
    assert r["ok"] and r["label"] == "老王" and r["mode"] == "quota"
    assert relay.redeems == [] and relay.peeks == 1  # 预览不兑换
    v = await mapp.call("models.share_add", {"pending_id": r["pending_id"]})
    assert v["sources"][0]["kind"] == "share"
    assert relay.redeems[-1] == {"code": CODE, "name": "我的 Mac"}  # 中继收到规范口令
    assert relay.last_redeem["code"] == CODE
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自老王"


async def test_one_shot_taken_is_not_a_dead_source(mapp, relay):
    """一次性链接被别人先兑换（redeemers_full）是「这条链接不能再兑了」，不是「我这个来源坏了」：
    已经在用的来源不因此冷却 / 失效，只是新的兑换被拒并说清要请对方再生成一条。"""
    import pam.model.share_receive as sr

    assert sr.cool_seconds("redeemers_full") is None and "redeemers_full" not in sr.DEAD
    sid = await redeem_and_add(mapp)
    relay.full = True
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r == {"ok": False, "code": "redeemers_full", "error": sr.ONE_SHOT_TAKEN}
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")  # 已经兑换过的那条照常用
    row = next(x for x in (await mapp.call("models.list", {}))["sources"] if x["id"] == sid)
    assert res.text == "来自老王" and row["in_use"] and not row["state"]


async def test_pending_approval_auto_adds(mapp, relay, monkeypatch):
    import asyncio

    import pam.model.model_sources as ms_mod
    monkeypatch.setattr(ms_mod, "APPROVAL_POLL", 0.05)
    relay.mode = "approval"
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"] is False and r["code"] == "pending" and r["error"] == "已发给对方确认，同意后自动生效" and r["expires_at"] > time.time()
    # 再点一次兑换不会多起一个后台任务
    await mapp.call("models.share_redeem", {"code": CODE})
    for _ in range(100):
        await asyncio.sleep(0.05)
        rows = [s for s in (await mapp.call("models.list", {}))["sources"] if s["kind"] == "share"]
        if rows:
            break
    assert len(rows) == 1 and rows[0]["name"] == "老王"
    assert len(set(relay.devices)) == 1  # 同一台设备重试
    # 和分享方 compute_share 同一把密钥
    assert (mapp.cfg.data_dir / "keys" / "share_ed25519.key").is_file() and not (mapp.cfg.data_dir / "keys" / "share.key").exists()


async def test_wrong_code_reports_reason(mapp, relay):
    r = await mapp.call("models.share_redeem", {"code": "FAMILIAR-0000-0000-0000-0000"})
    assert r == {"ok": False, "code": "wrong_code", "error": "口令不对"}
    r = await mapp.call("models.share_redeem", {"code": "FAMILIAR-1234"})
    assert r["ok"] is False and r["code"] == "bad_code"


async def test_redeem_prose_is_bad_code_and_sends_nothing(mapp, relay, monkeypatch):
    """散文不再被「find_code 认不出就按原文硬来」兜回中继：find_code 拒了就直接 bad_code，一个网络请求都不发。
    反证（改之前）：`code = find_code(code) or code` 把原文送回 norm_code，去空白正好凑成 16 位 →
    "Familiar will work fine when" 被当成口令 POST 给中继。审查 12-15。"""
    import pam.model.share_receive as sr

    built = []

    def boom(*a, **kw):
        built.append((a, kw))
        raise AssertionError("认不出口令时不该发任何网络请求")

    monkeypatch.setattr(sr.httpx, "AsyncClient", boom)  # sr.httpx 就是 httpx 模块：这一轮任何 AsyncClient 都炸
    for text in ("Familiar will work fine when", "Familiar apps keep data safe", "FAMILIAR HKWQ PTHM RJXV BGSN"):
        # add=False 走 peek（预览），add=True 直接走 redeem：两条路都必须先被 find_code 拦住
        for params in ({"code": text}, {"code": text, "name": "我的 Mac", "add": True}):
            assert await mapp.call("models.share_redeem", params) == {"ok": False, "code": "bad_code", "error": "口令格式不对"}, (text, params)
    assert built == [] and relay.redeems == [] and relay.sig_paths == [] and not getattr(relay, "peeks", 0)


async def _add_deepseek(mapp, relay, monkeypatch):
    from pam.model.model_sources import ModelSources

    async def ok_test(self, base_url, key, model, **_kw):
        return {"ok": True, "checks": [], "model_options": {}, "structured": "tool", "error": None}

    monkeypatch.setattr(ModelSources, "test", ok_test)  # 三项测试在 test_model_sources 里测过
    r = await mapp.call("models.set", {"preset": "custom", "base_url": f"{relay.url}/ds/v1", "model": "deepseek-chat", "name": "DeepSeek"})
    assert r["saved"]
    return r["id"]


async def test_new_sources_default_order_local_then_friend_then_paid_key(mapp, relay, monkeypatch):
    """新来源的默认位置：本机引擎 > 朋友共享 > 自己的付费 key，都在平台组前面；只排新来源自己，已有的相对顺序不动。"""
    from pam.model.model_sources import ModelSources

    async def ok_test(self, base_url, key, model, **_kw):
        return {"ok": True, "checks": [], "model_options": {}, "structured": "tool", "error": None}

    monkeypatch.setattr(ModelSources, "test", ok_test)

    async def add(url, name, key=None):
        r = await mapp.call("models.set", {"preset": "custom", "base_url": url, "model": "m", "name": name, **({"key": key} if key else {})})
        assert r["saved"], r
        return r["id"]

    ids = lambda: [x for x in mapp.model_sources._load()["order"]]  # noqa: E731
    paid = await add("https://api.paid.example/v1", "付费", "sk-test-PAIDPAIDPAIDPAID0001")
    assert ids() == [paid, PLATFORM]
    friend = await redeem_and_add(mapp)  # 朋友共享排在自己的付费 key 前面
    assert ids() == [friend, paid, PLATFORM]
    local = await add("http://127.0.0.1:11434/v1", "本机")  # 本机引擎排最前
    assert ids() == [local, friend, paid, PLATFORM]
    paid2 = await add("https://api.paid2.example/v1", "付费二", "sk-test-PAIDPAIDPAIDPAID0002")  # 又一把付费 key：排在已有付费 key 之后、平台组之前
    assert ids() == [local, friend, paid, paid2, PLATFORM]
    local2 = await add("http://192.168.1.9:8000/v1", "局域网引擎")  # 局域网 / tailnet 也算本机引擎，排在本机引擎之后、朋友共享之前
    assert ids() == [local, local2, friend, paid, paid2, PLATFORM]
    # 用户拖过的顺序不动：把平台组拖到最前、付费 key 拖到共享前，再加新来源，原有的相对顺序和平台组位置都保持
    await mapp.call("models.order", {"order": [PLATFORM, paid2, paid, local2, friend, local]})
    paid3 = await add("https://api.paid3.example/v1", "付费三", "sk-test-PAIDPAIDPAIDPAID0003")
    assert ids() == [PLATFORM, paid2, paid, local2, friend, local, paid3]  # 没有更靠后的档：排在最后一个自己的来源之后，平台组留在原位


async def test_daily_limit_falls_back_and_marks_row(mapp, relay, monkeypatch):
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    order = [s["id"] for s in (await mapp.call("models.list", {}))["sources"]]
    assert order[:2] == [ds, sid] or order[:2] == [sid, ds]
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    relay.mode = "daily_limit"
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自 DeepSeek"  # 额度用完：立即切下一个
    ms = mapp.model_sources
    alt = ms.instead_of(res.fallback_from, ms.source_of(res.provider))  # S13：回复上注明为什么没用朋友的共享
    assert alt["id"] == sid and alt["code"] == "daily_limit" and alt["note"] == "共享来源「老王」今天的额度用完了，这条改用「DeepSeek」回答", alt
    lst = await mapp.call("models.list", {})
    row = next(s for s in lst["sources"] if s["id"] == sid)
    assert row["state"] == "daily_limit" and row["cooling"] and not row["in_use"]
    assert next(s for s in lst["sources"] if s["id"] == ds)["in_use"]
    # 冷却期间不再打中继
    n = len(relay.sig_paths)
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert len([p for p in relay.sig_paths[n:] if p.endswith("/chat/completions")]) == 0
    alt = ms.instead_of(res.fallback_from, ms.source_of(res.provider), "en")  # 冷却中跳过的：按列表上记着的状态说
    assert alt["code"] == "daily_limit" and alt["note"] == "Shared source “老王” is out of today's allowance, so DeepSeek answered this one"
    # 额度回来（quota 显示没满）：标记清掉、冷却解除
    relay.mode = "ok"
    row = await mapp.call("models.share_quota", {"id": sid})
    assert row["state"] is None and row["today_left"] == 182000 and not row["cooling"]
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自老王"


async def test_owner_limit_marks_row_until_quota_has_room(mapp, relay, monkeypatch):
    """分享方回 429（剩余额度不够这次 / 并发满）→ 中继转成 owner_limit：列表打标，刷新额度看到没满就清掉"""
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    relay.mode = "owner_limit"
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自 DeepSeek"
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "owner_limit" and "剩余额度不够" in row["state_msg"] and row["cooling"]
    assert row["state_code"] == "owner_quota_short"  # 端上只按码映射文案，不再读 state_msg 里的中文
    relay.mode = "ok"
    # S12：「剩余额度不够这次请求」后刷新额度，剩的没变（还是 18.2 万）：照样不够，标记留着，界面照样能看到原因
    row = await mapp.call("models.share_quota", {"id": sid})
    assert row["state"] == "owner_limit" and "剩余额度不够" in row["state_msg"] and row["state_code"] == "owner_quota_short"
    mapp.model_sources._set_share_state(sid, "owner_limit", "同时进行的请求太多（这个分享最多 1 个），请稍后再试")
    assert next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)["state_code"] == "owner_limit"  # 并发满：仍是 owner_limit
    row = await mapp.call("models.share_quota", {"id": sid})  # 并发满那种：刷新时额度没满就清掉
    assert row["state"] is None and not row["cooling"]
    mapp.model_sources._set_share_state(sid, "owner_limit", "剩余额度不够这次请求（还剩约 300 额度）", "owner_quota_short")
    mapp.model_sources.mark_served(ds)
    mapp.model_sources.mark_served(sid)  # 这条共享又答上了：标记清掉
    assert next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)["state"] is None


async def test_kicked_drops_token_and_asks_for_new_code(mapp, relay):
    sid = await redeem_and_add(mapp)
    relay.mode = "kicked"
    with pytest.raises(LLMError):
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat", fallback=False, model="src:" + sid)
    lst = await mapp.call("models.list", {})
    row = next(s for s in lst["sources"] if s["id"] == sid)
    assert row["state"] == "kicked" and row["state_msg"] == "分享方已把你移出这个共享"
    assert not mapp.model_sources.key_file(sid).exists()  # 本地 token 删掉
    assert "src:" + sid not in mapp.cfg.sources
    # 重新兑换同一个分享：原位替换，状态清掉
    relay.mode = "ok"
    sid2 = await redeem_and_add(mapp)
    assert sid2 == sid
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] is None


async def test_reply_says_why_share_was_skipped(mapp, relay, monkeypatch):
    """S13：聊天回复的 model_source 带 instead_of，客户端在气泡上说明这条为什么没用朋友的共享；用上共享的回复不带"""
    from pam.entry.rpc import Rpc

    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    seen: list = []
    mapp.bus.subscribe(lambda e: e["event"] == "models.updated" and seen.append(e["payload"]) and False)
    relay.mode = "owner_limit"
    await mapp.agent.run_turn("你好", session_id="main")
    msgs = (await Rpc(mapp, background=lambda c: None).call("chat.history", {"session_id": "main"}))["messages"]
    src = [m for m in msgs if m["role"] == "assistant" and m["text"]][-1]["model_source"]
    assert src["id"] == ds and src["instead_of"]["id"] == sid and src["instead_of"]["code"] == "owner_limit"
    assert "剩下的额度不够这次请求" in src["instead_of"]["note"] and "DeepSeek" in src["instead_of"]["note"]
    assert {"in_use": ds} in seen  # S14：实际来源变了，各端重拉列表
    relay.mode = "ok"
    mapp.model_sources._uncool(sid)
    await mapp.agent.run_turn("再来", session_id="main")
    msgs = (await Rpc(mapp, background=lambda c: None).call("chat.history", {"session_id": "main"}))["messages"]
    src = [m for m in msgs if m["role"] == "assistant" and m["text"]][-1]["model_source"]
    assert src["id"] == sid and "instead_of" not in src


async def test_redeem_sends_user_call_name(mapp, relay):
    """S15：兑换时带上用户的称呼（USER.md「称呼：」），分享方据此认出是谁；没设称呼就不带"""
    await redeem_and_add(mapp)
    assert "user" not in relay.last_redeem
    mapp.ws.write("USER.md", "# 关于他\n称呼：小李\n")
    await redeem_and_add(mapp)
    assert relay.last_redeem["user"] == "小李" and relay.last_redeem["name"] == "我的 Mac"


async def test_revoked_not_downgraded_to_reenter_code(mapp, relay):
    """S13：先知道对方停止了共享，之后中继再回 invalid_token 也不改口成「请重新输入口令」"""
    sid = await redeem_and_add(mapp)
    relay.mode = "revoked"
    with pytest.raises(LLMError):
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat", fallback=False, model="src:" + sid)
    mapp.model_sources._set_share_state(sid, "invalid_token", "共享已失效，请重新输入口令")
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "revoked" and not row["in_use"]


async def test_remove_leaves_relay(mapp, relay):
    import asyncio

    sid = await redeem_and_add(mapp)
    await mapp.call("models.remove", {"id": sid})
    for _ in range(100):  # 退出是后台发的：机器忙时 0.2 s 不一定发完
        if relay.left:
            break
        await asyncio.sleep(0.05)
    assert relay.left == 1 and not mapp.model_sources.key_file(sid).exists()


async def test_module_off(mapp, relay):
    sid = await redeem_and_add(mapp)
    mapp.modules.set("share_receive", False)
    from pam.base.rpc_base import RpcError

    with pytest.raises(RpcError) as e:
        await mapp.call("models.share_redeem", {"code": CODE})
    assert e.value.code == "module_disabled"
    lst = await mapp.call("models.list", {})
    assert lst["share"]["available"] is False
    assert "src:" + sid not in mapp.cfg.sources  # 共享来源不进顺序，数据留着
    assert any(s["id"] == sid for s in lst["sources"])


async def test_call_retries_transient_and_resigns(tmp_path, monkeypatch):
    """国内到 CF 常超时：连不上 / 网关 5xx 重试 2 次、每次新 nonce；revoked、owner_offline 等明确的错误不重试。"""
    import httpx

    import pam.model.share_receive as sr

    monkeypatch.setattr(sr, "RETRY_S", (0, 0))
    cfg = load_config(tmp_path / "pam")
    a = App(cfg, llm_factory=LLMClient)
    r = sr.ShareRelay(a)
    plan: list = []
    nonces: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonces.append(req.headers["X-Familiar-Nonce"])
        step = plan.pop(0)
        if step == "timeout":
            raise httpx.ConnectTimeout("t", request=req)
        status, code = step
        if status == 200:
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(status, json={"error": {"code": code, "message": code, "type": "familiar_share"}})

    r._transport = httpx.MockTransport(handler)
    plan[:] = ["timeout", (502, "owner_error"), (200, "")]
    assert await r._call("GET", "https://relay.test", "/share/v1/quota", token="t") == {"ok": True}
    assert len(nonces) == 3 and len(set(nonces)) == 3  # 每次重新签名

    for status, code in ((401, "revoked"), (503, "owner_offline"), (429, "busy")):
        nonces.clear()
        plan[:] = [(status, code)]
        with pytest.raises(sr.ShareError) as e:
            await r._call("GET", "https://relay.test", "/share/v1/quota", token="t")
        assert e.value.code == code and len(nonces) == 1, code

    nonces.clear()
    plan[:] = ["timeout"] * 3
    with pytest.raises(sr.ShareError) as e:
        await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE})
    assert e.value.code == "unreachable" and len(nonces) == 3
    await a.close()


async def test_interactive_redeem_stays_under_client_timeout(tmp_path, monkeypatch):
    """用户点着「兑换」在等：中继一直不回时，连重试合计不超过 INTERACTIVE_S（比端上 30 s 短），回 ok:false + 照着做的话，不让端上先超时、按钮转一圈恢复原样。"""
    import asyncio

    import httpx

    import pam.model.model_sources as ms_mod
    import pam.model.share_receive as sr

    monkeypatch.setattr(sr, "RETRY_S", (0.05, 0.05))
    monkeypatch.setattr(sr, "TIMEOUT", 0.6)
    monkeypatch.setattr(ms_mod, "INTERACTIVE_S", 1.2)
    cfg = load_config(tmp_path / "pam")
    a = App(cfg, llm_factory=LLMClient)
    tries: list[float] = []

    async def handler(req: httpx.Request) -> httpx.Response:
        tries.append(asyncio.get_running_loop().time())
        raise httpx.ReadTimeout("slow", request=req)

    a.model_sources.share._transport = httpx.MockTransport(handler)
    monkeypatch.setattr(a.model_sources, "_share_on", lambda: True)
    t0 = asyncio.get_running_loop().time()
    got = await a.model_sources.share_redeem(CODE, None)
    assert asyncio.get_running_loop().time() - t0 < 1.2 + 0.6
    assert got["ok"] is False and got["code"] == "timeout" and "没回应" in got["error"]
    assert 1 <= len(tries) < 3  # 截止点到了不再重试（不截止时会试 3 次）
    await a.close()


async def test_retry_on_owner_timeout_and_hang(mapp, relay, monkeypatch):
    import pam.model.share_receive as sr
    import pam.model.llm as llm_mod
    monkeypatch.setattr(sr, "RETRY_S", (0.01, 0.02))
    monkeypatch.setattr(sr, "TIMEOUT", 0.5)
    monkeypatch.setattr(llm_mod, "SHARE_RETRY", (0.01, 0.02))
    # 兑换：前两次 504 owner_timeout，第三次成功；每次重新签名（nonce 不同）
    relay.flaky, relay.flaky_kind = 2, "504"
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"], r
    assert len(relay.nonces) == 3 and len(set(relay.nonces)) == 3
    # 卡住不回 → 读超时，重试成功
    relay.flaky, relay.flaky_kind = 1, "hang"
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"], r
    await mapp.call("models.share_add", {"pending_id": r["pending_id"]})
    # 三次都失败：报连不上 / 等分享方超时，不当成别的错
    relay.flaky, relay.flaky_kind = 3, "504"
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"] is False and r["code"] == "owner_timeout", r
    # 聊天：没出字之前 504 owner_timeout 两次，同一共享来源上再试，不切走、不冷却
    relay.flaky, relay.flaky_kind = 2, "504"
    n0 = len(relay.chats)
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自老王" and res.provider.startswith("share:")
    assert len(relay.chats) == n0 + 1
    assert not any(k.startswith("share:") and v > time.monotonic() for k, v in mapp.llm._down.items())


async def test_share_only_waits_normal_first_token_not_solo_cap(mapp, relay):
    # 只剩朋友的共享：首字按普通时限等，不按「当面只剩一条路」的短时限放弃（第一句经中继要二三十秒）
    await redeem_and_add(mapp)
    mapp.cfg.solo_first_token_timeout_s, mapp.cfg.first_token_timeout_s = 0.3, 3
    relay.slow = 0.8
    res = await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert res.text == "来自老王" and not getattr(relay, "canceled", [])


async def test_stalled_first_request_is_resent_not_waited_out(mapp, relay, monkeypatch):
    """K20 N-4：兑换后第一句话在路上卡住（一块数据都没有），不能干等到首字时限才报超时：等 SHARE_HEAD_S 就按编号收掉旧的、用新编号重发，状态行写一句。"""
    import pam.model.llm as llm_mod

    await redeem_and_add(mapp)
    monkeypatch.setattr(llm_mod, "SHARE_HEAD_S", 0.3)
    mapp.cfg.first_token_timeout_s = 8  # 够重发一次（SHARE_HEAD_S + 5）；没有备用路时按它等
    relay.stall_n = 1
    notes: list = []
    llm_mod.set_wait_note(notes.append)
    t0 = time.monotonic()
    res = await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert res.text == "来自老王" and res.provider.startswith("share:")
    assert time.monotonic() - t0 < 4  # 不是等满首字时限
    assert len(relay.req_ids) == 2 and len(set(relay.req_ids)) == 2 and None not in relay.req_ids  # 重发用新编号
    assert relay.canceled == [relay.req_ids[0]]  # 旧的按编号收掉，分享方不会再多做一份
    assert notes[0] == {"resend": True} and notes[-1] is None  # 提示写上、第一块文字到了 / 结束时收起
    assert not any(k.startswith("share:") and v > time.monotonic() for k, v in mapp.llm._down.items())  # 不冷却、不切走


async def test_stalled_twice_still_fails_within_first_token_limit(mapp, relay, monkeypatch):
    """重发只有一次：两次都没回就按首字时限照实报超时，不无限重发。
    只剩共享这一条路、用户当面发的话：平台组停用，否则会换到 PAM_DEV_PROVIDERS 的开发机隧道（127.0.0.1:18792 / 18790），
    那台机器上隧道通着就由它答出来、不报错，结果取决于跑测试的机器；当面这一档才按 solo 首字时限等，后台档没有首字时限、会一直等。"""
    import pam.model.llm as llm_mod
    from pam.model import model_gate

    sid = await redeem_and_add(mapp)
    await mapp.call("models.order", {"order": [sid, PLATFORM], "disabled": [PLATFORM]})
    monkeypatch.setattr(llm_mod, "SHARE_HEAD_S", 0.3)
    mapp.cfg.first_token_timeout_s = mapp.cfg.solo_first_token_timeout_s = 5.5
    relay.stall_n = 5
    t0 = time.monotonic()
    with pytest.raises(LLMError), model_gate.level(model_gate.USER):
        await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert time.monotonic() - t0 < 9 and len(relay.req_ids) == 2


async def test_no_usable_fallback_is_not_an_alternative(mapp, relay, monkeypatch):
    """新装的 Core 平台组没有后端：排在共享后面的平台模型不算备用，首字不被截到 SHARE_FIRST_TOKEN_S；平台有后端时仍截（有路可换，别让用户干等）。"""
    import pam.model.llm as llm_mod

    await redeem_and_add(mapp)
    mapp.cfg.first_token_timeout_s = 60
    seen: list = []
    orig = mapp.llm._once

    async def spy(*a, **kw):
        seen.append(kw.get("first_token_s"))
        return await orig(*a, **kw)

    monkeypatch.setattr(mapp.llm, "_once", spy)
    platform = [p for p in mapp.cfg.providers if not p.user]
    mapp.cfg.providers = [p for p in mapp.cfg.providers if p.user]
    assert mapp.cfg.sources and mapp.cfg.sources[-1] == PLATFORM  # 顺序里仍有平台，只是它一个后端都没有
    from pam.model import model_gate

    with model_gate.level(model_gate.USER):  # 用户当面发的话（手机上发第一句就是这一档）
        await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert llm_mod.SHARE_FIRST_TOKEN_S < seen[-1] <= 60  # 只剩这一条路：按普通首字时限等
    mapp.cfg.providers = [*mapp.cfg.providers, *platform] if platform else [*mapp.cfg.providers, Provider(name="own", base_url=f"{relay.url}/ds/v1", models=["*"])]
    with model_gate.level(model_gate.USER):
        await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert seen[-1] == llm_mod.SHARE_FIRST_TOKEN_S


async def test_redeem_warms_the_channel_connection(mapp, relay):
    """兑换成功后后台先向通道要一次额度（同聊天的连接池、带签名）：第一句话不再替握手买单，也顺便确认会话是通的。"""
    await redeem_and_add(mapp)
    for _ in range(100):
        if "/share/v1/quota" in relay.sig_paths:
            break
        await asyncio.sleep(0.05)
    assert "/share/v1/quota" in relay.sig_paths
    assert not any(k.startswith("share:") and v > time.monotonic() for k, v in mapp.llm._down.items())  # 预热不改来源状态


async def test_abandoned_share_request_is_canceled_at_relay(mapp, relay, monkeypatch):
    # 这边不等了：按这次请求的编号告诉中继收掉，分享方跟着停，不再做完照算。
    # 「不等」只在还有别的路可换时发生（llm.py has_alt）；备用路用本文件的假 DeepSeek、平台组停用，
    # 不让结果取决于跑测试那台机器上 PAM_DEV_PROVIDERS 的模型隧道（127.0.0.1:18792）通不通。
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM], "disabled": [PLATFORM]})
    mapp.cfg.solo_first_token_timeout_s = mapp.cfg.first_token_timeout_s = 0.3
    relay.slow = 3
    res = await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    assert res.text == "来自 DeepSeek" and not res.provider.startswith("share:")  # 共享首字超时 → 放弃并换到下一个来源
    for _ in range(50):
        if getattr(relay, "canceled", None):
            break
        await asyncio.sleep(0.05)
    assert relay.canceled and set(relay.canceled) <= set(relay.req_ids) and None not in relay.req_ids
    assert "/share/v1/cancel" in relay.sig_paths


def test_relay_url_first_of_many(mapp, monkeypatch):
    monkeypatch.setenv("PAM_SHARE_RELAY_URL", "https://env.example")  # 进程环境变量不是来源
    familiar_env.update(mapp.cfg.data_dir, {"PAM_SHARE_RELAY_URL": "https://share.example.test/  https://share2.example.test"})
    assert mapp.model_sources.share.relay_url() == "https://share.example.test"


async def test_no_relay_set_redeems_through_default_channel(mapp, monkeypatch):
    """familiar.env 里没写通道：填口令那一步直接走配置表默认的官方分享通道，不用先去「采用」；分享方也默认登记它。"""
    from pam.model import share_relay

    familiar_env.update(mapp.cfg.data_dir, {"PAM_SHARE_RELAY_URL": None})
    assert share_relay.explicit(mapp) == [] and share_relay.relays(mapp) == [share_relay.default_url()] and share_relay.view(mapp)["source"] == "default"
    v = await mapp.call("models.list", {})
    assert v["share"]["available"] is True and v["share"]["relay"] == share_relay.default_url()
    seen = []

    async def fake_call(method, relay, path, body=None, token=None, deadline=None):
        seen.append(relay)
        return {"share_id": "s1", "limits": {}, "usage": {}}

    monkeypatch.setattr(mapp.model_sources.share, "_call", fake_call)
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"] and seen == [share_relay.default_url()]
    assert mapp.compute_share.relay_url() == share_relay.default_url()


async def test_blank_share_relay_means_no_channel(mapp):
    """familiar.env 里写成 PAM_SHARE_RELAY_URL=（空）= 明确不用通道：兑换回 no_relay，不偷偷改用默认的。"""
    familiar_env.update(mapp.cfg.data_dir, {"PAM_SHARE_RELAY_URL": ""})
    assert mapp.model_sources.share.relay_url() == ""
    r = await mapp.call("models.share_redeem", {"code": CODE})
    assert r["ok"] is False and r["code"] == "no_relay"


async def test_redeem_add_directly_and_my_id(mapp, relay):
    assert (await mapp.call("models.list", {}))["share"]["my_id"] is None  # 读接口不建密钥
    mapp.model_sources.ensure_share_identity()
    v = await mapp.call("models.list", {})
    my = v["share"]["my_id"]
    assert len(my) == 16 and my == mapp.model_sources.share.device.device_id
    r = await mapp.call("models.share_redeem", {"code": CODE, "add": True})
    assert r["ok"] and r["added"] and r["mode"] == "quota" and not r["replaced"], r
    rows = [s for s in (await mapp.call("models.list", {}))["sources"] if s["kind"] == "share"]
    assert len(rows) == 1 and rows[0]["id"] == r["id"] and rows[0]["mode"] == "quota"
    # 再兑换一次同一个分享：原位替换，不多一行
    r2 = await mapp.call("models.share_redeem", {"code": CODE, "add": True})
    assert r2["replaced"] and r2["id"] == r["id"]
    assert sum(1 for s in (await mapp.call("models.list", {}))["sources"] if s["kind"] == "share") == 1


async def test_share_known_after_added(mapp, relay):
    """加过的口令 models.share_known 回 known:true（客户端据此不再弹「接受算力分享」）；没加过、只预览没确认、格式不对都是 false"""
    assert (await mapp.call("models.share_known", {"code": CODE})) == {"known": False}
    await mapp.call("models.share_redeem", {"code": CODE})  # 只预览
    assert not (await mapp.call("models.share_known", {"code": CODE}))["known"]
    r = await mapp.call("models.share_redeem", {"code": CODE, "add": True})
    assert r["ok"], r
    assert (await mapp.call("models.share_known", {"code": CODE.lower().replace("-", " ")}))["known"]  # 写法不同也认
    assert not (await mapp.call("models.share_known", {"code": "FAMILIAR-0000-0000-0000-0001"}))["known"]
    assert not (await mapp.call("models.share_known", {"code": "FAMILIAR-1234"}))["known"]
    assert not (await mapp.call("models.share_known", {}))["known"]
    assert "code_hash" not in next(s for s in (await mapp.call("models.list", {}))["sources"] if s["kind"] == "share")
    await mapp.call("models.remove", {"id": r["id"]})
    assert not (await mapp.call("models.share_known", {"code": CODE}))["known"]  # 删掉后不算加过


def test_share_mode_inference():
    from pam.model.model_sources import share_mode
    assert share_mode({"mode": "seat"}, {"total_tokens": 1}) == "seat"
    assert share_mode({}, {"daily_tokens": 5}) == "quota"
    assert share_mode({}, {"concurrency": 1}) is None


# ---------- 0.3.9.2 共享算力双向测试（bugs-0.3.9.1「共享算力」S1–S9） ----------

async def _only_share(mapp) -> str:
    """接收方只留共享来源（平台停用），测试里没有别的来源可换"""
    sid = await redeem_and_add(mapp)
    await mapp.call("models.order", {"order": [sid, PLATFORM], "disabled": [PLATFORM]})
    return sid


async def test_busy_queues_until_slot_frees(mapp, relay):
    """S1：并发满（中继 429 busy）且没有别的来源时排队：同一张排队票按 Retry-After 重试，状态行报前面还有几人，轮到了就正常出回复"""
    from pam.model.llm import set_wait_note

    await _only_share(mapp)
    relay.busy_n, relay.ahead = 3, 1
    notes: list = []
    set_wait_note(notes.append)
    res = await mapp.llm.chat([{"role": "user", "content": "写一段短文"}], role="chat")
    assert res.text == "来自老王"
    assert notes[:3] == [{"ahead": 1}] * 3 and notes[-1] is None  # 排队时报排位，轮到后收起
    tickets = relay.queue_tickets[-4:]
    assert tickets[0] and len(set(tickets)) == 1  # 同一个请求一直用同一张票
    # 下一个请求换新票
    relay.busy_n = 0
    await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert relay.queue_tickets[-1] != tickets[0]


async def test_busy_queue_gives_up_with_honest_message(mapp, relay, monkeypatch):
    """S1：排到上限还没轮到：说「朋友的共享正忙」，不说服务商限流"""
    import pam.model.llm as llm_mod
    from pam.model.model_errors import explain

    monkeypatch.setattr(llm_mod, "SHARE_QUEUE_S", 0.3)
    await _only_share(mapp)
    relay.busy_n = 10_000
    with pytest.raises(LLMError) as e:
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    info = explain(e.value, "zh")
    assert info["kind"] == "share_busy" and "朋友的共享正忙" in info["message"] and "服务商" not in info["message"]
    assert len(relay.queue_tickets) >= 2  # 排过队


async def test_busy_with_other_source_switches_instead_of_queueing(mapp, relay, monkeypatch):
    """还有别的来源时不排队：并发满就立即用下一个（旧行为），共享冷却几秒"""
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    relay.busy_n = 5
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自 DeepSeek" and relay.busy_n == 4


@pytest.mark.parametrize("mode,kind,zh,en", [
    ("total_limit", "share_total", "朋友分享给你的额度已经用完了", "allowance your friend shared"),
    ("daily_limit", "share_daily", "明天 0 点恢复", "resets at midnight"),
    ("kicked", "share_kicked", "分享方已把你移出这个共享", "removed you"),
    ("revoked", "share_revoked", "分享方已停止这个共享", "stopped this share"),
    ("owner_offline", "share_offline", "分享方现在不在线", "offline"),
    ("stream_kicked", "share_kicked", "分享方已把你移出这个共享", "removed you"),
])
async def test_relay_error_codes_explained(mapp, relay, mode, kind, zh, en):
    """S2 / S4 / S9：中继的错误码（额度用完、被移出、停止分享、不在线；流到一半被踢）给对原因，不说成服务商限流 / 去充值 / 服务商出错"""
    from pam.model.model_errors import explain

    await _only_share(mapp)
    relay.mode = mode
    with pytest.raises(LLMError) as e:
        await mapp.llm.chat([{"role": "user", "content": "写一段"}], role="chat")
    z, g = explain(e.value, "zh"), explain(e.value, "en")
    assert z["kind"] == kind and g["kind"] == kind, (z, str(e.value))
    assert zh in z["message"] and en in g["message"]
    for bad in ("服务商", "充值", "限流", "key"):
        assert bad not in z["message"], z["message"]
    for bad in ("provider", "Top up", "rate-limit"):
        assert bad not in g["message"], g["message"]


def test_share_kinds_cover_relay_codes():
    """share-relay.md 错误表里接收方聊天时会遇到的码都有说明；不是中继的错误照旧分类"""
    from pam.model.model_errors import KINDS, MESSAGES, classify, share_ahead, wait_note

    for code in ("busy", "daily_limit", "device_daily_limit", "total_limit", "kicked", "revoked", "expired", "invalid_token",
                 "owner_offline", "owner_limit", "owner_error", "owner_timeout", "too_large", "bad_signature"):
        k = classify(429, '{"error":{"code":"%s","message":"x","type":"familiar_share"}}' % code)
        assert k.startswith("share_") and k in KINDS and set(MESSAGES[k]) == {"zh", "en"}, code
    assert classify(429, "stream error: {'code': 'kicked', 'message': 'x', 'type': 'familiar_share'}") == "share_kicked"
    assert classify(429, '{"error":{"code":"rate_limit_exceeded","message":"Too many requests"}}') == "rate"
    assert classify(429, "insufficient_quota") == "quota"
    assert share_ahead('{"error":{"code":"busy","ahead":2,"type":"familiar_share"}}') == 2
    assert wait_note(1) == "朋友的共享正忙，前面还有 1 人，稍等…" and "next in line" in wait_note(0, "en") and "正在排队" in wait_note(None)


async def test_dead_share_does_not_silently_enable_platform(mapp, relay):
    """S5：只留共享来源、被踢后再发消息：不悄悄走已停用的平台模型，直接报「没有能用的来源」；列表里平台仍是停用、被踢的那条不标正在使用"""
    from pam.model.model_errors import explain

    sid = await _only_share(mapp)
    await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")  # 先正常用一次：in_use = 共享
    relay.mode = "kicked"
    with pytest.raises(LLMError):
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    with pytest.raises(LLMError) as e:
        await mapp.llm.chat([{"role": "user", "content": "你好"}], role="chat")
    info = explain(e.value, "zh")
    assert info["kind"] == "no_source" and "平台模型已停用" in info["message"]
    lst = await mapp.call("models.list", {})
    plat = next(s for s in lst["sources"] if s["id"] == PLATFORM)
    row = next(s for s in lst["sources"] if s["id"] == sid)
    assert plat["enabled"] is False and not plat["in_use"] and row["state"] == "kicked" and not row["in_use"]
    assert lst["in_use"] != sid


async def test_background_does_not_use_friend_share_by_default(mapp, relay, monkeypatch):
    """H-02 / D-PRO-22：共享算力功能开着（兑换了、前台能用），后台（主动 / 定时 / 工作流 / 记忆整理 …）默认不走朋友分享的来源；
    设置里给这个来源开「后台也用」（models.prefs.set bg_share）才走；关掉又不走。官方免费算力不受这项管。"""
    import asyncio

    from pam.model.compute_kind import step_kind
    from pam.model.llm import share_scope

    sid = await redeem_and_add(mapp)
    await mapp.call("models.order", {"order": [sid, PLATFORM], "disabled": [PLATFORM]})

    async def turn(origin, role="chat"):
        share_scope(origin)
        return await mapp.llm.chat([{"role": "user", "content": "hi"}], role=role)

    # 前台照常用朋友的
    assert (await asyncio.create_task(turn("chat"))).text == "来自老王"
    # 后台各类回合：不用，报错说清怎么开（只有朋友的算力）
    assert step_kind(mapp, "proactive_writer") is None
    n = len(relay.chats)
    for origin, role in (("proactive", "chat"), ("schedule", "tasks"), ("workflow", "chat"), ("hook", "tasks"), ("chat", "memory_writer")):
        with pytest.raises(LLMError) as e:
            await asyncio.create_task(turn(origin, role))
        assert e.value.kind == "share_reserved" and "后台也用" in str(e.value), (origin, role)
    assert len(relay.chats) == n  # 一个请求都没发给朋友
    row = next(r for r in (await mapp.call("models.list", {}))["sources"] if r["id"] == sid)
    assert row["bg_share"] is False
    # 用户在设置里允许：后台也走
    await mapp.call("models.prefs.set", {"id": sid, "bg_share": True})
    assert step_kind(mapp, "proactive_writer") == "share"
    assert (await asyncio.create_task(turn("proactive"))).text == "来自老王"
    # 再关上
    await mapp.call("models.prefs.set", {"id": sid, "bg_share": False})
    with pytest.raises(LLMError):
        await asyncio.create_task(turn("proactive"))
    with pytest.raises(Exception, match="请重新设置后台使用共享算力"):
        await mapp.call("models.prefs.set", {"id": sid, "bg_share": "yes"})


async def test_background_uses_share_before_paid_and_never_falls_to_paid(mapp, relay, monkeypatch):
    """用户 11-11（取代 S8；H-02 之后须先在设置里给这个朋友来源开「后台也用」）：后台回合（主动 / 定时任务 / 工作流 …）和管线角色（记忆整理、动态 …）也用朋友的共享，顺序 自己的 → 朋友的 → 付费的；
    有朋友的就不用付费的，朋友额度用完就报错停下（第二天接着），不自动换到付费 key。用户发起的聊天照他排的顺序。"""
    import asyncio

    import pam.model.model_sources as ms_mod
    from pam.model.compute_kind import step_kind
    from pam.model.llm import share_scope

    real = ms_mod.is_paid
    monkeypatch.setattr(ms_mod, "is_paid", lambda u: "/ds/" in u or real(u))  # 假 DeepSeek 在本机端口上，当成云端付费 key
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [ds, sid, PLATFORM], "disabled": [PLATFORM]})
    await mapp.call("models.prefs.set", {"id": sid, "bg_share": True})  # 用户允许后台用这个朋友的算力

    async def turn(origin, role="chat"):
        share_scope(origin)
        return await mapp.llm.chat([{"role": "user", "content": "hi"}], role=role)

    assert step_kind(mapp, "proactive_writer") == "share"
    for origin, role in (("proactive", "chat"), ("schedule", "tasks"), ("workflow", "chat"), ("hook", "tasks"), ("chat", "feed_writer"),
                         ("chat", "flush"), ("chat", "memory_writer"), ("todo", "chat"), ("idea", "chat"), ("loop", "chat")):
        res = await asyncio.create_task(turn(origin, role))
        assert res.text == "来自老王", (origin, role)
    # 用户发起的回合照他排的顺序：付费的 DeepSeek 排第一就用它
    assert (await asyncio.create_task(turn("chat"))).text == "来自 DeepSeek"
    # 朋友今天的额度用完：后台报错停下，不换到付费的
    relay.mode = "daily_limit"
    with pytest.raises(LLMError) as e:  # 换到了 DeepSeek 就会拿到「来自 DeepSeek」而不是报错
        await asyncio.create_task(turn("proactive"))
    assert e.value.kind == "share_daily"
    # 只剩付费 key 的用户：「后台也用付费 key」没开时后台不用它，开了才用（T-066）
    relay.mode = "ok"
    await mapp.call("models.order", {"disabled": [sid, PLATFORM]})
    assert step_kind(mapp, "proactive_writer") == "paid"
    with pytest.raises(LLMError) as e:
        await asyncio.create_task(turn("proactive"))
    assert e.value.kind == "bg_paid_off"
    mapp.bg_paid.set(on=True)
    assert (await asyncio.create_task(turn("proactive"))).text == "来自 DeepSeek"
    # 明确点名这条共享（设置 › 模型 的「测试」）不受顺序影响
    share_scope("proactive")
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="test", model="src:" + sid, fallback=False)
    assert res.text == "来自老王"


async def test_turn_started_before_redeem_keeps_old_source(mapp, relay, monkeypatch):
    """S11：兑换前就在跑的回合（另一个会话的长任务）不改走刚兑换的共享；兑换后新发的消息才用"""
    import asyncio

    from pam.model.llm import share_scope

    ds = await _add_deepseek(mapp, relay, monkeypatch)

    async def long_task():
        share_scope("chat")
        await asyncio.sleep(0.01)
        sid = await redeem_and_add(mapp)
        await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
        return sid, await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    n = len(relay.chats)
    sid, res = await asyncio.create_task(long_task())
    assert res.text == "来自 DeepSeek" and len(relay.chats) == n

    async def new_turn():
        share_scope("chat")
        return await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert (await asyncio.create_task(new_turn())).text == "来自老王"


async def test_quota_refresh_marks_owner_offline_same_as_chat(mapp, relay):
    """S9：刷新额度时中继说分享方不在线，就和聊天撞上 owner_offline 一样标出来、冷却；上线后清掉"""
    sid = await redeem_and_add(mapp)
    relay.online = False
    row = await mapp.call("models.share_quota", {"id": sid})
    assert row["state"] == "owner_offline" and row["state_msg"] == "分享方现在不在线" and row["owner_online"] is False
    assert next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)["cooling"]
    relay.online = True
    row = await mapp.call("models.share_quota", {"id": sid})
    assert row["state"] is None and not row["cooling"] and row["owner_online"] is True


async def test_wait_note_on_agent_status(app):
    """S1：排队时状态行（agent.status.note）显示「朋友的共享正忙，前面还有 n 人」，排到后收起"""
    import asyncio

    from conftest import hold_turn

    ag = app.agent
    sid = ag.app.session_store.main_session_id()
    blocker = asyncio.get_running_loop().create_future()
    holder = hold_turn(ag, sid, blocker, visible=True)
    q = app.bus.subscribe(lambda f: f.get("event") == "agent.status")
    ag._wait_note(sid, {"ahead": 2})
    assert (await asyncio.wait_for(q.get(), 1))["payload"]["note"] == "朋友的共享正忙，前面还有 2 人，稍等…"
    assert ag.status_of(sid).get("note") == "朋友的共享正忙，前面还有 2 人，稍等…"
    ag._wait_note(sid, None)
    assert "note" not in ag.status_of(sid)
    ag._wait_note(sid, {"resend": True})  # 共享请求卡在路上、收掉重发（llm.SHARE_HEAD_S）
    assert ag.status_of(sid).get("note") == "通道有点慢，正在重新发出…"
    ag._wait_note(sid, None)
    assert "note" not in ag.status_of(sid)
    ag.turns.finish(holder, "cancelled")
    blocker.cancel()


def test_same_name_share_rows_get_join_date(app):
    """S21：同名的两条共享来源，列表里名字后面带加入日期（同一天带到分钟，按所在地）；不同名的不动。"""
    from datetime import datetime
    from pam.model.model_sources import _tell_apart
    from pam.guard.safety import user_tz
    day = int(datetime(2026, 6, 3, 9, 5, tzinfo=user_tz(app)).timestamp() * 1000)
    rows = [{"id": "a", "kind": "share", "name": "测试A"}, {"id": "b", "kind": "share", "name": "测试A"},
            {"id": "c", "kind": "share", "name": "老王"}, {"id": "platform", "kind": "platform", "name": "平台模型"}]
    _tell_apart(app, rows, {"a": {"redeemed_at": day}, "b": {"redeemed_at": day + 86_400_000}, "c": {"redeemed_at": day}})
    assert [r["name"] for r in rows] == ["测试A · 06-03", "测试A · 06-04", "老王", "平台模型"]
    rows = [{"id": "a", "kind": "share", "name": "测试A"}, {"id": "b", "kind": "share", "name": "测试A"}]
    _tell_apart(app, rows, {"a": {"redeemed_at": day}, "b": {"redeemed_at": day + 600_000}})
    assert [r["name"] for r in rows] == ["测试A · 06-03 09:05", "测试A · 06-03 09:15"]


async def test_kicked_share_noted_once_in_chat(mapp, relay):
    """S13 / S15 补充：被移出后这条共享不再进候选（没有 fallback_from），第一条聊天回复说一次为什么换了来源，之后不再说。"""
    sid = await redeem_and_add(mapp)
    mapp.model_sources._set_share_state(sid, "kicked", "对方已把你移出共享")
    used = {"id": "platform", "kind": "platform", "name": "平台模型"}
    first = mapp.model_sources.dead_notice(used)
    assert first and first["id"] == sid and first["code"] == "kicked" and "已把你移出共享" in first["note"] and "平台模型" in first["note"]
    assert mapp.model_sources.dead_notice(used) is None
    assert mapp.model_sources.dead_notice({"id": sid, "name": "x"}) is None  # 答话的就是它自己（排在它前面的才算）


# ---------- T-259：兑换前确认不再是真兑换 ----------
async def test_preview_does_not_redeem_until_confirmed(mapp, relay):
    relay.peek_on = True
    r = await mapp.call("models.share_redeem", {"code": CODE, "name": "我的 Mac"})
    assert r["ok"] and r["label"] == "老王" and r["today_left"] == 199000 and r["mode"] == "quota"
    assert relay.redeems == [] and relay.peeks == 1  # 预览：中继不建成员、不发 token
    assert not any(s["kind"] == "share" for s in (await mapp.call("models.list", {}))["sources"])
    v = await mapp.call("models.share_add", {"pending_id": r["pending_id"]})  # 确认时才真兑换
    assert len(relay.redeems) == 1 and relay.redeems[0]["code"] == CODE and relay.redeems[0]["name"] == "我的 Mac"
    assert v["sources"][0]["kind"] == "share" and mapp.model_sources.key_file(v["id"]).read_text() == TOKEN


async def test_preview_cancel_and_two_previews_leave_nothing_behind(mapp, relay):
    relay.peek_on = True
    a = await mapp.call("models.share_redeem", {"code": CODE})
    b = await mapp.call("models.share_redeem", {"code": CODE})  # 两端同时预览：谁也不作废谁
    assert a["ok"] and b["ok"] and relay.redeems == []
    # 已经在用的口令再预览：已有的 token 不动
    v = await mapp.call("models.share_add", {"pending_id": a["pending_id"]})
    sid = v["id"]
    c = await mapp.call("models.share_redeem", {"code": CODE})
    assert c["replaces"] == sid and len(relay.redeems) == 1 and mapp.model_sources.key_file(sid).read_text() == TOKEN
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")  # 取消（不确认）后来源照常能用
    assert res.text == "来自老王"


async def test_confirm_reports_why_redeem_failed(mapp, relay):
    relay.peek_on = True
    r = await mapp.call("models.share_redeem", {"code": CODE})
    relay.full = True  # 预览之后、确认之前被别的设备先兑走了（一次性链接只有一台设备的位置）
    from pam.base.rpc_base import RpcError
    from pam.model.share_receive import ONE_SHOT_TAKEN

    with pytest.raises(RpcError) as e:
        await mapp.call("models.share_add", {"pending_id": r["pending_id"]})
    assert e.value.code == "redeemers_full" and str(e.value) == ONE_SHOT_TAKEN
    assert "一条链接只给一台设备" in str(e.value) and "再生成一条新链接" in str(e.value)
    assert not any(s["kind"] == "share" for s in (await mapp.call("models.list", {}))["sources"])


async def test_preview_wrong_code_counts_as_error(mapp, relay):
    relay.peek_on = True
    r = await mapp.call("models.share_redeem", {"code": "FAMILIAR-0000-0000-0000-0000"})
    assert r == {"ok": False, "code": "wrong_code", "error": "口令不对"} and relay.redeems == []


# ---------- T-267：朋友这边看到的状态说准 ----------
async def test_owner_daily_limit_marks_daily_not_busy(mapp, relay, monkeypatch):
    """分享方自己判的今日额度用完：标「今日额度已用完」、冷却到明天，中继额度显示没满也不清（不再每 30 秒撞一次）"""
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    relay.mode = "owner_daily"
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自 DeepSeek"
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "daily_limit" and row["cooling"]
    await mapp.call("models.share_quota", {"id": sid})  # 中继的计数没满（两边计量不一样）
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "daily_limit" and row["cooling"]


async def test_relay_down_is_not_owner_offline(mapp, relay):
    """中继整体用不了（不是中继自己的错误格式）：说共享中继用不了，不说对方离线"""
    sid = await _only_share(mapp)
    relay.mode = "relay_down"
    with pytest.raises(LLMError) as e:
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert e.value.kind == "share_relay_down"
    from pam.model.model_errors import explain

    assert "共享通道暂时不可用" in explain(e.value)["message"] and "不是对方离线" not in explain(e.value)["message"]
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "relay_down" and row["state"] != "owner_offline"
    relay.mode = "ok"
    await mapp.call("models.share_quota", {"id": sid})  # 中继好了：刷新额度时清掉
    assert next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)["state"] is None


async def test_owner_notice_shows_on_status_line(mapp, relay):
    """分享方那边排队 / 撤下重做发来的 pam_notice：这一轮的状态行写那句话，出字后收起，不进回复正文"""
    from pam.model.llm import set_wait_note

    await _only_share(mapp)
    relay.mode = "notice"
    notes: list = []
    set_wait_note(notes.append)
    res = await mapp.llm.chat([{"role": "user", "content": "写一段"}], role="chat")
    assert res.text == "来自老王" and "正忙" not in res.text
    assert notes == [{"text": "分享方那边正忙，你排在下一个，稍等…"}, None]


def test_agent_status_note_takes_owner_text(mapp):
    sid = mapp.session_store.main_session_id()
    mapp.agent._wait_note(sid, {"text": "分享方正忙，稍后继续"})
    assert mapp.agent._note[sid] == "分享方正忙，稍后继续"
    mapp.agent._wait_note(sid, None)
    assert sid not in mapp.agent._note


async def test_daily_mark_clears_after_midnight(mapp, relay, monkeypatch):
    """接收方：今日额度用完的标记过了北京时间 0 点就不再显示（now 和 time.time 一起挪）"""
    import time as _time

    sid = await redeem_and_add(mapp)
    mapp.model_sources._set_share_state(sid, "daily_limit", "今天的共享额度用完了，明天 0 点恢复")
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "daily_limit"
    later = _time.time() + 86400
    monkeypatch.setattr(_time, "time", lambda: later)  # model_sources / share_receive 都用 time.time 算北京时间 0 点
    row = next(s for s in mapp.model_sources.view(refresh=False)["sources"] if s["id"] == sid)
    assert row["state"] is None


async def test_idle_tier_never_uses_friend_share(mapp, relay, monkeypatch):
    """用户 11-13：闲时档（记忆整理和摘要、常驻目标…）不花朋友的额度、不占朋友那边的并发；只有朋友的算力时闲时的活先不做（busy_ahead 回 share_only）。
    他开的目标、主动工单（第 4–5 档）照旧能用朋友的；有自己的模型时闲时的活走自己的。"""
    from pam.model import model_gate

    sid = await redeem_and_add(mapp)
    await mapp.call("models.order", {"order": [sid, PLATFORM], "disabled": [PLATFORM]})
    assert mapp.background.idle_share_only() == "share_only"
    assert mapp.background.busy_ahead() == "share_only"

    async def call(tier, role="memory_writer"):
        with model_gate.level(tier):
            return await mapp.llm.chat([{"role": "user", "content": "hi"}], role=role)
    n = len(relay.chats)
    with pytest.raises(LLMError) as e:
        await asyncio.create_task(call(model_gate.IDLE))
    assert e.value.kind == "share_reserved" and len(relay.chats) == n  # 一个请求都没发给朋友
    assert (await asyncio.create_task(call(model_gate.GOAL, "tasks"))).text == "来自老王"
    # 没设档的记忆类角色（memory_writer）不按闲时算，但它是后台角色：H-02 之后默认不走朋友的，在设置里给这个来源开「后台也用」才走
    n = len(relay.chats)
    with pytest.raises(LLMError) as e:
        await asyncio.create_task(mapp.llm.chat([{"role": "user", "content": "hi"}], role="memory_writer"))
    assert e.value.kind == "share_reserved" and len(relay.chats) == n
    await mapp.call("models.prefs.set", {"id": sid, "bg_share": True})
    assert (await asyncio.create_task(mapp.llm.chat([{"role": "user", "content": "hi"}], role="memory_writer"))).text == "来自老王"
    await mapp.call("models.prefs.set", {"id": sid, "bg_share": None})
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM], "disabled": [PLATFORM]})
    assert mapp.background.idle_share_only() is None
    n = len(relay.chats)
    assert (await asyncio.create_task(call(model_gate.IDLE))).text == "来自 DeepSeek" and len(relay.chats) == n


async def test_unreachable_message_has_no_exception_class_name(tmp_path, monkeypatch):
    """11-15 sunny：兑换失败时界面直接露出「连不上通道：ConnectTimeout」。异常类名只进日志，给用户的话是整句能照着做的。"""
    import httpx

    import pam.model.share_receive as sr

    monkeypatch.setattr(sr, "RETRY_S", (0, 0))
    cfg = load_config(tmp_path / "pam")
    a = App(cfg, llm_factory=LLMClient)
    r = sr.ShareRelay(a)

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("t", request=req)

    r._transport = httpx.MockTransport(handler)
    with pytest.raises(sr.ShareError) as e:
        await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE})
    assert e.value.code == "unreachable"
    assert str(e.value) == "连不上通道，请检查网络后重试"
    assert "Timeout" not in str(e.value) and "Error" not in str(e.value)
    await a.close()


def test_refine_never_hands_internal_words_to_the_user():
    """通道自己的原话偶尔写「中继」（worker 默认的「中继出错了」）：给用户的 message 统一说「通道」；已有的错误码和原话不变。"""
    import pam.model.share_receive as sr

    assert sr.refine(500, "internal", "LLMError: HTTP 500: {}") == ("internal", sr.share_error_text("internal", "zh"))
    assert sr.refine(200, "wrong_code", "口令不对") == ("wrong_code", "口令不对")
    assert sr.refine(410, "revoked", "分享方已停止这个共享") == ("revoked", "分享方已停止这个共享")
    assert sr.refine(429, "owner_limit", "今天的额度已用完", "daily_limit") == ("daily_limit", "今天的额度已用完")
    assert sr.refine(429, "owner_limit", "今天的额度已用完") == ("owner_limit", sr.share_error_text("owner_limit", "zh"))  # 没有原因码就不按话归类
    assert sr.refine(502, "http_502", "分享通道返回 HTTP 502") == ("relay_down", sr.RELAY_DOWN)
    # 一次性链接已经有设备兑过：码不变（redeemers_full），话换成说清「一条链接只给一台设备 + 要请对方再生成一条」
    assert sr.refine(429, "redeemers_full", "这个共享的人数满了") == ("redeemers_full", sr.ONE_SHOT_TAKEN)
    assert "人数满了" not in sr.ONE_SHOT_TAKEN and "再生成一条新链接" in sr.ONE_SHOT_TAKEN


# ---- 11-15 sunny 第四轮：加入失败要能重试、「时间不准」只在真偏差时说 ----

def _sig_relay(tmp_path, monkeypatch, date_header):
    """假通道：先回 N 次 401 bad_signature（带 / 不带 Date 头），再成功；返回 (ShareRelay, 请求 nonce 列表, 计划)"""
    import httpx

    import pam.model.share_receive as sr

    monkeypatch.setattr(sr, "RETRY_S", (0, 0))
    cfg = load_config(tmp_path / "pam")
    a = App(cfg, llm_factory=LLMClient)
    r = sr.ShareRelay(a)
    nonces: list[str] = []
    plan = {"bad": 99}

    def handler(req: httpx.Request) -> httpx.Response:
        nonces.append(req.headers["X-Familiar-Nonce"])
        if plan["bad"] > 0:
            plan["bad"] -= 1
            h = {"Date": date_header()} if date_header else {}
            return httpx.Response(401, headers=h, json={"error": {"code": "bad_signature", "message": "请求签名不对，请用 Familiar 打开", "type": "familiar_share"}})
        return httpx.Response(200, json={"ok": True})

    r._transport = httpx.MockTransport(handler)
    return a, r, nonces, plan


async def test_bad_signature_with_correct_clock_is_not_reported_as_clock(tmp_path, monkeypatch):
    """sunny：Mac 与 Windows 只差 2 秒，重试后仍报「日期和时间不准」。通道的 Date 头和本机只差几秒时，bad_signature 当网络抖动：重签再试；试完还不行说「连不上」，不说时钟"""
    from email.utils import formatdate

    import pam.model.share_receive as sr

    a, r, nonces, plan = _sig_relay(tmp_path, monkeypatch, lambda: formatdate(time.time() + 2, usegmt=True))
    plan["bad"] = 1  # 第一次被拒、重签后成功
    assert await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE}) == {"ok": True}
    assert len(nonces) == 2 and len(set(nonces)) == 2
    nonces.clear()
    plan["bad"] = 99
    with pytest.raises(sr.ShareError) as e:
        await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE})
    assert e.value.code == "unreachable" and "日期" not in str(e.value) and len(nonces) == 3
    await a.close()


async def test_bad_signature_without_date_header_is_not_blamed_on_clock(tmp_path, monkeypatch):
    """通道没给 Date 头：没法证明是时钟，不说时钟"""
    import pam.model.share_receive as sr

    a, r, nonces, _ = _sig_relay(tmp_path, monkeypatch, None)
    with pytest.raises(sr.ShareError) as e:
        await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE})
    assert e.value.code == "unreachable"
    await a.close()


async def test_bad_signature_with_real_clock_skew_says_clock(tmp_path, monkeypatch):
    """通道的 Date 头比本机快 1 小时（超过 240 秒）：这才是「日期和时间不准」，不重试"""
    from email.utils import formatdate

    import pam.model.share_receive as sr

    a, r, nonces, _ = _sig_relay(tmp_path, monkeypatch, lambda: formatdate(time.time() + 3600, usegmt=True))
    with pytest.raises(sr.ShareError) as e:
        await r._call("POST", "https://relay.test", "/share/redeem", {"code": CODE})
    assert e.value.code == "clock" and "日期和时间不准" in str(e.value) and len(nonces) == 1
    assert sr.refine(401, e.value.code, str(e.value))[0] == "clock"
    await a.close()


def test_clock_skew_reads_date_header():
    from email.utils import formatdate

    import httpx

    import pam.model.share_receive as sr

    assert abs(sr.clock_skew(httpx.Headers({"date": formatdate(time.time() - 90, usegmt=True)})) + 90) < 3
    assert sr.clock_skew(httpx.Headers({})) is None and sr.clock_skew(httpx.Headers({"date": "not a date"})) is None


async def test_add_failure_keeps_preview_so_retry_works(mapp, relay, monkeypatch):
    """sunny P0：点「加入使用顺序」遇到分享通道超时，预览不能被吞掉（以前第一次失败就作废，之后每次点都是「兑换结果已过期」）。
    失败带原因码；网络类失败预览留着，再点一次就成；口令本身不能用（满员）的作废。"""
    import pam.model.share_receive as sr
    from pam.base.rpc_base import RpcError

    monkeypatch.setattr(sr, "RETRY_S", (0, 0))
    relay.peek_on = True
    r = await mapp.call("models.share_redeem", {"code": CODE})
    relay.flaky, relay.flaky_kind = 9, "504"  # 通道一直 504
    for _ in range(2):  # 连点两次：每次都是同一个原因，不变成「已过期」
        with pytest.raises(RpcError) as e:
            await mapp.call("models.share_add", {"pending_id": r["pending_id"]})
        assert e.value.code == "owner_timeout", (e.value.code, str(e.value))
    relay.flaky = 0
    v = await mapp.call("models.share_add", {"pending_id": r["pending_id"]})  # 通道好了，同一个预览直接加入
    assert v["sources"][0]["kind"] == "share"
    # 口令本身不能用：预览作废，再点是 preview_expired（端上据此重新预览）
    r2 = await mapp.call("models.share_redeem", {"code": CODE})
    relay.full = True
    with pytest.raises(RpcError) as e:
        await mapp.call("models.share_add", {"pending_id": r2["pending_id"]})
    assert e.value.code == "redeemers_full"
    with pytest.raises(RpcError) as e:
        await mapp.call("models.share_add", {"pending_id": r2["pending_id"]})
    assert e.value.code == "preview_expired"


async def test_connect_timeout_is_shorter_than_total_so_more_tries_fit(tmp_path, monkeypatch):
    """24 秒窗口里只试一次（连不上要等 20 秒）是「点了没反应」的原因之一：连接超时 6 秒，窗口里能试 3 次"""
    import pam.model.share_receive as sr

    assert sr.CONNECT_S < sr.TIMEOUT and sr.CONNECT_S * 3 + sum(sr.RETRY_S) <= sr.INTERACTIVE_S


def test_state_code_is_stable_code_not_text():
    from pam.model.share_receive import state_code
    assert state_code("owner_limit", "owner_quota_short") == "owner_quota_short"
    assert state_code("owner_limit", None) == "owner_limit" and state_code("owner_limit", "剩余额度不够这次请求") == "owner_limit"  # 只认码，原话一个字都不读
    assert state_code("kicked", "owner_quota_short") == "kicked" and state_code(None, None) is None


async def test_owner_limit_text_without_reason_code_is_not_guessed(mapp, relay, monkeypatch):
    """规矩《共享额度兑换》漏洞 1：旧版分享方 / 通道只给原话、不给原因码——不按「剩余额度不够」「额度已用完」这些话猜类别，就是通用 owner_limit"""
    sid = await redeem_and_add(mapp)
    ds = await _add_deepseek(mapp, relay, monkeypatch)
    await mapp.call("models.order", {"order": [sid, ds, PLATFORM]})
    relay.mode = "owner_limit_text_only"
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.text == "来自 DeepSeek"
    row = next(s for s in (await mapp.call("models.list", {}))["sources"] if s["id"] == sid)
    assert row["state"] == "owner_limit" and row["state_code"] == "owner_limit"  # 原话带「剩余额度不够」也不升级成 owner_quota_short
    assert "正忙" in row["state_msg"] and "token" not in row["state_msg"]


def test_owner_reason_codes_match_relay_contract():
    """分享方 Core 与中继使用同一组结构化原因码。"""
    import re
    from pathlib import Path
    import pam.model.share_receive as sr
    root = Path(sr.__file__).resolve().parents[1]
    # 分享方 Core 必须给码（relay/worker.js 的 OWNER_REASONS 与 share_receive.OWNER_REASONS 同一份清单）
    js = (root.parents[2] / "relay" / "share" / "worker.js").read_text()
    m = re.search(r"OWNER_REASONS = new Set\(\[([^\]]*)\]\)", js)
    assert m and set(re.findall(r"'(\w+)'", m.group(1))) == set(sr.OWNER_REASONS)


@pytest.mark.parametrize("code,status", [(None, 429), ("daily_limit", 429), ("total_limit", 429), ("owner_quota_short", 429), ("no_model", 502)])
async def test_sharer_core_denied_carries_reason_code_to_relay_frame(code, status):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from pam.compute_share.forward import Forwarder
    from pam.compute_share.store import Denied

    store = SimpleNamespace(check=Mock(side_effect=Denied(status, "fixture-denied", code)))
    forward = Forwarder(SimpleNamespace(store=store, on=lambda: True))
    send = AsyncMock()
    await forward.handle("request-1", {"share_id": "share-1", "member_id": "member-1"}, send)
    store.check.assert_called_once_with("share-1", "member-1")
    send.assert_awaited_once_with({"t": "err", "id": "request-1", "status": status, "error": "fixture-denied",
                                  **({"code": code} if code else {})})


# ---------- M1 / P0-06：旧分享会话的迟到失败与成功不能改写新兑换会话 ----------
TOKEN_NEW = "pst_owner_" + "cd" * 32


def _old_session_hook(relay, started, release, *, mode: str, old=TOKEN, new=TOKEN_NEW):
    async def hook(fr, req, raw):
        if req.headers.get("Authorization") == f"Bearer {old}":
            started.set()
            await release.wait()
            if mode == "stream":
                resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await resp.prepare(req)
                await resp.write(b'data: {"choices":[{"index":0,"delta":{"content":"\xe5\x86\x99"}}]}\n\n')
                await resp.write(b'data: {"error":{"code":"kicked","message":"\xe5\x88\x86\xe4\xba\xab\xe6\x96\xb9\xe5\xb7\xb2\xe6\x8a\x8a\xe4\xbd\xa0\xe7\xa7\xbb\xe5\x87\xba\xe8\xbf\x99\xe4\xb8\xaa\xe5\x85\xb1\xe4\xba\xab","type":"familiar_share"}}\n\n')
                await resp.write_eof()
                return resp
            if mode == "success":
                body = json.loads(raw)
                fr.chats.append(body)
                return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": "旧会话成功"}, "finish_reason": "stop"}],
                                          "usage": {"prompt_tokens": 3, "completion_tokens": 2}})
            return fr.err(401, "invalid_token", "共享已失效，请重新输入口令")
        return None
    return hook


async def _redeem_new_session(mapp, relay, new=TOKEN_NEW):
    relay.token = new
    r = await mapp.call("models.share_redeem", {"code": CODE, "name": "我的 Mac"})
    assert r["ok"]
    return await mapp.call("models.share_add", {"pending_id": r["pending_id"]})


@pytest.mark.parametrize("mode", ["http", "stream"])
async def test_stale_share_errors_do_not_clear_new_session(mapp, relay, mode):
    relay.token = TOKEN
    sid = await redeem_and_add(mapp)
    started, release = asyncio.Event(), asyncio.Event()
    relay.chat_hook = _old_session_hook(relay, started, release, mode=mode)
    old = asyncio.create_task(mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat"))
    await asyncio.wait_for(started.wait(), 5)
    try:
        v = await _redeem_new_session(mapp, relay)
        assert v["id"] == sid
        assert mapp.model_sources.key_file(sid).read_text() == TOKEN_NEW
        # 新会话正常成功
        res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
        assert res.text == "来自老王"
        release.set()
        with pytest.raises(LLMError):
            await old
        # 旧会话错误没有清掉新令牌 / 写失效标记，新会话继续可用
        assert mapp.model_sources.key_file(sid).read_text() == TOKEN_NEW
        item = next(x for x in mapp.model_sources._load()["items"] if x["id"] == sid)
        assert item.get("state") not in ("invalid_token", "kicked", "revoked") and mapp.model_sources._open(sid, item.get("key")) == TOKEN_NEW
        assert (await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")).text == "来自老王"
    finally:
        release.set()


async def test_late_share_success_cannot_overwrite_new_session_state(mapp, relay):
    # 旧会话请求已发出 → 新会话兑换并把新会话标记为有限额度状态 → 旧成功迟到不能清掉新状态 / 更改当前来源
    relay.token = TOKEN
    sid = await redeem_and_add(mapp)
    started, release = asyncio.Event(), asyncio.Event()
    relay.chat_hook = _old_session_hook(relay, started, release, mode="success")
    old = asyncio.create_task(mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat"))
    await asyncio.wait_for(started.wait(), 5)
    v = await _redeem_new_session(mapp, relay)
    assert v["id"] == sid
    # 新会话当前处于额度用完（冷却）状态：旧会话成功不能把它清掉
    mapp.model_sources._set_share_state(sid, "daily_limit", "今天的共享额度用完了")
    mapp.llm._served_id = None
    release.set()
    res = await old
    assert res.text == "旧会话成功"
    item = next(x for x in mapp.model_sources._load()["items"] if x["id"] == sid)
    assert item.get("state") == "daily_limit"
    assert mapp.model_sources.key_file(sid).read_text() == TOKEN_NEW
    assert getattr(mapp.model_sources, "_served_id", None) != sid  # 旧会话成功没有把新会话标成当前来源

async def test_share_errors_use_host_language_and_ignore_relay_debug_text(mapp, relay):
    from pam.model.share_receive import refine, share_error_text

    mapp.cfg.language = "en"
    result = await mapp.call("models.share_redeem", {"code": "bad"})
    assert result == {"ok": False, "code": "bad_code", "error": "Enter a valid compute link or code."}
    assert "Agent Computer" in share_error_text("clock", "en") and "Agent Computer" in share_error_text("clock", "zh")
    for code in ("wrong_code", "owner_offline", "pending", "redeemers_full", "invalid_token", "http_503"):
        actual, msg = refine(503, code, "LLMError: HTTP 503: {}", lang="en")
        assert actual == ("relay_down" if code == "http_503" else code)
        assert msg and "HTTP" not in msg and "LLMError" not in msg and not any("一" <= ch <= "鿿" for ch in msg)
