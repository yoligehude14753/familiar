# P1 收口：占位项目名（`Project` / `Project A` / `Unknown` / 未命名 / 纯数字）不许裸露到产物里。
# 这张票的现场：目录名真的叫 `project` 的用户，16 人画廊的卡片上会裸出 `Project`；`Project A/B/C` 这种
# v3.3 之前的匿名编号也可能回流。原因是判定被抄了两份——`themes.py` 自己有一份占位名过滤（主题侧挡住了），
# `census.py` 的 `projects.top` / `privacy.project_name()` 没有（卡片上照样裸出）。
#
# 现在的口径（本文件断言的就是这一版）：
#   - 判定唯一真相源：`privacy.is_placeholder_project` / `privacy.placeholder_project_name`：
#       命中集合 = `Project`（大小写 / 空白 / 尾随数字与单字母变体：`Project 2` / `Project A`）、
#       `Unknown` / `unknown` / `Unnamed` / `未命名` / `未命名项目`、纯数字 / 纯哈希 / 空串，
#       以及 misc / other / todo / tmp / demo 这类「等于没起名」的通用词（与主题侧共用一张表）；
#   - `census.projects.top`：命中即**整行剔除**（宁可少一行），组数记 `projects.unnamed` 对账；
#     `projects.count` **不含**没名字的目录（= top 的父集合大小）；
#   - 引用不到项目名的地方（`activity.busiest_day.project` / `activity.latest_night.project`）给一句人话
#     `privacy.PLACEHOLDER_PROJECT_NAME`（「几个没命名的目录」），绝不留裸占位名；
#   - `themes.py` 的标题闸调同一个函数（不再各写一份清单）。
# 纪律：只用 tmp_path 造盘（真建目录）、不读真实 $HOME、不联网、不调模型；本机不跑 pytest（远端门禁跑）。
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, privacy, themes
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
USER = "yolige"  # 假用户名：PAM_AGENT_HOME 的末级目录名（家目录判据要用它）

# 七个占位目录（票面点名的每一个变体都真在盘上造一遍）。`123456` 是纯数字：
# 它在更早的「项目噪声口径」里就被挡掉了（一条 Session 都不进 by_project），所以不计入 unnamed——
# 但它在任何可见字段里都不许出现，本文件对它单独的断言在 test_pure_digit_dir_never_surfaces。
PLACEHOLDER_DIRS = (
    "work/project",
    "loose/Project",
    "work/project 2",
    "loose/Project A",
    "work/unknown",
    "work/未命名",
    "work/123456",
)
# 纯数字 / 纯哈希目录名走的是噪声口径（census._hash_like），不进 by_project、不进 unnamed
NOISE_NAMED = frozenset({"work/123456"})
REAL_DIRS = ("work/familiar147-wt-annual-report", "work/薪酬复核")
REAL_NAMES = ("Familiar147 Wt Annual Report", "薪酬复核")

# 手算账（改夹具必须同步改这里）：
#   真项目：两个各 3 场 × 300 token = 900 / 900
#   占位名：`loose/Project` 3 场 × 500 token（当天最大 → 抢走 busiest_day，用来验 P3 兜底话术）
#           其余 5 个各 3 场 × 10 token；`work/123456` 1 场 × 1 token（噪声口径挡掉）
REAL_TOKENS = 3 * 300
PLACEHOLDER_HOT_TOKENS = 3 * 500
PLACEHOLDER_COLD_TOKENS = 3 * 10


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
    """claude 形状的四维 usage（只填 input / output，够分项目计 token 了）。"""
    return {"input_tokens": inp, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            "output_tokens": out}


def _write_session(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    """写一个 claude 会话文件：<home>/.claude/projects/<slug>/<session>.jsonl。"""
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _open_tmp_as_project_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """摘掉「覆盖本次 tmp_path 的那条临时目录前缀」：pytest 的 tmp_path 落在 /tmp 或 /private/var/folders 下，
    正好命中「临时目录不算项目」，而本夹具必须在盘上真造目录。其余前缀原样保留（判据本身不改）。"""
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)


