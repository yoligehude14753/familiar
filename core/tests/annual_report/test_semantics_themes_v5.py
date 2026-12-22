# CONTRACT v4.2 §3.2 / §3.3（W10b）的 P4 单测：语义三级命名 L1/L2/L3 + 主题去噪 / 0 幻觉 / 2–3 条。
#   1) L1：他自己给这个活起的名字压过模型（模型给别的名字也不许覆盖），没有模型时 L1 照样生效；
#   2) L2：每个目录 6–10 条真实首句进素材、按 id 对位，超出的丢掉；素材里不带 cwd / 用户名；
#   3) L3：没有正文语料的盘面（TraceLab 形态：有 token、没有一句 prompt 正文）→ `themes: []`，
#      连模型都不问；语义侧一条原话都没有时也不问模型，只认仓库名（0 编造）；
#   4) 去噪：契约 §3.3 点名的六类脏输入（跨 Agent 注入 / `<system-reminder>` / `<!-- 变量：` /
#      `用户要求：**` / `## ` / `撤回刚才的停止指令`）+ 代码块 / 堆栈 / 裸 URL / 绝对路径 / 纯哈希，
#      每一种一条用例：进不了 Prompt 素材、进不了产物；
#   5) 产物扫描：`themes` / `prompts` / 语义输出 0「会话」、0 §3.2 全部禁用词（含 v4.2 新增四个）；
#      提示词正文 0「会话」；
#   6) semantics 侧：0 裸印 `Project` / `Unknown` / 未命名。
# 纪律：全部用内存里的假 census / 假 caller / 假 FamiliarContext（只实现契约 §6.2 的公开方法），
# 不读真实 $HOME、不联网、不调模型、不改别的 Worker 的文件。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import semantics, themes

HOME = "/Users/someone"  # 假家目录：任何一条产物里都不许出现真用户名

# 契约 §3.2 的全链路禁用词：旧黑名单 + v4.2 新增四个 + 门禁里的「会话」
BANNED = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源", "含代理价",
    "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)

REAL_PROMPT = "先跑一遍完整的单测再谈发版"

# 提示词正文里会**故意**把这些形状写进规矩里（不点名，模型就不知道要避开），所以「脏东西有没有进素材」
# 一律只看围栏里的那份 JSON，不拿整段提示词去比。
_FENCE = re.compile(r"```json\s*(.+?)```", re.S)


def _material_json(prompt_text: str) -> str:
    """渲染后的提示词 → 里面那份素材 JSON（护栏之外的部分，也就是真正送模型的东西）。"""
    found = _FENCE.findall(str(prompt_text or ""))
    assert found, "提示词里没有素材 JSON 块"
    return "".join(found)


# ---------------------------------------------------------------- 夹具


class FakeContext:
    """契约 §6.2 的 FamiliarContext 公开面：本模块只吃这三样（不 import 别人的实现，签名对得上就够）。"""

    def __init__(self, names: tuple[str, ...] = (), forgotten: tuple[str, ...] = ()) -> None:
        self._names = tuple(names)
        self._forgotten = tuple(forgotten)

    def is_empty(self) -> bool:
        return not (self._names or self._forgotten)

    def project_names(self) -> tuple[str, ...]:
        return self._names

    def scrub(self, text: str) -> str:
        body = str(text or "")
        if not body:
            return ""
        return "" if any(term and term in body for term in self._forgotten) else body

    def allows_path(self, path: str) -> bool:
        return True


