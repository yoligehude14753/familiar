# persona（B:persona，docs/design/persona.md）：模板与语言、IDENTITY 解析、按会话的人设变体与块序、注释去除、
# 签名 emoji 冷却、外部改动通知（第一轮和自己写的不发）、identity.get / identity.updated、policy 读取与兜底。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_persona.py
from __future__ import annotations

import json
import re

import pytest

from pam.base import design
from pam import prompts
from pam.store.events import IDENTITY_UPDATED
from pam.store.workspace import CORE_FILES, TEMPLATES, Workspace, core_files, identity_fields, strip_comments
from conftest import prompt_of, streamed_text


def sys_of(call) -> str:
    return prompt_of(call["messages"])


def chat_calls(fake_llm):
    return [c for c in fake_llm.calls if c["role"] == "chat"]


# ---------- 模板与解析 ----------
def test_templates_both_languages(tmp_path):
    for lang in ("zh", "en"):
        files = core_files(lang)
        assert set(files) >= {"SOUL.md", "IDENTITY.md", "USER.md", "AGENTS.md", "TOOLS.md", "HEARTBEAT.md"}
        assert files["SOUL.md"].startswith("# SOUL")
        f = identity_fields(files["IDENTITY.md"])
        assert f["name"] == "mili" and f["emoji"] == "✨" and f["avatar"] is None  # #24 的签名 emoji 不倒退
        assert "mili" not in strip_comments(files["SOUL.md"])  # P-WHO-3：名字只在 IDENTITY，改名后 SOUL 不再注入旧名字
    assert "model-relay" not in CORE_FILES["HEARTBEAT.md"] and CORE_FILES["HEARTBEAT.md"].count("\n- ") == 2  # 默认两项（巡检查得了的，proactive-design r3）
    assert "MIT License" in (TEMPLATES / "THIRD_PARTY_NOTICES.md").read_text()
    ws = Workspace(tmp_path / "en", "en")  # J1：en 实例种英文模板
    ws.init()
    assert "Name: mili" in ws.read("IDENTITY.md") and "## Set by the user" in ws.read("SOUL.md") and ws.read("AGENTS.md").startswith("# AGENTS")
    (tmp_path / "en" / "SOUL.md").write_text("# SOUL\n用户自己的")
    ws.init()  # 运行时副本不动
    assert ws.read("SOUL.md") == "# SOUL\n用户自己的"


@pytest.mark.parametrize("lang,old,keyword", [
    ("zh", "一团会发光的小东西，住在你的设备里。", "黄色小鸡"),
    ("en", "a small glowing thing that lives in your devices.", "yellow chick"),
])
def test_existing_default_identity_updates_without_resetting_user_fields(tmp_path, lang, old, keyword):
    ws = Workspace(tmp_path / "ws", lang)
    ws.root.mkdir()
    p = ws.root / "IDENTITY.md"
    template = core_files(lang)["IDENTITY.md"]
    creature = identity_fields(template)["creature"]
    assert keyword in creature
    current = template.replace("warmth: 0.6", "warmth: 0.8") + "\nCustom notes\n"
    before = current.replace(creature, old)
    try:
        for name in ("Familiar", "Mochi"):
            p.write_text(before.replace("mili", name), encoding="utf-8")
            ws.init()
            ws.flush()
            assert ws.read("IDENTITY.md") == current.replace("mili", "mili" if name == "Familiar" else name)
            stat = p.stat().st_mtime_ns
            ws.init()
            assert p.stat().st_mtime_ns == stat
        custom = before.replace("mili", "Familiar").replace(old, "a dragon")
        p.write_text(custom, encoding="utf-8")
        ws.init()
        assert ws.read("IDENTITY.md") == custom
        # 同样的两行也可能出现在用户的注释里，且导入的原文件与新增笔记的换行可能不同。
        old_body = before.replace("mili", "Familiar").replace("\n", "\r\n")
        notes = "\n<!--\n" + old_body + "\n-->\nMy notes\n"
        p.write_bytes((old_body + notes).encode())
        ws.init()
        assert p.read_bytes() == (current.replace("\n", "\r\n") + notes).encode()
    finally:
        ws.close()


