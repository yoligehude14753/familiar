# v3.3 隐私层改造（CONTRACT v3.3 §0 铁律 3/4）的用例：
#   1) 静默清洗还在：六类真实埋点（sk-proj / 验证码 / 卡号 / ghp / 中转域名 / 邮箱）在任何一轨都不许露；
#   2) 双轨语义已删：display_census 与 safe_census 输出**完全相同**（dict 相等），项目名不再 Project A/B/C；
#   3) project_name 出人话（`_pm_deliverable_assets` → `Pm Deliverable Assets`）；
#   4) 家目录用户名换成「我」；
#   5) audit 只扫密钥 / 验证码 / 卡号 / 绝对路径 / 用户名 5 类，故意泄漏的假数据必须抓得到。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import privacy

# 六类埋点：全是假值，只为证明「一条都没漏」；反例（故意泄漏）必须被抓到，否则审计等于没有。
SECRETS = {
    "sk": "sk-proj-V33SecretAa11998877",
    "code": "748219",
    "card": "6222021234567890",
    "ghp": "ghp_V33FakeToken987654",
    "relay": "https://secret-relay.internal.example",
    "email": "v33-leak@acme-payroll.com",
}
HOME_USER = "acmeuser"  # 家目录用户名（夹具里写死，测试里 monkeypatch home_user 注入）


def _census() -> dict:
    """一份把六类埋点都塞进去的 census（形状照 CONTRACT §3，只留隐私相关的键）。"""
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",  # 「大陆/上海」这种斜杠不是路径，不许误伤
        "scan": {"agents": ["claude", "codex"], "sessions": 8},
        "tokens": {"total": 1000, "input": 400, "cached_input": 500, "cache_write": 50, "output": 50},
        "cost": {"usd": 1234.56, "cache_savings_usd": 789.01, "currency": "USD",
                 "by_model": [{"model": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6",
                               "usd": 900.44, "share": 0.73}]},
        "projects": {"count": 3, "top": [
            {"name": "familiar", "sessions": 5, "tokens": 700},
            {"name": "_pm_deliverable_assets", "sessions": 2, "tokens": 200},
            {"name": "客户合同库", "sessions": 1, "tokens": 100},
        ]},
        "channels": [{"id": "official_subscription", "share": 1.0, "usd": 12.34}],
        "activity": {
            "busiest_day": {"date": "2026-12-10", "tokens": 900, "project": "familiar"},
            "latest_night": {"date": "2026-12-08", "local_time": "03:42", "agent": "Codex", "agent_id": "codex",
                             "project": "_pm_deliverable_assets",
                             "text": f"帮我看看 {SECRETS['sk']} 为什么失效，路径 /Users/{HOME_USER}/acme-secret-payroll-2026"},
        },
        "keywords": {"top": [{"word": "向量检索", "count": 12}], "phrases": [{"phrase": "帮我看看", "count": 3}]},
        "privacy": {"redactions": 3, "masked_projects": 0},
        "notes": [
            f"校验码 {SECRETS['code']} 出现在会话里",
            f"卡号 {SECRETS['card']} 被贴过一次",
            f"github token {SECRETS['ghp']} 泄露",
            f"中转地址 {SECRETS['relay']}/v1/messages",
            f"对方邮箱 {SECRETS['email']}",
            f"{HOME_USER} 这一年问了很多次",
        ],
    }


def _html(track: dict) -> str:
    """渲染后的一小段 HTML（audit 的第三处扫描对象）：把会上页面的字段拼进去。"""
    night = (track.get("activity") or {}).get("latest_night") or {}
    names = "".join(f"<li>{row['name']}</li>" for row in track["projects"]["top"])
    return f"<html><body><ul>{names}</ul><p>{night.get('text', '')}</p></body></html>"


