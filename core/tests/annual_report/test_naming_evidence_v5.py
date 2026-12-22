# v5 收口的两个真问题各一组用例：
#   G1「命名幻觉」：`themes._project_rows` 的第二轮合并曾只按「Session 数恰好相同且唯一」就把 census 行的
#      名字换成 semantic 行的名字 —— 12 场会被挂到一个根本不是它们目录的名字下。现在的口径：第二轮只允许在
#      **名字有词级交集**（`_shares_name`：线索词有交集，或末级目录名出现在 semantic 的 name / cwd 里）时改名；
#      没有交集就连它一起丢，不拿它的计数新建一行（数相同是巧合，不是同一目录的证据）。
#   G2「轻度单工具用户裸奔」：全年只在一个通用目录（字面叫 `project`）里干活的人，项目侧被命名闸整条剔掉后
#     链路上三处一起失声。现在的口径：
#        ① census 补**一行聚合**（`unnamed: true`，自然说法，绝不回占位名），`count` 仍只数具名项目；
#        ② semantics 的 `_has_evidence` 把「`prompt_pool` 有 ≥2 条真人原话」也算证据，项目列表允许为空，
#           模型被问过就记 `engine = llm`；
#        ③ themes 在项目一个都不剩时用原话的动作词产出 2 条主题，0 编项目名；原话也不够才 `offline`。
# 纪律：G1/G2 的语义侧全部用内存里的假 census + 假 caller；只有「真盘面」那条用 tmp_path 造盘（真建目录与
# `.git`），不读真实 $HOME、不联网、不调模型。本机不跑 pytest（远端门禁跑）。
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, privacy, semantics, themes
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
USER = "yolige"  # 假用户名：PAM_AGENT_HOME 的末级目录名（家目录判据要用它）

# 6 条真人原话里挑 2 条干净、有明显动作词的（G2 的语义侧只用这两条）
HUMAN_1 = "先跑一遍完整的单测再谈发版"
HUMAN_2 = "把渲染那块的样式再收紧一点"

# 占位词：任何一句**展示文本**里都不许出现（G2 的聚合行更不许把占位名放回来）。
# 只查展示文本，不查整份 JSON：`projects` 是数据块名，整串扫会把键名当成命中。
PLACEHOLDER_WORDS = ("Project", "project", "unknown", "Unknown", "未命名")


def _assert_human(text: str) -> None:
    """一句展示文本不许带占位词（`Project` / `unknown` / 未命名…），也不许被判成占位名。"""
    body = str(text or "")
    for word in PLACEHOLDER_WORDS:
        assert word not in body, f"展示文本里出现了占位词 {word!r}：{body!r}"
    assert not privacy.is_placeholder_project(body), f"展示文本被判成占位名：{body!r}"


# ---------------------------------------------------------------- 夹具：内存里的假 census


def _alpha_census() -> dict:
    """G1 的盘面：census 只有一行 12 场（目录 `alpha`），语料足够支撑一条主题。"""
    return {
        "schema": "pam.annual_report.census.v3", "year": YEAR,
        "sessions": {"human": 12, "spawned": 0, "total": 24, "with_usage": 12, "estimated": 0},
        "projects": {"count": 1, "excluded": 0, "passersby": 0, "unnamed": 0, "top": [
            {"name": "alpha", "sessions": 12, "tokens": 900, "quotes": [HUMAN_1, HUMAN_2]},
        ]},
        "prompt_pool": [HUMAN_1, HUMAN_2],
    }


def _unnamed_only_census(pool: list[str] | None = None) -> dict:
    """G2 的盘面：具名项目一行都没有（`projects.top` 空、`count` 0），只有他的话还留着。"""
    return {
        "schema": "pam.annual_report.census.v3", "year": YEAR,
        "sessions": {"human": 40, "spawned": 0, "total": 40, "with_usage": 40, "estimated": 0},
        "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 1, "top": []},
        "prompt_pool": [HUMAN_1, HUMAN_2] if pool is None else list(pool),
    }


def _fake_reply(payload: dict, sink: list[str] | None = None):
    """可预测的假模型：记下 prompt，回固定 JSON（`semantics` 两种 call 写法都吃）。"""
    text = json.dumps(payload, ensure_ascii=False)

    def call(prompt: str, **_kw) -> str:
        if sink is not None:
            sink.append(prompt)
        return text

    return call


def _titles(census_data: dict, semantic: dict | None = None) -> list[str]:
    """走对外路径拿主题标题（`call=None`：确定性兜底那一档）。"""
    return [row["title"] for row in themes.build(census_data, semantic=semantic)["themes"]]


# ---------------------------------------------------------------- G1：不许按数字安名字


