# 语义 Summary（CONTRACT v3.3 §5 / v4.2 §3.1–§3.3 + §6.2）单测：模型正常回包、坏 JSON、无模型兜底、
# 用户名不外泄、空盘、各类闸门，以及 v4.2 的三级项目命名（L1 familiar_context.project_names() → L2 模型 → L3 兜底）。
# 口径：只用一份手写 census（形状照 §5，额外多写了一份可选的 `projects.top[].samples`）+ 一个假 `call`；
# 不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from pam.annual_report import llm, semantics
from pam.annual_report.familiar_context import FamiliarContext

HOME = Path.home().name
_CWD_FAMILIAR = f"/Users/{HOME}/Documents/familiar_core"
_CWD_SITE = f"/Users/{HOME}/Documents/site"
_CWD_DELIVERABLES = f"/Users/{HOME}/Downloads/_pm_deliverable_assets"

_SAMPLES_FAMILIAR = ["帮我把发版脚本跑一遍", "文档站要不要一起改", "release 之前先过测试", "这块重构一下"]


def census_sample() -> dict:
    """形状与 census 一致的非空盘面：Top 6 目录（其中一项带 samples），最忙日与最晚凌晨都有原话。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "empty": False,
        "projects": {"count": 8, "top": [
            {"cwd": _CWD_FAMILIAR, "name": "familiar_core", "sessions": 300, "tokens": 1,
             "samples": list(_SAMPLES_FAMILIAR)},
            {"cwd": _CWD_SITE, "name": "site", "sessions": 120, "tokens": 1,
             "samples": ["首页那个标题改一下", "样式在手机上错位了"]},
            {"cwd": _CWD_DELIVERABLES, "name": "_pm_deliverable_assets", "sessions": 90, "tokens": 1,
             "samples": ["把交付物整理成一份文档"]},
            {"cwd": f"/Users/{HOME}/Documents/diary", "name": "diary", "sessions": 60, "tokens": 1},
            {"cwd": f"/Users/{HOME}/Documents/eval", "name": "eval", "sessions": 40, "tokens": 1},
            {"cwd": f"/Users/{HOME}/Documents/ops", "name": "ops", "sessions": 30, "tokens": 1},
            {"cwd": f"/Users/{HOME}/Documents/proto", "name": "proto", "sessions": 20, "tokens": 1},
            {"cwd": f"/Users/{HOME}/Documents/site-old", "name": "site-old", "sessions": 10, "tokens": 1},
        ]},
        "activity": {
            "days_active": 101, "night_share": 0.34,
            "busiest_day": {"date": "2026-12-14", "tokens": 123_456_789, "turns": 45,
                            "project": "familiar_core", "agents": ["codex"],
                            "samples": ["把发版脚本的日志补齐"]},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25", "agent": "Codex",
                             "agent_id": "codex", "project": "familiar_core",
                             "text": "凌晨先把渲染那块修了"},
        },
    }


def census_empty() -> dict:
    """空盘：0 会话，projects.top 为空，最忙日与凌晨都是 None。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "empty": True,
        "projects": {"count": 0, "top": []},
        "activity": {"days_active": 0, "busiest_day": None, "latest_night": None, "night_share": 0.0},
    }


_LLM_OK = json.dumps({
    "projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"},
                 {"id": "p2", "name": "官网改版与手机端适配"}],
    "busiest_day": {"name": "发版前的一次收尾", "quote": "把发版脚本的日志补齐"},
    "latest_night": {"name": "凌晨排查渲染问题", "quote": "凌晨先把渲染那块修了"},
}, ensure_ascii=False)


def _fake(payload: str, sink: list[str] | None = None):
    """假模型：记下 prompt，返回固定回包。"""
    def call(prompt: str) -> str:
        if sink is not None:
            sink.append(prompt)
        return payload
    return call


def _names(result: dict) -> list[str]:
    return [row["name"] for row in result["projects"]]


# ---------------------------------------------------------------- 模型正常路径


def test_llm_happy_path():
    """模型回包能用：名字照用、quote 必须是素材原话、cwd 原样留着、缺的条目落兜底。"""
    prompts: list[str] = []
    out = semantics.build(census_sample(), call=_fake(_LLM_OK, prompts))

    assert _names(out)[0] == "Familiar 开源发版与文档筹备"
    assert _names(out)[1] == "官网改版与手机端适配"
    assert [row["cwd"] for row in out["projects"]][0] == _CWD_FAMILIAR  # cwd 原样保留（渲染不展示）
    assert len(out["projects"]) == semantics.PROJECT_CAP  # Top 6 上限
    assert all(isinstance(row["sessions"], int) for row in out["projects"])
    assert out["projects"][0]["sessions"] == 300
    # 模型没点名的 p3 起走兜底
    assert _names(out)[2] == "Pm Deliverable 文档相关"

    assert out["busiest_day"] == {"date": "2026-12-14", "name": "发版前的一次收尾",
                                  "quote": "把发版脚本的日志补齐"}
    assert out["latest_night"] == {"date": "2026-12-16", "local_time": "04:25",
                                   "name": "凌晨排查渲染问题", "quote": "凌晨先把渲染那块修了"}
    assert out["engine"] == "llm"  # 至少一条名字真来自模型

    # 只问一次模型，且 prompt 里带目录名与首句、不带绝对路径与用户名
    assert len(prompts) == 1
    assert "familiar_core" in prompts[0] and "帮我把发版脚本跑一遍" in prompts[0]
    assert _CWD_FAMILIAR not in prompts[0] and HOME not in prompts[0]  # 只送末级目录名，不送 cwd