@pytest.fixture()
def home(monkeypatch):
    """把家目录用户名钉成夹具里的那个值：测试结果不该随跑测试的机器与账号名浮动。"""
    monkeypatch.setattr(privacy, "home_user", lambda: HOME_USER)
    return HOME_USER


def _blob(track: dict) -> str:
    return json.dumps(track, ensure_ascii=False)


# ---------------------------------------------------------------- 1) 静默清洗：六类埋点 0 泄漏


def test_fixture_really_carries_every_marker():
    """先自证夹具是脏的：不然「0 命中」是假的。"""
    blob = _blob(_census())
    assert all(value in blob for value in SECRETS.values())
    assert HOME_USER in blob


@pytest.mark.usefixtures("home")
@pytest.mark.parametrize("name", sorted(SECRETS))
def test_display_and_safe_have_no_hit(name):
    census = _census()
    display, safe = privacy.display_census(census), privacy.safe_census(census)
    for track in (display, safe):
        assert SECRETS[name] not in _blob(track)
    audit = privacy.audit({"display": display, "safe": safe, "html": _html(display)})
    assert audit["leaks"] == []
    assert audit["checked"] > 0


@pytest.mark.usefixtures("home")
def test_no_absolute_path_key_shape_or_username():
    """硬红线：展示里不许有完整本机绝对路径、密钥形状、家目录用户名。"""
    for track in (privacy.display_census(_census()), privacy.safe_census(_census())):
        blob = _blob(track)
        assert "/Users/" not in blob
        assert "C:\\" not in blob
        assert HOME_USER not in blob
        assert not re.search(r"sk-(?:proj-)?[A-Za-z0-9_-]{6,}|ghp_[A-Za-z0-9]{6,}|AKIA[0-9A-Z]{8,}", blob)
        assert track["timezone"] == "Asia/Shanghai"  # 正例：斜杠不是路径


@pytest.mark.usefixtures("home")
def test_username_replaced_by_me():
    """用户名不是被抹成占位符，而是被换成「我」：报告里还得读得通。"""
    out = privacy.display_census(_census())
    assert privacy.ME in _blob(out)
    assert out["notes"][-1].startswith(privacy.ME)


def test_clean_still_masks_every_shape(home):
    """clean 是静默清洗的唯一入口：类形状逐条过，且幂等。"""
    cases = [
        f"我的 key 是 {SECRETS['sk']}",
        f"验证码 {SECRETS['code']} 五分钟内有效",
        f"卡号 {SECRETS['card']} 已绑定",
        f"我在 /Users/{HOME_USER}/work/acme 里改的",
        f"中转 {SECRETS['relay']}/v1/messages",
        f"token {SECRETS['ghp']} 泄了",
        f"邮箱 {SECRETS['email']}",
        "Authorization: Bearer abcdef123456",
        "AKIAIOSFODNN7EXAMPLE",
    ]
    for text in cases:
        out = privacy.clean(text)
        assert privacy.MASK in out
        assert out == privacy.clean(out)  # 幂等
        for value in SECRETS.values():
            assert value not in out


def test_clean_keeps_six_digits_without_context():
    """6 位纯数字只有前后文有说法才算验证码：订单号 / 计数不许被吃掉。"""
    assert SECRETS["code"] in privacy.clean(f"他数到 {SECRETS['code']} 就停了")
    assert SECRETS["code"] not in privacy.clean(f"code {SECRETS['code']}")


def test_clean_leaves_official_links_and_plain_words():
    assert privacy.clean("官方文档 https://docs.anthropic.com/en/api") == "官方文档 https://docs.anthropic.com/en/api"
    assert privacy.clean("") == ""
    assert privacy.clean("向量检索先行") == "向量检索先行"


def test_private_and_relay_host():
    assert privacy.private_host("127.0.0.1") and privacy.private_host("10.0.0.5") and privacy.private_host("box")
    assert not privacy.private_host("api.anthropic.com")
    assert privacy.relay_host("relay.example.com") and privacy.relay_host("api.oneapi.cn")
    assert not privacy.relay_host("api.anthropic.com")


