# 衍生文档的写作规范（P1 收口）：用户说「把这份年终总结导出一份 Word」「写个摘要版」时，聊天层不是导出
# 产物本身，而是**照着产物内容另写一份**文档；模型自己组织语言时会冒出黑名单里的旧叫法（`会话` 这类），
# 于是 grep 干净的产品在衍生文档里失守。根因是写作规范只活在模板与叙事提示词里，聊天层拿不到。
#
# 本文件守四件事（只加字段、不改既有键）：
#   ① `rpc._payload(...)` 的返回体带 `writing_rules.derived_documents`：
#      forbidden_words 含「会话」与全部既有禁用词，prefer 里「会话」->「对话」，note 提到导出/衍生且自己 0 禁用词；
#   ② 产品侧这份词表与 `ops/ci/check_annual_words.py: BANNED_WORDS` **集合对齐**：
#      「文案类」词显式列在下面（COPY_CLASS），两边谁多一个、少一个都在这里点名，不许悄悄漂移；
#   ③ 工具卡描述补了「导出 / 摘要」那条口径（沿用「对话」），且整张卡 0 禁用词；
#   ④ `latest` 的空态与有产物两个分支都带 `writing_rules`（用户多是看完上次那份才要导出）。
from __future__ import annotations

import re
import runpy
from pathlib import Path
from types import SimpleNamespace

import pam.annual_report.rpc as rpc
from pam.tools.annual_report import annual_report_tool

# 「文案类」禁用词：会被模型写进衍生文档的那一批（CONTRACT §0 第 4 条 + v4.2 §3.2 的卡片名）。
# 显式抄在这里是有意的——它是**独立的一份期望**，两边任何一侧改动都会让下面那条对齐断言变红。
COPY_CLASS: tuple[str, ...] = (
    "AI 分身",
    "数字分身",
    "热敏小票",
    "跨平台武器库",
    "武器库",
    "邮票",
    "指挥句式",
    "含估算来源",
    "含代理价",
    "置信度",
    "硅谷 VC",
    "VC 尽调",
    "深夜咨询师",
    "确诊病历体",
    "Bonjour",
    "损友锐评",
    "离谱夸夸榜",
    "人物侧写",
    "年度确诊单",
    "会话",
)

# 产品侧必须登记的替换建议：拦下来的词 -> 能写进文案的说法（顺序即推荐顺序）。
MUST_PREFER = {"会话": ("对话",)}

CENSUS = {
    "schema": "pam.annual_report.census/1",
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2_450_000_000},
    "cost": {"usd": 1234.5, "currency": "USD"},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "agents": [{"id": "claude", "name": "Claude", "sessions": 300}],
    "projects": {"count": 7, "top": [{"name": "Familiar 开源发版", "sessions": 120}]},
    "activity": {"first_day": "2026-01-04", "last_day": "2026-12-14", "days_active": 210},
}
NARRATIVE = {"engine": "llm", "headline": "这一年你把工具当成了同事", "subtag": "+ 凌晨四点调间距"}
ANGLES = {"angle": "diagnosis", "angle_title": "诊断的那一版", "verdict_title": "把工具当同事",
          "insights": [{"text": "凌晨四点还在调间距"}], "golden_quote": "写完这一版，天才刚亮"}
THEMES = {"themes": [{"title": "Familiar 发版与开源"}], "prompts": [{"text": "先读 CLAUDE.md 再动代码"}]}


def payload(**over) -> dict:
    """直接调 `_payload`（不走扫盘 / 渲染）：本文件只验返回体里的写作规范。"""
    kw = dict(art={"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1"},
              census=CENSUS, narrative=NARRATIVE, angles=ANGLES, themes=THEMES,
              labels=[{"id": "grinder", "label": "真·肝帝"}],
              audit={"checked": 7, "leaks": 0}, llm="live",
              timings={"semantics_ms": 10, "themes_ms": 20, "angles_ms": 30},
              title="2026 年终总结", generated_at="2026-12-16T12:30:00+08:00", lang="zh")
    kw.update(over)
    return rpc._payload(**kw)


# ───────────────────────── 禁用词比对工具（与 ops 门禁同一套口径） ─────────────────────────
def _ci_script() -> Path:
    """找到 ops/ci/check_annual_words.py：本机是 <repo>/ops/ci/…，daheng 门禁把它同步到 <root>/core/ops/ci/…，
    所以从测试文件往上逐层试「<parent>/ops/ci/…」。找不到就 fail——对齐断言不许静默跳过。"""
    here = Path(__file__).resolve()
    tried: list[str] = []
    for parent in here.parents[:5]:
        cand = parent / "ops" / "ci" / "check_annual_words.py"
        tried.append(str(cand))
        if cand.is_file():
            return cand
    raise AssertionError("找不到 ops/ci/check_annual_words.py，禁用词对齐断言没法做：" + " / ".join(tried))