def test_llm_bad_json_falls_back():
    """模型回的不是 JSON：不报错，整份走确定性兜底。"""
    out = semantics.build(census_sample(), call=_fake("抱歉，这条我做不了。"))
    assert _names(out)[0] == "Familiar Core 发版与文档相关"
    assert out["latest_night"]["quote"] == "凌晨先把渲染那块修了"


def test_llm_fence_and_chatter_tolerated():
    """回包带 ```json 围栏和前后解释：抽得出 JSON 就用。"""
    text = f"好的，结果如下：\n```json\n{_LLM_OK}\n```\n以上。"
    out = semantics.build(census_sample(), call=_fake(text))
    assert _names(out)[0] == "Familiar 开源发版与文档筹备"


def test_llm_raises_falls_back():
    """模型客户端抛异常：兜底接住，不把异常漏出去。"""
    def boom(_prompt: str) -> str:
        raise RuntimeError("endpoint down")

    out = semantics.build(census_sample(), call=boom)
    assert _names(out)[0] == "Familiar Core 发版与文档相关"


def test_llm_none_returns_falls_back():
    """模型回 None（llm.call 的失败口径）：兜底。"""
    out = semantics.build(census_sample(), call=lambda _p: None)
    assert _names(out)[0] == "Familiar Core 发版与文档相关"


# ---------------------------------------------------------------- 无模型兜底


def test_call_none_fallback_names():
    """call=None：目录名去分隔符 + 首字母大写，并进首句里的高频动作词。"""
    out = semantics.build(census_sample())
    names = _names(out)
    assert names[0] == "Familiar Core 发版与文档相关"      # familiar_core + 发版 / 文档
    assert names[1] == "Site 改页面相关"              # site + 改页面（页面 / 样式）
    assert names[2] == "Pm Deliverable 文档相关"      # _pm_deliverable_assets 去下划线、超过底名上限按整词收短
    assert names[3] == "Diary 相关折腾"               # 没有首句 → 宽的说法
    assert len(names) == 6  # 8 个目录只给 Top 6


def test_fallback_name_has_no_separators_or_codes():
    """兜底名字不许留 `_` / `-`，也不许出现 Project A 这类代号。"""
    out = semantics.build(census_sample())
    for name in _names(out):
        assert "_" not in name and not name.startswith("-")
        assert not re.search(r"Project\s+[A-Z]", name)
        assert semantics._CJK.search(name)


def test_quote_truncated_to_60():
    """quote 截到 60 字以内。"""
    census = census_sample()
    long_text = "先" + "把渲染那块的内存泄漏一点点查清楚" * 10
    census["activity"]["latest_night"]["text"] = long_text
    out = semantics.build(census)
    quote = out["latest_night"]["quote"]
    assert 0 < len(quote) <= semantics.QUOTE_CHARS


# ---------------------------------------------------------------- 闸门


def test_username_never_leaks(monkeypatch):
    """家目录名（用户名）不许进任何展示字段；家目录本身换成说明词，cwd 仍原样保留。"""
    monkeypatch.setenv("HOME", "/Users/leakyuser")
    census = census_sample()
    census["projects"]["top"] = [
        {"cwd": "/Users/leakyuser", "name": "leakyuser", "sessions": 50, "tokens": 1},
        {"cwd": "/Users/leakyuser/notes", "name": "notes", "sessions": 20, "tokens": 1,
         "samples": ["整理一下本周笔记"]},
    ]
    census["activity"]["latest_night"]["project"] = "leakyuser"
    # 模型故意把用户名写进名字与原话
    llm = json.dumps({
        "projects": [{"id": "p1", "name": "Leakyuser 的零散整理"}],
        "latest_night": {"name": "leakyuser 凌晨整理笔记", "quote": "leakyuser 的笔记"},
    }, ensure_ascii=False)

    out = semantics.build(census, call=_fake(llm))
    shown = _names(out) + [out["busiest_day"]["name"], out["latest_night"]["name"],
                           out["busiest_day"]["quote"], out["latest_night"]["quote"]]
    for text in shown:
        assert "leakyuser" not in text.lower()
    assert out["projects"][0]["cwd"] == "/Users/leakyuser"  # cwd 不动
    assert _names(out)[0] == "家里的零散折腾"


def test_banned_words_and_key_names_rejected():
    """名字踩禁用词 / 带点号键名 / 是 Project A：那一条退回兜底。"""
    llm = json.dumps({
        "projects": [{"id": "p1", "name": "集邮册与邮票整理"},
                     {"id": "p2", "name": "tokens.cache_hit_ratio 优化"},
                     {"id": "p3", "name": "Project A"}],
        "busiest_day": {"name": "置信度很高的结论", "quote": "把发版脚本的日志补齐"},
    }, ensure_ascii=False)
    out = semantics.build(census_sample(), call=_fake(llm))
    names = _names(out)
    assert names[0] == "Familiar Core 发版与文档相关"
    assert names[1] == "Site 改页面相关"
    assert names[2] == "Pm Deliverable 文档相关"
    assert out["busiest_day"]["name"] != "置信度很高的结论"