def _sem_census() -> dict:
    """语义素材：两个目录、都有真人首句（L2 的证据），对话数一高一低。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "empty": False,
        "sessions": {"total": 100},
        "projects": {"count": 2, "top": [
            {"cwd": f"{HOME}/Documents/familiar_core", "name": "familiar_core", "sessions": 60,
             "quotes": ["先跑一遍完整的单测再谈发版", "帮我把发版脚本跑一遍"]},
            {"cwd": f"{HOME}/Documents/site", "name": "site", "sessions": 40,
             "quotes": ["首页那个标题再短一点"]},
        ]},
    }


def _rich_census() -> dict:
    """P4 素材：3 个有对话的目录（前两个各自带原话）+ 5 条真人指令 + 一条凌晨原话。"""
    return {
        "schema": "pam.annual_report.census.v3", "year": 2026, "empty": False,
        "sessions": {"human": 180, "spawned": 20, "total": 300, "with_usage": 300, "estimated": 0},
        "tokens": {"total": 12_000_000},
        "projects": {"count": 5, "top": [
            {"name": "_pm_deliverable_assets", "sessions": 120, "tokens": 1,
             "quotes": ["把年度总结的渲染那段改一下", "交付物再整理成一页文档"]},
            {"name": "familiar_core", "sessions": 60, "tokens": 1,
             "quotes": ["先跑一遍完整的单测再谈发版"]},
            {"name": "orbit-launch", "sessions": 45, "tokens": 1},
            {"name": "audit-20261215", "sessions": 21, "tokens": 1},
        ]},
        "keywords": {"top": [{"word": "发版", "count": 9}], "phrases": []},
        "prompt_pool": [
            "先读 CLAUDE.md 再动代码", "先读 CLAUDE.md 再动代码", "先读 CLAUDE.md 再动代码",
            REAL_PROMPT, REAL_PROMPT,
            "别自己发挥，按 AGENTS.md 的规范来",
        ],
        "activity": {"latest_night": {"date": "2026-12-16", "local_time": "04:25",
                                      "text": "凌晨先把渲染那块修了"}},
    }


def _tracelab_census() -> dict:
    """TraceLab 形态：只有 token / usage / 目录计数，**一句 prompt 正文都没有**。"""
    return {
        "schema": "pam.annual_report.census.v3", "year": 2026, "empty": False,
        "sessions": {"human": 120, "spawned": 0, "total": 120, "with_usage": 120, "estimated": 0},
        "tokens": {"total": 8_000_000, "input": 7_000_000, "output": 1_000_000},
        "projects": {"count": 3, "top": [
            {"name": "unknown", "sessions": 70, "tokens": 5_000_000},
            {"name": "Project", "sessions": 40, "tokens": 2_000_000},
            {"name": "session_20261216_aa", "sessions": 10, "tokens": 1_000_000},
        ]},
        "activity": {"days_active": 30, "busiest_day": {"date": "2026-12-16", "tokens": 999,
                                                        "project": "unknown"}},
        "keywords": {"top": [], "phrases": []},
    }


_LLM_THEMES = {"themes": [
    {"title": "年度总结与开源发版", "summary": "把年度总结的渲染和发版文档一起推上线", "projects": [0]},
    {"title": "核心仓的测试与收尾", "summary": "先在核心仓把单测跑全再谈发版", "projects": [1]},
]}

_LLM_NAMES = {"projects": [{"id": "p1", "name": "模型自己起的名字"},
                           {"id": "p2", "name": "官网改版与手机端适配"}]}


def _fake_json(payload: dict, sink: list[str] | None = None):
    """可预测的假模型：记下 prompt，回固定 JSON。"""
    text = json.dumps(payload, ensure_ascii=False)

    def call(prompt: str, **_kw) -> str:
        if sink is not None:
            sink.append(prompt)
        return text

    return call


# ---------------------------------------------------------------- L1：他自己的叫法最高优先


def test_l1_name_beats_the_model():
    """L1 命中的行：模型给什么都不采信；没命中的行照用模型。"""
    asked: list[str] = []
    out = semantics.build(_sem_census(), call=_fake_json(_LLM_NAMES, asked),
                          context=FakeContext(names=("Familiar 发版与文档",)))
    names = [row["name"] for row in out["projects"]]
    assert names[0] == "Familiar 发版与文档"      # L1：用户自己的名字，模型不许覆盖
    assert names[1] == "官网改版与手机端适配"      # 没被 L1 占住的行照用模型
    assert out["engine"] == "llm"
    assert len(asked) == 1


def test_l1_applies_without_any_model():
    """call=None：L1 照样生效（不靠模型也能给出用户自己认得的名字）。"""
    out = semantics.build(_sem_census(), context=FakeContext(names=("Familiar 发版与文档",)))
    assert out["projects"][0]["name"] == "Familiar 发版与文档"
    assert out["engine"] == "offline"


def test_l1_forgotten_term_never_reaches_the_screen():
    """遗忘词（护栏③）：L1 名字命中遗忘词就不进结果，绝不半句上屏。"""
    out = semantics.build(_sem_census(), context=FakeContext(names=("私活与外包",), forgotten=("私活",)))
    for row in out["projects"]:
        assert "私活" not in row["name"]


# ---------------------------------------------------------------- L2：6–10 条真实首句


def test_l2_feeds_six_to_ten_real_first_sentences():
    """素材里每个目录最多 10 条首句；第 11 条起丢掉；素材里不带 cwd 与用户名。"""
    quotes = [f"第{n}版发版脚本的日志补齐再说" for n in range(14)]
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026,
        "sessions": {"total": 90},
        "projects": {"count": 1, "top": [
            {"cwd": f"{HOME}/Documents/familiar_core", "name": "familiar_core", "sessions": 90,
             "quotes": quotes}]},
    }
    asked: list[str] = []
    out = semantics.build(census, call=_fake_json({"projects": [{"id": "p1", "name": "发版脚本与日志核对"}]}, asked))
    assert out["projects"][0]["name"] == "发版脚本与日志核对"
    prompt = asked[0]
    assert quotes[0] in prompt and quotes[9] in prompt      # 前 10 条都在
    assert quotes[10] not in prompt and quotes[13] not in prompt   # 第 11 条起不进素材
    assert f"{HOME}/Documents/familiar_core" not in prompt   # 只送末级目录名
    assert "someone" not in prompt                          # 用户名不外送


def test_l2_model_names_are_gated_one_by_one():
    """逐条过闸：一条名字不合格只丢那一条（退回兜底），不连坐整份结果。"""
    payload = {"projects": [{"id": "p1", "name": "Project A"},          # 匿名代号：不采信
                            {"id": "p2", "name": "官网改版与手机端适配"}]}
    out = semantics.build(_sem_census(), call=_fake_json(payload))
    names = [row["name"] for row in out["projects"]]
    assert names[0] != "Project A"
    assert "Project" not in names[0]
    assert names[1] == "官网改版与手机端适配"


# ---------------------------------------------------------------- L3：没有正文语料就不编


def test_l3_tracelab_shape_yields_empty_themes():
    """TraceLab 形态（有 token、没有一句 prompt 正文）→ 主题块 `[]`，且连模型都不问。"""
    out = themes.build(_tracelab_census())
    assert out["themes"] == []
    assert out["prompts"] == []
    asked: list[str] = []
    out2 = themes.build(_tracelab_census(), call=lambda prompt, **_kw: asked.append(prompt) or "{}")
    assert out2["themes"] == []
    assert asked == []          # 没有正文语料：问模型只会换来一句编造


def test_l3_dirty_only_corpus_is_not_corpus():
    """池子里全是注入 / 系统标签：那不算正文语料，照样 `[]`。"""
    census = _tracelab_census()
    census["prompt_pool"] = ["Another Claude session sent a message: B2-2 我接了",
                             "<system-reminder>先跑一遍单测</system-reminder>"]
    assert themes.build(census)["themes"] == []


def test_l3_semantics_asks_no_model_and_invents_nothing():
    """语义侧：一处原话都没有时只认仓库名，不问模型、不编名字、不裸印占位名。"""
    asked: list[str] = []
    out = semantics.build(_tracelab_census(), call=lambda prompt, **_kw: asked.append(prompt) or "{}")
    assert asked == []
    assert out["engine"] == "offline"
    names = [row["name"] for row in out["projects"]]
    assert names and all(name.strip() for name in names)
    for name in names:
        assert name not in {"Project", "Unknown", "unknown", "project", "未命名", "项目"}


def test_l3_placeholder_titles_never_become_themes():
    """正文语料在、但目录名全是占位名（Project / Unknown / 未命名 / 纯数字）→ 占位名一条都不进标题。

    v5 G2 起这一档不再整块空着（那正是「轻度用户裸奔」那张票）：没有具名项目时主题改从**他的话**里长，
    标题 = 原话里认出来的动作词 + 固定句式，0 项目名、0 占位词；连 2 条真人原话都凑不出来才输出 `[]`。
    """
    census = _rich_census()
    census["projects"]["top"] = [
        {"name": "unknown", "sessions": 50},
        {"name": "Project", "sessions": 40},
        {"name": "未命名", "sessions": 30},
        {"name": "20261216", "sessions": 20},
    ]
    out = themes.build(census)
    titles = [row["title"] for row in out["themes"]]
    assert len(titles) == themes.THEME_MIN          # 有原话就出得话，不再一条都没有
    # 这一档是**纯确定性**兜底（由他的原话认动作词拼标题，没有模型参与）：engine 必须记 offline。
    # 只有 `_stitch`（真模型回包且过了闸）那一路才是 `llm`。
    assert out["engine"] == "offline"
    blob = json.dumps(titles, ensure_ascii=False)
    for bad in ("Project", "unknown", "未命名", "20261216"):
        assert bad not in blob, f"占位名回流成标题：{bad!r}"


# ---------------------------------------------------------------- §3.3 去噪：每一种脏输入一条用例

DIRTY_INPUTS = (
    ("another claude session sent a message: B2-2 我接了（云电脑查看器黑边/比例）", "B2-2"),
    ("<system-reminder>先跑一遍单测再发版</system-reminder>", "system-reminder"),
    ("<!-- 变量：{{slices}} 素材在这里 -->", "变量："),
    ("用户要求：**把所有功能做完", "用户要求"),
    ("## 变量表\n先把这段重写", "变量表"),
    ("撤回刚才的停止指令", "撤回"),
    ("停一下，重来", "重来"),
    ("sed -n 1,20p 那条日志贴给我", "sed -n"),
    ('Traceback (most recent call last):\nFile "x.py", line 3, in <module>', "Traceback"),
    ("https://example.com/a/b/c", "example.com"),
    ("/Users/someone/Documents/secret/prd.md", "secret"),
    ("9f8e7d6c5b4a39281706", "9f8e7d6c"),
)


@pytest.mark.parametrize("raw,marker", DIRTY_INPUTS, ids=[row[1] for row in DIRTY_INPUTS])
def test_dirty_inputs_never_reach_prompts_or_products(raw: str, marker: str):
    """脏输入重复 5 次（比真口头禅还高频也一样）→ 不进 Prompt 块、不进主题、不进渲染出的提示词素材。"""
    census = _rich_census()
    census["prompt_pool"] = [raw] * 5 + [REAL_PROMPT] * 2
    out = themes.build(census)
    texts = [row["text"] for row in out["prompts"]]
    assert marker not in "".join(texts)
    assert REAL_PROMPT in texts                      # 真指令还在，脏的一条都没进来
    assert marker not in json.dumps(out["themes"], ensure_ascii=False)
    assert marker not in _material_json(themes.prompt(census))


@pytest.mark.parametrize("raw,marker", DIRTY_INPUTS, ids=[row[1] for row in DIRTY_INPUTS])
def test_dirty_inputs_never_reach_semantic_material(raw: str, marker: str):
    """同一批脏输入塞进语义素材（目录首句 / 全盘原话）：既不上屏，也不进送模型的 payload。"""
    census = _sem_census()
    census["projects"]["top"][0]["quotes"] = [raw] * 5 + [REAL_PROMPT]
    census["prompt_pool"] = [raw] * 3
    asked: list[str] = []
    out = semantics.build(census, call=_fake_json({"projects": [{"id": "p1", "name": "发版脚本核对"}]}, asked))
    assert asked and marker not in _material_json(asked[0])
    assert marker not in json.dumps(out, ensure_ascii=False)


def test_markdown_heading_is_not_salvaged_into_a_prompt():
    """`## 把文档重写一遍` 洗掉井号就是一句「像人话」的碎片：整行不留，不许被救回来。"""
    census = {"sessions": {"total": 30},
              "projects": {"top": [{"name": "familiar_core", "sessions": 30}]},
              "prompt_pool": ["## 把文档重写一遍"] * 2 + [REAL_PROMPT] * 2}
    texts = [row["text"] for row in themes.build(census)["prompts"]]
    assert texts == [REAL_PROMPT]


# ---------------------------------------------------------------- 主题：2–3 条 / 形状不变 / 0 编造


def test_themes_are_two_to_three_and_shape_is_unchanged():
    """对外形状固定 `{"themes", "prompts", "engine"}`；主题 2–3 条、占比降序且和 ≤ 1；Prompt 3–5 条。"""
    census = _rich_census()
    census["prompt_pool"].append("别自己发挥，按 AGENTS.md 的规范来")
    out = themes.build(census)
    assert set(out) == {"themes", "prompts", "engine"}
    rows = out["themes"]
    assert 2 <= len(rows) <= 3
    shares = [row["share"] for row in rows]
    assert shares == sorted(shares, reverse=True)
    assert sum(shares) <= 1
    for row in rows:
        assert set(row) == {"title", "summary", "share"}
        assert 0 < row["share"] <= 1
        assert 4 <= len(row["title"]) <= themes.TITLE_MAX
    assert 3 <= len(out["prompts"]) <= themes.PROMPT_MAX
    for row in out["prompts"]:
        assert set(row) == {"text", "count"}
        assert isinstance(row["count"], int) and row["count"] >= 1


def test_summary_only_uses_that_project_own_evidence():
    """兜底 summary 只用该目录自己的证据：有原话认得出动作词就写动作，没有原话就只写对话数。"""
    out = themes.build(_rich_census())
    texts = {row["title"]: row["summary"] for row in out["themes"]}
    assert re.fullmatch(r"\d+ 个对话，主要在.+上", texts["Pm Deliverable Assets"])
    # 一句原话都没有：只写对话数与位置，不猜他在干什么（句式按序号轮换，三条主题不逐字重复）
    assert re.fullmatch(r"45 个对话.*", texts["Orbit Launch"])
    assert "主要在" not in texts["Orbit Launch"] and "常说的是" not in texts["Orbit Launch"]
    assert "整理全年会话记录" not in json.dumps(out, ensure_ascii=False)


def test_prompts_are_screen_ready():
    """Prompt 直接上屏：6–60 字、不带尖括号 / 反引号 / 花括号，也不撞渲染层那段最后一道闸。"""
    for row in themes.build(_rich_census())["prompts"]:
        text = row["text"]
        assert themes.PROMPT_LEN_MIN <= len(text) <= themes.PROMPT_LEN_MAX
        assert not re.search(r"[<>`{}]", text)
        assert themes._SCREEN_GATE.search(text) is None


def test_llm_themes_two_items_are_used():
    """模型给 2 条合格主题就够用（v4.2 下限从 4 降到 2），占比按 index 回 census 重算。"""
    out = themes.build(_rich_census(), call=_fake_json(_LLM_THEMES))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["年度总结与开源发版", "核心仓的测试与收尾"]
    assert out["themes"][0]["share"] == round(120 / 300, 4)


def test_bad_model_output_falls_back_and_invents_nothing():
    """模型挂掉 / 回垃圾 JSON / 只回 1 条：退回确定性兜底，不抛、不编。"""
    offline = themes.build(_rich_census())["themes"]
    for payload in ("这不是 JSON", "", "```json\n{broken\n```", "[1,2,3]", None):
        out = themes.build(_rich_census(), call=lambda prompt, payload=payload, **_kw: payload)
        assert out["engine"] == "offline"
        assert out["themes"] == offline

    def boom(prompt: str, **_kw) -> str:
        raise RuntimeError("模型超时")

    assert themes.build(_rich_census(), call=boom)["themes"] == offline
    one = {"themes": _LLM_THEMES["themes"][:1]}
    assert themes.build(_rich_census(), call=_fake_json(one))["themes"] == offline


def test_model_junk_and_digits_are_dropped():
    """模型自造的禁词 / 派单碎片 / 数字标题一律不采信（不够 2 条就整块回兜底）。"""
    junk = {"themes": [
        {"title": "损友锐评大赏", "summary": "今年被评了不少次，很热闹", "projects": [0]},
        {"title": "用户要求：**把所有功能做完", "summary": "派单碎片不该上屏", "projects": [1]},
        {"title": "发了 12 次版", "summary": "120 个对话都在发版", "projects": [2]},
    ]}
    out = themes.build(_rich_census(), call=_fake_json(junk))
    assert out["engine"] == "offline"
    assert out["themes"] == themes.build(_rich_census())["themes"]


# ---------------------------------------------------------------- 产物扫描：0「会话」+ 0 禁用词


def _products() -> list[str]:
    """三种盘面 × 两条路径（纯兜底 / 模型）下两个模块的上屏产物 JSON（就是渲染层拿到的那些字）。"""
    out: list[str] = []
    for census in (_rich_census(), _tracelab_census(), _sem_census()):
        out.append(json.dumps(themes.build(census), ensure_ascii=False))
        out.append(json.dumps(themes.build(census, call=_fake_json(_LLM_THEMES)), ensure_ascii=False))
        out.append(json.dumps(semantics.build(census), ensure_ascii=False))
        out.append(json.dumps(semantics.build(census, call=_fake_json(_LLM_NAMES)), ensure_ascii=False))
    return out


def _prompt_texts() -> list[str]:
    """两段提示词**渲染后的正文**（规矩里会点名禁用形状，所以只拿来查「会话」这一条）。"""
    out: list[str] = []
    for census in (_rich_census(), _tracelab_census()):
        out.append(themes.prompt(census))
    out.append(semantics.prompt(semantics._material(_sem_census())))
    return out


def test_products_have_no_banned_word():
    """用户可见产物 0 命中 §3.2 全部禁用词（含 v4.2 新增四个「会话」）。"""
    products = _products()
    for word in BANNED:
        for text in products:
            assert word not in text, f"产物里出现了禁用词 {word!r}：{text[:120]}"


def test_prompt_bodies_have_no_session_word():
    """提示词正文 0「会话」：中文只叫「对话」，旧中文称不许回到模板里。"""
    for text in _prompt_texts():
        assert "会话" not in text, f"提示词正文里出现了「会话」：{text[:120]}"


# ---------------------------------------------------------------- semantics：0 裸印占位名


def test_semantics_never_prints_bare_placeholders():
    """0 裸印 `Project` / `Unknown` / 未命名：占位名一律换成人话兜底，绝不原样上屏。"""
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026,
        "sessions": {"total": 60},
        "projects": {"count": 3, "top": [
            {"cwd": "", "name": "unknown", "sessions": 30},
            {"cwd": f"{HOME}/Documents/Project", "name": "Project", "sessions": 20},
            {"cwd": f"{HOME}/Documents/未命名", "name": "未命名", "sessions": 10},
        ]},
    }
    payload = {"projects": [{"id": "p1", "name": "Unknown"},
                            {"id": "p2", "name": "Project"},
                            {"id": "p3", "name": "未命名"}]}
    for out in (semantics.build(census), semantics.build(census, call=_fake_json(payload))):
        names = [row["name"] for row in out["projects"]]
        assert names and all(name.strip() for name in names)
        for name in names:
            assert name not in {"Project", "Unknown", "unknown", "project", "未命名", "项目", "未命名目录"}
            assert not re.search(r"(?i)\bproject\s*[A-Z]\b", name)


def test_zh_name_accepts_technical_session_and_keeps_english_names():
    """zh 语义名按字段语言校验，不因准确技术名词 Session 整条拒绝；英文名继续接受。"""
    for text in ("Session 整理与归档", "sessions 整理与归档", "模型 SESSION 名字"):
        assert semantics._name_ok(text), text
        assert semantics._name_ok(text, "zh"), text
    assert semantics._name_ok("Session cleanup and release", "en")
    assert semantics._name_ok("Sessions audit and review", "en")
    out = semantics.build(
        _sem_census(),
        call=_fake_json({"projects": [{"id": "p1", "name": "Session 整理与归档"},
                                       {"id": "p2", "name": "官网改版与手机端适配"}]}),
    )
    names = [row["name"] for row in out["projects"]]
    assert names[0] == "Session 整理与归档"
    assert names[1] == "官网改版与手机端适配"
    en_census = _sem_census()
    en_census["language"] = "en"
    out = semantics.build(
        en_census,
        call=_fake_json({"projects": [{"id": "p1", "name": "Session cleanup and release"},
                                       {"id": "p2", "name": "Website refresh and mobile layout"}]}),
    )
    assert out["projects"][0]["name"] == "Session cleanup and release"


if __name__ == "__main__":  # pragma: no cover - 手动跑
    raise SystemExit(pytest.main([__file__, "-q"]))