def ci_banned_words() -> frozenset[str]:
    """读 CI 脚本里的 BANNED_WORDS 常量（runpy 跑一遍，`if __name__ == "__main__"` 那段不会执行）。"""
    mod = runpy.run_path(str(_ci_script()), run_name="annual_words_ci")
    words = mod.get("BANNED_WORDS")
    assert words, "CI 脚本里没读到 BANNED_WORDS：常量改名了，对齐断言会失效，两边一起改"
    return frozenset(words)


def _pattern(word: str) -> re.Pattern[str]:
    """与门禁同一个匹配口径：词内空格可有可无（`AI分身` / `AI 分身` 都算），英文不分大小写。"""
    return re.compile(r"\s*".join(re.escape(piece) for piece in word.split()), re.IGNORECASE)


def banned_hits(text: str) -> list[str]:
    """一段文案里命中的禁用词（按 CI 的 BANNED_WORDS 判，不按本文件自己那份，防止自证清白）。"""
    return sorted({w for w in ci_banned_words() if _pattern(w).search(text)})


def app_of(tmp_path) -> SimpleNamespace:
    """latest 只读落盘状态：给一个只有数据目录的 App 就够（不碰库、不碰工作区）。"""
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"))


# ───────────────────────── ① _payload：writing_rules.derived_documents ─────────────────────────
def test_payload_carries_derived_writing_rules():
    """返回体带 `writing_rules.derived_documents`：三个键（forbidden_words / prefer / note）一个不少。"""
    rules = payload()["writing_rules"]
    assert isinstance(rules, dict) and set(rules) == {"derived_documents"}
    doc = rules["derived_documents"]
    assert set(doc) == {"forbidden_words", "prefer", "note"}
    assert isinstance(doc["forbidden_words"], list) and isinstance(doc["prefer"], dict)
    assert all(isinstance(w, str) for w in doc["forbidden_words"])
    assert all(isinstance(v, list) and v for v in doc["prefer"].values())


def test_forbidden_words_cover_the_blacklist_and_the_old_session_word():
    """词表里有「会话」，且至少 5 个既有禁用词；两者都在 COPY_CLASS 里（不是自己编的词）。"""
    words = payload()["writing_rules"]["derived_documents"]["forbidden_words"]
    assert "会话" in words, "「会话」必须拦：这就是模型写衍生文档时最常复活的词"
    others = [w for w in words if w in COPY_CLASS and w != "会话"]
    assert len(others) >= 5, f"既有禁用词太少，衍生文档管不住：{others}"
    assert len(set(words)) == len(words), "词表里有重复项"
    assert [w for w in words if w not in COPY_CLASS] == [], "词表里混进了 COPY_CLASS 之外的词"


def test_prefer_gives_writable_replacements():
    """`prefer` 把「会话」映射到「对话」：模型拿到的是能直接写下去的说法，不再用英文 Session。"""
    prefer = payload()["writing_rules"]["derived_documents"]["prefer"]
    assert set(prefer) == set(MUST_PREFER), f"替换表覆盖面对不上：{sorted(prefer)}"
    for word, cands in MUST_PREFER.items():
        assert [c for c in cands if c not in prefer[word]] == [], f"{word} 的替换建议缺了：{prefer[word]}"
    assert list(prefer["会话"]) == ["对话"]
    assert "Session" not in prefer["会话"]


def test_note_is_human_and_clean():
    """note 是给人看的那句：提到导出 / 衍生，且自己 0 禁用词（规范自己踩雷就等于没立）。"""
    note = payload()["writing_rules"]["derived_documents"]["note"]
    assert "导出" in note or "衍生" in note, f"note 必须点名「导出 / 衍生文档」这个场景：{note}"
    assert "对话" in note, f"note 要给能写下去的说法：{note}"
    assert "Session" not in note, f"note 不能给英文替代：{note}"
    assert banned_hits(note) == [], f"note 自己踩了禁用词：{banned_hits(note)}"


def test_writing_rules_are_fresh_copies_per_call():
    """每次返回都是新容器：调用方（聊天层 / 端上）改自己的副本，不会污染下一条返回。"""
    first = payload()["writing_rules"]["derived_documents"]
    first["forbidden_words"].append("临时加的词")
    first["prefer"]["会话"].append("临时说法")
    again = payload()["writing_rules"]["derived_documents"]
    assert "临时加的词" not in again["forbidden_words"]
    assert again["prefer"]["会话"] == list(MUST_PREFER["会话"])


def test_payload_keeps_the_old_keys_meaning():
    """只加不改：老键取值与既有口径一致（写作规范是加出来的,没有挤掉任何既有键）。"""
    r = payload()
    assert (r["tokens_total"], r["sessions"], r["cost_usd"]) == (2_450_000_000, 420, 1234.5)
    assert (r["ok"], r["note"]) == (True, rpc.OK_NOTE)
    assert "census_digest" in r and "verify" in r and "projects" in r


