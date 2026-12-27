# 系统提示并入首条用户消息（pam.model.system_fold）：有的中转 / 网关会丢掉 role=system，设置 › 模型 给该来源打开 system_fold 后才并入；默认原样发送。
from __future__ import annotations

from pam.conf.config import SRC_PREFIX
from pam.model import system_fold

from test_model_sources import KEY_A, _rpc, add, mapp, server  # noqa: F401  复用假上游与装配（含给 App 补 rpc_call 的 autouse）


def test_fold_moves_system_into_first_user_text():
    msgs = [{"role": "system", "content": "规则A"}, {"role": "user", "content": "你好"}, {"role": "assistant", "content": "嗨"}, {"role": "user", "content": "再来"}]
    out = system_fold.fold(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[0]["content"].startswith(system_fold.HEAD + "规则A") and out[0]["content"].endswith("你好") and out[2]["content"] == "再来"
    assert msgs[0]["role"] == "system" and msgs[1]["content"] == "你好"  # 入参不改


def test_fold_keeps_images_and_handles_no_user_or_no_system():
    img = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    out = system_fold.fold([{"role": "system", "content": "S"}, {"role": "user", "content": [{"type": "text", "text": "看图"}, img]}])
    assert len(out) == 1 and out[0]["content"][1] == img and out[0]["content"][0]["text"].endswith("看图") and "S" in out[0]["content"][0]["text"]
    only_img = system_fold.fold([{"role": "system", "content": "S"}, {"role": "user", "content": [img]}])
    assert only_img[0]["content"][0]["type"] == "text" and only_img[0]["content"][1] == img
    assert system_fold.fold([{"role": "system", "content": "S"}])[0]["role"] == "user"
    plain = [{"role": "user", "content": "x"}]
    assert system_fold.fold(plain) is plain


def test_fold_joins_multiple_system_and_never_emits_developer():
    msgs = [{"role": "system", "content": "规则A"}, {"role": "developer", "content": "规则B"},
            {"role": "user", "content": "你好"}]
    out = system_fold.fold(msgs)
    assert [m["role"] for m in out] == ["user"]
    assert out[0]["content"].startswith(system_fold.HEAD + "规则A\n\n规则B") and out[0]["content"].endswith("你好")
    assert "developer" not in [m["role"] for m in out]


def test_fold_preserves_turn_context_tags_and_user_visible_text():
    tagged = "<turn-context>\n# 本轮上下文\n现在：09:00\n</turn-context>\n\n用户原话"
    msgs = [{"role": "system", "content": "规则"}, {"role": "user", "content": tagged},
            {"role": "assistant", "content": "嗨"}, {"role": "user", "content": "再来"}]
    out = system_fold.fold(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[0]["content"].startswith(system_fold.HEAD + "规则")
    assert out[0]["content"].endswith(tagged)  # 标签与用户原文逐字保留
    assert out[2]["content"] == "再来"


async def test_pref_off_by_default_and_on_folds_request(mapp, server):  # noqa: F811
    r = await add(mapp, server, "a", KEY_A)
    sid = next(s["id"] for s in r["sources"] if s["kind"] == "user")
    assert next(s for s in r["sources"] if s["id"] == sid)["system_fold"] is False
    msgs = [{"role": "system", "content": "人设规则"}, {"role": "user", "content": "hi"}]
    await mapp.llm.chat(msgs, role="chat")
    sent = [b for p, b in server.calls if p == "a"][-1]
    assert [m["role"] for m in sent["messages"]] == ["system", "user"]  # 默认：原样发
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "system_fold": True})
    assert next(s for s in v["sources"] if s["id"] == sid)["system_fold"] is True
    assert mapp.cfg.system_fold_pref[SRC_PREFIX + sid] is True
    await mapp.llm.chat(msgs, role="chat")
    sent = [b for p, b in server.calls if p == "a"][-1]
    assert [m["role"] for m in sent["messages"]] == ["user"] and "人设规则" in sent["messages"][0]["content"] and sent["messages"][0]["content"].endswith("hi")
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "system_fold": None})
    assert next(s for s in v["sources"] if s["id"] == sid)["system_fold"] is False