def test_llm_quote_must_be_verbatim():
    """模型编的原话（素材里找不到）不采信，退回素材里的原话。"""
    llm = json.dumps({"latest_night": {"quote": "凌晨三点我在调渲染，越调越精神"}}, ensure_ascii=False)
    out = semantics.build(census_sample(), call=_fake(llm))
    assert out["latest_night"]["quote"] == "凌晨先把渲染那块修了"


@pytest.mark.parametrize("original", [None, "", "凌晨先把渲染那块修了"])
def test_latest_night_never_quotes_same_day_samples(original):
    day = "2026-11-26"
    afternoon = "下午一点核对发版清单"
    night = {"date": day, "local_time": "05:00"}
    if original is not None:
        night["text"] = original
    census = {"year": 2026, "activity": {
        "latest_night": night, "busiest_day": {"date": day},
        "samples": [{"date": day, "local_time": "13:00", "text": afternoon}],
    }}
    for call in (None, lambda _: {"latest_night": {"name": afternoon, "quote": afternoon}}):
        out = semantics.build(census, call=call)
        assert out["latest_night"]["quote"] == (original or "")
        if not original:
            assert out["latest_night"]["name"] == semantics.DEFAULT_NIGHT
        assert out["busiest_day"]["quote"] == afternoon


def test_dict_reply_is_accepted():
    """`call` 已经把 JSON 解好了（`return llm.parse_json(raw)` 这种写法）：直接吃，不许当「不是 JSON」。"""
    reply = {"projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"},
                          {"id": "p2", "name": "官网改版与手机端适配"}],
             "busiest_day": {"name": "发版前的一次收尾", "quote": "把发版脚本的日志补齐"},
             "latest_night": {"name": "凌晨排查渲染问题", "quote": "凌晨先把渲染那块修了"}}
    out = semantics.build(census_sample(), call=lambda _p: reply)
    assert _names(out)[0] == "Familiar 开源发版与文档筹备"
    assert _names(out)[1] == "官网改版与手机端适配"
    assert out["busiest_day"]["quote"] == "把发版脚本的日志补齐"
    assert out["engine"] == "llm"


def test_partial_gate_keeps_passing_names():
    """一条名字不过闸只丢那一条：过闸的照用，其余槽位用兜底名补，engine 仍是 llm。"""
    reply = {"projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"},
                          {"id": "p2", "name": "集邮册与邮票整理"},   # 禁用词
                          {"id": "p3", "name": "tokens.cache_hit_ratio 优化"}]}  # 键名
    out = semantics.build(census_sample(), call=lambda _p: reply)
    names = _names(out)
    assert names[0] == "Familiar 开源发版与文档筹备"
    assert names[1] == "Site 改页面相关"
    assert names[2] == "Pm Deliverable 文档相关"
    assert out["engine"] == "llm"


def test_missing_id_slot_does_not_shift_neighbours():
    """回包用了我们的 id 却漏了 p2：那一槽走兜底，后面不许整体错位。"""
    reply = {"projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"},
                          {"id": "p3", "name": "交付物整理与说明撰写"}]}
    out = semantics.build(census_sample(), call=lambda _p: reply)
    names = _names(out)
    assert names[0] == "Familiar 开源发版与文档筹备"
    assert names[1] == "Site 改页面相关"          # p2 漏了 → 兜底，不是把 p3 的名字挪上来
    assert names[2] == "交付物整理与说明撰写"


def test_project_names_without_id_matched_by_order():
    """回包没带 id：按顺序对。"""
    llm = json.dumps({"projects": [{"name": "Familiar 开源发版筹备"}, {"name": "官网改版与适配"}]},
                     ensure_ascii=False)
    out = semantics.build(census_sample(), call=_fake(llm))
    assert _names(out)[:2] == ["Familiar 开源发版筹备", "官网改版与适配"]


# ---------------------------------------------------------------- 素材口径


def test_dataset_samples_win_over_row_samples():
    """`activity.samples` 里有属主对得上的首句 → 优先用它。"""
    census = census_sample()
    census["activity"]["samples"] = [
        {"cwd": _CWD_SITE, "text": "把落地页的样式整体换一版"},
        {"cwd": "/Users/someone-else/other", "text": "别人的盘面"},
    ]
    prompts: list[str] = []
    semantics.build(census, call=_fake(_LLM_OK, prompts))
    assert "把落地页的样式整体换一版" in prompts[0]
    assert "别人的盘面" not in prompts[0]


def test_legacy_census_without_cwd():
    """老 census 只有 name（没有 cwd）：照样出人话名，cwd 给空串。"""
    census = census_sample()
    census["projects"]["top"] = [
        {"name": "familiar", "sessions": 40, "tokens": 1, "samples": ["帮我发版"]},
        {"name": "ops", "sessions": 10, "tokens": 1},
    ]
    out = semantics.build(census)
    assert _names(out) == ["Familiar 发版相关", "Ops 相关折腾"]
    assert [row["cwd"] for row in out["projects"]] == ["", ""]


def test_day_and_night_without_material_are_none():
    """最忙日 / 凌晨没有任何证据（没日期、没原话、没项目）：给 None，不硬凑。"""
    census = census_sample()
    census["activity"]["busiest_day"] = {"date": "", "tokens": 1}
    census["activity"]["latest_night"] = None
    out = semantics.build(census)
    assert out["busiest_day"] is None and out["latest_night"] is None
    assert len(out["projects"]) == 6