# ───────────────────────── ② 与 ops 门禁的词表对齐 ─────────────────────────
def test_forbidden_words_align_with_the_ci_gate():
    """产品侧词表与 `ops/ci/check_annual_words.py: BANNED_WORDS` 对齐：
    —— 产品侧必须是门禁的子集（多出来的词门禁不认，等于自己加规则）；
    —— 必须包含全部「文案类」词（COPY_CLASS）；
    —— 门禁那边也不能多出产品侧没有的词（那类词会被门禁拦、但聊天层不知道）。
    差异项在这里显式点名，防止两边悄悄漂移。"""
    gate = ci_banned_words()
    product = set(rpc.DERIVED_FORBIDDEN_WORDS)

    extra = sorted(product - gate)
    missing = sorted(gate - product)
    assert product <= gate, f"产品侧多出门禁不认的词：{extra}"
    assert not missing, f"门禁有、产品侧没登记（会被拦但聊天层不知道）：{missing}"
    assert set(COPY_CLASS) <= product, f"文案类词缺了：{sorted(set(COPY_CLASS) - product)}"

    # 反过来盯门禁：COPY_CLASS 是独立抄的一份期望，门禁加词 / 删词都要在这里显式改一行
    assert set(COPY_CLASS) == gate, (
        "ops/ci/check_annual_words.py 的 BANNED_WORDS 变了："
        f"门禁多出 {sorted(gate - set(COPY_CLASS))}，门禁少了 {sorted(set(COPY_CLASS) - gate)}；"
        "请同步 rpc.DERIVED_FORBIDDEN_WORDS 与本文件的 COPY_CLASS（两边一起改）")


def test_payload_list_is_the_same_source_as_the_module_constant():
    """返回体里的词表就是模块常量（不是另抄一份）：改一处，generate / latest 一起变。"""
    assert payload()["writing_rules"]["derived_documents"]["forbidden_words"] == list(rpc.DERIVED_FORBIDDEN_WORDS)
    assert rpc.DERIVED_FORBIDDEN_WORDS == COPY_CLASS


# ───────────────────────── ③ 工具卡：导出 / 摘要那条口径 ─────────────────────────
def test_tool_description_covers_derived_documents_and_stays_clean():
    """工具描述补了「导出 Word / 写摘要」那条，并给出「对话」；整张卡 0 禁用词。
    同时 v5 的「核对看 census_digest」那句必须原样还在（这句是本轮之前就立好的口径）。"""
    tool = annual_report_tool()
    desc = tool.description
    assert "导出" in desc or "摘要" in desc, "工具描述必须点名「导出 Word / 写摘要」这个场景"
    assert "对话" in desc, "工具描述要给出能写下去的说法"
    assert "writing_rules" in desc, "描述要把模型指回返回体里那块词表"
    # v5 那句不动
    assert "census_digest" in desc and "verify" in desc and "展示名" in desc, "v5 的核对口径不许被顺掉"

    texts = {"description": desc, "summary": tool.summary,
             **{f"action.{k}": a.description for k, a in tool.actions.items()}}
    hits = {name: banned_hits(text) for name, text in texts.items()}
    assert {name: h for name, h in hits.items() if h} == {}, f"工具文案里有禁用词：{hits}"

    gen = tool.actions["generate"].description
    assert "writing_rules" in gen and ("导出" in gen or "摘要" in gen), "generate 动作说明也要带上这条"
    latest = tool.actions["latest"].description
    assert "writing_rules" in latest and ("导出" in latest or "摘要" in latest), "latest 动作说明也要带上这条"


# ───────────────────────── ④ latest：两个分支都带 ─────────────────────────
def test_latest_carries_writing_rules_in_both_branches(tmp_path):
    """空态与有产物两个分支都带同一块 `writing_rules`：用户常常是看完上次那份才说「导成 Word」。"""
    app = app_of(tmp_path)
    empty = rpc.latest(app)
    assert empty["empty"] is True
    assert empty["writing_rules"] == payload()["writing_rules"], "空态与 generate 必须是同一块口径"

    rpc.save_state(app, {"year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
                         "generated_at": "2026-12-16T12:30:00+08:00",
                         "artifact": {"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1"},
                         "census": CENSUS, "narrative": NARRATIVE, "angles": ANGLES, "themes": THEMES,
                         "labels": [{"id": "grinder", "label": "真·肝帝"}],
                         "meta": {"llm": "live", "semantics_ms": 10, "themes_ms": 20, "angles_ms": 30}})
    r = rpc.latest(app)
    assert (r["ok"], r["artifact_id"], r["empty"]) == (True, "art_1", False)
    doc = r["writing_rules"]["derived_documents"]
    assert "会话" in doc["forbidden_words"] and doc["prefer"]["会话"] == list(MUST_PREFER["会话"])
    assert banned_hits(doc["note"]) == []
