# 云浏览器不碰用户本人输的框（T-116）、办事途中直接注册并说清在哪用哪个号注册（T-115）、现查短信读邮件抹掉验证码（T-114）。
# 假运行时 + 假页面，不起 Chromium、不连手机和邮箱。
# 用法：pytest tests/test_browser_own_fields.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import uuid

import pytest

from test_browser import FakeRuntime as BrowserFakeRuntime
from pam.guard import credentials
from pam.tools import mail as mail_tool
from pam.tools import phone as mobile_tools
from pam.browser.agent import BotChallengeSpecialist, BrowserWorker
from pam.browser.lease import BrowserTask
from pam.browser.manager import Entry, get_manager
from pam.browser.runtime import MASK, OWN_FIELD_JS, OWN_FIELD_JS_HUMAN_VERIFICATION, ActionRefused, BrowserRuntime, account_id
from pam.base.tool_api import ToolContext


class FakeLoc:
    """假元素：判只由用户输的框的脚本（日常版 / 正式版两份）回 kind，别的脚本回 value。"""

    def __init__(self, kind="", value="s3cret-99"):
        self.kind, self.value, self.filled = kind, value, None

    @property
    def first(self):
        return self

    async def count(self):
        return 1

    async def evaluate(self, js, *args):
        return self.kind if js in (OWN_FIELD_JS, OWN_FIELD_JS_HUMAN_VERIFICATION) else self.value

    async def fill(self, text, timeout=None):
        self.filled = text

    async def press(self, combo, timeout=None):
        self.filled = (self.filled or "") + combo


class FakeKeys:
    def __init__(self):
        self.pressed = []

    async def press(self, combo):
        self.pressed.append(combo)


class FakeHandle:
    def __init__(self, el):
        self.el = el

    def as_element(self):
        return self.el


class FakePage:
    def __init__(self, loc, values=()):
        self.loc, self.values, self.keyboard = loc, list(values), FakeKeys()

    def locator(self, sel):
        return self.loc

    async def evaluate(self, js, *args):
        return self.values

    async def evaluate_handle(self, js, *args):
        return FakeHandle(self.loc)


def runtime(tmp_path):
    return BrowserRuntime("browser-task:x", tmp_path)


# ---------- T-116 运行时 ----------
@pytest.mark.parametrize("kind", ["password", "code", "identity"])
async def test_fill_into_own_field_refused(tmp_path, kind):
    loc = FakeLoc(kind)
    with pytest.raises(ActionRefused) as ex:
        await runtime(tmp_path)._step(FakePage(loc), {"kind": "fill", "ref": "e3", "text": "123456"})
    assert ex.value.reason == "user_only_field" and ex.value.extra == {"field": kind}
    assert loc.filled is None


async def test_typing_keys_into_own_field_refused(tmp_path):
    loc = FakeLoc("password")
    with pytest.raises(ActionRefused):
        await runtime(tmp_path)._step(FakePage(loc), {"kind": "press", "ref": "e3", "key": "a"})
    page = FakePage(loc)  # 没给 ref：看当前焦点
    with pytest.raises(ActionRefused):
        await runtime(tmp_path)._step(page, {"kind": "press", "key": "7"})
    assert page.keyboard.pressed == []
    await runtime(tmp_path)._step(page, {"kind": "press", "key": "Enter"})  # 回车不是往框里打字
    assert page.keyboard.pressed == ["Enter"]


async def test_plain_field_and_image_captcha_for_bot_challenge(tmp_path):
    loc = FakeLoc("")
    await runtime(tmp_path)._step(FakePage(loc), {"kind": "fill", "ref": "e3", "text": "牛奶"})
    assert loc.filled == "牛奶"
    code = FakeLoc("code")
    await runtime(tmp_path)._step(FakePage(code), {"kind": "fill", "ref": "e3", "text": "ab12", "own_code_ok": True})
    assert code.filled == "ab12"
    pw = FakeLoc("password")
    with pytest.raises(ActionRefused):
        await runtime(tmp_path)._step(FakePage(pw), {"kind": "fill", "ref": "e3", "text": "x", "own_code_ok": True})


async def test_reading_own_field_value_returns_mask(tmp_path):
    rt = runtime(tmp_path)
    got = await rt._fields(FakePage(FakeLoc("password", "hunter22")), "e3", ["value"])
    assert got == {"value": MASK}
    got = await rt._fields(FakePage(FakeLoc("", "北京")), "e3", ["value"])
    assert got == {"value": "北京"}


