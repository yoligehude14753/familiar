# v5 U2 单测：卡上不许出现内部提示词；用户原话按字面保留，模型文案才允许处理真正的强调标记。
# 现场：p3「凌晨」那屏引用的「原话」是 `[子任务] 他没有开口…你不用、也不能自己写文件` —— 子任务派单模板
# 混进了原话池；同一句里的 `**…**` 也没渲染，直接把星号印在卡上。
# 口径：
#   1) 判据函数 `privacy.is_instruction_like`（census 用本地名 `_is_instruction_like` 引用同一份，
#      semantics 的 `_sample_ok` 也走它）：结构化信号优先（信封标签 / 工具调用壳 / 英文自述模板），
#      文本兜底只认「第二人称规约口气 + > 40 字」；
#   2) 挡在**采集端**：prompt_pool / corpus / 凌晨原话 / 项目首句 / 平均字数五个入池一次干净；
#   3) 用户原话由 `plainQuote()` 只归一空白、按字面保留（`__init__` / `2*3*4` 都不丢字符）；
#      模型新写文案另走 `plainCopy()`，只脱真正强调标记并避开标识符与算式；
#   4) 正例不许误杀：他的口语里有「你先」「别」「你全都」这类字样，都得留在池子里。
# 纪律：只造 tmp 盘面，不读真实 $HOME、不联网、不调模型。
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, privacy, render, semantics, themes

TZ = "Asia/Shanghai"
YEAR = 2026

# 现场那句（用户真卡 p3）：前半是派单信封，后半是写给执行者的规约
REAL = "[子任务] 他没有开口…你不用、也不能自己写文件"

# Claude Code 等外部工具的定时任务自动提示词：带 XML 包装，以及剥掉标签后裸露的声明句。
SCHEDULED_TAG = (
    '<scheduled-task name="nightly-check">\n'
    "This is an automated run of a scheduled task. The user is not present to answer questions. "
    "For implementation details, e"
)
SCHEDULED_BARE = (
    "This is an automated run of a scheduled task. The user is not present to answer questions. "
    "For implementation details, e"
)
SCHEDULED_DECLARATIONS = [
    "This is an automated execution of a scheduled job.",
    "The user is not present to answer questions.",
]

WRAPPERS = [
    "[Image 1: ] 你来review这段代码",
    "[Image 23: screenshot.png] 帮我看看",
    "Sender (untrusted metadata): [Mon 2026-04-13 16:30 GMT+8] 测试",
    'Sender (untrusted metadata):\n```json\n{"name":"外部发送者"}\n```\n测试',
]

# 三类结构化模板 + 一条成段规约（文本兜底信号）
SYSTEM_TAG = "[系统] 你是一个精简的助手，只回结论"
XML_SHELL = "<system-reminder>当前目录 **/Users/dev/proj**，别乱跑</system-reminder>"
TOOL_SHELL = '{"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": "ls"}}'
EN_TEMPLATE = "You are a helpful coding assistant. Keep the answer short."
LONG_RULE = ("你不需要解释任何过程，你不要问问题，你必须先读 AGENTS.md 再动代码，你的任务是把这个接口"
             "重构成可以重试的版本（**重点**那条重试路径），请不要改动任何与本次无关的文件")

# 他的真话（四条正例来自票面；后两条是常规人话，一起验证不误杀）
HUMANS = [
    "把这个接口对接一下，加上重试",
    "你全都看了吗",
    "别测麦克风了",
    "你先别动，我自己来",
    "聊天记录里那个压缩包还没下载",
    "先跑一遍回归，绿了再发版",
]


# ---------------------------------------------------------------- 判据函数


def test_real_line_is_instruction_like() -> None:
    """现场那句必须被判成模板 —— 挡住它的是「信封标签」这条结构化信号，不是口气判据。"""
    assert privacy.is_instruction_like(REAL) is True
    # 长度只有 24 字，够不到口气判据的 40 字门：能挡住它的是信号①（`[子任务]` 前缀）
    assert len(REAL) < privacy.INSTRUCTION_TONE_MIN


