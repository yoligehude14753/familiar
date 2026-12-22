# 年度报告推卡「不出选项」收口（v5，用户 12-17）：
#   「不要给用户不同视角的选项，没有意义。就是卡片或者说 HTML 就行。不要出选项。」
#
# 这条测试钉三件事，全部钉在**数据**上（不是「端上把按钮藏起来」）：
#   ① annual_report 的主动卡只有一个收尾动作（生成 / 打开），`dismiss=None`；posted kwargs 里不存在
#      reangle / restyle / export / options / 视角 这类东西——卡上就没有第二个动作键可点；
#   ② 卡面文案（seen / did / why / 按钮字）0 禁用词（含「会话」）、0 内部词（视角 / 皮肤 / skin / 模板）；
#      即使有人把内部叫法写回 `_texts`，`public_copy` 也会整句丢掉并用兜底句顶上；
#   ③ 挂了产物的那一轮：`attach_card` 打上 `NO_OPTIONS`，`tools/reply.create_options` 直接 error 且
#      **一条 option 记录都不落库**；没挂产物的普通轮次逐字不变（同一份校验路径照走）。
#
# 纪律：全部假宿主 / 假 ctx，不碰真 $HOME、不碰真库、不碰真 presentations。
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from pam.annual_report import proactive
from pam.tools.annual_report import NO_OPTIONS, attach_card
from pam.tools.reply import create_options

YEAR = 2026
NOW = 1_780_000_000.0  # 只用来钉年份（与既有 proactive 测试同一把尺）

# CONTRACT §0.4 的禁用词（与 themes._BANNED / semantics.BANNED 同一份名单，含「会话」）。
BANNED = ("AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源",
          "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
          "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话")
# 产品内部叫法：用户不该在卡上看到（与 proactive.INTERNAL_WORDS 同一份）。
INTERNAL = proactive.INTERNAL_WORDS
# 卡片数据里一个都不许出现的动作键 / 关键词（换视角、重出一版、导出都是选项思维）。
FORBIDDEN_KEYS = ("reangle", "restyle", "export", "options", "actions", "buttons", "angle", "skin", "视角", "导出")


# ---------------------------------------------------------------- 假宿主