async def test_snapshot_masks_values_in_own_fields():
    body = '- textbox "短信验证码": "482913"\n- textbox "城市": "北京"'
    out = await BrowserRuntime._mask_own_values(FakePage(FakeLoc(), values=["482913"]), body)
    assert "482913" not in out and MASK in out and "北京" in out


# ---------- T-116 浏览器 agent：被拒后请用户接管，接不了就交回 ----------
class OwnFieldRuntime(BrowserFakeRuntime):
    async def act(self, a):
        self.acts.append(a)
        return {"results": [{"index": 0, "kind": "fill", "status": "refused", "reason": "user_only_field",
                             "detail": "这是密码框", "field": "password"}], "view": await self.view()}


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    yield m
    await m.shutdown()


def _entry(mgr, parent="main"):
    task = BrowserTask(task_id=f"browser-task:{uuid.uuid4()}", session_id=parent, title="办事")
    task.set_status("running")
    e = Entry(task=task, parent_session_id=parent)
    mgr.entries[task.task_id] = e
    return e


async def test_own_field_refusal_asks_takeover_or_reports(mgr):
    mgr.runtime_factory = OwnFieldRuntime.start
    e = _entry(mgr)
    asked = []

    async def ask(entry, why):
        asked.append(why)
        return "unavailable"

    mgr.ask_user_takeover = ask
    w = BrowserWorker(mgr, e)
    out = await w.t_browser_act({"tab": "t1", "intent": "填密码", "actions": [{"kind": "fill", "ref": "e3", "text": "x"}]})
    assert asked and "密码" in asked[0]
    assert "needs_input" in out["note"] and "user_action" in out["note"]
    assert e.runtime.acts[0]["own_code_ok"] is False

    async def released(entry, why):
        return "released"

    mgr.ask_user_takeover = released
    out = await w.t_browser_act({"tab": "t1", "intent": "填密码", "actions": [{"kind": "fill", "ref": "e3", "text": "x"}]})
    assert "交还" in out["note"]


async def test_bot_challenge_may_type_image_captcha(mgr):
    mgr.runtime_factory = BrowserFakeRuntime.start
    e = _entry(mgr)
    bc = BotChallengeSpecialist(mgr, e, {"tab": "t1", "instruction": "过验证"})
    await bc.t_browser_act({"tab": "t1", "intent": "输图形码", "actions": [{"kind": "fill", "ref": "e3", "text": "ab12"}]})
    assert e.runtime.acts[0]["own_code_ok"] is True


# ---------- T-115 注册 ----------
class SignupRuntime(BrowserFakeRuntime):
    label = "注册"

    async def submit_probe(self, tab, step, pointer=None):
        return {"label": self.label, "button": True, "submit": True, "in_form": True, "composer": True, "composer_box": True}

    async def account_of(self, tab, step):
        return "138****5678"


def test_account_id_masks_phone_and_keeps_email():
    assert account_id(["张三", "13812345678"]) == "138****5678"
    assert account_id(["+1 415 555 0123"]) == "+141****0123"
    assert account_id(["a.b@example.com", "13812345678"]) == "a.b@example.com"
    assert account_id(["牛奶", "12"]) is None


@pytest.mark.parametrize("label", ["注册", "立即注册", "同意协议并注册", "Sign up", "Create an account"])
async def test_signup_button_not_blocked_and_recorded(mgr, label):
    mgr.runtime_factory = SignupRuntime.start
    e = _entry(mgr)
    w = BrowserWorker(mgr, e)
    rt = await mgr.runtime(e)
    rt.label = label
    out = await w.t_browser_act({"tab": "t1", "intent": "注册", "actions": [{"kind": "click", "ref": "e9", "effect": "register"}]})
    assert "error" not in out, out
    assert e.registrations == [{"site": "shop.example", "account": "138****5678", "told": False}]
    text = mgr.handoff_text(e, {"status": "completed", "summary": "注册好了"})
    assert "registered:" in text and "shop.example" in text and "138****5678" in text


async def test_non_signup_submit_still_needs_approval(mgr):
    mgr.runtime_factory = SignupRuntime.start
    e = _entry(mgr)
    w = BrowserWorker(mgr, e)
    rt = await mgr.runtime(e)
    rt.label = "提交订单"
    out = await w.t_browser_act({"tab": "t1", "intent": "提交", "actions": [{"kind": "click", "ref": "e9", "effect": "submit"}]})
    assert out["error"] == "needs_approval" and e.registrations == []