def test_identity_fields_rules():
    f = identity_fields("# IDENTITY\n<!-- 名字：注释里的不算 -->\n名字：（还没定）\n形态：\n签名 emoji：🌙✨\n头像：avatars/a.png\n随便一行\n")
    assert f["name"] == "mili" and f["creature"] is None and f["emoji"] == "🌙" and f["avatar"] == "avatars/a.png"
    assert identity_fields("Name: Pip\nSignature emoji: 👨‍👩‍👧 family")["emoji"] == "👨‍👩‍👧"  # 只取第一个字素簇
    assert identity_fields("- **name:** Pip\nemoji: 🔥")["name"] == "Pip"  # 标签不分大小写，兼容 OpenClaw 写法
    assert identity_fields("")["name"] == "mili" and identity_fields("")["emoji"] is None


def test_policy_defaults_readable():
    p = design.policy("persona")
    assert p.get("signature_emoji.cooldown_replies", 0) == 6 and p.get("signature_emoji.enforce", "x") == "cooldown"
    assert p.get("signature_emoji.cooldown_scope", "x") == "visible"
    assert p.get("change_notice.enabled", False) is True and "SOUL.md" in p.get("change_notice.files", [])
    assert p.get("change_notice.max_diff_chars", 0) == 1200 and p.get("standing.strip_html_comments", False) is True
    ids = {u["id"] for u in design.registry()}
    assert {"persona.files_main", "persona.files_side", "persona.files_subagent", "persona.files_worker", "persona.agents", "persona.tools",
            "persona.signature_emoji_cooldown", "persona.file_changed", "persona.policy", "persona.notices", "persona.design"} <= ids
    assert design.where("persona.agents")["effective"] in ("template", "workspace")


# ---------- 块序与按会话的变体 ----------
def test_layout_variants_order():
    want = {"user_chat": "user_chat/persona_files", "side_chat": "side_chat/persona_files",
            "subagent": "subagent/persona_files", "scheduler_worker": "scheduler_worker/persona_files"}
    assert not set(want.values()) & set(prompts.LAYOUTS["proactive_delivery"])  # 投递回合不改人设文件，不拼这块（pg-conflict）
    for layout, block in want.items():
        bs = prompts.LAYOUTS[layout]
        assert block in bs and bs[-1] == "shared/runtime_files", layout  # 常驻文件会随整理变，放系统提示最后（docs/design/prompt-prefix.md）
        others = {b for b in want.values() if b != block}
        assert not others & set(bs), layout  # 每个会话只用自己的变体
    main = prompts.assemble("user_chat", {})
    # 0.3.9.5 提示词瘦身后 how_you_evolve 删除，人设块后面接「怎么做事」；「也归你演化」改写成「也由你维护」
    assert main.index("# 你是谁") < main.index("# 你的人设文件") < main.index("# 怎么做事") < main.index("# 常驻文件")
    assert "也由你维护" in main and "personal-ai-muse" not in main and "model-relay" not in main and "Familiar" in main
    side = prompts.assemble("side_chat", {})
    assert "# 你的人设文件（旁聊）" in side and "也由你维护" not in side  # E4
    sub = prompts.assemble("subagent", {})
    assert "# 主助理的人设文件" in sub and "不是你" in sub and "也由你维护" not in sub  # F3
    w = prompts.assemble("scheduler_worker", {})
    assert "以主助理的名义" in w and "也由你维护" not in w


async def test_runtime_files_strip_comments(app, fake_llm):
    fake_llm.push("好")
    await app.agent.run_turn("你好", session_id="main")
    s = sys_of(chat_calls(fake_llm)[0])
    assert '<file path="AGENTS.md">' in s and '<file path="TOOLS.md">' in s
    assert "OpenClaw" not in s and "<!--" not in s.split("# 常驻文件")[1].split("# 你的人设文件")[0]  # P-FILE-5
    assert "名字：mili" in s and "签名 emoji：✨" in s and "dials" not in s and "warmth" not in s  # 陪伴层：旋钮 frontmatter 不给模型看


# ---------- 冷却 ----------
@pytest.fixture
def persona_directives(app, monkeypatch):
    seen = []
    real = app.persona.directives

    def capture(sid, layout):
        lines = real(sid, layout)
        seen.append(lines)
        return lines

    monkeypatch.setattr(app.persona, "directives", capture)
    return seen


