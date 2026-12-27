# census 项目口径 + prompt_pool 垃圾过滤的单测（v4.2 迁移版）。
# v4.2 的新口径（本文件断言的就是这一版，CONTRACT-v4.2 §6.4 / 架构 4 L2）：
#   - 项目按 **git 根**归并：同一个仓库的 `core/` / `web/` / 任意子目录在会话记录里是不同 cwd，
#     往上找 `.git`（目录，或 worktree 的 `.git` **文件**）归到同一层，算 1 个项目（`census._git_root`）；
#   - 剔掉「只有 1–2 次」的过客目录：`MIN_PROJECT_SESSIONS = 3`，`projects.count` 只数留下来的，
#     剔掉的**组数**进 `projects.passersby`；被噪声判据整条剔掉的**会话条数**仍进 `projects.excluded`；
#   - `projects.top[].quotes` / `activity.busiest_day.quotes`：每个项目实采 6–10 条真实首句当语义素材
#     （只喂 `semantics`，`rpc` 落盘前剥掉，不进产物）；首句里不许留代码块 / URL / 绝对路径；
#   - 噪声判据本身不变：家目录本身 / 临时目录 / 隐藏目录 / 依赖与构建产物 / 纯数字与哈希 / 空 cwd / `/`；
#   - prompt_pool 只留人话：跨 Agent 注入前缀、shell 命令 / 代码块、路径行、纯英文 tool schema 行、
#     >120 字整段全丢。
# 纪律：只用 tmp_path 造盘（真建目录与 `.git`），不读真实 $HOME、不联网、不加依赖。
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, parsers, privacy
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
USER = "yolige"  # 假用户名：PAM_AGENT_HOME 的末级目录名，用来验「家目录本身」这条判据

# 跨 Agent 注入 + 派单模板字段：整条不许进 prompt_pool
INJECT_TEXT = ("Another Claude session sent a message:\n"
               "Message Type: task\n"
               "Sender: x3-themes\n"
               "帮我看看 themes 那边的过滤")
# shell 命令：整条不许进 prompt_pool
SHELL_TEXT = "curl -s https://api.example.com/v1/runs -o out.json"
# 真人短句：必须留在池里
HUMAN_TEXT = "把项目口径重新算一遍"
# >120 字的整段：不截断凑数，整条丢掉
LONG_TEXT = ("帮我把年度报告里项目那一块从头到尾重新想一遍，先看 census 的口径再看渲染的字段，"
             "把家目录、临时目录、依赖目录都剔掉，然后核对 top 的数量跟 count 对不对得上，"
             "最后把口径说明补到文档里，顺便确认一下凌晨原话有没有混进 prompt 池。")

# ---- 夹具的手算账（改动夹具必须同步改这里，三条断言全从这里来）
#   够次数的项目：alpha = 910+810+710 = 2430 ｜ beta = 610+510+410 = 1530
#   过客（次数不足 **且** token 占比 < PASSERBY_TOKEN_SHARE = 2%）：
#     gamma = 15+5 = 20（1 次）｜ delta = (8+2)+(8+2) = 20（2 次）
#   噪声会话（9 条）：各 1 token → 9
#   → 全盘 2430+1530+20+20+9 = 4009；gamma / delta 各占 0.50% < 2% → 真的算过客
ALPHA_TOKENS = 910 + 810 + 710
BETA_TOKENS = 610 + 510 + 410
GAMMA_TOKENS = 15 + 5
DELTA_TOKENS = (8 + 2) + (8 + 2)
PROJECT_SESSIONS_TOKENS = ALPHA_TOKENS + BETA_TOKENS + GAMMA_TOKENS + DELTA_TOKENS
NOISE_SESSIONS = 9
SESSIONS_TOTAL = 9 + NOISE_SESSIONS  # 9 条项目会话 + 9 条噪声会话 = 18
TOTAL_TOKENS = PROJECT_SESSIONS_TOKENS + NOISE_SESSIONS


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


