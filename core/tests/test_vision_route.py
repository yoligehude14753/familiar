# T-064 看不了图的模型收到图（pam.vision_route）、T-077 key 只发往存它时的地址：用 test_model_sources 的本机假 OpenAI 服务。
from __future__ import annotations

import json

import pytest

from pam.model import vision_route
from pam.base.turn_context import CURRENT_SESSION
from pam.conf.config import PLATFORM, SRC_PREFIX
from pam.model.llm import LLMError
from pam.model.model_errors import classify, explain
from test_model_sources import KEY_A, KEY_B, _rpc, add, mapp, server  # noqa: F401  （夹具）

IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
MSGS = [{"role": "user", "content": [{"type": "text", "text": "看看这张图"}, IMG]}]


@pytest.fixture(autouse=True)
def _clean():
    vision_route._LEARNED.clear()
    vision_route._DESC.clear()
    vision_route._CAPS.clear()
    yield
    vision_route._LEARNED.clear()
    vision_route._DESC.clear()


def sent_to(server, path: str) -> list[dict]:
    return [b for p, b in server.calls if p == path]


def has_image(body: dict) -> bool:
    return any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in body["messages"])


def text_of(body: dict) -> str:
    out = []
    for m in body["messages"]:
        c = m.get("content")
        out += [p.get("text", "") for p in c if isinstance(p, dict)] if isinstance(c, list) else [c or ""]
    return "\n".join(out)


async def only(mapp, *ids):
    await mapp.rpc_call("models.order", {"order": [*ids, PLATFORM], "disabled": [PLATFORM]})


async def test_model_test_has_vision_item(mapp, server):
    server.mode["t"] = "noimg"
    r = await add(mapp, server, "t", KEY_A)
    assert r["saved"] and r["ok"]  # 看图不是必过项
    ck = next(c for c in r["checks"] if c["id"] == "vision")
    assert ck["ok"] is False and ck["required"] is False and ck["error_kind"] == "image" and "看不了图" in ck["error"]
    assert mapp.llm.sources.images.tested(SRC_PREFIX + r["id"]) is False
    r = await add(mapp, server, "v", KEY_B)
    assert next(c for c in r["checks"] if c["id"] == "vision")["ok"] and mapp.llm.sources.images.tested(SRC_PREFIX + r["id"]) is True


async def test_model_test_vision_result_drives_phone_and_data_source_status(mapp, server):
    """数据源页的 images.vision 走 phone_vision.capable：来源 /models 没报模态、但刚测过「看图」通过时必须算看得了图，
    不能被 /models 的「没说」或旧探测缓存判成看不了图。"""
    from pam.ingest import images
    from pam.ingest.summarize import ROLE
    from pam.phone import phone_vision

    server.model_modes["v"] = {"json": {"data": [{"id": "m-v"}]}}  # /models 有条目，但没报 input_modalities
    r = await add(mapp, server, "v", KEY_B)
    assert r["saved"] and next(c for c in r["checks"] if c["id"] == "vision")["ok"]
    sid = r["id"]
    await only(mapp, sid)
    assert (await phone_vision.capable(mapp, SRC_PREFIX + sid))[0] is True
    st = await images.status(mapp, ROLE)
    assert st["compute"] == "own" and st["vision"] is True


async def test_text_only_model_gets_description_from_vision_source(mapp, server):
    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    await only(mapp, t, v)
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat")
    assert r.provider.endswith("#" + t)  # 还是用户排第一的那个答
    to_t, to_v = sent_to(server, "t"), sent_to(server, "v")
    assert len(to_t) == 1 and not has_image(to_t[0]) and "看过之后的转述" in text_of(to_t[0]) and "红色" in text_of(to_t[0])
    assert len(to_v) == 1 and has_image(to_v[0])  # 能看图的来源只转述了一次
    server.calls.clear()
    await mapp.llm.chat(MSGS, role="chat")
    assert not sent_to(server, "v")  # 同一张图不再转述