async def test_signature_emoji_cooldown(app, fake_llm, persona_directives):
    fake_llm.push("好呀 ✨", "嗯", "嗯", "嗯", "嗯", "嗯", "嗯", "嗯")
    for _ in range(8):
        await app.agent.run_turn("聊聊", session_id="main")
    cooldown = prompts.render("blocks/turn_directives/signature_emoji_cooldown", emoji="✨").strip()
    assert cooldown
    has = [cooldown in lines for lines in persona_directives]
    assert has == [False] + [True] * 6 + [False]  # 用过一次后接下来六条有冷却指令（B2；陪伴层 design §1.3 冷却 ≥6）
    app.ws.write("IDENTITY.md", app.ws.read("IDENTITY.md").replace("✨", "🌙"))
    fake_llm.push("晚安 ✨")
    await app.agent.run_turn("晚安", session_id="main")
    assert not app.persona.cooldown_active("main", "🌙")
    assert len(persona_directives[-1]) == 1 and "+签名 emoji：🌙" in persona_directives[-1][0]


async def test_cooldown_policy_override_and_enforce(app, fake_llm, persona_directives):
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text('[signature_emoji]\ncooldown_replies = 0\nenforce = "strip_extra"\n')
    fake_llm.push("✨ 第一段\n\n✨ 第二段 ✨", "嗯")
    r = await app.agent.run_turn("讲讲", session_id="main")
    assert r["text"] == "✨ 第一段\n\n第二段"  # 兜底只留第一个，去掉处不留空格
    stored = app.db.one("SELECT content FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")
    assert stored["content"].count("✨") == 1
    await app.agent.run_turn("再说", session_id="main")
    assert persona_directives[-1] == []  # cooldown_replies=0 关掉


# ---------- 外部改动通知 ----------
async def test_change_notice_external_only(app, fake_llm, persona_directives):
    fake_llm.push("好", "好", "好")
    await app.agent.run_turn("在吗", session_id="main")
    assert persona_directives[-1] == []  # 第一轮只记基线
    soul = app.ws.read("SOUL.md")
    app.ws.write("SOUL.md", soul + "- 像老派管家那样说话（2026-10-30）\n")  # 用户在设置页改（G1）
    await app.agent.run_turn("在吗", session_id="main")
    assert len(persona_directives[-1]) == 1
    assert "SOUL.md" in persona_directives[-1][0] and "+- 像老派管家那样说话" in persona_directives[-1][0]
    await app.agent.run_turn("在吗", session_id="main")
    assert persona_directives[-1] == []  # 只通知一次
    # 本会话自己用 pam.edit 改的，下一轮不发（G3）
    fake_llm.push({"text": "", "tool_calls": [("file.edit", {"path": "SOUL.md", "old_string": "像老派管家", "new_string": "像朋友"})]}, "好，以后像朋友那样说话", "嗯")
    await app.agent.run_turn("别像管家了", session_id="main")
    assert "像朋友" in app.ws.read("SOUL.md")
    await app.agent.run_turn("嗯", session_id="main")
    assert persona_directives[-1] == []


async def test_change_notice_not_for_subagent_and_disabled(app, fake_llm, persona_directives):
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text("[change_notice]\nenabled = false\n")
    fake_llm.push("好", "好")
    await app.agent.run_turn("在吗", session_id="main")
    app.ws.write("SOUL.md", "# SOUL\n改了")
    await app.agent.run_turn("在吗", session_id="main")
    assert persona_directives[-1] == []
    assert app.persona.directives("main", "subagent") == []


# ---------- identity ----------
async def test_identity_rpc_and_event(app, fake_llm):
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, background=lambda c: None)
    got = await rpc.call("identity.get", {}, None)
    assert set(got) == {"name", "creature", "description", "vibe", "emoji", "tagline", "avatar"}  # 契约七个键，旋钮不出 Core
    assert got["description"] and all(got[k] == v for k, v in identity_fields(app.ws.read("IDENTITY.md")).items() if k in got)
    app.persona.check_identity()  # 基线
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    await rpc.handler("memory.files.put")({"name": "IDENTITY", "content": "# IDENTITY\n名字：小P\n签名 emoji：🌙\n"}, None)
    ev = app.db.all("SELECT payload FROM events WHERE type=? AND seq>?", (IDENTITY_UPDATED, seq0))
    assert len(ev) == 1 and json.loads(ev[0]["payload"])["name"] == "小P" and json.loads(ev[0]["payload"])["emoji"] == "🌙"
    assert "dials" not in json.loads(ev[0]["payload"]) and "preset" not in json.loads(ev[0]["payload"])
    # 模型自己改名（A3）也发
    fake_llm.push({"text": "", "tool_calls": [("file.edit", {"path": "IDENTITY.md", "old_string": "小P", "new_string": "Pip"})]}, "好，以后叫我 Pip")
    await app.agent.run_turn("以后叫你 Pip", session_id="main")
    ev = app.db.all("SELECT payload FROM events WHERE type=? AND seq>?", (IDENTITY_UPDATED, seq0))
    assert json.loads(ev[-1]["payload"])["name"] == "Pip"