def _write_session(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    """写一个 claude 会话文件：<home>/.claude/projects/<slug>/<session>.jsonl。"""
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _scan(home: Path) -> dict:
    """统一入口：固定年 / 时区 / 单进程（测试只求确定，不求快）。"""
    return census.scan(home=home, year=YEAR, tz=TZ, workers=1)


def _isolate_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """把 Familiar 自己的数据目录指进 tmp：`parsers.iter_files` 会无条件把本机 `pam.db` 挂进每次扫描，
    不隔离就会把宿主真库的几千条 Session 混进夹具（scan_cache 也一起隔离）。"""
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))


def _open_tmp_as_project_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """摘掉「覆盖本次 tmp_path 的那条临时目录前缀」，并返回一个**仍然算临时目录**的哨兵前缀。

    pytest 的 tmp_path 落在 /tmp（Linux）或 /private/var/folders（macOS）下，正好命中 census 的
    「临时目录不算项目」判据——而本夹具必须在盘上真造带 `.git` 的仓库，所以只把覆盖 tmp_path 的那一条
    摘掉，其余前缀原样保留；前缀判据本身在 test_noise_predicate_matches_each_rule 里对真实常量逐条断言。
    """
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    return kept[0]


def _repo(root: Path, rel: str, subdirs: tuple[str, ...] = (), *, worktree: bool = False) -> Path:
    """造一个**盘上真存在**的仓库：`<root>/<rel>` + `.git`（目录；`worktree=True` 时是 worktree 的 `.git` 文件）。

    `_git_root` 只认 `.git` 真在不在盘上（不猜目录名），所以夹具必须把标记落盘，不能只用字符串路径。
    """
    base = root.joinpath(*rel.split("/"))
    base.mkdir(parents=True, exist_ok=True)
    marker = base / ".git"
    if worktree:
        marker.write_text(f"gitdir: ../{base.parent.name}/.git/worktrees/{base.name}\n", encoding="utf-8")
    else:
        marker.mkdir(parents=True, exist_ok=True)
    for sub in subdirs:
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一片「真实感」盘面：2 个真仓库（子目录合并）+ 2 个过客 + 9 条噪声会话 = 18 条会话。

    目录结构（`root` = `<pytest tmp>/yolige`，等价真实机器上的 `/Users/<用户名>`）：
      root/work/alpha/.git        ← 目录形式的仓库标记
        root/work/alpha/cli  web  ← 同一仓库的两个子目录（会话 cwd 各一）
      root/work/beta/.git         ← **worktree**：`.git` 是文件，也算仓库
        root/work/beta/api        ← 同一仓库的一个子目录（来 2 次）
      root/work/gamma             ← 不是仓库，只来 1 次 → 过客
      root/work/delta/.git        ← 是仓库，但只来 2 次 → 过客
        root/work/delta/adapter
      root/.cache  root/work/web/.venv  root/work/web/node_modules/pkg  root/work/9f3a1c2d  ← 噪声目录

    手算期望值（全从这里来，不许在断言里现编）：
      alpha = root + cli + web   = 3 个 Session ≥ MIN_PROJECT_SESSIONS(3) → 留下，2430 token
      beta  = root + api + api   = 3 个 Session → 留下，1530 token
      gamma = 1 次 / 20 token = 0.50%、delta = 2 次 / 20 token = 0.50%，都低于 PASSERBY_TOKEN_SHARE(2%)
            → 过客：projects.passersby = 2（组数，不是会话数）
      → projects.count = 2；top = [Alpha 2430, Beta 1530]
      → projects.excluded = 9（家目录 2 + 隐藏 1 + .venv 1 + node_modules 1 + 哈希 1 + 临时 1 + 空 cwd 1 + `/` 1）
      → sessions.total = 18、tokens.total = 4000 + 9
      → busiest_day = 09-02（Alpha 的 a1 当天 910 token，其余日子都更小）
    """
    root = tmp_path / USER  # 末级目录名就是「用户名」，等价于真实机器上的 /Users/<用户名>
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    sentinel = _open_tmp_as_project_tree(monkeypatch, tmp_path)

    alpha = _repo(root, "work/alpha", ("cli", "web"))
    beta = _repo(root, "work/beta", ("api",), worktree=True)
    register_project(alpha, "Alpha", project_id="prj_projects_v33_alpha")
    register_project(beta, "Beta", project_id="prj_projects_v33_beta")
    gamma = root / "work" / "gamma"
    gamma.mkdir(parents=True, exist_ok=True)
    delta = _repo(root, "work/delta", ("adapter",))
    (root / ".cache").mkdir(parents=True, exist_ok=True)
    (root / "work" / "web" / ".venv").mkdir(parents=True, exist_ok=True)
    (root / "work" / "web" / "node_modules" / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "work" / "9f3a1c2d").mkdir(parents=True, exist_ok=True)

    # ---- 9 条项目会话：cwd 落在真仓库（或它的子目录）里，每个会话独占一个本地日
    for slug, cwd, day, inp, out, text in (
        ("s-a1", alpha, "09-02", 900, 10, HUMAN_TEXT),
        ("s-a2", alpha / "cli", "09-03", 800, 10, "先读 CLAUDE.md 再动代码"),
        ("s-a3", alpha / "web", "09-04", 700, 10, "这个报错是什么意思"),
        ("s-b1", beta, "09-05", 600, 10, INJECT_TEXT),
        ("s-b2", beta / "api", "09-06", 500, 10, SHELL_TEXT),
        ("s-b3", beta / "api", "09-07", 400, 10, "继续，别停"),
        ("s-g1", gamma, "09-08", 15, 5, LONG_TEXT),
        ("s-d1", delta, "09-09", 8, 2, "[Image: source: ]"),
        ("s-d2", delta / "adapter", "09-10", 8, 2, "把 adapter 的接口对一遍"),
    ):
        _write_session(root, slug, slug, [
            _claude_row("assistant", f"2026-{day}T10:00:00", session=slug, cwd=str(cwd),
                        usage=_usage(inp=inp, out=out)),
            _claude_row("user", f"2026-{day}T10:00:10", session=slug, cwd=str(cwd), text=text),
        ])

    # ---- 9 条噪声会话：一条判据一条会话，全部只 1 token（别把 busiest_day 抢走）
    noise_cwds = (
        (str(root), "s-home-path"),                                        # 家目录本身（按路径）
        (f"/Users/{USER}", "s-home-name"),                                 # 家目录本身（按用户名）
        (str(root / ".cache"), "s-cache"),                                 # 末级隐藏目录
        (str(root / "work" / "web" / ".venv"), "s-venv"),                  # 任意一层 .venv（依赖目录）
        (str(root / "work" / "web" / "node_modules" / "pkg"), "s-nm"),     # 依赖目录
        (str(root / "work" / "9f3a1c2d"), "s-hash"),                       # 纯哈希目录名
        (f"{sentinel}/ar-scratch", "s-tmp"),                               # 临时目录前缀
        ("", "s-nocwd"),                                                   # 空 cwd
        ("/", "s-root"),                                                   # 根目录
    )
    for index, (cwd, slug) in enumerate(noise_cwds):
        day = f"09-{11 + index:02d}"
        _write_session(root, slug, slug, [
            _claude_row("assistant", f"2026-{day}T10:00:00", session=slug, cwd=cwd, usage=_usage(inp=1)),
            _claude_row("user", f"2026-{day}T10:00:10", session=slug, cwd=cwd, text="家里的零散折腾"),
        ])
    return root


# ---------------------------------------------------------------- 1. git 根归并 + 过客过滤


def test_projects_merge_by_git_root(home: Path) -> None:
    """已注册项目的子目录合并为一个身份：count 数规范 project_id，不是 cwd 数。"""
    data = _scan(home)
    projects = data["projects"]
    alpha = str(home / "work" / "alpha")
    beta = str(home / "work" / "beta")
    assert projects["count"] == 2
    assert [row["name"] for row in projects["top"]] == [privacy.project_name(alpha), privacy.project_name(beta)]
    assert [row["name"] for row in projects["top"]] == ["Alpha", "Beta"]
    assert [row["sessions"] for row in projects["top"]] == [3, 3]
    assert [row["tokens"] for row in projects["top"]] == [ALPHA_TOKENS, BETA_TOKENS]
    # 归并的是 git 根：子目录名（cli / web / api）一个都不许单独成项目
    names = [row["name"] for row in projects["top"]]
    assert not set(names) & {"Cli", "Web", "Api", "Adapter"}
    # count 必须 = 留下的项目数（= top 的父集合大小）；过客不许混进 count
    assert projects["count"] == len(projects["top"])


def test_git_root_walks_up_to_marker(home: Path) -> None:
    """判据本体：往上找 `.git`（目录或 worktree 的 `.git` 文件）就是仓库根；不在仓库里就返回空串。

    这一步只测判据本身（不经过噪声口径），所以**真在盘上**造了 `.git`：字符串路径猜不出仓库归属。
    """
    dirs = census._home_dirs(home)
    alpha = home / "work" / "alpha"
    beta = home / "work" / "beta"
    # 子目录 → 仓库根；仓库根本身 → 自己
    assert census._git_root(str(alpha / "web"), dirs) == str(alpha)
    assert census._git_root(str(alpha), dirs) == str(alpha)
    # worktree 的 `.git` 是文件，也必须认
    assert (beta / ".git").is_file()
    assert census._git_root(str(beta / "api"), dirs) == str(beta)
    # 不在任何仓库里 → 空串（调用方按 cwd 自己算，绝不拿目录名瞎猜）
    assert census._git_root(str(home / "work" / "gamma"), dirs) == ""
    assert census._git_root("", dirs) == ""
    assert census._git_root("/", dirs) == ""


def test_passersby_drops_one_and_two_session_groups(home: Path) -> None:
    """未注册的 gamma / delta 无论次数与 token 多少都只是零散活动，不属于任何项目。"""
    projects = _scan(home)["projects"]
    assert census.MIN_PROJECT_SESSIONS == 3
    assert census.PASSERBY_TOKEN_SHARE == 0.02
    names = [row["name"] for row in projects["top"]]
    assert privacy.project_name(str(home / "work" / "gamma")) not in names
    assert privacy.project_name(str(home / "work" / "delta")) not in names
    assert projects["passersby"] == 0
    assert projects["count"] == 2
    assert projects["excluded"] == 12
    # unnamed 按工作区根归组（同 git 子目录合并）；它只做零散记录对账，与 excluded 会话条数分开计数。
    # 第三轮 R2-01：根目录 "/" 不再被归成空串，与空 cwd 是两个不同的工作区键。
    assert projects["unnamed"] == 11


def test_explicit_project_keeps_single_tiny_session_and_placeholder_like_name(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """显式项目不按次数 / token / 占位词筛除：1 场 1 token、名字叫 Project A 也保留；未注册的 cold 不算。"""
    root = tmp_path / "share"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    hot = _repo(root, "work/hot", ("svc",))
    cold = _repo(root, "work/cold")
    register_project(hot, "Project A", project_id="prj_projects_v33_tiny")
    for slug, cwd, day, tokens in (("h1", hot / "svc", "09-02", 1), ("c1", cold, "09-04", 5)):
        _write_session(root, slug, slug, [
            _claude_row("assistant", f"2026-{day}T10:00:00", session=slug, cwd=str(cwd),
                        usage=_usage(inp=tokens)),
            _claude_row("user", f"2026-{day}T10:00:10", session=slug, cwd=str(cwd), text="把这条链路再跑一遍"),
        ])
    projects = _scan(root)["projects"]
    assert projects["count"] == 1
    assert projects["passersby"] == 0
    assert projects["excluded"] == 1 and projects["unnamed"] == 1
    assert [row["name"] for row in projects["top"]] == ["Project A"]
    assert projects["top"][0]["sessions"] == 1 < census.MIN_PROJECT_SESSIONS
    assert projects["top"][0]["tokens"] == 1


# ---------------------------------------------------------------- 2. 噪声判据 / excluded


def test_projects_excluded_counts_noise_sessions(home: Path) -> None:
    """excluded 是未归到显式项目的零散会话条数（gamma/delta 3 + 未注册工作区 9 = 12），总量仍照常统计。"""
    data = _scan(home)
    projects = data["projects"]
    assert projects["excluded"] == 12
    assert projects["count"] == 2
    assert data["sessions"]["total"] == SESSIONS_TOTAL == 18
    # 家目录不许借 busiest_day / latest_night 的 project 字段回流（噪声目录不进项目归因）
    busiest = data["activity"]["busiest_day"]
    assert busiest is not None
    assert busiest["date"] == "2026-09-02"
    assert busiest["project"] == privacy.project_name(str(home / "work" / "alpha"))
    # v4.2 §6.4：最忙日的语义素材跟它当天的主力项目走
    assert busiest["quotes"] == projects["top"][0]["quotes"]


def test_home_dir_never_becomes_a_project(home: Path) -> None:
    """家目录本身（/Users/<用户名> 与扫描家目录两条路径）都不出现在 top 里，名字也化不成项目名。"""
    data = _scan(home)
    names = [row["name"] for row in data["projects"]["top"]]
    assert all(USER.lower() not in name.lower() for name in names)
    assert privacy.project_name(f"/Users/{USER}") not in names
    assert privacy.project_name(str(home)) not in names
    # 会话本身照常统计（只剔项目归属，不剔 Session / token）
    assert data["sessions"]["total"] == SESSIONS_TOTAL
    assert data["tokens"]["total"] == TOTAL_TOKENS


def test_noise_predicate_matches_each_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """判据逐条对齐：家目录 / 临时 / 隐藏 / 依赖与构建产物 / 纯数字与哈希 / 空 cwd / `/`，真项目必须留下。

    这条**直接用真实的 PROJECT_NOISE_PREFIXES**（不走夹具对 tmp_path 的那一步适配）：
    /tmp、/private/var、/var/folders 这些前缀规则必须逐条成立。
    """
    root = tmp_path / USER
    root.mkdir(parents=True)
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    dirs = census._home_dirs(root)
    names = census._home_names(root)
    assert USER in names  # PAM_AGENT_HOME 反推的用户名
    noise = [
        f"/Users/{USER}",                       # 家目录本身（按用户名）
        str(root),                              # 家目录本身（按路径）
        "/tmp/x",
        "/private/var/folders/zz/T",            # macOS 临时目录
        "/var/folders/ab/12/T",
        f"/Users/{USER}/.cache",                # 末级隐藏目录
        f"/Users/{USER}/work/.venv",            # 末级隐藏目录
        f"/Users/{USER}/work/.git",
        f"/Users/{USER}/work/web/node_modules/pkg",
        f"/Users/{USER}/work/core/__pycache__",
        f"/Users/{USER}/work/dist/bundle",
        f"/Users/{USER}/work/build/out",
        f"/Users/{USER}/work/9f3a1c2d",         # 纯哈希
        f"/Users/{USER}/work/2026",             # 纯数字
        "",
        "/",
    ]
    for cwd in noise:
        assert census._project_dir_noise(cwd, dirs, names), f"{cwd!r} 应该算噪声"
    real = [
        f"/Users/{USER}/work/annual-report",
        f"/Users/{USER}/work/census",
        f"/Users/{USER}/Documents/Familiar147-wt-annual-report",
        f"/Users/{USER}/work/facade",           # 全是十六进制字符的英文真词：不许当哈希剔掉
        "/opt/work/pipeline",
    ]
    for cwd in real:
        assert not census._project_dir_noise(cwd, dirs, names), f"{cwd!r} 是真项目，不该被剔"


# ---------------------------------------------------------------- 3. 语义素材 quotes


# 11 条真人原话：上限 10 条，最后一条按 cap 被截掉
QUOTES = (
    "把登录接口的重试补上",
    "这个报错是什么意思",
    "继续，别停",
    "先读一遍 CLAUDE.md",
    "把 adapter 的接口对一遍",
    "顺手把日志里那行噪音删掉",
    "这个字段到底是谁写的",
    "先把测试补上再动实现",
    "别动别的文件",
    "跑完告诉我结果",
    "再确认一遍口径",
)


def _write_quote_sessions(root: Path, *, creation_order: tuple[str, ...] = ("q1", "q2", "q3")) -> Path:
    """写 q1/q2/q3 三场引语夹具；`creation_order` 控制落盘顺序，验证枚举顺序不随创建顺序漂移。"""
    eps = _repo(root, "work/eps", ("svc",))
    register_project(eps, "Eps", project_id="prj_projects_v33_eps")
    noisy = [QUOTES[0], "```python\nraise ValueError(\"boom\")\n```", QUOTES[1],
             "https://example.com/a/b", QUOTES[2], f"{eps}/svc/run.sh 跑一下", QUOTES[3], QUOTES[4]]
    plan = {
        "q1": (eps, "09-02", 300, noisy),
        "q2": (eps / "svc", "09-03", 200, list(QUOTES[5:8])),
        "q3": (eps, "09-04", 100, list(QUOTES[8:11])),
    }
    for slug in creation_order:
        cwd, day, tokens, texts = plan[slug]
        rows = [_claude_row("assistant", f"2026-{day}T10:00:00", session=slug, cwd=str(cwd),
                            usage=_usage(inp=tokens))]
        for index, text in enumerate(texts):
            rows.append(_claude_row("user", f"2026-{day}T10:{index + 1:02d}:00", session=slug,
                                    cwd=str(cwd), text=text))
        _write_session(root, slug, slug, rows)
    return eps


def test_project_quotes_are_real_user_sentences(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """v4.2 §6.4：`projects.top[].quotes` 是**真用户首句**、≤10 条、不含代码 / URL / 路径。

    一个仓库三场会话（≥3 次才留下）：q1 的 8 条用户消息里有代码块、URL、绝对路径行（清洗后为空 / 不足 4 字，
    整条丢掉），q2 / q3 各 3 条 → 采到 10 条就封顶，第 11 条（）不进。
    """
    root = tmp_path / "quotes"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    _write_quote_sessions(root)

    data = _scan(root)
    top = data["projects"]["top"]
    assert [row["name"] for row in top] == ["Eps"]
    quotes = top[0]["quotes"]
    assert quotes == list(QUOTES[:10])          # 真原话、按会话 / 行号顺序、采满 10 条就封顶
    assert len(quotes) <= census.PROJECT_QUOTE_MAX == 10
    for text in quotes:
        assert 4 <= len(text) <= census.PROJECT_QUOTE_CHARS
        for leak in ("```", "http", "<", "/", "raise", "ValueError", "run.sh"):
            assert leak not in text
    # 语义素材挂在项目上，最忙日那一格跟同一天的主力项目一致（rpc 落盘前才剥，不归本文件）
    assert data["activity"]["busiest_day"]["quotes"] == quotes


def test_iter_files_walk_order_is_stable_when_scandir_order_is_reversed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """决定性证据：即使目录枚举顺序被人为倒过来，`walk()` 仍按名称稳定输出 q1/q2/q3。"""
    root = tmp_path / "walk-order"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    projects = root / ".claude" / "projects"
    for slug in ("q3", "q2", "q1"):
        target = projects / slug / f"{slug}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"type":"user"}\n', encoding="utf-8")

    real_scandir = os.scandir

    class _ReversedScandir:
        def __init__(self, path):
            self._cm = real_scandir(path)

        def __enter__(self):
            return iter(reversed(list(self._cm.__enter__())))

        def __exit__(self, *exc):
            return self._cm.__exit__(*exc)

    monkeypatch.setattr(parsers.os, "scandir", lambda path: _ReversedScandir(path))
    found = [p.relative_to(projects).as_posix()
             for _src, p in parsers.iter_files(root, since=0.0, until=9e18, only_source_ids=None)]
    assert found == ["q1/q1.jsonl", "q2/q2.jsonl", "q3/q3.jsonl"]


@pytest.mark.parametrize("creation_order", (
    ("q1", "q2", "q3"),
    ("q3", "q2", "q1"),
    ("q2", "q3", "q1"),
))
@pytest.mark.parametrize("workers", (1, 2))
def test_project_quotes_stable_across_creation_order_and_workers(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        creation_order: tuple[str, ...], workers: int) -> None:
    """确定性证据：换创建顺序、换单/多 worker，引语仍是同一份有序映射（不改成集合断言）。"""
    root = tmp_path / "quotes-order"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    _write_quote_sessions(root, creation_order=creation_order)
    if workers > 1:
        # 夹具只有 3 个文件，低于默认串行阈值；压到 0 才能真正覆盖进程池路径。
        monkeypatch.setattr(census, "SERIAL_FILE_LIMIT", 0)
    data = census.scan(home=root, year=YEAR, tz=TZ, workers=workers, cache=False)
    top = data["projects"]["top"]
    assert [row["name"] for row in top] == ["Eps"]
    quotes = top[0]["quotes"]
    assert quotes == list(QUOTES[:10])
    assert len(quotes) == census.PROJECT_QUOTE_MAX == 10


# ---------------------------------------------------------------- 4. prompt_pool 只留人话


def test_prompt_pool_drops_injection_and_shell(home: Path) -> None:
    """prompt_pool：跨 Agent 注入与 shell 命令整条丢掉，真人短句留下。"""
    pool = _scan(home)["prompt_pool"]
    assert isinstance(pool, list) and 0 < len(pool) <= census.PROMPT_POOL_MAX
    assert HUMAN_TEXT in pool
    assert "先读 CLAUDE.md 再动代码" in pool
    low = [item.lower() for item in pool]
    assert all("another claude session sent" not in item for item in low)
    assert all("message type:" not in item for item in low)
    assert all("sender:" not in item for item in low)
    assert all("system-reminder" not in item for item in low)
    assert all("tool_result" not in item for item in low)
    assert all("curl" not in item for item in low)
    assert all("```" not in item for item in pool)
    # 客户端塞进来的附件占位 / 中断提示也不算人话
    assert all(not item.startswith("[") for item in pool)
    assert all("request interrupted" not in item for item in low)


def test_prompt_pool_drops_long_paragraphs(home: Path) -> None:
    """>120 字的整段不进池（不截断凑数）：每条都不超过 120 字，超长那段一句都不剩。"""
    pool = _scan(home)["prompt_pool"]
    assert all(isinstance(item, str) and 0 < len(item) <= 120 for item in pool)
    assert all(item[:12] != LONG_TEXT[:12] for item in pool)
    assert len(LONG_TEXT) > 120


def test_prompt_junk_predicate_units() -> None:
    """判据本体：注入前缀 / shell 形状 / 路径行 / tool schema / 超长，逐条判定。"""
    junk = [
        "Another Claude session sent a message: 帮我看看",
        "Message Type: task",
        "Sender: lead",
        "Background (from another agent)",
        "<system-reminder>继续</system-reminder>",
        "tool_result 的结果是这个",
        "curl -s https://example.com/a -o out.json",
        "git status 看看",
        "npm run build && 看日志",
        "$(date) 现在几点",
        "/Users/dev/proj/run.sh 跑一下",
        "~/work/census 在这里",
        '"type": "object"',
        "name: Bash",
        "tool_use.input",
        "[Image: source: ]",
        "[Request interrupted by user]",
        "[Your previous response had no visible output. Please continue and produce a user-visible response.]",
        LONG_TEXT,
    ]
    for text in junk:
        assert census._prompt_junk(census._collapse(text)), f"{text!r} 应该是垃圾"
    human = [
        "把项目口径重新算一遍",
        "先读 CLAUDE.md 再动代码",
        "这个报错是什么意思",
        "继续，别停",
    ]
    for text in human:
        assert not census._prompt_junk(census._collapse(text)), f"{text!r} 是人话，不该被剔"
