# RC6 T9：产品内部完整链路（不调用外部 eval，不读真实 HOME / 真实对话 / 真实模型）。
#
# 一份真实的临时 Claude 原始会话目录 + 真实 App/SQLite/项目注册/来源开关/屏蔽目录 →
# familiar_context 授权上下文 → census／原始解析与流式去重 → 项目与账单事实 →
# 三段语义生成（受控模型替身只回文案，不计算事实、也不绕过产品的校验与兜底）→
# 真实 wrapped.html → 分享令牌读取 → 撤销后拒绝读取。
#
# 独立运行：
#   cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/test_rc6_annual_pipeline.py -q
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pam.annual_report import census as census_mod
from pam.annual_report import render, rpc as annual_rpc
from pam.base import clock
from pam.project import service as project_service
from pam.works.artifacts import SHARE_OF

YEAR = 2026
NOW = datetime.fromisoformat("2026-12-16T12:00:00+08:00")
PUBLIC = "https://core.example.org"
MODEL = "claude-sonnet-4-5"

AUTHORIZED_TEXTS = (
    "请整理发布清单并核对版本",
    "把发布流程的检查项补齐",
    "核对年度账单和项目名称",
)
DENIED_SOURCE_MARKER = "未授权来源机密路线图Z91"
BLOCKED_FOLDER_MARKER = "屏蔽目录机密账本Q82"

# 产品负责算出的唯一事实：只来自授权来源的 3 条原始会话，流式重复只取最终 usage。
EXPECTED_TOKENS = 10_500
EXPECTED_DIMENSIONS = {"input": 7_500, "cached_input": 1_500, "cache_write": 300, "output": 1_200}
EXPECTED_PROJECT = "Aurora Release"
EXPECTED_PROJECT_COPY = "整理年度发布流程"
EXPECTED_CARD_BADGE = "持续打磨发布流程"
EXPECTED_THEME_TITLES = {"年度发布流程整理", "账单与项目核对"}


class ControlledModel:
    """只模拟远端模型的文字/JSON 回包；事实、过滤、校验、兜底全部仍走产品代码。

    回包里故意塞了错误的 sessions/token 数：产品只接受它有权接受的文案字段，事实必须仍从 census 来。
    """

    live = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, prompt: str, **kwargs: Any) -> str:
        text = str(prompt)
        if "# 年度总结的语义命名" in text:
            kind = "semantics"
            reply: dict[str, Any] = {
                "projects": [
                    {"id": "p1", "name": EXPECTED_PROJECT_COPY, "sessions": 999_999, "cwd": "/untrusted/fake"}
                ],
                "busiest_day": {"name": EXPECTED_PROJECT_COPY, "quote": AUTHORIZED_TEXTS[0]},
                "latest_night": {"name": EXPECTED_PROJECT_COPY, "quote": AUTHORIZED_TEXTS[0]},
                "sessions": 999_999,
                "cost_usd": -1,
            }
        elif "# 年度核心主题" in text:
            kind = "themes"
            reply = {
                "year": YEAR,
                "themes": [
                    {"title": "年度发布流程整理", "summary": "梳理发布清单并补齐检查项", "projects": [0], "share": 0.99},
                    {"title": "账单与项目核对", "summary": "核对年度账单并校准项目名称", "projects": [0]},
                ],
                "prompts": [{"text": "模型假造的高频提示词", "count": 999_999}],
                "sessions": 999_999,
            }
        elif "# 收官海报" in text:
            kind = "angles"
            reply = {
                "card_badge": EXPECTED_CARD_BADGE,
                "insights": [],
                "golden_quote": AUTHORIZED_TEXTS[0],
                "golden_quote_source": "fact",
                "tokens_total": 999_999,
                "cost_usd": -1,
            }
        elif "# 年度总结文案" in text:
            kind = "narrative"
            # P1–P4 产品摘要文案用确定性兜底；P5 用产品验收后的 angles 结果。
            reply = {}
        else:
            raise AssertionError(f"受控模型只认识年报四段提示词，收到未知提示词：{text[:120]!r}")
        self.calls.append(kind)
        return json.dumps(reply, ensure_ascii=False)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def _claude_user(timestamp: str, *, session: str, cwd: Path, text: str) -> dict[str, Any]:
    return {
        "type": "user",
        "timestamp": timestamp,
        "cwd": str(cwd),
        "sessionId": session,
        "entrypoint": "cli",
        "isSidechain": False,
        "message": {"role": "user", "content": text},
    }