# ---------- 审查修复（第二轮） ----------
def test_templates_no_dev_info_and_en_default_path(tmp_path):
    """模板注释不带内部信息（设置页虽然藏开头注释，文件还能用别的方式打开）：模板里不出现出处、第三方产品名、内部路径（出处只在 THIRD_PARTY_NOTICES）；en 实例 design 默认模板指向 en。"""
    for lang in ("zh", "en"):
        for name, text in core_files(lang).items():
            for bad in ("OpenClaw", "Muse", "MIT", "f7d7148", "prompts/", "Familiar 常驻", "asked Familiar"):
                assert bad not in text, (lang, name, bad)
            # 编辑页（web Memory.tsx / Android MemoryScreen.kt 的 split）只藏 frontmatter、# 标题和紧跟的注释：正文里不能再有注释
            m = re.match(r"^(\s*---\n[\s\S]*?\n---[ \t]*\n)?(\s*#\s[^\n]*\n?)?((?:\s*<!--[\s\S]*?-->)*)([\s\S]*)$", text)
            assert "<!--" not in m.group(4), (lang, name)
    ws = tmp_path / "ws_en"
    ws.mkdir()
    design.configure(None, ws, "en")
    try:
        st = design.where("persona.identity")
        assert st["effective"] == "template" and "/en/" in st["default_path"]
        idt = design.prompt("persona.identity")
        assert idt.startswith("---\n") and "\n# IDENTITY\n" in idt and "Name: mili" in idt and "preset: default" in idt
    finally:
        design.configure(None, None)


def test_identity_lines_and_model_display():
    from pam.chat.persona import model_display
    from pam.store.workspace import identity_lines

    s = identity_lines(core_files("en")["IDENTITY.md"])
    assert "名字：mili" in s and "签名 emoji：✨" in s and "形态：" in s and "<!--" not in s and "头像" not in s and "dials" not in s
    assert model_display("qwen3.8-flash-next-gyro-gyro-s") == "Qwen3.8-Flash"
    assert model_display("qwen3.8-flash-next-abc") == "qwen3.8-flash" and model_display("gpt-x") == "gpt-x"


async def test_enforce_sends_full_text_on_done(app, fake_llm):
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text('[signature_emoji]\nenforce = "strip_extra"\n')
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    fake_llm.push("✨ 一 ✨ 二")
    await app.agent.run_turn("讲讲", session_id="main")
    done = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='delta.message_done' AND seq>?", (seq0,))]
    assert any(d.get("text") == "✨ 一，二" for d in done)


async def test_diff_without_comments_and_identity_baseline_on_init(app, fake_llm):
    fake_llm.push("好", "好")
    await app.agent.run_turn("在吗", session_id="main")
    app.ws.write("SOUL.md", app.ws.read("SOUL.md").replace("改了要告诉用户", "注释改了") + "- 别客套（2026-10-30）\n")
    await app.agent.run_turn("在吗", session_id="main")
    td = sys_of(chat_calls(fake_llm)[-1]).split("# 本轮指令")[-1]
    assert "+- 别客套" in td and "注释改了" not in td and "<!--" not in td
    # App.init 已记基线：第一次改名就推送
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    app.ws.write("IDENTITY.md", "# IDENTITY\n名字：小P\n")
    assert app.persona.check_identity() is True
    assert app.db.one("SELECT COUNT(*) AS n FROM events WHERE type=? AND seq>?", (IDENTITY_UPDATED, seq0))["n"] == 1


