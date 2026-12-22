# 0.3.9.12 连跑：助理问了他一句、他还没回，几分钟后整点主动推送把「等待用户回复…」当成答应过的提醒连发 5 条，其中一条在提醒回合里直接把产物改了，
# 另一条同一回合连着出了两条几乎一样的消息。三处：承诺账本不记没有时间的「等他回话」、主动回合不新建 / 改动他的东西、最后一步重写上一步的话只留一条。
# 跑：PYTHONPATH=core/src:diary/src python -m pytest tests/test_fix0398_wait_nag.py -q -p no:cacheprovider
from __future__ import annotations

from datetime import datetime, timedelta

from conftest import modules_on, tool_call
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy, responder  # noqa: F401

from pam import prompts

_mods = modules_on("companion")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


# 线上 12:20 那次扫描入账的五条（what / quote 原样），when 都是扫描当时
WAITING = [
    ("等待用户回复是否要做打地鼠不限时版本（爪出来就一直玩，点空扣2分，手动结束，最高分存本地）",
     "要不要我照当时说的样子做一版不限时的：爪子出来就一直玩，点空扣 2 分，手动结束，最高分存本地？"),
    ("等待用户回复海边火舞素材是否还要做以及它们在哪儿、放哪个平台的草稿箱", "还要不要做？要的话告诉我它们在哪儿、放哪个平台的草稿箱。"),
    ("等待用户回复是否发送给LL的「这周先不用」消息", "要发那句「这周先不用」吗？你说一声我就发。"),
    ("等待调研agent返回各harness跑本地模型的踩坑案例后，与显卡实测一起拼成可发给团队的PPT",
     "已派一个调研 agent 去查各 harness 跑本地模型的真实踩坑案例（带出处，不用星标数），回来后我把它和显卡实测一起拼成 PPT。"),
    ("等待用户在小米手机上打开 Familiar 连接后，进入微信查看封号提示并走申诉页面", "打开手机上的 Familiar，连上之后我进微信帮你看封号提示、走申诉页面"),
]


# ---------- 2. 主动回合不新建 / 改动他的东西 ----------
async def _make_app(app, fake_llm) -> str:
    fake_llm.push(tool_call("artifact.create_app", title="猫抓板打地鼠", files=[{"path": "index.html", "content": "<h1>30 秒</h1>"}]), "做好了。")
    await app.agent.run_turn("做个打地鼠", session_id="main")
    return app.db.one("SELECT artifact_id FROM artifacts ORDER BY created_at DESC LIMIT 1")["artifact_id"]


async def test_proactive_turn_does_not_edit_or_create_artifacts(app, fake_llm):
    aid = await _make_app(app, fake_llm)
    before = app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"]
    fake_llm.push(tool_call("artifact.list", query="打地鼠"),
                  tool_call("artifact.edit", artifact_id=aid, file="index.html", old_string="30 秒", new_string="已玩 N 秒"),
                  tool_call("artifact.create_file", format="markdown", title="不限时版说明", content="# x"),
                  tool_call("file.write", path="outputs/notes.md", content="x"),
                  tool_call("file.write", path="memory/2026-11-11.md", content="\n- 问了他要不要不限时版\n", mode="append"),
                  "打地鼠那版还带倒计时。要不要我做一版不限时的？")
    res = await app.agent.run_turn("[后台更新] 主动推送草稿（提个醒，今天该知道）\n待说的事：答应过提醒他：等待用户回复是否要做打地鼠不限时版本",
                                   session_id="main", origin="proactive", layout="proactive_delivery", hidden_input=True, buffered=True)
    tools = {r["name"]: r for r in app.session_store.history("main") if r["role"] == "tool" and r["name"] != "artifact.create_app"}
    assert aid in tools["artifact.list"]["content"]  # 只读照常
    for name in ("artifact.edit", "artifact.create_file"):
        assert "没有执行" in tools[name]["content"] and "先问他" in tools[name]["content"], tools[name]["content"]
    writes = [r["content"] for r in app.session_store.history("main") if r["role"] == "tool" and r["name"] == "file.write"]
    assert "没有执行" in writes[0] and "没有执行" not in writes[1]  # 日记照常记
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == before
    assert not (app.ws.root / "outputs" / "notes.md").exists()
    assert res["status"] == "done" and "要不要" in res["text"]


async def test_user_turn_still_edits_artifacts(app, fake_llm):
    """他自己开口让改的那一轮不受影响。"""
    aid = await _make_app(app, fake_llm)
    fake_llm.push(tool_call("artifact.edit", artifact_id=aid, file="index.html", old_string="30 秒", new_string="不限时"), "改好了，现在不限时。")
    await app.agent.run_turn("做一版不限时的", session_id="main")
    tool = [r for r in app.session_store.history("main") if r["role"] == "tool"][-1]
    assert tool["name"] == "artifact.edit" and "没有执行" not in tool["content"] and '"version"' in tool["content"]


# ---------- 3. 最后一步把上一步的话换几个字再写一遍：两条都照它写的发，程序不替它删（R-13） ----------
A = "调研那边还没交回结果，踩坑案例还没拿到，所以 PPT 没动（原文件还是 14 页那版）。结果回来我马上把它和显卡实测拼好给你。"
B = "调研那边还没交回结果，踩坑案例还没拿到，所以 PPT 没动（还是原来那 14 页）。结果回来我马上把它和显卡实测拼好交给你。"


async def test_restated_reply_is_sent_as_written(app, fake_llm):
    from pam.base import design
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "reply.toml").write_text("[repeat]\noverlap = 0.7\n", encoding="utf-8")  # 线上覆盖文件里留着旧键：不读、不报错
    try:
        fake_llm.push({"text": A, "tool_calls": [("device.list", {})]}, B)
        res = await app.agent.run_turn("调研做到哪了", session_id="main")
    finally:
        (d / "reply.toml").unlink()
    said = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND content!='' ORDER BY created_at, rowid")]
    assert said == [A, B] and res["status"] == "done"


async def test_different_interim_text_is_kept(app, fake_llm):
    fake_llm.push({"text": "我先看看设备在不在线，再回你这件事的进度。", "tool_calls": [("device.list", {})]}, B)
    await app.agent.run_turn("调研做到哪了", session_id="main")
    said = [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND content!='' ORDER BY created_at, rowid")]
    assert said == ["我先看看设备在不在线，再回你这件事的进度。", B]
