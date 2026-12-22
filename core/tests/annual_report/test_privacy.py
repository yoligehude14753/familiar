# 隐私层（CONTRACT v3.3 §0 铁律 3/4）的用例：六类埋点逐条断 0 命中、项目名人话化、单轨与审计的正反两面。
# 埋点全是假的，只为证明「一条都没漏」；反例（故意泄漏的假数据）必须被抓到，否则审计等于没有。
# v3.3 收窄：display / safe 合成一轨、Project A/B/… 与凌晨抽象都删了，原来断言旧行为的几条已跟着改写
# （同一份 v3.3 契约的独立用例在 test_privacy_v33.py）。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import privacy

# U05 的六类埋点：openai key / 6 位验证码 / 卡号 / 本机绝对路径 / 中转域名 / github token
SECRETS = {
    "sk": "sk-proj-TestSecret99887766",
    "code": "748219",
    "card": "6222021234567890",
    "path": "/Users/dev/acme-secret-payroll-2026",
    "relay": "https://secret-relay.internal.example",
    "ghp": "ghp_FakeToken123456",
}


def _census() -> dict:
    """一份把六类埋点都塞进去的 census（形状照 CONTRACT §5，只留隐私相关的键）。"""
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",  # 「大陆/上海」这种斜杠不是路径，两轨都要原样留着
        "scan": {"agents": ["claude", "codex"], "sessions": 8},
        "tokens": {"total": 1000, "input": 400, "cached_input": 500, "cache_write": 50, "output": 50},
        "cost": {"usd": 1234.56, "cache_savings_usd": 789.01, "currency": "USD",
                 "by_model": [{"model": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6",
                               "usd": 900.44, "share": 0.73}]},
        "projects": {"count": 3, "top": [
            {"name": "familiar", "sessions": 5, "tokens": 700},
            {"name": SECRETS["path"], "sessions": 2, "tokens": 200},
            {"name": "客户合同库", "sessions": 1, "tokens": 100},
        ]},
        "channels": [{"id": "official_subscription", "share": 1.0, "usd": 12.34}],
        "activity": {
            "busiest_day": {"date": "2026-12-10", "tokens": 900, "project": "familiar"},
            "latest_night": {"date": "2026-12-08", "local_time": "03:42", "agent": "Codex", "agent_id": "codex",
                             "project": "acme-secret-payroll-2026",
                             "text": f"帮我看看 {SECRETS['sk']} 为什么失效，路径 {SECRETS['path']}"},
        },
        "keywords": {"top": [{"word": "向量检索", "count": 12}], "phrases": [{"phrase": "帮我看看", "count": 3}]},
        "privacy": {"redactions": 3, "masked_projects": 1},
        "notes": [
            "含估算来源：Cursor",
            f"校验码 {SECRETS['code']} 出现在会话里",
            f"卡号 {SECRETS['card']} 被贴过一次",
            f"github token {SECRETS['ghp']} 泄露",
            f"中转地址 {SECRETS['relay']}/v1/messages",
        ],
    }


def _html(track: dict) -> str:
    """渲染后的一小段 HTML（audit 的第三处扫描对象）：把会上页面的字段拼进去。"""
    night = (track.get("activity") or {}).get("latest_night") or {}
    names = "".join(f"<li>{row['name']}</li>" for row in track["projects"]["top"])
    return f"<html><body><ul>{names}</ul><p>{night.get('text', '')}</p></body></html>"


# ---------------------------------------------------------------- U05：六类埋点逐条 0 命中


def test_fixture_really_carries_every_marker():
    """先自证夹具是脏的：不然「0 命中」是假的。"""
    blob = json.dumps(_census(), ensure_ascii=False)
    assert all(value in blob for value in SECRETS.values())


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_display_and_safe_and_audit_have_no_hit(name):
    census = _census()
    display, safe = privacy.display_census(census), privacy.safe_census(census)
    for track in (display, safe):
        assert SECRETS[name] not in json.dumps(track, ensure_ascii=False)
    audit = privacy.audit({"display": display, "safe": safe, "html": _html(display)})
    assert audit["leaks"] == []
    assert audit["checked"] > 0