async def test_no_vision_source_sends_text_only_with_note(mapp, server):
    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    await only(mapp, t)
    assert (await mapp.rpc_call("models.vision", {})) == {"sees": False, "describer": None, "model": "m-t"}
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat")
    assert r.text == "42"
    body = sent_to(server, "t")[0]
    assert not has_image(body) and "当前用的模型看不了图" in text_of(body)


async def test_failed_image_not_carried_again_this_session(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]  # 测试里看图过了
    await only(mapp, a)
    server.mode["a"] = "noimg"  # 聊天时才发现收不了图
    tok = CURRENT_SESSION.set("ses_img")
    try:
        with pytest.raises(LLMError) as ei:
            await mapp.llm.chat(MSGS, role="chat")
        info = explain(ei.value)
        assert info["kind"] == "image" and "去掉这张图重试" in info["message"] and "模型名" not in info["message"]
        assert SRC_PREFIX + a in json.loads(mapp.db.kv_get("vision.skip:ses_img"))
        server.calls.clear()
        r = await mapp.llm.chat(MSGS, role="chat")  # 再发一次：只送文字
        assert r.text == "42" and not has_image(sent_to(server, "a")[0])
    finally:
        CURRENT_SESSION.reset(tok)


async def test_too_large_image_skipped_for_session_but_model_not_marked(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    await only(mapp, a)
    err = LLMError("HTTP 413: too large", 413)
    tok = CURRENT_SESSION.set("ses_big")
    try:
        mapp.llm.sources.images.failed(SRC_PREFIX + a, MSGS, err)
        out = await mapp.llm.sources.images.prepare(MSGS, SRC_PREFIX + a)
        assert not vision_route.image_urls(out) and "之前发给当前模型没成功" in json.dumps(out, ensure_ascii=False)
    finally:
        CURRENT_SESSION.reset(tok)
    assert SRC_PREFIX + a not in vision_route._LEARNED  # 图太大不等于看不了图：别的会话照常送
    assert vision_route.image_urls(await mapp.llm.sources.images.prepare(MSGS, SRC_PREFIX + a))


def test_error_wording():
    assert classify(404, "") == "address" and "/v1" in explain(LLMError("HTTP 404: page not found", 404))["message"]
    assert classify(404, '{"error":{"code":"model_not_found"}}') == "model"
    assert classify(400, "image_url is only supported by certain models") == "image"
    assert classify(400, "bad things") == "bad_request"


# ---------- T-077 ----------
async def test_changed_address_needs_key_again(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    server.calls.clear()
    with pytest.raises(Exception, match="重新填 key"):
        await mapp.rpc_call("models.test", {"id": a, "base_url": f"{server.url}/evil/v1", "model": "m-a"})
    with pytest.raises(Exception, match="重新填 key"):
        await mapp.rpc_call("models.set", {"id": a, "base_url": f"{server.url}/evil/v1", "model": "m-a"})
    assert not sent_to(server, "evil")
    # 地址没变、只改模型：照旧用已存的 key
    r = await mapp.rpc_call("models.test", {"id": a, "base_url": f"{server.url}/a/v1", "model": "m-a"})
    assert r["ok"]
    # 改地址时重填了 key：可以
    server.keys["b"] = KEY_B
    r = await mapp.rpc_call("models.set", {"id": a, "base_url": f"{server.url}/b/v1", "model": "m-b", "key": KEY_B})
    assert r["saved"]


async def test_plain_http_public_address_asks_first(mapp, server):
    r = await mapp.rpc_call("models.set", {"preset": "custom", "base_url": "http://api.example.com/v1", "key": KEY_A, "model": "m"})
    assert r["saved"] is False and r["needs_confirm"] == "plain_http" and "明文" in r["error"] and not r["checks"]
    r = await mapp.rpc_call("models.test", {"base_url": "http://api.example.com/v1", "key": KEY_A, "model": "m"})
    assert r["needs_confirm"] == "plain_http"
    # 本机 / 局域网的 http 不问
    server.keys["a"] = KEY_A
    r = await mapp.rpc_call("models.test", {"base_url": f"{server.url}/a/v1", "key": KEY_A, "model": "m-a"})
    assert "needs_confirm" not in r and r["ok"]


async def test_queued_call_reads_key_after_gate(mapp, server, monkeypatch):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    await only(mapp, a)
    gate_run = mapp.llm.gate.run

    once = {"done": False}

    async def changed_while_queued(prov, fn, **kw):
        if not once["done"]:  # models.set 里的连通性测试现在也过这同一个门（被本用例替换过的 run）：只在第一次进门时换 key，免得递归
            once["done"] = True
            server.keys["a"] = KEY_B
            await mapp.rpc_call("models.set", {"id": a, "key": KEY_B})  # 排队时换了 key
            server.calls.clear()
        return await gate_run(prov, fn, **kw)

    monkeypatch.setattr(mapp.llm.gate, "run", changed_while_queued)
    r = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert r.text == "42"  # 带的是新 key（假服务按新 key 校验）

    async def removed_while_queued(prov, fn, **kw):
        mapp.model_sources.remove(a)
        server.calls.clear()
        return await gate_run(prov, fn, **kw)

    monkeypatch.setattr(mapp.llm.gate, "run", removed_while_queued)
    with pytest.raises(LLMError):
        await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat", model=SRC_PREFIX + a, fallback=False)
    assert not sent_to(server, "a")


# ---------- M2 / P0-07：图片转述沿用原请求的完整顺序、付费备用与授权 ----------
async def test_paid_description_is_not_used_without_confirmation(mapp, server, monkeypatch):
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "ask"})
    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: "/v/" in u)
    await only(mapp, t, v)
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat")
    assert r.provider.endswith("#" + t)
    assert not sent_to(server, "v")  # ask 未确认：付费识图请求 0
    assert "当前用的模型看不了图" in text_of(sent_to(server, "t")[0])
    # never 同样 0 次付费图片请求
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "never"})
    server.calls.clear()
    await mapp.llm.chat(MSGS, role="chat")
    assert not sent_to(server, "v")
    # allow 时还要有显式的图片外发授权：没有授权回调时付费来源仍不参与转述
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "allow"})
    vision_route._DESC.clear()
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat")
    assert r.provider.endswith("#" + t) and not sent_to(server, "v")
    # 边界给了云端图片授权后，通过真实 LLMClient.chat() 入口仍由付费视觉来源完成转述，文本主模型拿到文字
    vision_route._DESC.clear()
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat", allow_cloud_images=lambda: True)
    to_v, to_t = sent_to(server, "v"), sent_to(server, "t")
    assert r.provider.endswith("#" + t)
    assert len(to_v) == 1 and has_image(to_v[0])
    assert len(to_t) == 1 and not has_image(to_t[0])
    assert "看过之后的转述" in text_of(to_t[0]) and "红色" in text_of(to_t[0])