class FakeExits:
    """假的主动出口：按契约的公开签名收 post(...)，逐次原样记下来。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_noopt1"} if ret is None else ret

    def post(self, **kw):
        self.calls.append(kw)
        return dict(self.ret, exit=kw["exit"])


class FakeModules:
    def enabled(self, _name: str) -> bool:
        return True


class FakeCfg:
    def __init__(self, data_dir: Path, language: str = "zh"):
        self.data_dir = Path(data_dir)
        self.language = language


class FakeApp:
    def __init__(self, data_dir: Path, *, exits=None):
        self.cfg = FakeCfg(data_dir)
        self.proactive_exits = exits if exits is not None else FakeExits()
        self.modules = FakeModules()


@pytest.fixture
def app_factory(tmp_path, monkeypatch):
    """三道门全钉住：够不够格（has_sessions）/ 读取开关 / 落盘状态——本文件只测「卡长什么样」。"""

    def make(*, generated: str | None = None, exits=None) -> FakeApp:
        state = {} if generated is None else {
            "year": YEAR,
            "census": {"sessions": {"total": 42}},
            "artifact": {"artifact_id": generated},
        }
        monkeypatch.setattr(proactive, "has_sessions", lambda app, year: True)
        monkeypatch.setattr(proactive, "reading_off", lambda app: False)
        monkeypatch.setattr(proactive, "_report_state", lambda app: dict(state))
        return FakeApp(tmp_path, exits=exits)

    return make


def _posted(app: FakeApp) -> dict:
    assert len(app.proactive_exits.calls) == 1, f"应当只发一条卡，实际 {len(app.proactive_exits.calls)} 条"
    return app.proactive_exits.calls[0]


def _card_blob(call: dict) -> str:
    """卡上所有会给他看的字：四段正文 + 按钮字 + do + 主题。"""
    return "\n".join([str(call.get("seen") or ""), str(call.get("did") or ""), str(call.get("why") or ""),
                      str(call.get("button", ("", ""))[0]), str(call.get("topic") or ""), str(call.get("do") or "")])


# ================================================================ ① 卡上只有一个收尾动作

@pytest.mark.parametrize("artifact,button", [(None, ("Create my report", "go")),
                                              ("art_2026", ("Open my report", "open"))])
def test_english_invitation_and_completed_report(app_factory, artifact, button):
    app = app_factory(generated=artifact)
    app.cfg.language = "en"
    proactive.maybe_notify(app, year=YEAR, now=NOW)
    call = _posted(app)
    assert call["topic"] == f"{YEAR} Year in Review"
    assert call["button"] == button and call["dismiss"] is None
    assert call["artifact_id"] == artifact and call["payload"] == {"year": YEAR}
    assert call["origin"] == f"annual_report:{YEAR}"
    assert all(call[key] for key in ("seen", "did", "why"))
    assert _card_blob(call).isascii()
    if artifact:
        assert call["do"] == ""
    else:
        assert proactive.DO_TOOL in call["do"] and str(YEAR) in call["do"]
    assert proactive.maybe_notify(app, year=YEAR, now=NOW + 1) is None
    assert len(app.proactive_exits.calls) == 1


def test_proactive_card_has_exactly_one_action(app_factory):
    """还没出过：一个「生成我的年度总结 / go」；没有第二颗按钮，也没有「先不用」（dismiss=None）。"""
    app = app_factory()

    proactive.maybe_notify(app, year=YEAR, now=NOW)
    call = _posted(app)

    assert call["button"] == (proactive.LABEL_GENERATE, "go")
    assert call["dismiss"] is None
    assert call["exit"] == "suggest"
    # 数据里就没有别的动作：post 的 kwargs 只有那一个 button=
    assert sum(1 for k in call if k in ("button", "dismiss")) == 2
    assert isinstance(call["button"], tuple) and len(call["button"]) == 2


def test_proactive_card_after_generation_opens_instead_of_asking(app_factory):
    """已出过：一个「打开我的年度总结 / open」直达产物；同样没有第二颗按钮。"""
    app = app_factory(generated="art_2026")

    proactive.maybe_notify(app, year=YEAR, now=NOW)
    call = _posted(app)

    assert call["button"] == (proactive.LABEL_OPEN, "open")
    assert call["dismiss"] is None
    assert call["exit"] == "done"
    assert call["artifact_id"] == "art_2026"


def test_no_reangle_restyle_export_keys_in_the_card(app_factory):
    """卡片数据里 0 处 reangle / restyle / export / options / actions / angle / 导出 / 视角。"""
    for i, generated in enumerate((None, "art_2026")):
        app = app_factory(generated=generated)
        proactive.mark_path(app).unlink(missing_ok=True)  # 两轮各自独立（标记文件是「一年只问一次」的那份）
        assert not proactive.mark_path(app).exists()
        proactive.maybe_notify(app, year=YEAR, now=NOW)
        dumped = json.dumps(_posted(app), ensure_ascii=False, default=str).lower()
        for key in FORBIDDEN_KEYS:
            assert key.lower() not in dumped, f"卡片数据里出现了 {key!r}"
        # seen / did / why / topic 也不可能带中文「视角」
        assert "视角" not in _card_blob(_posted(app))


def test_exit_is_recorded_once_even_if_pressed_twice(app_factory):
    """连点两次（连着调两遍）只记一次 exit：第二次一条都不发，标记里这一年也只有一条。"""
    app = app_factory()

    first = proactive.maybe_notify(app, year=YEAR, now=NOW)
    second = proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert first is not None and second is None
    assert len(app.proactive_exits.calls) == 1
    marks = json.loads(proactive.mark_path(app).read_text(encoding="utf-8"))
    assert list(marks["pushed"]) == [str(YEAR)]
    assert marks["pushed"][str(YEAR)]["exit"] == "suggest"
    assert marks["pushed"][str(YEAR)]["item_id"] == "pci_noopt1"


# ================================================================ ② 文案：0 禁用词、0 内部词

def test_card_copy_has_no_banned_or_internal_words(app_factory):
    for generated in (None, "art_2026"):
        app = app_factory(generated=generated)
        proactive.mark_path(app).unlink(missing_ok=True)  # 同上：两条用例各自从「没问过」开始
        proactive.maybe_notify(app, year=YEAR, now=NOW)
        blob = _card_blob(_posted(app))
        for word in BANNED:
            assert word not in blob, f"卡面出现禁用词 {word!r}"
        for word in INTERNAL:
            assert word.lower() not in blob.lower(), f"卡面出现内部词 {word!r}"
        assert str(YEAR) in blob


def test_public_copy_drops_the_sentence_that_says_the_angle():
    """「用的是吐槽视角」这一句整句不许上卡；相邻那句好话留着（不粘成半句）。"""
    dirty = "这一年跑得挺猛。这里用的是吐槽视角，读着挺好笑。随时能打开。"

    out = proactive.public_copy(dirty, fallback="兜底句")

    assert "视角" not in out
    assert "这一年跑得挺猛。" in out
    assert "随时能打开。" in out
    assert "吐槽" not in out  # 那一句整句丢了，不留半句


def test_public_copy_falls_back_when_everything_is_internal():
    """整句都是内部叫法 → 一个字都不留，用兜底句（不返回空串、也不返回半句）。"""
    assert proactive.public_copy("用的是杂志皮肤模板那一套。", fallback="已经做好了") == "已经做好了"
    assert proactive.public_copy("", fallback="已经做好了") == "已经做好了"


def test_public_copy_leaves_clean_copy_untouched():
    """没有内部词的文案一个字符都不动（兜底不许篡改正常文案）。"""
    clean = "把这一年跑过的 AI 对话做成了一份能翻的总结，随时能打开"

    assert proactive.public_copy(clean, fallback="兜底") == clean


def test_wired_sanitizer_keeps_internal_words_off_the_card(app_factory, monkeypatch):
    """就算 `_texts` 被人写回内部叫法，post 出去的仍然是洗过的文案 + 兜底句。"""
    monkeypatch.setattr(proactive, "_texts", lambda year, *, generated, lang: (
        f"{year} 年用的是吐槽视角，卡已经出好了",
        "用的是杂志皮肤那一套，随时能打开",
        "刚做完，视角挑的是吐槽",
        (proactive.LABEL_OPEN, "open"),
    ))
    app = app_factory(generated="art_2026")

    proactive.maybe_notify(app, year=YEAR, now=NOW)
    call = _posted(app)

    assert call["seen"] == proactive.SAFE_SEEN.format(year=YEAR)
    assert call["did"] == proactive.SAFE_DID_DONE
    assert call["why"] == ""
    blob = _card_blob(call)
    for word in INTERNAL:
        assert word.lower() not in blob.lower()
    assert call["button"] == (proactive.LABEL_OPEN, "open")  # 只清文案，不动卡的形状


# ================================================================ ③ 这一轮挂了产物 → 不出选项卡

class FakePresentations:
    """假的卡片表：记下每一次 create（没被调用就是没落库）。"""

    def __init__(self):
        self.calls: list[tuple] = []

    def create(self, kind, data, sid):
        self.calls.append((kind, data, sid))
        return {"presentation_id": f"wgt_{len(self.calls)}"}


class FakeDB:
    def one(self, *_a, **_k):
        return None


class FakeCtx:
    """假的一轮：turn 是那个会被 attach_card 打标记的 dict。"""

    def __init__(self, *, audience: str = "chat"):
        self.turn: dict = {}
        self.session_id = "s_main"
        self.audience = audience


def _tool_app(tmp_path: Path):
    app = FakeApp(tmp_path)
    app.presentations = FakePresentations()
    app.db = FakeDB()
    return app


def test_attach_card_marks_the_turn_when_a_product_is_attached(tmp_path):
    """挂了产物（有 embed_token）→ 本轮置 NO_OPTIONS，并把 token 记进 published。"""
    ctx = FakeCtx()

    out = attach_card(ctx, {"embed_token": "[[widget:wgt_abc123456789]]"})

    assert out["embed_token"] == "[[widget:wgt_abc123456789]]"
    assert ctx.turn["published"] == ["[[widget:wgt_abc123456789]]"]
    assert ctx.turn[NO_OPTIONS] is True


def test_attach_card_does_not_mark_an_empty_result(tmp_path):
    """空态 / 没产物（没有 embed_token）→ 不打标记，普通轮次的行为一点都不变。"""
    ctx = FakeCtx()

    attach_card(ctx, {"state": "empty"})

    assert ctx.turn.get(NO_OPTIONS) is None
    assert "published" not in ctx.turn


def test_options_refused_after_the_product_is_delivered(tmp_path):
    """同一轮里挂了产物 → create_options 返回 error，**一条 option 记录都不落库**。"""
    app = _tool_app(tmp_path)
    ctx = FakeCtx()
    attach_card(ctx, {"embed_token": "[[widget:wgt_abc123456789]]"})

    r = asyncio.run(create_options(app, ctx, {"options": ["换成杂志视角", "换成吹爆视角", "导出 Word", "先不用"]}))

    assert "error" in r and "不再出选项" in r["error"]
    assert app.presentations.calls == []  # 数据层没建卡：不是把按钮 hidden 掉
    assert ctx.turn.get("option_made") is None


def test_options_unchanged_in_a_normal_turn(tmp_path):
    """没挂产物的普通轮次逐字不变：空选项照旧走「需要 N 个选项」这条校验，合格选项照旧建卡。"""
    app = _tool_app(tmp_path)
    ctx = FakeCtx()

    bad = asyncio.run(create_options(app, ctx, {"options": []}))
    assert bad == {"error": "需要 1–4 个选项"}
    assert app.presentations.calls == []

    good = asyncio.run(create_options(app, ctx, {"options": ["查一下磁盘占用", "先不用查磁盘"]}))
    assert good["presentation_id"] == "wgt_1"
    assert [c[0] for c in app.presentations.calls] == ["option"]
    assert ctx.turn["option_made"] == "wgt_1"