def test_day_name_maps_to_semantic_project():
    """最忙日的名字能对上语义项目名时，直接用那个名字。"""
    llm = json.dumps({"projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"}]}, ensure_ascii=False)
    census = census_sample()
    census["activity"]["busiest_day"].pop("samples")
    out = semantics.build(census, call=_fake(llm))
    assert out["busiest_day"]["name"] == "Familiar 开源发版与文档筹备"
    assert out["busiest_day"]["quote"] == ""  # 那天没有原话，就空着


# ---------------------------------------------------------------- 空盘


def test_empty_census_returns_empty_structure():
    """空盘：空结构，且不去问模型。"""
    def must_not_call(_prompt: str) -> str:
        raise AssertionError("空盘不该调模型")

    for census in (census_empty(), {}):
        out = semantics.build(census, call=must_not_call)
        assert out == {"projects": [], "busiest_day": None, "latest_night": None, "engine": "offline"}


def test_output_is_json_serializable():
    """输出能直接塞进 wrapped payload（渲染侧会 to_json 一次）。"""
    out = semantics.build(census_sample(), call=_fake(_LLM_OK))
    assert json.loads(json.dumps(out, ensure_ascii=False)) == out


# ---------------------------------------------------------------- Prompt


def test_prompt_file_covers_contract():
    """Prompt 文件必须写清任务 / 输入形状 / 输出形状 / 人话规范 / 禁止事项，且不残留模板变量。"""
    material = semantics._material(census_sample())
    text = semantics.prompt(material)
    for must in ("8–16", "动宾", "禁止事项", "禁用词", "Project A", "绝对路径", "键名", "quote"):
        assert must in text
    assert "{{" not in text  # 变量都渲染掉了
    assert '"p1"' in text and "familiar_core" in text  # 输入 JSON 形状照实渲染
    assert _CWD_FAMILIAR not in text and HOME not in text  # 素材里没有 cwd 与用户名


def test_prompt_omits_fallback_fields():
    """送模型的素材里不许有 cwd / 兜底文案（模型只看证据，不抄我们的兜底）。"""
    payload = semantics._payload(semantics._material(census_sample()))
    blob = json.dumps(payload, ensure_ascii=False)
    assert _CWD_FAMILIAR not in blob and "fallback" not in blob and HOME not in blob
    assert payload["projects"][0]["sessions"] == 300


def test_prompt_renders_without_registry_entry():
    """Prompt 走 pam.prompts 的资源加载：文件在就能读到（登记 REGISTRY.toml 是 lead 的事）。"""
    from pam.prompts import render

    text = render("steps/annual_report_semantic", material="{}", year="2026",
                  max_projects="6", samples="5")
    assert "2026" in text and "语义命名" in text


@pytest.mark.parametrize("tokens", [("a1b2c3d4e5", "纯哈希段"), ("20261216", "纯数字段")])
def test_humanize_drops_hash_segments(tokens):
    """目录名里的纯哈希 / 纯数字段丢掉，不让人看到一串乱码。"""
    seg, _label = tokens
    assert seg not in semantics._humanize(f"notes_{seg}_final")


def test_long_ascii_directory_keeps_action_word():
    """长英文目录名挤不下两个动作词时，把底名收短也要保住动作词（名字必须是中文人话，不能掉成兜底句）。"""
    census = census_sample()
    census["projects"]["top"] = [
        {"cwd": f"/Users/{HOME}/Documents/Familiar147-wt-annual-report",
         "name": "Familiar147-wt-annual-report", "sessions": 300, "tokens": 1,
         "samples": ["帮我把发版脚本跑一遍"]},
    ]
    name = semantics.build(census)["projects"][0]["name"]
    assert name == "Familiar147 发版相关"
    assert name != semantics.LAST_RESORT and semantics._CJK.search(name)


