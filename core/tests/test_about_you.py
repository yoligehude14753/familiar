# 「关于你」每日自述（mem/about_you.py）：每天只写一次、用户手写不被覆盖、敏感与他人信息不进模型也不进正文、清除后不再回填。假模型，不连线上。
from __future__ import annotations

import re

from conftest import finish, step_of
from test_memory_infer import add_claim, rpc

USER = "# USER\n\n称呼：小林\n"
MEM = ("# MEMORY\n\n## 长期事实\n- 用户在北京海淀做后端开发\n- 用户在准备一个叫 Familiar 的个人助理项目\n- 用户的银行卡验证码是 123456\n"
       "- 用户最近在服用抗抑郁药物\n- 同事小王说他下周要离职\n")


def prompt_of(fake_llm) -> str:
    return "\n".join(m["content"] for m in fake_llm.calls[-1]["messages"])


def ref_of(prompt: str, needle: str) -> int:
    m = re.search(rf"\[(\d+)\][^\n]*{re.escape(needle)}", prompt)
    assert m, f"提示词里没有「{needle}」"
    return int(m.group(1))


def writer(fake_llm, sentences):
    """sentences: [(句子, 依据行里的关键词)]；按提示词里的行号给 refs。"""
    def r(m, role, t):
        if step_of(m) != "about_you/about":
            return finish(outcome="no_change")
        p = "\n".join(x["content"] for x in m)
        ss = [{"text": s, "refs": [ref_of(p, k)]} for s, k in sentences]
        return finish(about="".join(s for s, _ in sentences), sentences=ss)
    fake_llm.responder = r


def seed(app):
    app.ws.write("USER.md", USER)
    app.ws.write("MEMORY.md", MEM)


async def test_written_once_per_day(app, fake_llm):
    seed(app)
    writer(fake_llm, [("你在北京做后端开发，最近在做 Familiar 这个个人助理项目。", "后端开发")])
    r = await app.about_you.run(trigger="heartbeat")
    assert r["outcome"] == "written"
    g = app.about_you.get()
    assert "后端开发" in g["text"] and g["updated_at"] and g["auto"] and g["sentences"][0]["lines"]
    n = len(fake_llm.calls)
    assert (await app.about_you.run(trigger="review"))["outcome"] == "already_today"  # 同一天第二次：不调模型
    assert (await app.about_you.run_if_due())["outcome"] == "idle" and len(fake_llm.calls) == n
    app.about_you.today = lambda: "2999-01-01"  # 隔天：再写一次
    assert (await app.about_you.run(trigger="heartbeat"))["outcome"] == "written" and len(fake_llm.calls) == n + 1


async def test_user_written_profile_is_kept_and_listed_apart(app, fake_llm):
    seed(app)
    writer(fake_llm, [("你在北京做后端开发。", "后端开发")])
    await app.about_you.run()
    assert app.ws.read("USER.md") == USER  # 单写手约定：这条路径不碰 USER.md
    assert "他自己写的" in prompt_of(fake_llm) and "小林" in prompt_of(fake_llm)  # 手写的当参照给模型
    r = await rpc(app).call("memory.list", {}, None)
    assert "小林" in r["profile"]["text"] and "后端开发" not in r["profile"]["text"]  # 用户手写与 AI 写的分开
    assert "后端开发" in r["about"]["text"] and r["about"]["auto"] is True
    # 用户之后改了手写内容：AI 段作废等重写，手写的原样保留
    await rpc(app).call("memory.files.put", {"name": "USER.md", "content": USER + "称呼：小林\n时区：东八区\n"}, None)
    assert "东八区" in app.ws.read("USER.md") and app.about_you.get()["text"] == ""


async def test_sensitive_never_reaches_model_or_text(app, fake_llm):
    seed(app)
    app.ws.write("MEMORY.md", MEM + "- 用户的订单号是 20261120998877\n")
    writer(fake_llm, [("你在北京做后端开发。", "后端开发"), ("你的验证码是 123456。", "北京海淀"), ("你最近在服用抗抑郁药物。", "北京海淀")])
    r = await app.about_you.run()
    p = prompt_of(fake_llm)
    assert r["outcome"] == "written"
    for bad in ("123456", "抗抑郁", "20261120998877"):
        assert bad not in p  # 材料里就已经过滤
    text = app.about_you.get()["text"]
    assert text == "你在北京做后端开发。"  # 模型自己写出的敏感句再被代码拦掉（验证码、药物）
    # 句子没有依据行也不要
    fake_llm.responder = lambda m, role, t: finish(about="你喜欢爬山。", sentences=[{"text": "你喜欢爬山。", "refs": [999]}])
    app.about_you.today = lambda: "2999-01-02"
    assert (await app.about_you.run())["outcome"] == "no_change" and app.about_you.get()["text"] == "你在北京做后端开发。"


async def test_others_do_not_leak_in(app, fake_llm):
    seed(app)
    add_claim(app, "o1", "同事小王说他下周要离职", kind="fact", origin="message:wechat", hyp=0)
    sid = app.session_store.new_session("group", title="项目群")
    app.session_store.add_message(sid, "user", "我是群里的小李，我下周去上海出差")  # 群聊里别人（和他）说的话不读
    app.session_store.add_message("main", "user", "我最近晚上都在改 Familiar 的记忆页")
    writer(fake_llm, [("你最近在改 Familiar 的记忆页。", "记忆页")])
    assert (await app.about_you.run())["outcome"] == "written"
    p = prompt_of(fake_llm)
    assert "小王" not in p and "小李" not in p and "上海出差" not in p  # 他人消息来源的条目、群聊发言都不进
    assert "记忆页" in p and "后端开发" in p  # 他本人在主聊天里说的、他自己的条目照常用


async def test_clear_stops_backfill_until_reenabled(app, fake_llm):
    seed(app)
    writer(fake_llm, [("你在北京做后端开发。", "后端开发")])
    await app.about_you.run()
    r = await rpc(app).call("memory.about.clear", {}, None)
    assert r["text"] == "" and r["auto"] is False and app.ws.read("USER.md") == USER
    n = len(fake_llm.calls)
    app.about_you.today = lambda: "2999-02-01"
    assert (await app.about_you.run())["outcome"] == "disabled"
    assert (await app.about_you.run(force=True))["outcome"] == "disabled"  # 手动也不回填
    assert (await app.about_you.run_if_due())["outcome"] == "idle" and len(fake_llm.calls) == n
    await app.portrait.run()  # 夜间任务那条线同样不回填
    assert app.about_you.get()["text"] == ""
    assert (await rpc(app).call("memory.about.set", {"auto": True}, None))["auto"] is True
    assert (await app.about_you.run())["outcome"] == "written" and "后端开发" in app.about_you.get()["text"]


async def test_no_signal_is_quiet(app, fake_llm):
    r = await app.about_you.run()
    assert r["outcome"] == "no_signal" and not fake_llm.calls
    assert app.about_you.due() == ""  # 没材料：隔几小时才再看，不每次复核都记一次空运行
