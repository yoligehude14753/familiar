# 前缀缓存（docs/design/prompt-prefix.md）：同一会话连续几轮，发给模型的「系统提示 + 工具定义 + 历史」逐字节不变，
# 每轮变的（记忆检索、现在几点、本轮指令）只在这一轮输入前面的那条本轮上下文里。
import datetime as dt
import json

from pam.guard import safety
from pam.chat.session_store import MAIN


class _Later(dt.datetime):
    shift = dt.timedelta(0)

    @classmethod
    def now(cls, tz=None):
        return dt.datetime.now(tz) + cls.shift


def _ctx_index(msgs: list[dict]) -> int:
    return next(i for i, m in enumerate(msgs) if isinstance(m["content"], str) and m["content"].startswith("# 本轮上下文"))


def _bytes(x) -> bytes:
    return json.dumps(x, ensure_ascii=False, sort_keys=False).encode()


async def test_prefix_is_byte_identical_across_turns(app, fake_llm, monkeypatch):
    monkeypatch.setattr(safety, "datetime", _Later)
    texts = ["帮我想想这周末去哪儿玩，最好离家近一点", "那天气怎么样，要不要带伞出门呢", "顺便提醒我周六早上记得给植物浇水"]
    firsts = []
    for k, text in enumerate(texts):
        if k == 1:  # 两轮之间：记下一条新记忆、时间跨过一分钟
            await app.memory.note("他周六要去爬香山", kind="event", quote="记住：我周六去爬香山", explicit=True)
            _Later.shift = dt.timedelta(minutes=2)
        if k == 2:
            _Later.shift = dt.timedelta(minutes=5)
        n = len(fake_llm.calls)
        await app.agent.run_turn(text, session_id=MAIN)
        firsts.append(fake_llm.calls[n])

    sys0 = firsts[0]["messages"][0]
    for c in firsts[1:]:
        assert _bytes(c["messages"][0]) == _bytes(sys0)  # 系统提示
        assert _bytes(c["tools"]) == _bytes(firsts[0]["tools"])  # 工具定义（顺序、序列化）
    assert "香山" not in sys0["content"]

    for k in range(1, len(firsts)):
        p, c = firsts[k - 1]["messages"], firsts[k]["messages"]
        i = _ctx_index(p)
        assert _bytes(c[:i]) == _bytes(p[:i])  # 上一轮本轮上下文之前的全部历史原样不动
        assert texts[k - 1] in c[i]["content"]  # 原来放上下文的位置现在接的是上一轮的输入，历史里不留旧上下文
        assert texts[k] in c[_ctx_index(c) + 1]["content"]  # 本轮上下文紧挨着这一轮输入

    ctx1, ctx2 = (c["messages"][_ctx_index(c["messages"])]["content"] for c in firsts[:2])
    assert "香山" in ctx2 and "香山" not in ctx1
    assert "现在：" in ctx1 and ctx1.split("现在：")[1][:16] != ctx2.split("现在：")[1][:16]
    assert "本轮指令" in ctx1


async def test_old_user_messages_keep_their_labels(app, fake_llm):
    for i in range(25):
        await app.agent.run_turn(f"第 {i} 条消息，随便聊聊", session_id=MAIN)
    msgs = fake_llm.calls[-1]["messages"]
    users = [m for m in msgs if m["role"] == "user" and isinstance(m["content"], str) and "随便聊聊" in m["content"]]
    assert len(users) == 25 and all(m["content"].startswith("[u") for m in users)


async def test_timezone_change_keeps_system_prefix_and_updates_turn_time_context(app, fake_llm, monkeypatch):
    """时区只影响本轮上下文里的时间 / 时区块（time-context），系统提示逐字节不变。"""
    from zoneinfo import ZoneInfo

    zone = [ZoneInfo("Asia/Shanghai")]
    monkeypatch.setattr(safety, "datetime", _Later)
    monkeypatch.setattr(type(app.tasks), "tz", property(lambda self: zone[0]))
    monkeypatch.setattr(type(app.memory), "tz", property(lambda self: zone[0]))

    _Later.shift = dt.timedelta(0)
    n = len(fake_llm.calls)
    await app.agent.run_turn("帮我记一下今天要做什么", session_id=MAIN)
    first = fake_llm.calls[n]
    ctx1 = first["messages"][_ctx_index(first["messages"])]["content"]
    assert "Asia/Shanghai" in ctx1 and "本轮指令" in ctx1

    zone[0] = ZoneInfo("America/Los_Angeles")
    _Later.shift = dt.timedelta(minutes=3)
    n = len(fake_llm.calls)
    await app.agent.run_turn("那明天呢，也提醒我一下", session_id=MAIN)
    second = fake_llm.calls[n]
    ctx2 = second["messages"][_ctx_index(second["messages"])]["content"]
    assert _bytes(second["messages"][0]) == _bytes(first["messages"][0])  # 系统提示不随时区 / 时间变
    assert _bytes(second["tools"]) == _bytes(first["tools"])
    now_line = next(ln for ln in ctx2.splitlines() if ln.startswith("现在："))
    assert "America/Los_Angeles" in now_line and "Asia/Shanghai" not in now_line
    i = _ctx_index(first["messages"])
    assert _bytes(second["messages"][:i]) == _bytes(first["messages"][:i])