def _claude_assistant(
    timestamp: str,
    *,
    session: str,
    cwd: Path,
    message_id: str,
    usage: tuple[int, int, int, int],
) -> dict[str, Any]:
    input_tokens, cached_input, cache_write, output = usage
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "cwd": str(cwd),
        "sessionId": session,
        "entrypoint": "cli",
        "isSidechain": False,
        "message": {
            "id": message_id,
            "role": "assistant",
            "model": MODEL,
            "content": [{"type": "text", "text": "已处理。"}],
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": cached_input,
                "cache_creation_input_tokens": cache_write,
                "output_tokens": output,
            },
        },
    }


def _write_authorized_claude(source_home: Path, project_root: Path) -> None:
    """授权来源的原始记录：三条真人会话；同一 message.id 的流式旧稿只留最终大 usage。"""
    folder = source_home / ".claude" / "projects" / "aurora-release"
    _write_jsonl(folder / "session-1.jsonl", [
        _claude_user("2026-03-02T10:00:00.000Z", session="s1", cwd=project_root, text=AUTHORIZED_TEXTS[0]),
        # 流式重复的中间态（同一 message.id，较小 usage）不许计两遍。
        _claude_assistant("2026-03-02T10:00:05.000Z", session="s1", cwd=project_root, message_id="msg-s1-a",
                          usage=(500, 0, 0, 50)),
        _claude_assistant("2026-03-02T10:00:08.000Z", session="s1", cwd=project_root, message_id="msg-s1-a",
                          usage=(2_000, 500, 100, 200)),
        _claude_assistant("2026-03-02T10:01:00.000Z", session="s1", cwd=project_root, message_id="msg-s1-b",
                          usage=(1_000, 0, 0, 100)),
        # 年外行一律不算，哪怕 token 极大。
        _claude_assistant("2025-06-01T10:00:00.000Z", session="s1", cwd=project_root, message_id="msg-old",
                          usage=(999_999, 999_999, 999_999, 999_999)),
    ])
    _write_jsonl(folder / "session-2.jsonl", [
        _claude_user("2026-03-03T10:00:00.000Z", session="s2", cwd=project_root, text=AUTHORIZED_TEXTS[1]),
        _claude_assistant("2026-03-03T10:00:08.000Z", session="s2", cwd=project_root, message_id="msg-s2-a",
                          usage=(3_000, 1_000, 0, 400)),
    ])
    _write_jsonl(folder / "session-3.jsonl", [
        _claude_user("2026-03-04T10:00:00.000Z", session="s3", cwd=project_root, text=AUTHORIZED_TEXTS[2]),
        _claude_assistant("2026-03-04T10:00:08.000Z", session="s3", cwd=project_root, message_id="msg-s3-a",
                          usage=(1_500, 0, 200, 500)),
    ])


def _write_blocked_claude(source_home: Path, project_root: Path) -> None:
    """同来源但位于屏蔽目录：即使有 3 条会话、token 很大、项目已注册，也必须整条不计。"""
    folder = source_home / ".claude" / "projects" / "blocked-ledger"
    for index in range(1, 4):
        session = f"blocked-{index}"
        _write_jsonl(folder / f"{session}.jsonl", [
            _claude_user(f"2026-04-0{index}T10:00:00.000Z", session=session, cwd=project_root,
                         text=f"{BLOCKED_FOLDER_MARKER} 第{index}条"),
            _claude_assistant(f"2026-04-0{index}T10:00:08.000Z", session=session, cwd=project_root,
                              message_id=f"msg-{session}", usage=(900_000, 0, 0, 100_000)),
        ])