def _scan(home: Path) -> dict:
    """统一入口：固定年 / 时区 / 单进程（测试只求确定，不求快）。"""
    return census.scan(home=home, year=YEAR, tz=TZ, workers=1, cache=False)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """盘面：2 个起过名字的真项目 + 7 个占位名目录（票面点名的每个变体）。

    占位名分散在 `work/` 与 `loose/` 两个父目录下：macOS 的盘默认大小写不敏感，`project` 与 `Project`
    放同一个父目录会撞成同一个目录，夹具就测不到「大写的 Project」那一条了。
    """
    root = tmp_path / USER  # 末级目录名就是用户名，等价真实机器上的 /Users/<用户名>
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    # Familiar 自己的数据目录指进 tmp：`parsers.iter_files` 会无条件把本机 pam.db 挂进每次扫描
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    _open_tmp_as_project_tree(monkeypatch, tmp_path)

    plan: list[tuple[str, str, str, int, str]] = []
    day = 2
    for index, rel in enumerate(REAL_DIRS):
        folder = root.joinpath(*rel.split("/"))
        folder.mkdir(parents=True, exist_ok=True)
        register_project(folder, REAL_NAMES[index], project_id=f"prj_naming_{index:04d}")
        for _ in range(3):
            plan.append((rel, f"2026-09-{day:02d}", "把这一版的口径再核一遍", 300, "real"))
            day += 1
    for rel in PLACEHOLDER_DIRS:
        (root.joinpath(*rel.split("/"))).mkdir(parents=True, exist_ok=True)
        if rel in NOISE_NAMED:  # 纯数字目录名：1 场 1 token，噪声口径挡掉，连 by_project 都进不去
            plan.append((rel, f"2026-09-{day:02d}", "临时目录里翻了一下", 1, "noise"))
            day += 1
            continue
        for _ in range(3):
            hot = rel == "loose/Project"
            plan.append((rel, f"2026-09-{day:02d}", "随便起个目录先放着",
                         PLACEHOLDER_HOT_TOKENS // 3 if hot else PLACEHOLDER_COLD_TOKENS // 3, "placeholder"))
            day += 1

    for index, (rel, day_iso, text, tokens, _kind) in enumerate(plan):
        cwd = str(root.joinpath(*rel.split("/")))
        slug = f"s{index:02d}"
        _write_session(root, slug, slug, [
            _claude_row("assistant", f"{day_iso}T10:00:00", session=slug, cwd=cwd, usage=_usage(inp=tokens)),
            _claude_row("user", f"{day_iso}T10:00:10", session=slug, cwd=cwd, text=text),
        ])
    return root


# ---------------------------------------------------------------- 0. 判据本体


def test_placeholder_predicate_covers_every_variant() -> None:
    """判定本体的命中集合：Project 的各种变体 / Project A / Unknown / 未命名 / 纯数字 / 纯哈希 / 空串。"""
    hits = ("Project", "project", "  PROJECT  ", "project 2", "Project 2", "Project A", "Project C",
            "project-c", "Unknown", "unknown", "Unnamed", "unnamed", "未命名", "未命名项目", "项目", "项目 2",
            "123456", "2026", "9f3a1c2d", "", "   ", None, "misc", "todo")
    for name in hits:
        assert privacy.is_placeholder_project(name), f"{name!r} 应该是占位名"
        # 兜底展示名必须是人话，且绝不能把占位词带回去
        shown = privacy.placeholder_project_name(name)
        assert shown == privacy.PLACEHOLDER_PROJECT_NAME
        assert "Project" not in shown and "Unknown" not in shown


def test_real_project_names_are_not_placeholders() -> None:
    """真名字一个都不许误伤：产品名里的 Familiar147 / 中文项目名 / 含 Project 的真词。"""
    for name in ("Familiar147 Wt Annual Report", "薪酬复核", "Pm Deliverable Assets", "Annual Report",
                 "Projectile", "myproject", "stats-review", "Audit 20261215", "OAuth 2"):
        assert not privacy.is_placeholder_project(name), f"{name!r} 是真名字，不该被当成占位名"
        assert privacy.placeholder_project_name(name) == name.strip()


# ---------------------------------------------------------------- 1. 判据只有一份（防止再分叉）


def test_themes_and_census_share_one_predicate() -> None:
    """③ `themes.py` 与 `census.py` 用的是**同一个函数**：import 层面同一对象，且 themes 不再留本地清单。

    抄两份是这张票的成因：主题侧挡住了、卡片上照样裸出 `Project`。所以这里直接断言对象同一性，
    而不是「两边行为看起来一样」。
    """
    assert themes.privacy is privacy and census.privacy is privacy
    assert themes.privacy.is_placeholder_project is privacy.is_placeholder_project
    assert themes.privacy.PLACEHOLDER_PROJECT_NAME == privacy.PLACEHOLDER_PROJECT_NAME
    # 本地那份等价清单已经删掉（留着就迟早会被拿去当第二真相）
    assert not hasattr(themes, "_GENERIC_TITLE")
    # 同一判据真的在两道闸上都生效：占位名 → themes 的标题闸 False
    for name in ("Project", "Project A", "Unknown", "未命名", "20261216"):
        assert privacy.is_placeholder_project(name)
        assert themes._title_ok(name) is False
    for name in ("Annual Report", "薪酬复核年报"):
        assert not privacy.is_placeholder_project(name)
        assert themes._title_ok(name) is True


# ---------------------------------------------------------------- 2. projects.top 一行都不出现


def test_placeholder_dirs_never_reach_projects_top(home: Path) -> None:
    """未登记的目录（哪怕叫 Project / Project A）没有项目身份，projects.top 只列显式项目。"""
    data = _scan(home)
    projects = data["projects"]
    names = [row["name"] for row in projects["top"]]
    assert names, "真项目应该还在榜上"
    for name in names:
        assert not privacy.is_placeholder_project(name), f"占位名上榜了：{name!r}"
    # 也不许借「子目录名 / basename」的形态回流
    blob = json.dumps(data, ensure_ascii=False)
    assert "Project" not in blob, "产物里出现了裸的 Project（卡片上就是这么裸出去的）"
    for rel in PLACEHOLDER_DIRS:
        base = rel.rsplit("/", 1)[-1]
        assert not any(base.lower() in name.lower() for name in names), f"{rel} 不该上榜"
    # top 的父集合：count 只数有名字的项目
    assert projects["count"] == len(names) == len(REAL_DIRS)


def test_unnamed_counter_matches_removed_rows(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`projects.unnamed` 是未归到显式项目的工作区组数（7 个目录）；它们都不是项目、也不计 passersby。"""
    data = _scan(home)
    projects = data["projects"]
    assert projects["unnamed"] == len(PLACEHOLDER_DIRS) == 7
    assert projects["passersby"] == 0
    assert projects["count"] == len(REAL_DIRS)
    assert projects["excluded"] == 6 * 3 + 1
    # 改展示词判定也不再影响身份：普通/占位 cwd 仍不是项目，只有显式登记才算。
    monkeypatch.setattr(privacy, "is_placeholder_project", lambda _name: False)
    again = _scan(home)["projects"]
    assert again["unnamed"] == projects["unnamed"] and again["count"] == projects["count"]


def test_explicit_registration_keeps_placeholder_like_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """显式登记的项目名保真：名字叫 `Project A` 也是权威身份，不按占位词 / 次数 / token 剔除。"""
    root = tmp_path / USER
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    project = root / "work" / "explicit-project-a"
    register_project(project, "Project A", project_id="prj_naming_explicit_a")
    _write_session(root, "explicit", "explicit", [
        _claude_row("assistant", "2026-09-02T10:00:00", session="explicit", cwd=str(project), usage=_usage(inp=1)),
        _claude_row("user", "2026-09-02T10:00:10", session="explicit", cwd=str(project), text="把这件事记下来"),
    ])
    projects = _scan(root)["projects"]
    assert projects["count"] == 1
    assert [row["name"] for row in projects["top"]] == ["Project A"]
    assert projects["top"][0]["sessions"] == 1 and projects["top"][0]["tokens"] == 1


def test_pure_digit_dir_never_surfaces(home: Path) -> None:
    """`123456` 这种纯数字目录名：更早的噪声口径就挡掉了（不计项目），产物里一个字符都不留。"""
    data = _scan(home)
    blob = json.dumps(data, ensure_ascii=False)
    assert "123456" not in blob
    assert data["projects"]["excluded"] >= 1  # 它那条 Session 记在 excluded 里对账


# ---------------------------------------------------------------- 3. 真项目照旧、名字体面


def test_real_projects_keep_their_place_and_decent_names(home: Path) -> None:
    """② 正常目录照旧上 top、名字体面（人话化后的展示名，不是 slug）。"""
    projects = _scan(home)["projects"]
    rows = projects["top"]
    assert [row["name"] for row in rows] == list(REAL_NAMES)
    assert [row["sessions"] for row in rows] == [3, 3]
    assert [row["tokens"] for row in rows] == [REAL_TOKENS, REAL_TOKENS]
    # 名字体面：没有分隔符 / 没有裸占位词 / 不是 slug 原样
    for row in rows:
        assert "_" not in row["name"] and "-" not in row["name"]
        assert any(ch.isalpha() for ch in row["name"])


# ---------------------------------------------------------------- 4. 引用不到项目名 → 一句人话


def test_busiest_day_falls_back_to_a_human_sentence(home: Path) -> None:
    """最忙日的目录未登记项目时，项目位给统一零散聚合文案，不许把 cwd 名称当项目。"""
    data = _scan(home)
    busiest = data["activity"]["busiest_day"]
    assert busiest is not None
    assert busiest["project"] == census.UNNAMED_PROJECT_LABEL
    assert busiest["project_unnamed"] is True
    night = data["activity"].get("latest_night")
    if night:  # 夹具里没有凌晨会话就不设这条断言
        assert night["project"] != "Project"