def test_snapshot_pruned(app):
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text("[change_notice]\nkeep_sessions = 2\n")
    for sid in ("a", "b", "c"):
        app.persona.changes(sid)
    assert app.db.kv_get("persona_snap:a") is None and app.db.kv_get("persona_snap:c") is not None
    assert json.loads(app.db.kv_get("persona_snap_index")) == ["b", "c"]


# ---------- F40 10-30 复现：代码兜底 ----------
def test_strip_emoji_punctuation():
    from pam.chat.persona import strip_emoji

    assert strip_emoji("做成了 ✨ 今日简报已经生成", "✨") == "做成了，今日简报已经生成"
    assert strip_emoji("正在帮你打开淘宝 ✨ 下面的卡片", "✨") == "正在帮你打开淘宝，下面的卡片"
    assert strip_emoji("好呀 ✨", "✨") == "好呀" and strip_emoji("✨ 开始", "✨") == "开始"
    assert strip_emoji("搞定了！✨ 你看", "✨") == "搞定了！你看"
    assert strip_emoji("Done ✨ Here it is", "✨") == "Done. Here it is" and strip_emoji("all ✨ set", "✨") == "all set"
    assert strip_emoji("一 ✨ 二 ✨ 三", "✨", keep_first=True) == "一 ✨ 二，三"