async def test_background_signup_told_in_main_chat(app, mgr, monkeypatch):
    posted = []
    monkeypatch.setattr(app.session_store, "main_session_id", lambda: "main")
    monkeypatch.setattr(app.session_store, "post_agent_message", lambda sid, text, meta=None: posted.append((sid, text)) or "m1")
    e = _entry(mgr, parent="cron-session")
    mgr.registered(e, "https://shop.example/signup", "a@b.com")
    mgr.registered(e, "https://shop.example/signup?x=1", "a@b.com")  # 同站同号只记一次
    mgr._tell_registered(e)
    mgr._tell_registered(e)  # 每个注册只说一次
    assert posted == [("main", "「办事」途中注册了账号：在 shop.example 用 a@b.com 提交了注册。")]
    assert "已在主对话告诉用户" in mgr.handoff_text(e, {"status": "completed", "summary": "好"})
    fg = _entry(mgr, parent="main")
    mgr.registered(fg, "https://x.example/", "a@b.com")
    mgr._tell_registered(fg)
    assert len(posted) == 1  # 从主对话派的由主助手回复时说


# ---------- T-114 现查短信、读邮件抹掉验证码 ----------
def test_redact_all_nested():
    out = credentials.redact_all({"messages": [{"body": "【某站】验证码 482913，5 分钟内有效", "from": "10690000", "n": 3}]})
    assert "482913" not in out["messages"][0]["body"] and out["messages"][0]["from"] == "10690000" and out["messages"][0]["n"] == 3


async def test_sms_search_result_redacted(monkeypatch):
    async def inner(app, ctx, a):
        return {"messages": [{"body": "您的验证码是 739201，请勿告诉他人"}]}

    monkeypatch.setattr(mobile_tools, "_mapped", lambda name, table: inner)
    h = mobile_tools._sms_handler(mobile_tools.SMS)
    out = await h(None, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "search", "query": "验证码"})
    assert "739201" not in out["messages"][0]["body"]


async def test_mail_get_and_search_redacted(monkeypatch):
    async def run(cfg, fn):
        return {"messages": [{"subject": "登录验证", "body": "verification code: 556677"}], "body": "验证码：556677"}

    monkeypatch.setattr(mail_tool, "_config", lambda app: ({}, None))
    monkeypatch.setattr(mail_tool, "_run", run)
    for action in ("list", "search", "get"):
        out = await mail_tool._handler(None, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": action, "uid": "1", "query": "x"})
        assert "556677" not in str(out), action


# ---------- 正式版（browser.human_verification_only）：图形验证码 / 人机验证框也交给用户 ----------
@pytest.fixture
def official_edition(monkeypatch):
    from pam.browser import edition

    monkeypatch.setattr(edition, "human_verification_only", lambda: True)


def test_own_field_script_follows_edition(official_edition):
    from pam.browser import runtime as bruntime

    assert bruntime.own_field_js() == OWN_FIELD_JS_HUMAN_VERIFICATION
    assert "return 'captcha'" in OWN_FIELD_JS_HUMAN_VERIFICATION and "return 'captcha'" not in OWN_FIELD_JS


def test_daily_own_field_script_is_original():
    from pam.browser import runtime as bruntime

    assert bruntime.own_field_js() == OWN_FIELD_JS


async def test_official_captcha_field_refused(official_edition, tmp_path):
    captcha = FakeLoc("captcha")
    with pytest.raises(ActionRefused) as refused:
        await runtime(tmp_path)._step(FakePage(captcha), {"kind": "fill", "ref": "e3", "text": "ab12", "own_code_ok": True})
    assert refused.value.extra["field"] == "captcha" and captcha.filled is None


async def test_official_captcha_refusal_hands_page_to_user(official_edition, mgr):
    mgr.runtime_factory = BrowserFakeRuntime.start
    e = _entry(mgr)
    w = BrowserWorker(mgr, e)
    rt = await mgr.runtime(e)

    async def refuse_captcha(a):
        rt.acts.append(a)
        return {"results": [{"index": 0, "kind": "fill", "status": "refused", "reason": "user_only_field", "field": "captcha"}],
                "view": await rt.view(a.get("tab"))}

    rt.act = refuse_captcha
    asked = []

    async def released(entry, why):
        asked.append(why)
        return "released"

    mgr.ask_user_takeover = released
    out = await w.t_browser_act({"tab": "t1", "intent": "输图形码", "actions": [{"kind": "fill", "ref": "e3", "text": "ab12"}]})
    assert out["state"] == "user_returned" and asked == [mgr.text("own_captcha")]
    assert "own_code_ok" in rt.acts[0] and rt.acts[0]["own_code_ok"] is False