async def test_vision_source_respects_original_no_share_and_dynamic_cloud_permission(mapp, server, monkeypatch):
    from pam.model.model_errors import explain

    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: "/v/" in u)
    await only(mapp, t, v)
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "allow"})
    server.calls.clear()
    perm = {"allow": False}
    # 图片转述上下文里的外发授权回调为 False：付费视觉来源不参与转述，也不查它或发请求
    out = await mapp.llm.sources.images.prepare(MSGS, SRC_PREFIX + t, context={
        "role": "chat", "bg": False, "no_share": False, "allow_cloud_images": lambda: perm["allow"], "outer_model": SRC_PREFIX + t})
    assert not sent_to(server, "v") and "当前用的模型看不了图" in json.dumps(out, ensure_ascii=False)
    # 动态授权关闭时，即使 fallback 也不把原图发给公网付费来源；主模型收到“看不了图”的说明照常作答
    vision_route._DESC.clear()
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat", allow_cloud_images=lambda: perm["allow"])
    assert r.provider.endswith("#" + t) and not sent_to(server, "v")
    assert "当前用的模型看不了图" in text_of(sent_to(server, "t")[0]) and not has_image(sent_to(server, "t")[0])
    # 排队期间授权打开后，真实聊天入口允许付费视觉来源转述一次，主模型仍由文本来源作答
    perm["allow"] = True
    vision_route._DESC.clear()
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat", allow_cloud_images=lambda: perm["allow"])
    to_v, to_t = sent_to(server, "v"), sent_to(server, "t")
    assert r.provider.endswith("#" + t)
    assert len(to_v) == 1 and has_image(to_v[0])
    assert len(to_t) == 1 and not has_image(to_t[0]) and "看过之后的转述" in text_of(to_t[0]) and "红色" in text_of(to_t[0])