def _write_disabled_codex(source_home: Path, project_root: Path) -> None:
    """Codex 原始 rollout：用户只授权 Claude，来源开关关闭后这一源不得进账/进产物。"""
    def counts(total_input: int) -> dict[str, int]:
        return {"input_tokens": total_input, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                "output_tokens": 50_000, "reasoning_output_tokens": 0, "total_tokens": total_input + 50_000}

    rows = [
        {"timestamp": "2026-03-05T10:00:00.000Z", "type": "session_meta",
         "payload": {"id": "denied-src", "session_id": "denied-src", "cwd": str(project_root),
                     "originator": "codex_cli_rs", "source": "cli", "thread_source": "user"}},
        {"timestamp": "2026-03-05T10:00:00.000Z", "type": "turn_context",
         "payload": {"turn_id": "t1", "cwd": str(project_root), "model": "gpt-5.4", "effort": "medium"}},
        {"timestamp": "2026-03-05T10:00:05.000Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {"total_token_usage": counts(888_888),
                                                     "last_token_usage": counts(888_888)}}},
        {"timestamp": "2026-03-05T10:00:06.000Z", "type": "response_item",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": f"{DENIED_SOURCE_MARKER} 不要读这个来源"}]}},
    ]
    path = source_home / ".codex" / "sessions" / "2026" / "03" / "rollout-denied.jsonl"
    _write_jsonl(path, rows)