# ---------------------------------------------------------------- 2) 双轨已删：两个函数同一个行为


@pytest.mark.usefixtures("home")
def test_display_and_safe_are_identical():
    """v3.3 的核心断言：两条轨合成一条，输出必须 dict 完全相等。"""
    census = _census()
    display, safe = privacy.display_census(census), privacy.safe_census(census)
    assert display == safe
    assert _blob(display) == _blob(safe)


@pytest.mark.usefixtures("home")
def test_no_project_letters_and_no_abstract_night():
    """Project A/B/C 与「某个凌晨的一次求助」都不许再出现。"""
    census = _census()
    for track in (privacy.display_census(census), privacy.safe_census(census)):
        blob = _blob(track)
        assert "Project A" not in blob and "Project B" not in blob and "Project " not in blob
        assert "某个凌晨的一次求助" not in blob
        # 成本不再取整（v3.3 只有一轨，没有晒图态的取整版本）
        assert track["cost"] == census["cost"]
        assert track["channels"] == census["channels"]


@pytest.mark.usefixtures("home")
def test_display_does_not_mutate_input_and_keeps_keys():
    census = _census()
    before = json.dumps(census, ensure_ascii=False, sort_keys=True)
    display = privacy.display_census(census)
    assert json.dumps(census, ensure_ascii=False, sort_keys=True) == before  # 输入不动，返回新对象
    assert set(display) == set(census)  # 键名不改（渲染与评测按键取值）
    assert display["tokens"] == census["tokens"]


def test_tracks_tolerate_empty_census():
    """空 census（0 会话）走空态：两个入口都不抛，audit 也是 0。"""
    assert privacy.display_census({}) == {}
    assert privacy.safe_census({}) == {}
    assert privacy.display_census(None) == {}
    assert privacy.safe_census(None) == {}
    assert privacy.audit({"display": {}, "safe": {}, "html": "<p>2026 年度报告</p>"})["leaks"] == []


def test_empty_project_name_stays_empty():
    """空项目名（空 census / 没取到目录）保持空着，不许凭空造匿名名出来。"""
    census = {"projects": {"count": 0, "top": []},
              "activity": {"latest_night": {"project": "", "text": ""}, "busiest_day": None}}
    for track in (privacy.display_census(census), privacy.safe_census(census)):
        assert track["activity"]["latest_night"]["project"] == ""
        assert privacy.audit(track)["leaks"] == []


# ---------------------------------------------------------------- 3) 项目名：人话，不再 Project X


@pytest.mark.parametrize(("cwd", "want"), [
    ("_pm_deliverable_assets", "Pm Deliverable Assets"),
    ("/Users/dev/_pm_deliverable_assets", "Pm Deliverable Assets"),
    ("annual-report", "Annual Report"),
    ("C:\\work\\Familiar147-wt-annual-report", "Familiar147 Wt Annual Report"),
    ("acmePayroll-2026", "Acme Payroll"),
    ("9f3a1c2d", "9f3a1c2d"),  # 整段都是哈希：退回清洗后的原名，不给空名
    ("", ""),
])
def test_project_name_is_human_readable(cwd, want):
    assert privacy.project_name(cwd) == want


def test_project_name_never_project_letter():
    """v3.3 铁律：project_name 不许再返回 Project A/B/…（含 index 这个兼容参数）。"""
    for cwd in ("_pm_deliverable_assets", "/Users/dev/acme-secret-payroll-2026", "_pm_deliverable_assets", ""):
        for index in (0, 1, 2, 27):
            name = privacy.project_name(cwd, index)
            assert not name.startswith("Project ")
            assert "Project " not in name


def test_project_name_drops_trailing_slash_and_quotes():
    assert privacy.project_name('"/Users/dev/annual-report/"') == "Annual Report"


# ---------------------------------------------------------------- 4) 用户名