@pytest.mark.parametrize("text", [SYSTEM_TAG, XML_SHELL, TOOL_SHELL, EN_TEMPLATE, LONG_RULE])
def test_other_template_shapes_are_caught(text: str) -> None:
    """方括号标签 / XML 壳 / 工具调用壳 / 英文自述 / 成段规约：五类各挡一条。"""
    assert privacy.is_instruction_like(text) is True


@pytest.mark.parametrize("text", [SCHEDULED_TAG, SCHEDULED_BARE, *SCHEDULED_DECLARATIONS])
def test_claude_scheduled_task_envelopes_are_caught(text: str) -> None:
    """Claude Code 定时任务信封（XML 包装 / 裸露声明句）两个判据都必须拦住。"""
    assert privacy.is_instruction_like(text) is True
    assert privacy.is_non_evidence_text(text) is True


@pytest.mark.parametrize("text", [
    "Please help me write a scheduled task in Python",
    "How do I debug an automated run of a scheduled task?",
    "I will run this scheduled task every morning",
])
def test_scheduled_task_english_speech_is_not_killed(text: str) -> None:
    """正例：真人讨论 scheduled task / automated 的英文短句不许误杀。"""
    assert privacy.is_instruction_like(text) is False
    assert privacy.is_non_evidence_text(text) is False


@pytest.mark.parametrize("text", HUMANS)
def test_human_speech_is_not_killed(text: str) -> None:
    """正例不许误杀：口语里的「你先」「别」「你全都」都是人话。"""
    assert privacy.is_instruction_like(text) is False


def test_tone_rule_needs_length() -> None:
    """口气判据必须有 40 字门：短句「你不用管了」「你不能这么写吧」是他的口语，不是模板。"""
    short = "你不用管了，我自己来"
    long = short + "，剩下那部分我已经在另一个窗口里处理完了，跑完记得把结论贴回这里"
    assert len(short) <= privacy.INSTRUCTION_TONE_MIN < len(long)
    assert privacy.is_instruction_like(short) is False
    assert privacy.is_instruction_like(long) is True


def test_one_criterion_everywhere() -> None:
    """判据只有一份：census 的本地名就是 privacy 里那个函数，semantics 的首句闸也吃它。"""
    assert census._is_instruction_like is privacy.is_instruction_like
    assert semantics._sample_ok(REAL) is False
    assert semantics._sample_ok(HUMANS[0]) is True


# ---------------------------------------------------------------- 采集端：prompt_pool / corpus / 凌晨原话