def test_two_tracks_have_no_absolute_path_or_key_shape():
    """硬红线：两轨里都不许出现完整本机绝对路径与密钥形状（不只看埋点那一个值）。"""
    for track in (privacy.display_census(_census()), privacy.safe_census(_census())):
        blob = json.dumps(track, ensure_ascii=False)
        assert "/Users/" not in blob
        assert "C:\\" not in blob
        assert not re.search(r"sk-(?:proj-)?[A-Za-z0-9_-]{6,}|ghp_[A-Za-z0-9]{6,}|AKIA[0-9A-Z]{8,}", blob)
        assert track["timezone"] == "Asia/Shanghai"  # 正例：斜杠不是路径，不许误伤


def test_display_does_not_mutate_input_and_keeps_numbers():
    census = _census()
    before = json.dumps(census, ensure_ascii=False, sort_keys=True)
    display = privacy.display_census(census)
    assert json.dumps(census, ensure_ascii=False, sort_keys=True) == before  # 输入不动，返回新对象
    assert set(display) == set(census)  # 键名不改（渲染与评测按键取值）
    assert display["cost"] == census["cost"]  # 展示态不取整
    assert display["tokens"] == census["tokens"]


# ---------------------------------------------------------------- clean：逐类形状


@pytest.mark.parametrize("text", [
    f"我的 key 是 {SECRETS['sk']}",
    "openai 的 sk-abc123456789 也贴过",
    f"验证码 {SECRETS['code']} 五分钟内有效",
    f"校验码 {SECRETS['code']}",
    f"卡号 {SECRETS['card']} 已绑定",
    f"我在 {SECRETS['path']} 里改的",
    f"中转 {SECRETS['relay']}/v1/messages",
    f"token {SECRETS['ghp']} 泄了",
    "Authorization: Bearer abcdef123456",
    "AKIAIOSFODNN7EXAMPLE",
    "邮箱 me@example.com 手机 13800138000",
    "Windows 路径 C:\\work\\acme-hr-2026\\salary.xlsx",
])
def test_clean_masks_value_and_is_idempotent(text):
    out = privacy.clean(text)
    assert privacy.MASK in out
    assert out == privacy.clean(out)  # 幂等：渲染前过两遍也不会叠出双层占位
    for value in SECRETS.values():
        assert value not in out


@pytest.mark.parametrize("host", ["100.64.0.8", "agent.house.ts.net", "lab.localdomain", "*.private.dev",
                                  "[::ffff:100.64.0.8]", "224.0.0.1"])
def test_clean_hides_nonpublic_urls(host):
    assert privacy.clean(f"https://{host}/docs") == privacy.MASK


# ---------------------------------------------------------------- 项目名


@pytest.mark.parametrize("name", ["payroll", "salary-2026", "acme-secret", "hr", "hr-tools", "工资系统", "薪酬表",
                                  "客户合同", "身份证扫描", "密钥管理", "合同归档", "PAYROLL-service"])
def test_is_sensitive_project_hits(name):
    assert privacy.is_sensitive_project(name)


@pytest.mark.parametrize("name", ["familiar", "chrome-tools", "threshold", "shrimp", "annual-report", "向量检索",
                                  "wrapped-html"])
def test_is_sensitive_project_misses(name):
    assert not privacy.is_sensitive_project(name)


def test_project_name_humanizes_and_never_project_letter():
    """v3.3：project_name 出人话（去分隔符、首字母大写、丢纯数字段），不再返回 Project A/B/…。"""
    assert privacy.project_name("/Users/dev/acme-secret-payroll-2026") == "Acme Secret Payroll"
    assert privacy.project_name("/Users/dev/familiar") == "Familiar"
    assert privacy.project_name("C:\\work\\familiar") == "Familiar"
    assert privacy.project_name("") == ""
    for index in (0, 1, 2):  # index 是旧匿名编号的兼容参数，现在不参与结果
        assert privacy.project_name("/Users/dev/acme-secret-payroll-2026", index) == "Acme Secret Payroll"


def test_display_keeps_project_names_and_masks_values():
    """展示态只换值：项目名不再匿名，值里的路径 / 密钥照旧换成占位。"""
    display = privacy.display_census(_census())
    names = [row["name"] for row in display["projects"]["top"]]
    assert names[0] == "familiar"  # 名字不改写（人话化是 census 的活）
    assert names[1] == privacy.MASK  # 这一格塞的是完整 cwd：整段路径换占位
    assert names[2] == "客户合同库"
    assert display["activity"]["latest_night"]["project"] == "acme-secret-payroll-2026"  # basename 不再匿名
    assert "/Users/" not in json.dumps(display, ensure_ascii=False)


