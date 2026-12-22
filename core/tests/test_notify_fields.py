# bot_message 的 notify_title / notify_text（N4）：系统通知里给用户看的标题和一句摘要；不带卡片 token、Markdown、内部 id，不进消息 meta。
# 跑：uv run pytest tests/test_notify_fields.py
import json

from pam.chat.presentations import notify_line


def bot_messages(app):
    return [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "bot_message"]


def test_notify_line_is_one_plain_sentence():
    s = "**意大利四城**三套口径人口对照已做好。罗马、米兰、那不勒斯、都灵在市区、连片都市区、行政大都会区口径下的数字矩阵。\n\n[[widget:file_0123456789ab]]"
    assert notify_line(s) == "意大利四城三套口径人口对照已做好。"
    # 太短的开头句连下一句；任何 [[…]] 记号、内部 id 和留下的空括号都去掉
    assert notify_line("好了。产物 art_0a1b2c3d4e5f（见卡片）已经放进目标里。[[hatch_widget:x]]") == "好了。产物（见卡片）已经放进目标里。"
    assert notify_line("看这里（art_0a1b2c3d4e5f）就行，没问题的话我继续") == "看这里就行，没问题的话我继续"
    assert len(notify_line("长" * 300)) == 80 and notify_line("长" * 300).endswith("…")


async def test_post_agent_message_passes_notify_fields_but_not_into_meta(app):
    mid = app.session_store.post_agent_message("main", "这件事我拆成了 4 步，先做好了第一份「意日六城人口对照」。\n\n要点如下。",
                                       meta={"source": "proactive", "notify_title": "意日六城人口对照", "notify_text": "东京、大阪、名古屋和意大利三城的人口按同一口径对上了。"})
    b = bot_messages(app)[-1]
    assert b["message_id"] == mid and b["notify_title"] == "意日六城人口对照"
    assert b["notify_body"] == "东京、大阪、名古屋和意大利三城的人口按同一口径对上了。"
    assert b["preview"].startswith("这件事我拆成了")  # preview 照旧，老客户端不受影响
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])
    assert "notify_title" not in meta and "notify_text" not in meta and meta["source"] == "proactive"


def test_timezone_ids_and_reminder_head_are_dropped():
    from pam.chat.presentations import reminder_line
    assert notify_line("提醒：notif-0391（现在 21:28，周二，Asia/Shanghai）。") == "提醒：notif-0391（现在 21:28，周二）。"
    assert reminder_line("提醒：notif-0391（现在 21:28，周二，Asia/Shanghai）。") == "notif-0391（现在 21:28，周二）。"
    assert reminder_line("该出门接孩子了，记得带上雨伞和水壶，今天下午有雷阵雨。别忘了顺路买牛奶。") == "该出门接孩子了，记得带上雨伞和水壶，今天下午有雷阵雨。别忘了顺路买牛奶。"


async def test_reminder_bot_message_keeps_the_whole_reminder(app):
    # N8：到点提醒的正文不按「取第一句、80 字」再截一次，提醒的事整段留着
    long = "该出门接孩子了，记得带上雨伞和水壶，今天下午有雷阵雨。别忘了顺路买牛奶和明早的面包，还有给老师的那份表格。"
    app.session_store.post_agent_message("main", "提醒：" + long, meta={"source": "task", "job_id": "job_0123456789ab", "notify_kind": "reminder", "notify_text": long})
    b = bot_messages(app)[-1]
    assert b["notify_kind"] == "reminder" and b["notify_body"] == long


def test_is_reminder():
    from pam.tasking.tasks import is_reminder
    assert is_reminder({"title": "提醒 notif-0391", "prompt": "到点提醒用户"})
    assert is_reminder({"title": "", "prompt": "Remind me to call mom"})
    assert not is_reminder({"title": "每周报价汇总", "prompt": "汇总本周报价"})


async def test_user_chat_reply_emits_bot_message_reply(app, fake_llm):
    # N5 / PU-42：用户开口的那轮回复完了发 bot_message{source:reply, origin:chat}；端上自己判断在不在看这个会话
    fake_llm.push("放下手机，**泡个脚**或写两行明天的待办。这样睡得更快。")
    turn = await app.agent.run_turn("睡前十分钟适合做什么？", session_id="main")
    b = [x for x in bot_messages(app) if x["source"] == "reply"]
    assert len(b) == 1 and b[0]["message_id"] == turn["message_ids"][-1] and b[0]["origin"] == "chat"
    assert b[0]["notify_body"] == "放下手机，泡个脚或写两行明天的待办。这样睡得更快。"  # 聊天回复整段进通知，不只第一句


async def test_hidden_turn_emits_no_reply_bot_message(app, fake_llm):
    # 内部续跑（hidden_input）不是用户开口的那轮：不按聊天回复发通知
    fake_llm.push("内部续跑的结果。")
    await app.agent.run_turn("（系统）继续", session_id="main", hidden_input=True)
    assert not [x for x in bot_messages(app) if x.get("origin") == "chat"]


async def test_notify_body_of_task_result_is_whole_cleaned_message_and_title_is_optional(app):
    app.session_store.post_agent_message("main", "## 今天的天气\n明天**晴**，最高 18 度。记得带伞以防万一。", meta={"source": "task", "job_id": "job_0123456789ab"})
    b = bot_messages(app)[-1]
    assert "notify_title" not in b and b["notify_body"] == "今天的天气 明天晴，最高 18 度。记得带伞以防万一。" and "notify_text" not in b