async def test_cooldown_strips_within_same_turn(app, fake_llm):
    """系统提示一轮只拼一次：同一轮第一步带了 ✨，后面一步再带就在入库前去掉，message_done 带改后全文。"""
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text("[signature_emoji]\ncooldown_replies = 3\n")
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    fake_llm.push({"text": "正在帮你看 ✨ 稍等", "tool_calls": [("file.read", {"path": "SOUL.md"})]}, "看完了 ✨ 没问题")
    r = await app.agent.run_turn("看看", session_id="main")
    rows = app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND content!='' ORDER BY created_at")
    assert [x["content"] for x in rows] == ["正在帮你看 ✨ 稍等", "看完了，没问题"] and r["text"] == "看完了，没问题"
    done = [json.loads(x["payload"]) for x in app.db.all("SELECT payload FROM events WHERE type='delta.message_done' AND seq>?", (seq0,))]
    assert any(d.get("text") == "看完了，没问题" for d in done)
    fake_llm.push("好 ✨", "好 ✨", "好 ✨", "好 ✨")
    for _ in range(3):
        await app.agent.run_turn("嗯", session_id="main")
    last = [x["content"] for x in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND content!='' ORDER BY created_at")]
    assert last[-3:] == ["好", "好", "好 ✨"]  # 最近 3 条里有 ✨ 就去掉；第三条时窗口里已没有，放行一次
    await app.agent.run_turn("嗯", session_id="main")
    assert app.db.one("SELECT content FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")["content"] == "好"


async def test_cooldown_across_visible_sessions(app, fake_llm):
    """点子 / 旁聊会话里刚用过，主聊天也在冷却期（scope=visible）；scope=session 只看本会话。"""
    sid = app.session_store.new_session("idea", title="点子")
    fake_llm.push("做成了 ✨ 简报好了", "淘宝打开了 ✨ 你看")
    await app.agent.run_turn("执行", session_id=sid)
    await app.agent.run_turn("打开淘宝", session_id="main")
    assert app.db.one("SELECT content FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")["content"] == "淘宝打开了，你看"
    dd = design.design_dir()
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    (dd / "policies" / "persona.toml").write_text('[signature_emoji]\ncooldown_scope = "session"\n')
    sid2 = app.session_store.new_session("side", title="旁聊")
    fake_llm.push("好 ✨")
    await app.agent.run_turn("嗯", session_id=sid2)
    assert app.db.one("SELECT content FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at DESC LIMIT 1", (sid2,))["content"] == "好 ✨"


def test_emoji_hold_split_chunks():
    from pam.chat.persona import EmojiHold

    h = EmojiHold("❤️", drop_all=False)  # 两个码位、被切在两块之间
    out = h.feed("好 \u2764") + h.feed("\ufe0f 再") + h.feed(" \u2764") + h.feed("\ufe0f 完") + h.flush()
    assert out == "好 ❤️ 再  完"
    h = EmojiHold("✨", drop_all=True)
    assert h.feed("做成了 ✨ 好") + h.flush() == "做成了  好"


async def test_cooldown_emoji_never_streamed(app, fake_llm, stream_frames):
    """冷却期内的签名 emoji 流式时就不推（F40：不再"✨ 先出来再被删"）；非冷却期只推第一个。"""
    fake_llm.push("做好了 ✨ 你看看 ✨ 还有一份 ✨", "淘宝已经打开了 ✨ 页面正常")
    await app.agent.run_turn("做一下", session_id="main")
    assert streamed_text(stream_frames).count("✨") == 1
    seq1 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    f1 = len(stream_frames)
    await app.agent.run_turn("打开淘宝", session_id="main")
    streamed = streamed_text(stream_frames[f1:])
    assert "✨" not in streamed and "淘宝已经打开了" in streamed
    ends = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type IN ('delta.message_done','delta.message_patch') AND seq>?", (seq1,))]
    assert any(d.get("text") == "淘宝已经打开了，页面正常" for d in ends)  # 补标点后的全文替换已流出的正文


# ---------- 审查修复（第四轮） ----------
def test_templates_r4_fields_and_no_inline_notes():
    """IDENTITY 七个字段（P-ID-1）、frontmatter 只放旋钮；SOUL 正文不留括号占位（P-FILE-5）；HEARTBEAT 不写死名字；说明只在开头一段注释里。"""
    from pam.store.workspace import split_identity

    for lang in ("zh", "en"):
        files = core_files(lang)
        meta, _ = split_identity(files["IDENTITY.md"])
        assert set(meta) == {"preset", "dials"}
        f = identity_fields(files["IDENTITY.md"])
        assert all(f[k] for k in ("name", "creature", "description", "vibe", "emoji", "tagline")) and f["avatar"] is None
        body = strip_comments(files["SOUL.md"])
        assert "（" not in body.split("## 不做的事")[0] and "(When" not in body and "(Anything" not in body
        assert "Familiar" not in files["HEARTBEAT.md"]
        for name in ("SOUL.md", "IDENTITY.md", "AGENTS.md", "USER.md", "TOOLS.md", "HEARTBEAT.md"):
            rest = files[name].split("-->", 1)[1]
            assert "<!--" not in rest, (lang, name)  # 设置页只藏开头那段，正文里不再有注释


def test_who_you_are_defers_personality_and_values():
    t = prompts.load("blocks/user_chat/who_you_are")
    assert "有点损" not in t and "温和、聪明、有点俏皮" in t and "性格和语气在 SOUL.md，照它们来" in t  # 性格以 SOUL 为准（P-WHO-4）
    for w in ("真实", "尽职", "尊重", "不说教", "你是 AI，被真诚问到就如实说"):
        assert w in t, w  # 0.3.9.5 提示词瘦身后七条价值观收成三条（P-WHO-2）


def test_signature_emoji_fe0f_variants(app):
    from pam.chat.persona import has_emoji, strip_emoji

    assert has_emoji("晴 ☀ 了", "☀️") and has_emoji("晴 ☀️ 了", "☀") and not has_emoji("晴了", "☀️")
    assert strip_emoji("晴 ☀ 了", "☀️") == "晴，了"
    sid = app.session_store.new_session("side", title="x")
    app.session_store.add_message(sid, "assistant", "好 ❤")
    assert app.persona._recent_used(sid, "❤️", 6)


async def test_style_item_needs_matching_user_evidence(app, fake_llm):
    """P-B5-1：相处总结里"回应带 ✨"，证据只是用户的普通短消息，算 stale；他自己发过 ✨ 才撑得住。"""
    from pam.store.workspace import ALIGNMENT_SYNTHESIS

    u1 = app.session_store.add_message("main", "user", "帮我买双鞋子")
    u2 = app.session_store.add_message("main", "user", "太好了 ✨")
    a = app.session_store.add_message("main", "assistant", "做成了 ✨")
    app.ws.write(ALIGNMENT_SYNTHESIS, "# x\n\n## 和这位用户怎么相处\n"
                 f"- 回应保持简短、带 ✨（msg:{u1}, msg:{a}）\n- 他爱用 ✨，回应也可以带（msg:{u2}）\n- 回应保持简短（msg:{u1}）\n")
    stale = [it["text"] for it in app.alignment.stale_items()]
    assert any("简短、带" in x for x in stale) and not any("爱用" in x for x in stale) and "回应保持简短" not in stale
    assert "设置页" not in prompts.load("blocks/turn_directives/persona_change_mention")