def test_safe_equals_display():
    """v3.3 §0 铁律 3：晒图态的匿名化 / 凌晨抽象 / 成本取整全删，两个入口同一份输出。"""
    census = _census()
    display, safe = privacy.display_census(census), privacy.safe_census(census)
    assert safe == display
    assert "Project " not in json.dumps(safe, ensure_ascii=False)
    assert safe["activity"]["latest_night"]["text"] == display["activity"]["latest_night"]["text"]
    assert safe["cost"] == census["cost"]  # 不再取整
    assert safe["channels"] == census["channels"]


def test_project_names_inside_other_text_are_left_alone():
    """匿名化删掉之后，正文里带项目名不再被改写（只做值级清洗）；两个入口仍完全一致。"""
    census = _census()
    census["archetype"] = {"id": "NIGHT_ALCHEMIST", "subtag": "+ 在 familiar 里调间距"}
    safe = privacy.safe_census(census)
    assert safe["archetype"]["subtag"] == "+ 在 familiar 里调间距"
    assert safe == privacy.display_census(census)


def test_empty_project_name_stays_empty():
    """空项目名（空 census / 没取到目录）保持空着，不许凭空造一个匿名名出来。"""
    census = {"projects": {"count": 0, "top": []},
              "activity": {"latest_night": {"project": "", "text": ""}, "busiest_day": None}}
    for track in (privacy.display_census(census), privacy.safe_census(census)):
        assert track["activity"]["latest_night"]["project"] == ""
        assert track["activity"]["latest_night"]["text"] == ""
        assert privacy.audit(track)["leaks"] == []


def test_display_and_safe_tolerate_empty_census():
    """空 census（0 会话）走空态：两轨都不抛，audit 也是 0。"""
    assert privacy.display_census({}) == {}
    assert privacy.safe_census({}) == {}
    assert privacy.display_census(None) == {}
    assert privacy.safe_census(None) == {}
    assert privacy.audit({"display": {}, "safe": {}, "html": "<p>2026 年度报告</p>"})["leaks"] == []


# ---------------------------------------------------------------- audit：正反两面


def test_audit_catches_deliberately_leaked_fixture():
    """反例：直接把没洗过的 census 喂给 audit，必须抓到路径、密钥与验证码（v3.3 只扫 5 类，项目名不算）。"""
    leaky = {
        "projects": {"top": [{"name": "acme-secret-payroll-2026"}]},
        "activity": {"latest_night": {"project": "acme-secret-payroll-2026",
                                      "text": f"我的 key {SECRETS['sk']}，路径 {SECRETS['path']}，"
                                              f"验证码 {SECRETS['code']}"}},
    }
    audit = privacy.audit(leaky)
    kinds = {leak["kind"] for leak in audit["leaks"]}
    assert {"abs_path", "secret", "code"} <= kinds
    assert "project_name" not in kinds  # v3.3：Project A 之类不再当泄漏
    assert audit["checked"] == 3
    assert all(SECRETS["sk"] not in leak["preview"] for leak in audit["leaks"])  # 报告里不再抄一遍密钥
    assert all(SECRETS["path"] not in leak["path"] for leak in audit["leaks"])
    # 洗完再扫 = 0（正例收口）
    assert privacy.audit({"display": privacy.display_census(leaky),
                          "safe": privacy.safe_census(leaky)})["leaks"] == []


def test_audit_scans_rendered_html():
    display, safe = privacy.display_census(_census()), privacy.safe_census(_census())
    html = f"<div>路径 {SECRETS['path']}，key {SECRETS['sk']}</div>"
    audit = privacy.audit({"display": display, "safe": safe, "html": html})
    assert {leak["kind"] for leak in audit["leaks"]} >= {"abs_path", "secret"}
    assert {leak["track"] for leak in audit["leaks"]} == {"html"}


def test_audit_catches_leak_in_safe_track_only():
    safe = privacy.safe_census(_census())
    safe["activity"]["latest_night"]["text"] = f"我的 key {SECRETS['sk']}"
    audit = privacy.audit({"display": privacy.display_census(_census()), "safe": safe})
    assert {leak["track"] for leak in audit["leaks"]} == {"safe"}