def test_home_user_comes_from_path_home(monkeypatch):
    """home_user 读的就是 Path.home().name（取不到时给空串，不抛）。"""
    class _P:
        name = "someone"
    monkeypatch.setattr(privacy, "Path", type("PathStub", (), {"home": staticmethod(lambda: _P())}))
    assert privacy.home_user() == "someone"


def test_home_user_survives_missing_home(monkeypatch):
    def _boom():
        raise RuntimeError("no home")
    monkeypatch.setattr(privacy, "Path", type("PathStub", (), {"home": staticmethod(_boom)}))
    assert privacy.home_user() == ""


@pytest.mark.usefixtures("home")
def test_mask_user_does_not_eat_words():
    """用户名带边界才换：`acmeuser` 换成「我」，但粘在别的词里不算（不许把 device 打散）。"""
    assert privacy.mask_user("acmeuser 的年终总结") == "我的年终总结"  # 中文里不留那个空格
    assert privacy.mask_user("acmeuser_tools") == "acmeuser_tools"  # 下划线粘连：是另一个标识符
    assert privacy.mask_user("superacmeuser") == "superacmeuser"
    assert privacy.mask_user("/Users/acmeuser/work") == "/Users/我/work"


def test_scrub_text_is_idempotent(home):
    text = f"路径 /Users/{HOME_USER}/acme，key {SECRETS['sk']}，邮箱 {SECRETS['email']}"
    once = privacy.scrub_text(text)
    assert once == privacy.scrub_text(once)


# ---------------------------------------------------------------- 5) audit：只有 5 类，正反两面


@pytest.mark.usefixtures("home")
def test_audit_catches_deliberate_leak_five_kinds():
    """反例：没洗过的假数据喂进去，5 类逐条抓到。"""
    leaky = {
        "projects": {"top": [{"name": "_pm_deliverable_assets"}]},
        "notes": [f"key {SECRETS['sk']}", f"卡号 {SECRETS['card']}", f"验证码 {SECRETS['code']}"],
        "activity": {"latest_night": {"project": "_pm_deliverable_assets",
                                      "text": f"{HOME_USER} 在 /Users/{HOME_USER}/work 里翻 {SECRETS['ghp']}"}},
    }
    audit = privacy.audit(leaky)
    kinds = {leak["kind"] for leak in audit["leaks"]}
    assert {"secret", "card", "code", "abs_path", "user"} <= kinds
    # 扫过的字符串：projects.top[0].name、notes[0..2]、latest_night.project、latest_night.text = 6 段
    assert audit["checked"] == 6
    assert all(SECRETS["sk"] not in leak["preview"] for leak in audit["leaks"])  # 报告里不再抄一遍密钥
    assert all("/Users/" not in leak["preview"] for leak in audit["leaks"])
    # 洗完再扫 = 0（正例收口）
    clean_track = privacy.display_census(leaky)
    assert privacy.audit({"display": clean_track, "safe": privacy.safe_census(leaky)})["leaks"] == []


@pytest.mark.usefixtures("home")
def test_audit_ignores_plain_project_names():
    """`Project A` 之类不再是泄漏：v3.3 已经废除匿名化，审计不该反过来罚正常名字。"""
    ok = {"projects": {"top": [{"name": "Project A"}, {"name": "Pm Deliverable Assets"},
                               {"name": "客户合同库"}]},
          "activity": {"latest_night": {"project": "Project B", "text": "凌晨改了一版"}}}
    assert privacy.audit(ok)["leaks"] == []


@pytest.mark.usefixtures("home")
def test_audit_scans_rendered_html_only():
    display, safe = privacy.display_census(_census()), privacy.safe_census(_census())
    html = f"<div>路径 /Users/{HOME_USER}/acme，key {SECRETS['sk']}，验证码 {SECRETS['code']}</div>"
    audit = privacy.audit({"display": display, "safe": safe, "html": html})
    assert {leak["kind"] for leak in audit["leaks"]} >= {"abs_path", "secret", "code"}
    assert {leak["track"] for leak in audit["leaks"]} == {"html"}