def _setup_real_sources(app, monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    # pytest 的临时根位于 macOS /private/var 下；与既有年报扫描测试同一做法：只摘掉
    # 覆盖本次 tmp_path 的那条系统临时前缀，夹具才能在真实盘上造出显式注册的项目目录。
    kept = tuple(p for p in census_mod.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census_mod, "PROJECT_NOISE_PREFIXES", kept)
    source_home = tmp_path / "source-home"
    authorized_root = tmp_path / "projects" / "aurora-release"
    blocked_root = tmp_path / "projects" / "blocked-ledger"
    denied_root = tmp_path / "projects" / "private-ledger"
    for root in (authorized_root, blocked_root, denied_root):
        root.mkdir(parents=True)

    # 显式产品项目身份（不靠 cwd/git 自动把目录当项目）：真实注册三处；只有一处会进获授权的盘面。
    project_service.create_project(
        app.db, authorized_root, name=EXPECTED_PROJECT, kind="mixed", owner_member="mem_owner",
    )
    project_service.create_project(
        app.db, blocked_root, name="Blocked Ledger", kind="finance", owner_member="mem_owner",
    )
    project_service.create_project(
        app.db, denied_root, name="Private Ledger", kind="finance", owner_member="mem_owner",
    )

    _write_authorized_claude(source_home, authorized_root)
    _write_blocked_claude(source_home, blocked_root)
    _write_disabled_codex(source_home, denied_root)

    # 来源配置/授权：走真实 AgentIngest.enable（等价 settings 的 agents.ingest.enable），只开 claude。
    assert app.agent_ingest is not None
    app.agent_ingest.enable(["claude"])
    assert app.ingest.enabled("agent.claude_code")
    assert not app.ingest.enabled("agent.codex")

    # 屏蔽目录也走真实 guard 读取的 <data_dir>/blocked_folders.json。
    data_dir = Path(app.cfg.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "blocked_folders.json").write_text(json.dumps([str(blocked_root)]), encoding="utf-8")

    monkeypatch.setenv("PAM_AGENT_HOME", str(source_home))
    monkeypatch.setattr(clock, "now_local", lambda tz=None: NOW)
    return source_home, authorized_root, blocked_root


def _injected_payload(html: str) -> dict[str, Any]:
    assert html.lower().startswith("<!doctype html>")
    assert render.PLACEHOLDER not in html
    head, rest = html.split(render._tag(), 1)
    assert head.count(render._tag()) == 0 and rest.count("</script>") >= 1
    return json.loads(rest.split("</script>", 1)[0])


def test_authorized_sources_reach_html_share_and_revocation(app, monkeypatch, tmp_path):
    source_home, authorized_root, blocked_root = _setup_real_sources(app, monkeypatch, tmp_path)
    app.cfg.language = "zh"
    app.cfg.internet_url = PUBLIC
    app.cfg.relay_url = ""
    app.cfg.relay_token_file = ""

    model = ControlledModel()
    monkeypatch.setattr(
        annual_rpc, "_caller_for",
        lambda module, app=None: model if module in {"semantics", "themes", "angles"} else None,
    )

    # 1) 来源配置 → 授权判断：只授权 Claude，屏蔽目录明确拒读；公开项目允许读。
    from pam.annual_report import familiar_context

    ctx = familiar_context.host_context(app)
    assert "agent.claude_code" in ctx.sources_enabled
    assert "codex" in ctx.sources_disabled
    assert ctx.allows_path(str(authorized_root)) is True
    assert ctx.allows_path(str(blocked_root)) is False
    assert ctx.ingest_all_off is False

    # 2) 授权上下文进入真实生成：原始记录解析 → census → 项目/账单事实 → 模型文案 → HTML。
    result = annual_rpc.generate(app, force=True)
    assert result["ok"] is True and result["artifact_id"]
    assert result["llm"] == "live"
    assert model.calls == ["semantics", "themes", "angles", "narrative"]

    # 产品事实不采纳替身夹带的假数字；只接收过闸后的文案。
    assert result["sessions"] == 3
    assert result["tokens_total"] == EXPECTED_TOKENS
    assert result["census_digest"]["tokens_total"] == EXPECTED_TOKENS
    assert result["census_digest"]["sessions_total"] == 3
    assert result["projects"]["count"] == 1
    top = result["projects"]["top"][0]
    assert top["name"] == EXPECTED_PROJECT and top["sessions"] == 3
    assert result["cost_usd"] > 0
    assert result["angle_title"] and result["verdict_title"] == EXPECTED_CARD_BADGE
    assert {row["title"] for row in result["themes"]} == EXPECTED_THEME_TITLES
    assert result["golden_quote"] == AUTHORIZED_TEXTS[0]
    assert result["prompts"] and all(row["text"] != "模型假造的高频提示词" for row in result["prompts"])

    state = annual_rpc.load_state(app)
    census = state["census"]
    assert census["year"] == YEAR and census["language"] == "zh"
    assert census["sessions"]["human"] == 3 and census["sessions"]["total"] == 3
    assert census["tokens"]["total"] == EXPECTED_TOKENS
    assert {key: census["tokens"][key] for key in EXPECTED_DIMENSIONS} == EXPECTED_DIMENSIONS
    assert census["projects"]["count"] == 1
    assert [row["name"] for row in census["projects"]["top"]] == [EXPECTED_PROJECT]
    top_state = census["projects"]["top"][0]
    # W10/W32：显式项目身份必须真实存在并贯穿 census -> semantics -> HTML，不能再退回旧目录语义名。
    assert top_state["project_id"].startswith("pam.project:")
    assert top_state["provenance"]
    assert census["cost"]["usd"] > 0
    assert census["cost"]["usd"] == result["cost_usd"]
    # W11/W32：维度账是必需契约；字段缺失直接 KeyError/断言失败，不允许条件跳过。
    dims = census["tokens"]["dimensions"]
    assert census["tokens"]["available"] is True and census["tokens"]["reported"] is True
    assert dims["total"]["value"] == EXPECTED_TOKENS
    assert {key: dims[key]["value"] for key in EXPECTED_DIMENSIONS} == EXPECTED_DIMENSIONS
    assert census["cost"]["available"] is True and census["cost"]["priced"] is True
    assert census["cost"]["price_source"]["as_of"]

    # 3) 实际交出的 HTML 文件（不是只查 state）：五屏模板 + 单点注入的真实可见数据。
    artifact_path, _ = app.artifacts.file_of(result["artifact_id"])
    html = artifact_path.read_text(encoding="utf-8")
    assert all(f'data-screen="{screen}"' in html for screen in range(1, 6))
    payload = _injected_payload(html)
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert payload["lang"] == "zh"
    assert payload["census"]["year"] == YEAR
    assert payload["census"]["tokens"]["total"] == EXPECTED_TOKENS
    assert payload["census"]["projects"]["count"] == 1
    assert payload["census"]["projects"]["top"][0]["name"] == EXPECTED_PROJECT
    payload_top = payload["census"]["projects"]["top"][0]
    assert payload_top["project_id"] == top_state["project_id"]
    semantic_projects = payload["semantics"]["projects"]
    assert len(semantic_projects) == 1
    assert semantic_projects[0]["project_id"] == top_state["project_id"]
    assert semantic_projects[0]["provenance"]
    # W10/W32：显式项目身份是权威名，模型不得覆盖，也不再接受旧目录语义名的兼容分支。
    assert [(row["name"], row["sessions"]) for row in semantic_projects] == [(EXPECTED_PROJECT, 3)]
    assert {row["title"] for row in payload["themes"]["themes"]} == EXPECTED_THEME_TITLES
    assert {row["share"] for row in payload["themes"]["themes"]} == {0.5}
    assert payload["angles"]["card_badge"] == EXPECTED_CARD_BADGE
    assert payload["angles"]["verdict_title"] == EXPECTED_CARD_BADGE
    assert payload["angles"]["golden_quote"] == AUTHORIZED_TEXTS[0]
    assert payload["angles"]["golden_quote_source"] == "user"
    assert payload["angles"]["insights"] and all(row["text"] for row in payload["angles"]["insights"])
    assert payload["narrative"]["p1"]["headline"]
    assert payload["narrative"]["lang"] == "zh"
    # W11/W32：账单视图同样必需，并与 census 的维度/金额逐项对账，缺失即失败。
    billing = payload["narrative"]["billing"]
    assert billing["available"] is True
    assert billing["total"]["value"] == EXPECTED_TOKENS == dims["total"]["value"]
    assert billing["cost"]["available"] is True and billing["cost"]["priced"] is True
    assert billing["cost"]["amount"] == census["cost"]["usd"]
    assert billing["accessible"]
    billing_rows = {row["id"]: row for row in billing["rows"]}
    assert billing_rows["total"]["value"] == EXPECTED_TOKENS
    assert {key: billing_rows[key]["value"] for key in EXPECTED_DIMENSIONS} == EXPECTED_DIMENSIONS
    assert "cache_write" in billing_rows
    # 隐私与来源隔离：拒绝来源/屏蔽目录的标记、假造模型数字都不能落到产物。
    assert DENIED_SOURCE_MARKER not in html and BLOCKED_FOLDER_MARKER not in html
    assert str(blocked_root) not in html and "Blocked Ledger" not in html
    assert "Private Ledger" not in html and "模型假造的高频提示词" not in html
    assert "999999" not in html and "999_999" not in html
    assert str(source_home) not in html
    assert census["scan"]["blocked_sessions"] == 3
    assert census["scan"]["skipped_sources"] >= 1

    # 4) 分享 → 访客拿到的就是这份真实产物；撤销后旧令牌当场失效。
    shared = app.artifacts.share(result["artifact_id"], link=True)
    assert shared["shared"] is True
    token = app.db.kv_get(SHARE_OF + result["artifact_id"])
    assert token and shared["share_url"] == f"{PUBLIC}/v1/shared/{token}"
    served = app.artifacts.shared_annual_html(token)
    assert served is not None and served.decode("utf-8") == html
    assert _injected_payload(served.decode("utf-8"))["angles"]["card_badge"] == EXPECTED_CARD_BADGE
    assert [row["artifact_id"] for row in app.artifacts.shares()] == [result["artifact_id"]]

    revoked = app.artifacts.unshare(result["artifact_id"])
    assert revoked == {"artifact_id": result["artifact_id"], "shared": False, "revoked": True}
    assert app.artifacts.shared_annual_html(token) is None
    assert app.artifacts.share_url(token) is None
    assert app.artifacts.shares() == []
