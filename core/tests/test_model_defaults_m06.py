"""M06 调用边界默认值回归：kind_call.chat 角色契约，NoiseSender.close / _Virtual.close 的 source 缺省语义。"""
from __future__ import annotations

import pytest

from pam.entry.gateway_conn import NoiseSender
from pam.identity.noise import Cipher, NoiseChannel
from pam.mesh import relay_link as rl
from pam.model import kind_call
from pam.model.llm import LLMResult
from pam.model.llm_kinds import KindCfg


class _StubLLM:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def chat(self, messages, **kw):
        self.calls.append(kw)
        return LLMResult(text="ok")


async def test_kind_call_chat_role_default_cfg_role_and_override_precedence():
    llm = _StubLLM()
    # 缺省：cfg.role 为空时用调用点传的 role（现状）
    await kind_call.chat(llm, KindCfg(kind="demo.kind", role=""), [], role="chat")
    assert llm.calls[-1] == {"role": "chat"}
    # cfg.role 优先于调用点 role
    cfg = KindCfg(kind="demo.kind", role="subagent")
    await kind_call.chat(llm, cfg, [], role="chat")
    assert llm.calls[-1] == {"role": "subagent"}
    # 显式 role_override 覆盖 cfg.role
    await kind_call.chat(llm, cfg, [], role="chat", role_override="diagnostic")
    assert llm.calls[-1] == {"role": "diagnostic"}
    # 空串 override 不算覆盖（沿用既有 or 语义），继续按 cfg.role → role 回落
    await kind_call.chat(llm, cfg, [], role="chat", role_override="")
    assert llm.calls[-1] == {"role": "subagent"}
    await kind_call.chat(llm, KindCfg(kind="demo.kind", role=""), [], role="chat", role_override="")
    assert llm.calls[-1] == {"role": "chat"}


@pytest.mark.parametrize(
    "cfg_role, role, override",
    [
        ("", "", None),     # role 必填但可传空；最终有效角色为空必须拒绝
        ("", "   ", None),  # 全空白同样不是有效角色
        ("", "", ""),       # 三者都是空值
        ("", "chat", "   "),  # 空白 override 不能被当成有效角色
    ],
)
async def test_kind_call_chat_rejects_empty_effective_role(cfg_role, role, override):
    llm = _StubLLM()
    kwargs = {} if override is None else {"role_override": override}
    with pytest.raises(ValueError, match="角色"):
        await kind_call.chat(llm, KindCfg(kind="demo.kind", role=cfg_role), [], role=role, **kwargs)
    assert llm.calls == []  # 拒绝发生在任何模型调用之前


class _FakeWS:
    def __init__(self) -> None:
        self.closed = False
        self.sent: list[tuple[int, bytes, bytes]] = []


class _FakeLink:
    def __init__(self) -> None:
        self.ws = _FakeWS()
        self.conns: dict[bytes, rl._Virtual] = {}

    async def send(self, kind: int, cid: bytes, payload: bytes, *, alive=None) -> None:
        if alive is not None and not alive():
            raise ConnectionError("closed")
        self.ws.sent.append((kind, cid, payload))


def _virtual(cid: bytes) -> tuple[_FakeLink, rl._Virtual]:
    link = _FakeLink()
    v = rl._Virtual(link, cid)
    link.conns[cid] = v
    return link, v


def _sender(v: rl._Virtual) -> NoiseSender:
    return NoiseSender(NoiseChannel(v, Cipher(), Cipher(), b""))


async def test_virtual_close_without_source_records_core_close_and_sends_one_close():
    cid = b"a" * 16
    link, v = _virtual(cid)
    await v.close()
    assert v.closed and cid not in link.conns
    assert (v.close_source, v.close_code, v.close_detail) == ("core_close", 1000, None)
    assert link.ws.sent == [(rl.CLOSE, cid, (1000).to_bytes(2, "big"))]
    # 重复 close（带来源 / 别的码）不覆盖首个原因，也不重发 CLOSE
    await v.close(1013, source="cleanup")
    await v.close(4400)
    assert (v.close_source, v.close_code) == ("core_close", 1000)
    assert link.ws.sent == [(rl.CLOSE, cid, (1000).to_bytes(2, "big"))]


async def test_virtual_close_without_source_does_not_overwrite_existing_noise_error():
    cid = b"b" * 16
    link, v = _virtual(cid)
    detail = "handshake: NoiseError('short message')"
    assert v.note_close("noise_error", detail=detail) is True
    await v.close(4400)  # source=None → core_close 只尝试登记，不改首个 noise_error；缺的码补成 4400
    assert (v.close_source, v.close_code, v.close_detail) == ("noise_error", 4400, detail)
    assert link.ws.sent == [(rl.CLOSE, cid, (4400).to_bytes(2, "big"))]


async def test_noise_sender_close_without_source_does_not_fabricate_cause_and_keeps_code():
    cid = b"c" * 16
    link, v = _virtual(cid)
    await _sender(v).close(1013)
    assert v.closed and cid not in link.conns
    # NoiseSender 不额外登记来源；沿用 _Virtual 的通用 core_close 诊断，传下去的关闭码不被吞成默认 1000
    assert (v.close_source, v.close_code, v.close_detail) == ("core_close", 1013, None)
    assert link.ws.sent == [(rl.CLOSE, cid, (1013).to_bytes(2, "big"))]


async def test_noise_sender_close_without_source_keeps_prior_note_close_first_cause_and_code():
    cid = b"d" * 16
    link, v = _virtual(cid)
    assert v.note_close("gateway_write_failure", code=1013, detail="send timeout") is True
    await _sender(v).close(4400)
    assert (v.close_source, v.close_code, v.close_detail) == ("gateway_write_failure", 1013, "send timeout")
    assert link.ws.sent == [(rl.CLOSE, cid, (1013).to_bytes(2, "big"))]