async def test_chat_rechecks_explicit_cloud_permission_before_queued_vision_send(mapp, server, monkeypatch):
    """已授权后进入排队，发送前撤销授权：付费视觉来源必须零请求，主模型只拿到“看不了图”的说明。"""
    server.mode["t"] = "noimg"
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: "/v/" in u)
    await only(mapp, t, v)
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "allow"})
    vision_route._DESC.clear()
    server.calls.clear()
    perm = {"allow": True}
    gate_run = mapp.llm.gate.run
    once = {"hit": False}

    async def revoke_while_queued(prov, fn, **kw):
        if not once["hit"]:
            once["hit"] = True
            perm["allow"] = False
        return await gate_run(prov, fn, **kw)

    monkeypatch.setattr(mapp.llm.gate, "run", revoke_while_queued)
    r = await mapp.llm.chat(MSGS, role="chat", allow_cloud_images=lambda: perm["allow"])
    assert once["hit"] is True
    assert r.provider.endswith("#" + t)
    assert not sent_to(server, "v")
    to_t = sent_to(server, "t")
    assert len(to_t) == 1 and not has_image(to_t[0]) and "当前用的模型看不了图" in text_of(to_t[0])


async def test_chat_no_share_never_forwards_images_to_shared_source(mapp, server, monkeypatch):
    t = (await add(mapp, server, "t", KEY_A))["id"]
    v = (await add(mapp, server, "v", KEY_B))["id"]
    await only(mapp, t, v)
    for p in mapp.cfg.providers:
        if p.name.endswith("#" + v):
            p.sign = lambda method, url, body: {}
            p.friend = True
    server.calls.clear()
    r = await mapp.llm.chat(MSGS, role="chat", no_share=True, allow_cloud_images=lambda: True)
    assert r.provider.endswith("#" + t)
    assert not sent_to(server, "v")
    assert len(sent_to(server, "t")) == 1 and has_image(sent_to(server, "t")[0])


async def test_user_real_image_cannot_use_diagnostic_role_to_bypass_paid_authorization(mapp, server, monkeypatch):
    from pam.model.model_errors import explain
    from pam.model.model_sources import test_image

    v = (await add(mapp, server, "v", KEY_B))["id"]
    monkeypatch.setattr("pam.model.model_sources.is_paid", lambda u: "/v/" in u)
    await only(mapp, v)
    await mapp.rpc_call("models.paid_fallback.set", {"policy": "allow"})
    real = [{"role": "user", "content": [
        {"type": "text", "text": "看这张真实照片"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,REALUSERIMAGEDATA"}}]}]
    server.calls.clear()
    with pytest.raises(LLMError) as ei:
        await mapp.llm.chat(real, role="chat")
    assert explain(ei.value)["kind"] == "image" and not sent_to(server, "v")
    # 即使误传诊断角色，普通用户真实图片在没有显式授权回调时也不能发往付费来源
    with pytest.raises(LLMError) as ei2:
        await mapp.llm.chat(real, role="diagnostic")
    assert explain(ei2.value)["kind"] == "image" and not sent_to(server, "v")
    # 自检合成图 + diagnostic 角色仍可执行既有的来源测试
    server.calls.clear()
    r = await mapp.llm.chat([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": test_image()}}]}], role="diagnostic")
    assert r.text == "红色" and len(sent_to(server, "v")) == 1 and has_image(sent_to(server, "v")[0])