def test_same_count_but_alien_name_never_renames_the_row():
    """census 一行 12 场（目录 `alpha`）+ semantic 另给一行 12 场、名字来自 `beta` → 不许出现 `beta` 顶着 12 场。"""
    semantic = {"projects": [{"cwd": "", "name": "beta", "sessions": 12}]}
    out = themes.build(_alpha_census(), semantic=semantic)
    titles = [row["title"] for row in out["themes"]]
    assert [title.lower() for title in titles] == ["alpha"], f"12 场只能挂在 alpha 名下，实际 {titles}"
    blob = json.dumps(out, ensure_ascii=False)
    assert "beta" not in blob.lower(), f"`beta` 顶着 12 场回流了：{blob[:200]}"
    assert [row["share"] for row in out["themes"]] == [round(12 / 24, 4)]
    # 素材行也只有一条：不许拿 semantic 的计数新建一行
    rows = themes._project_rows(_alpha_census(), semantic)
    assert [(row["title"].lower(), row["sessions"]) for row in rows] == [("alpha", 12)]


def test_same_count_and_same_directory_still_allows_the_rename():
    """semantic 名字是 `Alpha`（同目录改名）→ 允许覆盖：词级交集正是 G1 要收窄的那道闸的放行条件。"""
    semantic = {"projects": [{"cwd": "", "name": "Alpha", "sessions": 12}]}
    rows = themes._project_rows(_alpha_census(), semantic)
    assert [(row["title"], row["sessions"]) for row in rows] == [("Alpha", 12)]
    assert _titles(_alpha_census(), semantic) == ["Alpha"]


def test_name_overlap_predicate_is_word_level_not_numeric():
    """`_shares_name` 本体：线索词交集 / 末级目录名出现在对面名字里 放行；只数相同、名字无关一律不放行。"""
    row = {"title": "Alpha", "sessions": 12, "names": ["alpha"]}
    assert themes._shares_name(row, {"name": "Alpha", "sessions": 12}) is True
    assert themes._shares_name(row, {"name": "alpha 的报表", "sessions": 12}) is True
    assert themes._shares_name(row, {"name": "beta", "cwd": "", "sessions": 12}) is False
    # 中文目录名整段出现在人话名里：`薪酬复核` ⊂ `薪酬复核与报表`
    cn = {"title": "薪酬复核", "sessions": 9, "names": ["薪酬复核"]}
    assert themes._shares_name(cn, {"name": "薪酬复核与报表", "sessions": 9}) is True
    assert themes._shares_name(cn, {"name": "官网改版", "sessions": 9}) is False


def test_semantics_merge_rows_also_ignores_bare_numbers():
    """`semantics._merge_rows` 的同目录归并同样只看路径与词段：数一样但不同目录的两行不许被并成一条。"""
    same_count = [
        {"cwd": "/w/alpha", "name": "alpha", "sessions": 12},
        {"cwd": "/w/beta", "name": "beta", "sessions": 12},
    ]
    merged = semantics._merge_rows(same_count)
    assert [(row["token"], row["sessions"]) for row in merged] == [("alpha", 12), ("beta", 12)]
    # 真·同一仓库的多级子目录照旧归并（判据是路径父子关系，不是计数）
    family = semantics._merge_rows([
        {"cwd": "/w/alpha", "name": "alpha", "sessions": 7},
        {"cwd": "/w/alpha/core", "name": "core", "sessions": 5},
    ])
    assert len(family) == 1 and family[0]["sessions"] == 12