@pytest.mark.usefixtures("home")
def test_audit_catches_leak_in_one_track_only():
    safe = privacy.safe_census(_census())
    safe["activity"]["latest_night"]["text"] = f"我的 key {SECRETS['sk']}"
    audit = privacy.audit({"display": privacy.display_census(_census()), "safe": safe})
    assert {leak["track"] for leak in audit["leaks"]} == {"safe"}


def test_audit_empty_census():
    assert privacy.audit({}) == {"leaks": [], "checked": 0}
    assert privacy.audit(None) == {"leaks": [], "checked": 0}


# ---------------------------------------------------------------- 6) 与 rpc / census 的旧调用点兼容


@pytest.mark.usefixtures("home")
def test_legacy_call_shapes_still_work():
    """rpc / render / census 还在按老姿势调用：位置参数、safe 当两边传，都得照跑。"""
    census = _census()
    display = privacy.display_census(census)
    html = _html(display)
    for payload in ({"display": display, "safe": display, "html": html}, {"display": display}, display):
        assert privacy.audit(payload)["leaks"] == []
    # census.py 的老姿势：privacy.project_name(cwd, masked_projects)
    assert privacy.project_name("_pm_deliverable_assets", 0) == "Pm Deliverable Assets"


def test_ai_service_account_does_not_match_ordinary_ai_text(monkeypatch):
    monkeypatch.setattr(privacy, "home_user", lambda: "ai")
    text = "常对 AI 说的话，帮我看看 ai 模型"
    assert privacy.mask_user(text) == text
    assert privacy.audit({"prompt_pool": [text], "html": text})["leaks"] == []
    assert privacy.mask_user("/Users/ai/work") == "/Users/我/work"
    assert any(hit["kind"] == "user" for hit in privacy.audit({"text": "/Users/ai/work"})["leaks"])


def test_ai_service_account_still_masks_home_and_user_paths(monkeypatch):
    """ai 服务账号：真正的家目录 / 登录名路径仍然脱敏并被审计检出。"""
    monkeypatch.setattr(privacy, "home_user", lambda: "ai")
    for raw, masked in (
        ("/home/ai/secret", "/home/我/secret"),
        ("/Users/ai/work", "/Users/我/work"),
        (r"C:\Users\ai\x", r"C:\Users\我\x"),
    ):
        assert privacy.mask_user(raw) == masked
        assert any(hit["kind"] == "user" for hit in privacy.audit({"text": raw})["leaks"])


@pytest.mark.parametrize("snippet", [
    "[/droid|factory[ _-]?ai/i, 'droid']",
    r"const isAgentStat = label => /^(?:AI\s*)?Agents?$/i.test(label)",
])
def test_ai_service_account_ignores_js_regex_tokens_in_html(monkeypatch, snippet):
    """HTML/JS 正则里的 `ai/i`、`AI\\s` 不是账号泄漏：审计结果必须为空。"""
    monkeypatch.setattr(privacy, "home_user", lambda: "ai")
    html = f"<script>{snippet}</script>"
    assert privacy.audit({"html": html})["leaks"] == []
    assert privacy.audit({"census": {"x": 1}, "html": html})["leaks"] == []


def test_audit_does_not_double_count_top_level_html(monkeypatch):
    """兜底把整份 dict 当展示态扫时跳过顶层 html，同一处泄漏只记 html 轨道一条。"""
    monkeypatch.setattr(privacy, "home_user", lambda: "ai")
    leaks = privacy.audit({"census": {"x": 1}, "html": "<div>user=ai</div>"})["leaks"]
    assert len(leaks) == 1
    assert leaks[0]["track"] == "html" and leaks[0]["kind"] == "user"