def _census_like_u04() -> dict:
    """照 U04 真盘面的形状：census 只给展示名（没有 cwd、没有 samples、没有 quotes）。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "empty": False,
        "projects": {"count": 5, "top": [
            {"name": "Harbor Metrics", "sessions": 30, "tokens": 51_204_122},
            {"name": "Ledger Audit", "sessions": 30, "tokens": 51_204_122},
            {"name": "Harbor Queue", "sessions": 30, "tokens": 51_186_522},
            {"name": "Ledger Dash", "sessions": 20, "tokens": 20_000_000},
            {"name": "Harbor Cron", "sessions": 10, "tokens": 10_000_000},
        ]},
        "activity": {"busiest_day": {"date": "2026-09-19", "tokens": 17_146_823, "sessions": 10,
                                     "turns": 13, "project": "Ledger Dash",
                                     "agents": ["codex", "claude"]},
                     "latest_night": {"date": "2026-09-26", "local_time": "03:08", "agent": "Gemini CLI",
                                      "agent_id": "gemini", "project": "Harbor Alert",
                                      "text": "想想有没有更省事的写法，别再加抽象层了"}},
    }


def test_u04_like_census_accepts_id_only_dict_reply():
    """真端点现场的复现：census 只有展示名、`call` 返回已解好的 dict、回包只给 `id + name`。

    这正是 lead 报告里「合法回包被判成不可解析 → 全线兜底」的那条路径：名字要吃进去、engine 要标 llm。
    """
    reply = {"projects": [{"id": "p1", "name": "Harbor 指标采集与监控统计"},
                          {"id": "p2", "name": "Ledger 账目审计与核对"},
                          {"id": "p3", "name": "维护 Harbor 消息队列"},
                          {"id": "p4", "name": "账目看板搭建"},
                          {"id": "p5", "name": "定时任务巡检"}]}
    out = semantics.build(_census_like_u04(), call=lambda _p: reply)
    assert _names(out) == ["Harbor 指标采集与监控统计", "Ledger 账目审计与核对", "维护 Harbor 消息队列",
                           "账目看板搭建", "定时任务巡检"]
    assert out["engine"] == "llm"
    assert out["busiest_day"]["name"] == "账目看板搭建"  # 当天项目能对上语义名
    assert out["latest_night"]["quote"] == "想想有没有更省事的写法，别再加抽象层了"


def test_malformed_projects_block_does_not_crash():
    """回包是 dict 但 `projects` 不是数组：逐条兜底，engine 记 offline，不许抛。"""
    out = semantics.build(census_sample(), call=lambda _p: {"projects": {"p1": "Familiar 发版"}})
    assert _names(out)[0] == "Familiar Core 发版与文档相关"
    assert out["engine"] == "offline"


# ---------------------------------------------------------------- 三级项目命名（契约 v4.2 §6.2）


def test_l1_context_names_beat_model_names():
    """L1：`FamiliarContext.project_names()` 里对得上的名字最高优先，模型给的同一槽位一句都不采信。"""
    context = FamiliarContext(projects=({"name": "Familiar 发版工程", "source": "work_graph"},))
    reply = {"projects": [{"id": "p1", "name": "模型起的 Familiar 核心仓"},
                          {"id": "p2", "name": "官网改版与手机端适配"}]}
    out = semantics.build(census_sample(), call=lambda _p: reply, context=context)
    names = _names(out)
    assert names[0] == "Familiar 发版工程"           # L1 压过模型对 p1 的命名
    assert names[1] == "官网改版与手机端适配"         # 没被 L1 命中的槽位照用 L2
    assert names[2] == "Pm Deliverable 文档相关"      # L1 / L2 都没有 → L3 兜底
    assert out["engine"] == "llm"


def test_l1_name_matching_nothing_falls_to_model_then_to_fallback():
    """L1 名字对不上任何目录就不硬安（宁可漏配，也不把名字安到别的项目上）：有模型走 L2，没模型走 L3。"""
    context = FamiliarContext(projects=({"name": "Quantum Ledger 审计平台", "source": "work_graph"},))
    reply = {"projects": [{"id": "p1", "name": "模型起的 Familiar 核心仓"}]}
    l2 = semantics.build(census_sample(), call=lambda _p: reply, context=context)
    assert _names(l2)[0] == "模型起的 Familiar 核心仓"
    l3 = semantics.build(census_sample(), context=context)
    assert _names(l3)[0] == "Familiar Core 发版与文档相关"
    assert l3["engine"] == "offline"
    # 上下文只改名字，不改数量 / 顺序 / cwd
    assert len(l3["projects"]) == semantics.PROJECT_CAP
    assert [row["cwd"] for row in l2["projects"]] == [row["cwd"] for row in l3["projects"]]


def test_forgotten_word_scrubs_l1_and_output_names():
    """护栏③ `scrub()`：遗忘词命中 L1 名字 → 那条 L1 整句作废退回 L2；
    命中模型名 → 整句清空后落 LAST_RESORT（绝不把半句话上屏）。"""
    context = FamiliarContext(projects=({"name": "Familiar 发版工程", "source": "work_graph"},),
                              forgotten=("发版工程", "手机端"))
    reply = {"projects": [{"id": "p1", "name": "模型起的 Familiar 核心仓"},
                          {"id": "p2", "name": "官网改版与手机端适配"}]}
    out = semantics.build(census_sample(), call=lambda _p: reply, context=context)
    names = _names(out)
    assert names[0] == "模型起的 Familiar 核心仓"     # L1 被清空 → L2 顶上
    assert names[1] == semantics.LAST_RESORT         # 模型名整句命中遗忘词 → 兜底，不留「官网改版与」半句
    for shown in names:
        assert "发版工程" not in shown and "手机端" not in shown


def test_empty_context_behaves_like_no_context():
    """`collect(app)` 退空（is_empty()）与根本不传 context 完全等价：老调用点行为不变。"""
    reply = {"projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"}],
             "latest_night": {"name": "凌晨排查渲染问题", "quote": "凌晨先把渲染那块修了"}}
    with_ctx = semantics.build(census_sample(), call=lambda _p: reply, context=FamiliarContext())
    without = semantics.build(census_sample(), call=lambda _p: reply)
    assert FamiliarContext().is_empty()
    assert with_ctx == without


# ---------------------------------------------------------------- 英文实例（census.language == "en"）
# 口径：只换「系统文案 + 自动项目说明」；他的项目原名、原话、cwd、Session 数、证据一处不动。
# 中文实例由上面的用例逐条守住（这些英文用例不改任何中文默认值）。

def _english(census: dict | None = None) -> dict:
    out = copy.deepcopy(census if census is not None else census_sample())
    out["language"] = "en"
    return out


def test_english_normal_build_localizes_system_copy_only():
    """正常盘面：项目说明、最忙日 / 凌晨兜底名换英文；原话 / cwd / Session 数原样保留。"""
    census = _english()
    out = semantics.build(census)

    assert _names(out) == ["Familiar Core release", "Site frontend", "Pm Deliverable docs",
                           "Diary tinkering", "Eval tinkering", "Ops tinkering"]
    assert out["busiest_day"]["name"] == "Familiar Core release"
    assert out["latest_night"]["name"] == "Familiar Core release"
    assert out["busiest_day"]["quote"] == "把发版脚本的日志补齐"
    assert out["latest_night"]["quote"] == "凌晨先把渲染那块修了"
    assert [row["sessions"] for row in out["projects"]] == [300, 120, 90, 60, 40, 30]
    assert [row["cwd"] for row in out["projects"]][:3] == [
        _CWD_FAMILIAR, _CWD_SITE, _CWD_DELIVERABLES]
    assert out["engine"] == "offline"
    shown = " ".join(_names(out) + [out["busiest_day"]["name"], out["latest_night"]["name"]])
    assert not semantics._CJK.search(shown)
    for chinese_only in ("相关折腾", "相关", "文档相关", "凌晨的事", "当天的事", "的事"):
        assert chinese_only not in shown


def test_chinese_normal_build_keeps_original_copy():
    """同一份盘面走中文：名字 / 兜底口径与改动前完全一致（英文分支不许污染中文行为）。"""
    zh = semantics.build(census_sample())
    en = semantics.build(_english())

    assert _names(zh)[:4] == ["Familiar Core 发版与文档相关", "Site 改页面相关",
                              "Pm Deliverable 文档相关", "Diary 相关折腾"]
    assert zh["busiest_day"]["name"] == "Familiar Core 发版与文档相关"
    assert zh["latest_night"]["name"] == "Familiar Core 发版与文档相关"
    assert zh["latest_night"]["quote"] == en["latest_night"]["quote"] == "凌晨先把渲染那块修了"
    assert [row["sessions"] for row in zh["projects"]] == [row["sessions"] for row in en["projects"]]
    assert [row["cwd"] for row in zh["projects"]] == [row["cwd"] for row in en["projects"]]
    assert _names(zh) != _names(en)


@pytest.mark.parametrize("language,busy,night", [
    ("zh", "当天的事", "凌晨的事"),
    ("en", "The day's work", "Late-night work"),
])
def test_sparse_projectless_dates_are_localized(language, busy, night):
    """无项目的日期（只有日期 + 原话）：中文保持原句，英文给英文宽说法；原话不翻译。"""
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": language, "empty": False,
        "projects": {"count": 0, "top": []},
        "activity": {
            "busiest_day": {"date": "2026-05-01", "samples": ["整理一下本周笔记"]},
            "latest_night": {"date": "2026-05-02", "local_time": "04:00", "text": "先把渲染那块修了"},
        },
    }
    out = semantics.build(census)

    assert out["projects"] == []
    assert out["busiest_day"]["name"] == busy
    assert out["latest_night"]["name"] == night
    assert out["busiest_day"]["quote"] == "整理一下本周笔记"
    assert out["latest_night"]["quote"] == "先把渲染那块修了"
    assert out["engine"] == "offline"


def test_english_unmapped_day_project_keeps_original_name():
    """日期上挂的项目对不上 Top 项目：原项目名（中文也照留）不动，只补英文说明尾巴。"""
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "en", "empty": False,
        "projects": {"count": 0, "top": []},
        "activity": {"latest_night": {"date": "2026-05-03", "local_time": "04:10",
                                      "project": "私人事务", "text": "整理一下本周笔记"}},
    }
    out = semantics.build(census)

    assert out["latest_night"]["name"] == "私人事务 work"
    assert out["latest_night"]["quote"] == "整理一下本周笔记"
    assert semantics._CJK.search(out["latest_night"]["name"])  # 不因为「英文实例」就把中文项目名过滤掉
    del census["activity"]["latest_night"]["text"]
    assert semantics.build(census)["latest_night"]["name"] == semantics.DEFAULT_NIGHT_EN


def test_english_prompt_requires_target_language():
    """在线提示词显式要求英文；中文实例一个字节都不加。"""
    en_text = semantics.prompt(semantics._material(_english()))
    assert "Language requirement: English" in en_text
    assert "English only" in en_text
    assert "never translate" in en_text
    assert '"language":"en"' in en_text
    assert "{{" not in en_text

    zh_text = semantics.prompt(semantics._material(census_sample()))
    assert "Language requirement: English" not in zh_text
    assert "8–16" in zh_text
    assert "脱敏占位" in zh_text and "短格式修复" in zh_text


def test_english_model_names_and_quotes_are_accepted():
    """英文回包：名字过闸照用（不再被中文闸挡），quote 仍必须逐字来自素材。"""
    prompts: list[str] = []
    reply = json.dumps({
        "projects": [{"id": "p1", "name": "Familiar Core release wrap-up"}],
        "latest_night": {"name": "Late-night rendering fix", "quote": "凌晨先把渲染那块修了"},
    }, ensure_ascii=False)
    out = semantics.build(_english(), call=_fake(reply, prompts))

    assert "Language requirement: English" in prompts[0]
    assert _names(out)[0] == "Familiar Core release wrap-up"
    assert _names(out)[1] == "Site frontend"  # 没被模型点名的槽位仍走英文兜底
    assert out["latest_night"]["name"] == "Late-night rendering fix"
    assert out["latest_night"]["quote"] == "凌晨先把渲染那块修了"
    assert out["engine"] == "llm"


def test_english_keeps_user_l1_name_verbatim():
    """L1 是用户自己起的名字：英文实例也原样保留，不翻译、不改写。"""
    context = FamiliarContext(projects=({"name": "Familiar 发版工程", "source": "work_graph"},))
    out = semantics.build(_english(), context=context)

    assert _names(out)[0] == "Familiar 发版工程"
    assert out["engine"] == "offline"


def test_english_privacy_gate_still_blocks_username(monkeypatch):
    """英文实例的隐私口径不放松：用户名不进任何展示字段，cwd 仍原样保留。"""
    monkeypatch.setenv("HOME", "/Users/leakyuser")
    census = _english()
    census["projects"]["top"] = [
        {"cwd": "/Users/leakyuser", "name": "leakyuser", "sessions": 50, "tokens": 1},
        {"cwd": "/Users/leakyuser/notes", "name": "notes", "sessions": 20, "tokens": 1,
         "samples": ["整理一下本周笔记"]},
    ]
    census["activity"]["latest_night"]["project"] = "leakyuser"
    reply = json.dumps({
        "projects": [{"id": "p1", "name": "Leakyuser notes"}],
        "latest_night": {"name": "leakyuser late work", "quote": "leakyuser 的笔记"},
    }, ensure_ascii=False)

    out = semantics.build(census, call=_fake(reply))
    shown = _names(out) + [out["busiest_day"]["name"], out["latest_night"]["name"],
                           out["busiest_day"]["quote"], out["latest_night"]["quote"]]
    for text in shown:
        assert "leakyuser" not in text.lower()
    assert out["projects"][0]["cwd"] == "/Users/leakyuser"


def test_english_semantic_names_reach_theme_titles():
    """串到 P4：语义英文名直接成为主题标题，不再出现「相关折腾 / 文档相关」这类中文尾巴。"""
    from pam.annual_report import themes

    census = _english()
    semantic = semantics.build(census)
    out = themes.build(census, semantic=semantic)
    titles = [row["title"] for row in out["themes"]]

    assert titles
    assert not any(semantics._CJK.search(title) for title in titles)
    assert not any(mark in title for title in titles for mark in ("相关", "折腾", "凌晨的事"))


# ---------------------------------------------------------------- rc6 D：占位过滤 / 局部恢复 / 阶段诊断

def _full_semantics_reply() -> dict:
    """覆盖 census_sample() 全部可采纳槽位，用来验证修好后 fallback_reason 归零。"""
    return {
        "projects": [
            {"id": "p1", "name": "Familiar 开源发版与文档筹备"},
            {"id": "p2", "name": "官网改版与手机端适配"},
            {"id": "p3", "name": "交付物整理与说明撰写"},
            {"id": "p4", "name": "日记回顾与内容整理"},
            {"id": "p5", "name": "评测脚本与数据核对"},
            {"id": "p6", "name": "运维巡检与日志整理"},
        ],
        "busiest_day": {"name": "发版前的一次收尾", "quote": "把发版脚本的日志补齐"},
        "latest_night": {"name": "凌晨排查渲染问题", "quote": "凌晨先把渲染那块修了"},
    }


def test_placeholders_are_not_samples_and_time_fact_is_kept_without_calling_model():
    for raw in ("…", "...", "。。。！？", "[已隐去]", "（已隐去的密码）", "(password removed)", "[REDACTED]", "***"):
        assert semantics._sample_ok(raw) is False, raw
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "zh", "empty": False,
        "projects": {"count": 0, "top": []},
        "activity": {
            "busiest_day": {"date": "2026-12-14", "samples": ["…", "[已隐去]", "（已隐去的密码）"]},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25",
                             "text": "…", "samples": ["(password removed)", "!!"]},
            "prompt_pool": ["…", "..."],
        },
    }
    calls: list[str] = []
    out = semantics.build(census, call=lambda prompt: calls.append(prompt) or "{}")
    assert calls == []
    assert out["latest_night"] == {"date": "2026-12-16", "local_time": "04:25",
                                  "name": "凌晨的事", "quote": ""}
    assert out["busiest_day"] == {"date": "2026-12-14", "name": "当天的事", "quote": ""}
    assert "…" not in json.dumps(out, ensure_ascii=False)
    diag = llm.stage_diagnostic(out)
    assert diag == {
        "stage": "semantics", "attempted": False, "finish_reason": None, "body_length": 0,
        "parse_result": "not_attempted", "accepted_slots": 0, "fallback_reason": "no_material",
        "stage_failure_kind": "no_material", "gate_reason": None,
    }
    plain, taken = llm.take_stage_diagnostic(out)
    assert type(plain) is dict and taken == diag and "_stage_diagnostic" not in plain
    assert "stage" not in json.loads(json.dumps(out, ensure_ascii=False))
    material = semantics._material(census)
    assert material["busiest_day"]["texts"] == [] and material["latest_night"]["texts"] == []
    assert semantics._has_evidence(material) is False
    assert semantics._has_evidence({"projects": [{"texts": ["…", "[已隐去]"]}], "quote_pool": ["..."]}) is False


def test_bad_json_repairs_once_with_clean_facts_and_no_raw_error():
    prompts: list[tuple[str, dict]] = []
    bad = "说明 RAW_SECRET_MARKER 这不是 JSON"

    def call(prompt: str, **kwargs):
        prompts.append((prompt, dict(kwargs)))
        if len(prompts) == 1:
            return bad
        return json.dumps(_full_semantics_reply(), ensure_ascii=False)

    out = semantics.build(census_sample(), call=call)
    assert len(prompts) == 2
    assert prompts[0][1].get("system") == llm.JSON_ONLY_SYSTEM
    assert prompts[1][1].get("system") == llm.JSON_ONLY_SYSTEM
    assert prompts[1][1].get("retries") == 0
    repair_prompt = prompts[1][0]
    assert bad not in repair_prompt and "RAW_SECRET_MARKER" not in repair_prompt
    assert "familiar_core" in repair_prompt and "帮我把发版脚本跑一遍" in repair_prompt
    assert _CWD_FAMILIAR not in repair_prompt and HOME not in repair_prompt
    assert "busiest_day" in repair_prompt and "latest_night" in repair_prompt
    assert _names(out)[0] == "Familiar 开源发版与文档筹备"
    diag = llm.stage_diagnostic(out)
    assert diag["attempted"] is True and diag["parse_result"] == "ok"
    assert diag["body_length"] == len(json.dumps(_full_semantics_reply(), ensure_ascii=False))
    assert diag["accepted_slots"] == 10 and diag["fallback_reason"] is None


def test_truncated_reply_repairs_at_most_once_and_logs_only_structured_reason(caplog):
    import logging

    class TruncatedCall:
        finish_reason = None

        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        def __call__(self, prompt: str, **kwargs):
            self.calls.append((prompt, dict(kwargs)))
            self.finish_reason = "length"
            return '{"projects":[{"id":"p1","name":"RAW_SECRET_MARKER 截断'

    call = TruncatedCall()
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.semantics"):
        out = semantics.build(census_sample(), call=call)
    assert len(call.calls) == 3
    assert call.calls[1][1].get("retries") == 0 and call.calls[2][1].get("retries") == 0
    diag = llm.stage_diagnostic(out)
    assert diag["attempted"] is True and diag["finish_reason"] == "length"
    assert diag["body_length"] == len('{"projects":[{"id":"p1","name":"RAW_SECRET_MARKER 截断')
    assert (diag["parse_result"], diag["fallback_reason"]) == ("truncated", "truncated")
    assert diag["accepted_slots"] == 0
    assert out["engine"] == "offline"
    assert "RAW_SECRET_MARKER" not in caplog.text


def test_empty_body_with_length_is_truncated_and_repair_recovers():
    class LengthThenGood:
        finish_reason = None

        def __init__(self):
            self.calls = 0

        def __call__(self, prompt: str, **kwargs):
            self.calls += 1
            if self.calls == 1:
                self.finish_reason = "length"
                return None
            self.finish_reason = "stop"
            return json.dumps(_full_semantics_reply(), ensure_ascii=False)

    call = LengthThenGood()
    out = semantics.build(census_sample(), call=call)
    assert call.calls == 2
    diag = llm.stage_diagnostic(out)
    assert diag["finish_reason"] == "stop" and diag["parse_result"] == "ok"
    assert diag["body_length"] > 0 and diag["fallback_reason"] is None


def test_repair_not_triggered_for_fact_rejections_and_valid_slots_are_kept():
    calls: list[str] = []
    reply = {
        "projects": [{"id": "p1", "name": "Familiar 开源发版与文档筹备"},
                     {"id": "p2", "name": "集邮册与邮票整理"}],
        "busiest_day": {"name": "发版前的一次收尾", "quote": "编造的不存在原话"},
    }
    out = semantics.build(census_sample(), call=lambda p: calls.append(p) or json.dumps(reply, ensure_ascii=False))
    assert len(calls) == 1
    assert _names(out)[0] == "Familiar 开源发版与文档筹备"
    assert _names(out)[1] == "Site 改页面相关"
    assert out["busiest_day"]["name"] == "发版前的一次收尾"
    assert out["busiest_day"]["quote"] == "把发版脚本的日志补齐"
    diag = llm.stage_diagnostic(out)
    assert diag["parse_result"] == "ok" and diag["accepted_slots"] == 2
    assert diag["fallback_reason"] == "fact_rejected"


def test_stage_service_privacy_and_unconfigured_are_distinguished():
    service_calls = 0

    def boom(prompt: str, **kwargs):
        nonlocal service_calls
        service_calls += 1
        raise RuntimeError("endpoint down")

    out = semantics.build(census_sample(), call=boom)
    assert service_calls == 1
    diag = llm.stage_diagnostic(out)
    assert (diag["attempted"], diag["parse_result"], diag["fallback_reason"]) == (True, "not_attempted", "service_error")

    privacy_calls = 0

    def denied(prompt: str, **kwargs):
        nonlocal privacy_calls
        privacy_calls += 1
        raise RuntimeError("privacy policy denied")

    out = semantics.build(census_sample(), call=denied)
    assert privacy_calls == 1
    diag = llm.stage_diagnostic(out)
    assert (diag["attempted"], diag["fallback_reason"]) == (True, "privacy_denied")

    out = semantics.build(census_sample(), call=None)
    diag = llm.stage_diagnostic(out)
    assert (diag["attempted"], diag["parse_result"], diag["fallback_reason"]) == (
        False, "not_attempted", "not_configured")


def test_host_caller_error_kind_metadata_marks_service_error_without_repair():
    class FailedHostCaller:
        last_error_kind = "service_error"

        def __init__(self):
            self.calls = 0

        def __call__(self, prompt: str, **kwargs):
            self.calls += 1
            return None

    call = FailedHostCaller()
    out = semantics.build(census_sample(), call=call)
    assert call.calls == 1
    diag = llm.stage_diagnostic(out)
    assert (diag["attempted"], diag["parse_result"], diag["fallback_reason"]) == (
        True, "not_attempted", "service_error")