# ---------------------------------------------------------------- G2①：census 补一行聚合


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6") -> dict:
    """一行 claude jsonl：`local_iso` 是本地时间（不带时区），落盘前换成 Z 结尾的 UTC 串。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    utc_iso = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    row = {"type": kind, "timestamp": utc_iso, "cwd": cwd, "sessionId": session, "entrypoint": "cli",
           "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "好"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text or "继续做这个"
    row["message"] = message
    return row


def _usage(inp: int = 0, out: int = 0) -> dict:
    """claude 形状的四维 usage（只填 input / output，够 census 分项目计 token 了）。"""
    return {"input_tokens": inp, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            "output_tokens": out}


def _open_tmp_as_project_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """摘掉「覆盖本次 tmp_path 的那条临时目录前缀」：夹具必须在盘上真造目录。其余前缀原样保留。"""
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)


def _scan_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dirs: dict[str, int],
               *, registered: dict[str, str] | None = None) -> tuple[Path, dict]:
    """造盘并扫描：`dirs` = {相对目录: 场数}；`registered` 给显式项目正例登记。"""
    root = tmp_path / USER
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    day = 2
    for rel, count in dirs.items():
        (root.joinpath(*rel.split("/"))).mkdir(parents=True, exist_ok=True)
        folder = root.joinpath(*rel.split("/"))
        if registered and rel in registered:
            register_project(folder, registered[rel])
        cwd = str(folder)
        for index in range(count):
            slug = f"s{day:02d}"
            path = root / ".claude" / "projects" / slug / f"{slug}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            text = HUMAN_1 if index % 2 == 0 else HUMAN_2
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in (
                _claude_row("assistant", f"2026-09-{day:02d}T10:00:00", session=slug, cwd=cwd,
                            usage=_usage(inp=300)),
                _claude_row("user", f"2026-09-{day:02d}T10:00:10", session=slug, cwd=cwd, text=text),
            )) + "\n", encoding="utf-8")
            day += 1
    data = census.scan(home=root, year=YEAR, tz=TZ, workers=1, cache=False)
    return root, data


def test_single_generic_dir_gets_one_rollup_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """全年只有一个字面叫 `project` 的目录 → top 补一行聚合（unnamed: true），`count` 仍是 0。"""
    _root, data = _scan_home(tmp_path, monkeypatch, {"work/project": 3})
    projects = data["projects"]
    assert projects["unnamed"] == 1        # 组数口径不变
    assert projects["count"] == 0          # 城建口径只数具名项目：聚合行不污染它
    assert len(projects["top"]) == 1, projects["top"]
    row = projects["top"][0]
    assert row["unnamed"] is True
    assert row["sessions"] == 3 and row["tokens"] == 3 * 300
    assert row["agents"] and row["agents"][0] == "claude"   # 占多数的前 2 个 Agent id
    assert row["name"] in {"这一年的随手记录"} or row["name"].endswith("里的日常")
    assert row["quotes"]                       # 他自己的原话跟着这一行走（下游素材）
    _assert_human(row["name"])
    for text in row["quotes"]:
        _assert_human(text)
    assert "未命名目录" not in json.dumps(data, ensure_ascii=False)


def test_named_project_present_means_no_rollup_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """只要还有一个显式项目，就不补聚合行（未注册目录只记进 unnamed，不算项目）。"""
    _root, data = _scan_home(tmp_path, monkeypatch, {"work/薪酬复核": 3, "loose/project": 3},
                             registered={"work/薪酬复核": "薪酬复核"})
    projects = data["projects"]
    assert projects["count"] == 1 and projects["unnamed"] == 1
    assert [row["name"] for row in projects["top"]] == ["薪酬复核"]
    assert all(not row.get("unnamed") for row in projects["top"])


# ---------------------------------------------------------------- G2②③：不许一起掉 offline


def test_quotes_are_evidence_for_semantics_with_empty_projects():
    """`projects=[]` + 2 条真人原话 → semantics 记 `llm`（项目列表允许为空），不再整份掉 offline。"""
    asked: list[str] = []
    out = semantics.build(_unnamed_only_census(), call=_fake_reply({"projects": []}, asked))
    assert asked, "有原话就该问模型（主题命名交给它）"
    assert out["projects"] == []
    assert out["engine"] == "llm"
    assert HUMAN_2 in asked[0]           # 原话真的进了素材，不是空手问模型


def test_quotes_only_census_still_yields_two_themes():
    """`projects=[]` + 2 条真人原话 → themes 非空（2 条），标题只由动作词拼出来、0 编造项目名。"""
    out = themes.build(_unnamed_only_census())
    assert out["themes"], "有原话就不该一条主题都没有"
    assert len(out["themes"]) == 2
    for row in out["themes"]:
        _assert_human(row["title"])       # 0 编造项目名：标题只由动作词拼出来
        assert not privacy.is_placeholder_project(row["title"])
        assert themes._title_ok(row["title"])
        assert themes._summary_ok(row["summary"])
        assert not any(ch.isdigit() for ch in row["title"] + row["summary"])
    assert sum(row["share"] for row in out["themes"]) <= 1


def test_no_quotes_no_themes_stays_offline():
    """`projects=[]` + 一条原话都没有 → 仍然 offline、主题为空（保持「一个字都不编」）。"""
    empty = _unnamed_only_census(pool=[])

    def must_not_call(_prompt: str, **_kw) -> str:
        raise AssertionError("一处原话都没有时不该问模型")

    out = themes.build(empty)
    assert out == {"themes": [], "prompts": [], "engine": "offline"}
    sem = semantics.build(empty, call=must_not_call)
    assert sem == {"projects": [], "busiest_day": None, "latest_night": None, "engine": "offline"}


def test_rollup_row_carries_the_whole_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """真盘面串起来：census → semantics → themes 三步都不掉链子，产物里 0 占位词。"""
    _root, data = _scan_home(tmp_path, monkeypatch, {"work/project": 4})
    sem = semantics.build(data, call=_fake_reply({"projects": []}))
    theme_out = themes.build(data, semantic=sem)
    assert theme_out["themes"], "聚合行必须让主题长得出话"
    titles = [row["title"] for row in theme_out["themes"]]
    assert titles and all(themes._title_ok(title) for title in titles)
    for row in theme_out["themes"]:
        _assert_human(row["title"])
        _assert_human(row["summary"])
    _assert_human(data["projects"]["top"][0]["name"])
    blob = json.dumps([data, sem, theme_out], ensure_ascii=False)
    assert "会话" not in blob and "未命名目录" not in blob