def _row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
         usage: dict | None = None) -> dict:
    """一行 claude jsonl：`local_iso` 是本地时间（不带时区），落盘前换成 Z 结尾的 UTC 串。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    row = {"type": kind, "timestamp": stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
           "cwd": cwd, "sessionId": session, "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = "claude-sonnet-4-6"
        message["content"] = [{"type": "text", "text": "处理完了"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text
    row["message"] = message
    return row


def _write(root: Path, slug: str, session: str, rows: list[dict]) -> None:
    path = root / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def _usage(tokens: int = 1000) -> dict:
    return {"input_tokens": tokens, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            "output_tokens": tokens // 10}


@pytest.fixture()
def plate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """一小片盘面：3 条模板句混进 3 场真人会话，其中一场是凌晨（p3 那张卡的原料）。

    s1 = 凌晨 03:20，首条用户消息就是现场那句（模板）→ 它既不许进池，也不许占凌晨原话；
    s2 / s3 = 白天，各一句他的真话；s4 = 04:40 更晚的凌晨场，通篇只有模板 → 整场不许成为凌晨那条。
    """
    root = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))  # 隔离 Familiar 自己的 pam.db
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES",
                        tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p)))
    alpha = root / "work" / "alpha"
    (alpha / ".git").mkdir(parents=True, exist_ok=True)

    _write(root, "proj-s1", "s1", [
        _row("assistant", "2026-03-02T03:20:00", session="s1", cwd=str(alpha), usage=_usage()),
        _row("user", "2026-03-02T03:20:10", session="s1", cwd=str(alpha), text=REAL),
        _row("user", "2026-03-02T03:21:00", session="s1", cwd=str(alpha), text=HUMANS[0]),
        _row("assistant", "2026-03-02T03:21:30", session="s1", cwd=str(alpha), usage=_usage()),
    ])
    _write(root, "proj-s2", "s2", [
        _row("assistant", "2026-03-03T10:00:00", session="s2", cwd=str(alpha), usage=_usage(2000)),
        _row("user", "2026-03-03T10:00:10", session="s2", cwd=str(alpha), text=HUMANS[1]),
        _row("user", "2026-03-03T10:01:00", session="s2", cwd=str(alpha), text=SYSTEM_TAG),
        _row("assistant", "2026-03-03T10:02:00", session="s2", cwd=str(alpha), usage=_usage()),
    ])
    _write(root, "proj-s3", "s3", [
        _row("assistant", "2026-03-04T11:00:00", session="s3", cwd=str(alpha), usage=_usage(3000)),
        _row("user", "2026-03-04T11:00:10", session="s3", cwd=str(alpha), text=HUMANS[3]),
        _row("user", "2026-03-04T11:01:00", session="s3", cwd=str(alpha), text=EN_TEMPLATE),
        _row("assistant", "2026-03-04T11:02:00", session="s3", cwd=str(alpha), usage=_usage()),
    ])
    _write(root, "proj-s4", "s4", [
        _row("assistant", "2026-03-02T04:40:00", session="s4", cwd=str(alpha), usage=_usage()),
        _row("user", "2026-03-02T04:40:10", session="s4", cwd=str(alpha), text=XML_SHELL),
        _row("user", "2026-03-02T04:40:20", session="s4", cwd=str(alpha), text=LONG_RULE),
        *[_row("user", f"2026-03-02T04:40:3{i}", session="s4", cwd=str(alpha), text=text)
          for i, text in enumerate(WRAPPERS)],
        _row("assistant", "2026-03-02T04:41:00", session="s4", cwd=str(alpha), usage=_usage()),
    ])
    return census.scan(home=root, year=YEAR, tz=TZ, workers=1)


def _blob(census_data: dict) -> str:
    """把 census 里所有「原话会流进去的键」拼成一段可搜索的文本（对账用，不含任何展示字段）。"""
    parts = [str(item) for item in census_data.get("prompt_pool") or []]
    parts += [str(item) for item in census_data.get("corpus") or []]
    night = (census_data.get("activity") or {}).get("latest_night") or {}
    parts += [str(night.get("text") or "")]
    for row in (census_data.get("projects") or {}).get("top") or []:
        parts += [str(item) for item in row.get("quotes") or []]
    return "\n".join(parts)


def test_attachment_and_sender_wrappers_are_not_evidence(plate: dict) -> None:
    for text in WRAPPERS:
        assert privacy.is_non_evidence_text(text)
    blob = json.dumps([plate, themes.build(plate, call=None)], ensure_ascii=False)
    for marker in ("[Image", "untrusted metadata", "外部发送者", "你来review", "GMT+8"):
        assert marker not in blob
    assert not privacy.is_non_evidence_text("[Image processing] 帮我看看")


def test_template_lines_never_enter_any_pool(plate: dict) -> None:
    """采集端五个入池口（prompt_pool / corpus / 凌晨原话 / 项目首句）都不许出现模板句。"""
    blob = _blob(plate)
    assert REAL not in blob
    assert "[子任务]" not in blob and "[系统]" not in blob
    assert "system-reminder" not in blob
    assert "You are a helpful" not in blob
    assert "你的任务是" not in blob


def test_his_own_words_survive(plate: dict) -> None:
    """过滤不是清空池子：他真说过的话还在（他要能听到自己说的话）。"""
    pool = plate["prompt_pool"]
    assert HUMANS[0] in pool
    assert HUMANS[1] in pool
    assert HUMANS[3] in pool


def test_latest_night_falls_back_to_his_line(plate: dict) -> None:
    """凌晨那条：s1 的首句是模板 → 顺延到他自己那句；更晚的 s4 通篇模板 → 整场不入选。"""
    night = plate["activity"]["latest_night"]
    assert night["text"] == HUMANS[0]
    # 凌晨原话归属到它实际发生的用户消息时间（03:21），不再用会话开始时间（03:20）冒充。
    assert night["local_time"] == "03:21"


def test_claude_scheduled_task_envelope_never_enters_any_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """采集端回归：Claude Code 定时任务信封（带 XML 壳与剥壳裸句）都不进池、不占凌晨原话。"""
    root = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES",
                        tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p)))
    alpha = root / "work" / "alpha"
    (alpha / ".git").mkdir(parents=True, exist_ok=True)
    _write(root, "proj-sched", "sched", [
        _row("assistant", "2026-03-02T03:20:00", session="sched", cwd=str(alpha), usage=_usage()),
        _row("user", "2026-03-02T03:20:10", session="sched", cwd=str(alpha), text=SCHEDULED_TAG),
        _row("user", "2026-03-02T03:20:20", session="sched", cwd=str(alpha), text=SCHEDULED_BARE),
        _row("assistant", "2026-03-02T03:21:00", session="sched", cwd=str(alpha), usage=_usage()),
    ])
    _write(root, "proj-real", "real", [
        _row("assistant", "2026-02-02T03:10:00", session="real", cwd=str(alpha), usage=_usage()),
        _row("user", "2026-02-02T03:10:10", session="real", cwd=str(alpha), text=HUMANS[0]),
    ])
    data = census.scan(home=root, year=YEAR, tz=TZ, workers=1)
    assert data["activity"]["latest_night"]["text"] == HUMANS[0]
    assert data["activity"]["latest_night"]["local_time"] == "03:10"
    blob = _blob(data)
    assert "scheduled-task" not in blob
    assert "automated run of a scheduled task" not in blob
    assert "not present to answer questions" not in blob


def test_avg_user_chars_does_not_count_templates(plate: dict) -> None:
    """平均字数只算人话（模板句算进「他一年说多少字」本身就是错的账）。"""
    chars = sum(len(text) for text in (HUMANS[0], HUMANS[1], HUMANS[3]))
    assert plate["activity"]["avg_user_chars"] == round(chars / 3, 2)


# ---------------------------------------------------------------- 语义侧：同一判据


def test_semantics_quote_pool_drops_stale_template() -> None:
    """老盘面 / 外部拼的 census 漏过来的模板句，`_quote_pool` 这层还会再挡一次。"""
    pool = semantics._quote_pool({"prompt_pool": [REAL, SYSTEM_TAG, HUMANS[0], HUMANS[1]]})
    assert pool == [HUMANS[0], HUMANS[1]]


# ---------------------------------------------------------------- 星号：模板里唯一的出口


PLAIN_CASES = [
    ("**重点**这段", "**重点**这段"),
    ("*a* __b__", "*a* __b__"),
    ("***三重***强调", "***三重***强调"),
    ("这句里一个星号都没有，逐字不动", "这句里一个星号都没有，逐字不动"),
    ("把 __init__ 里的公式改成 2*3*4", "把 __init__ 里的公式改成 2*3*4"),
]
COPY_CASES = [
    ("**重点**这段", "重点这段"),
    ("***三重***强调", "三重强调"),
    ("**重点**里的 __init__ 和 2*3*4", "重点里的 __init__ 和 2*3*4"),
    ("2*3*4 和 2**3**4", "2*3*4 和 2**3**4"),
]


def _plain_quote_source() -> str:
    """从模板里切出 `plainQuote` 函数原文（跑的是卡上真正会执行的那段 JS，不是测试里的复写）。"""
    source = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    start = source.index("  function plainQuote(v) {")
    end = source.index("\n  }\n", start) + len("\n  }\n")
    return source[start:end]


def _plain_copy_source() -> str:
    """从模板里切出 `plainCopy` 函数原文（只给模型新写文案脱强调标记）。"""
    source = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    start = source.index("  function plainCopy(v) {")
    end = source.index("\n  }\n", start) + len("\n  }\n")
    return source[start:end]


def test_plain_quote_is_defined_once_and_used_at_quote_exits() -> None:
    """原话 / 模型文案处理只写一份：p3、p4 出口都调 plainQuote / plainCopy；P5 改走 letter 正文。"""
    source = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    assert source.count("function plainQuote(v) {") == 1
    assert "plainQuote(value)" in source
    assert "plainQuote(p.text)" in source
    # P5 岁末短来信没有旧金句位：模板优先读 page.letter / angles.letter / narrative.p5.letter
    assert "plainQuote(page.golden_quote)" not in source
    assert "page.letter" in source and "p5SanitizeLetter" in source
    # p4 的「最后一道闸」不再拿裸 `**` 当丢弃条件（那样他的粗体句会被整条丢光）
    gate = next(line for line in source.splitlines() if "最后一道闸" in line or "markdown 星号**已经**" in line)
    assert "\\*\\*" not in gate


@pytest.mark.skipif(shutil.which("node") is None, reason="模板星号剥离跑的是真 JS，本机没有 node")
def test_plain_quote_keeps_literals_and_plain_copy_strips_safe_marks() -> None:
    """用户原话逐字保留；模型文案只剥真强调标记，不改 `__init__` / 算式。"""
    node = shutil.which("node")
    script = (_plain_quote_source()
              + "\n" + _plain_copy_source()
              + "\nconst cases = " + json.dumps([text for text, _ in PLAIN_CASES], ensure_ascii=False) + ";"
              + "\nconst copies = " + json.dumps([text for text, _ in COPY_CASES], ensure_ascii=False) + ";"
              + "\nconsole.log(JSON.stringify({quotes: cases.map(plainQuote), copies: copies.map(plainCopy)}));")
    done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["quotes"] == [want for _, want in PLAIN_CASES]
    assert got["copies"] == [want for _, want in COPY_CASES]


# ---------------------------------------------------------------- 端到端：3 条模板 + 3 条真话 → 渲染


def test_end_to_end_card_hides_one_off_prompts_and_no_template(plate: dict) -> None:
    """整条链路：census → themes → render。单次原话可作引用，但不得冒充 P4“常说”；模板与星号不进产物。"""
    themes_block = {"year": YEAR, "themes": themes.build(plate).get("themes", []),
                    "prompts": themes.extract_prompts(plate)}
    html = render.render_html(plate, {"year": YEAR}, themes=themes_block)
    assert "[子任务]" not in html                     # 模板句连产物里都不许有

    # 卡上真正吃到的数据（注入的那段 JSON）：星号一个都不许有
    begin = html.index('<script id="' + render.DATA_ID + '" type="application/json">')
    begin = html.index(">", begin) + 1
    payload = json.loads(html[begin:html.index("</script>", begin)])
    assert "**" not in json.dumps(payload, ensure_ascii=False)

    prompts = [row["text"] for row in payload["themes"]["prompts"]]
    # 夹具中三句真人原话各只出现一次：保留在合法引用池里，但不能被展示成“常对 AI 说的话”。
    assert prompts == []
    pool = plate["prompt_pool"]
    for line in (HUMANS[0], HUMANS[1], HUMANS[3]):
        assert line in pool
    assert all("子任务" not in line and "系统" not in line for line in prompts)
    assert re.search(r"\[子任务\]|system-reminder", json.dumps(payload, ensure_ascii=False)) is None
