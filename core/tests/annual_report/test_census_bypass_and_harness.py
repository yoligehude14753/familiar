# census：bypass_cache 真正重解析并刷新缓存；DSH harness 注入时间戳不进凌晨原话 / 原话池。
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pam.annual_report import census, privacy, render
from pam.annual_report.types import Session, Usage

TZ = "Asia/Shanghai"
ZONE = ZoneInfo(TZ)
YEAR = 2026
MODEL = "claude-sonnet-4-6"


def _local_utc(local_iso: str) -> str:
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _claude_rows(text: str) -> list[dict]:
    return [
        {"type": "assistant", "timestamp": _local_utc("2026-09-02T03:10:00"), "cwd": "/work/app",
         "sessionId": "s1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "assistant", "model": MODEL, "content": [{"type": "text", "text": "好"}],
                     "usage": {"input_tokens": 100, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0, "output_tokens": 10}}},
        {"type": "user", "timestamp": _local_utc("2026-09-02T03:10:10"), "cwd": "/work/app",
         "sessionId": "s1", "entrypoint": "cli", "isSidechain": False,
         "message": {"role": "user", "content": text}},
    ]


def _write_claude_file(root: Path, text: str) -> Path:
    path = root / ".claude" / "projects" / "proj" / "s1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in _claude_rows(text)) + "\n",
                    encoding="utf-8")
    return path


def test_census_scan_bypass_cache_reparses_and_refreshes(tmp_path, monkeypatch):
    root = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    old_text = "old marker alpha beta gamma"
    new_text = "new marker alpha beta gamma"
    assert len(old_text.encode()) == len(new_text.encode())
    path = _write_claude_file(root, old_text)
    original_parse = census.parse_file
    calls: list[str] = []

    def counting_parse(source, file_path, *, year, tz):
        calls.append(str(file_path))
        return original_parse(source, file_path, year=year, tz=tz)

    monkeypatch.setattr(census, "parse_file", counting_parse)
    moment = datetime(2026, 12, 16, 12, 0, tzinfo=ZONE)
    kw = dict(home=root, year=YEAR, tz=TZ, workers=1, cache=True, now=moment)

    first = census.scan(**kw)
    assert len(calls) == 1
    assert first["scan"]["cache_miss"] >= 1 and first["scan"]["cache_hit"] == 0
    assert any("old marker" in item for item in first["prompt_pool"])

    # 改内容但保持 size / mtime_ns 不变：普通扫描只认指纹，会命中旧缓存；force 重扫必须重新解析。
    st = path.stat()
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in _claude_rows(new_text)) + "\n",
                    encoding="utf-8")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

    second = census.scan(**kw)
    assert len(calls) == 1, "普通扫描应命中旧缓存，不重新解析"
    assert second["scan"]["cache_hit"] == 1 and second["scan"]["cache_miss"] == 0
    assert any("old marker" in item for item in second["prompt_pool"])
    assert all("new marker" not in item for item in second["prompt_pool"])

    forced = census.scan(**kw, bypass_cache=True)
    assert len(calls) == 2, "bypass_cache=True 必须跳过旧缓存重新解析"
    assert forced["scan"]["cache_hit"] == 0 and forced["scan"]["cache_miss"] == 1
    assert any("new marker" in item for item in forced["prompt_pool"])
    assert all("old marker" not in item for item in forced["prompt_pool"])

    after = census.scan(**kw)
    assert len(calls) == 2, "重解析结果已写回缓存，后续普通扫描命中新缓存"
    assert after["scan"]["cache_hit"] == 1 and after["scan"]["cache_miss"] == 0
    assert any("new marker" in item for item in after["prompt_pool"])
    assert all("old marker" not in item for item in after["prompt_pool"])


def test_latest_night_filters_dsh_harness_injected_timestamp(tmp_path):
    real_at = datetime(2026, 9, 2, 3, 10, tzinfo=ZONE).timestamp()
    injected_at = datetime(2026, 9, 2, 4, 24, 45, tzinfo=ZONE).timestamp()
    injected = ("Time sampled while preparing turn 1, step 1: 2026-12-24T04:24:45+08:00[Asia/Shanghai] "
                "Browser time zone for this request")
    real_text = "凌晨把年度报告的核对脚本补齐再睡。"
    real = Session(source="claude", agent="claude", session_id="real", path="/tmp/real.jsonl",
                   started_at=real_at, ended_at=real_at + 60, usage=Usage(input=100), cwd="/work/app",
                   model=MODEL, human=True, turns=1, user_texts=[real_text], user_times=(real_at,))
    polluted = Session(source="dsh", agent="dsh", session_id="dsh-1", path="/tmp/dsh.jsonl.zstd",
                       started_at=injected_at, ended_at=injected_at + 60, usage=Usage(input=100),
                       cwd="/work/app", model="deepseek-chat", human=True, turns=1,
                       user_texts=[injected], user_times=(injected_at,))
    data = census._aggregate(
        [real, polluted], year=YEAR, zone=ZONE, tz_name=TZ, language="zh",
        generated_at="2026-12-16T12:00:00+08:00", files=2, bytes_=2, elapsed_ms=1,
        empty_note="空盘", home=tmp_path / "home", ctx=None)
    night = data["activity"]["latest_night"]
    assert night is not None
    assert night["text"] == real_text and night["local_time"] == "03:10" and night["agent_id"] == "claude"
    assert all("Time sampled while preparing turn" not in item for item in data["prompt_pool"])
    assert "Time sampled while preparing turn" not in json.dumps(data["activity"], ensure_ascii=False)

    only_injected = census._aggregate(
        [polluted], year=YEAR, zone=ZONE, tz_name=TZ, language="zh",
        generated_at="2026-12-16T12:00:00+08:00", files=1, bytes_=1, elapsed_ms=1,
        empty_note="空盘", home=tmp_path / "home", ctx=None)
    assert only_injected["activity"]["latest_night"] is None
    assert only_injected["prompt_pool"] == []
    assert census._strip_harness_injected(injected + "\n" + real_text) == real_text


SAMPLE = ("Time sampled while preparing turn 36, step 1: 2026-11-26T05:00:59+08:00[Asia/Shanghai]\n"
          "Browser time zone for this request: Asia/Shanghai. Interpret otherwise-unqualified dates and times in this zone.\n"
          "Elapsed since the preceding model-visible message: 12m 51s.")


def _night_report(home, *texts):
    end = datetime(2026, 11, 26, 5, 0, tzinfo=ZONE).timestamp()
    times = tuple(end - 60 * i for i in reversed(range(len(texts))))
    session = Session("dsh", "dsh", "night", "", times[0], end, turns=len(texts),
                      user_texts=list(texts), user_times=times)
    return census._aggregate([session], year=YEAR, zone=ZONE, tz_name=TZ, language="zh",
                             generated_at="2026-12-29", files=1, bytes_=0, elapsed_ms=0, empty_note="", home=home)


@pytest.mark.parametrize("callback", [
    "background job bash-66027ff7795b4594 (bash: echo done) finished",
    "background job workflow-045cfae13a9e43af (workflow: audit) finished",
    "Background subagent pwa-edge finished and will do no further work unless you send it more.",
    "Background subagent build failed before it finished.",
    "Background subagent audit failed before it finished. Summary: All checks passed.",
    "[user] Background subagent build was stopped before it finished.",
    "Background subagent audit completed.\nSummary: All checks passed.",
    "Background subagent audit timed out. Status: stopped",
    "[SCHEDULE REMINDER BATCH]\nThis is a scheduled message from the user",
    "[SCHEDULE REMINDER 42] 继续", "[SCHEDULE CHANGE] A scheduled task was changed.",
    "Agent lead sent a message: 继续", "Another Claude Code session sent a message: 好",
    "<cross-session-message from=\"lead\">继续</cross-session-message>",
    "[user] <agent_notification>好</agent_notification>",
    "Briefly inform the user about the task result and perform any follow-up actions (if needed).",
    "Automation: nightly check\nAutomation ID: run\nAutomation memory: memory.md\nLast run: today",
    ".\n\nYou MUST follow these steps in order:\n1. Read the history.",
    "你是服务的第二重值守，定时启动。工作目录在此。本轮目标：核对。",
    SAMPLE, SAMPLE.replace("\n", " "), "[user] " + SAMPLE.replace("12m 51s.", "12m."),
    SAMPLE.splitlines()[0] + " Browser time zone for this request: unavailable.",
])
def test_callbacks_cannot_displace_a_human_at_night(tmp_path, callback):
    data = _night_report(tmp_path, "继续", callback)
    night = data["activity"]["latest_night"]
    assert (night["local_time"], night["text"]) == ("04:59", "继续")
    assert data["prompt_pool"] == ["继续"]
    assert _night_report(tmp_path, callback)["activity"]["latest_night"] is None


@pytest.mark.parametrize("message", ["好", "继续", "现在把1做完吧", "修好了吗", "帮我看看后台任务的值守记录",
                                     "Background subagent audit failed, why?", "Background subagent audit failed. Why?",
                                     "Background subagent audit failed before it finished. What happened?",
                                     "Browser time zone for this request is wrong. Why?",
                                     "Browser time zone for this request: UTC or PST?",
                                     "Time sampled while preparing turn is wrong.",
                                     "你是发布值守，工作目录为 core，本轮目标：修复按钮。", "[user] .user 是什么选择器？"])
def test_night_keeps_even_short_replies_after_metadata(tmp_path, message):
    assert not privacy.is_instruction_like(message)
    assert census._strip_harness_injected(message) == message
    assert census._strip_harness_injected("[user] " + SAMPLE.replace("12m 51s.", "12m.") + " " + message) == message
    assert census._strip_harness_injected(SAMPLE + "\n" + message) == message
    prefix = SAMPLE.splitlines()[0] + " Browser time zone for this request: Asia/Shanghai."
    assert census._strip_harness_injected(prefix + " " + message) == message
    assert census._strip_harness_injected(prefix + message) == message
    data = _night_report(tmp_path, SAMPLE.replace("\n", " ") + " " + message)
    night = data["activity"]["latest_night"]
    assert (night["local_time"], night["text"]) == ("05:00", message)
    assert render.boot_payload(data, {})["census"]["activity"]["latest_night"] == night


@pytest.mark.parametrize(("stored", "expected"), [
    ("[SCHEDULE REMINDER 42] 继续", ""),
    (SAMPLE + "\n[user] Agent lead sent a message: 继续", ""),
    (SAMPLE + "\n继续", "继续"),
])
def test_guest_rerender_cleans_v22_night_text(stored, expected):
    night = {"date": "2026-11-26", "local_time": "05:00", "agent": "DSH", "text": stored}
    payload = {"census": {"censused_with": 22, "empty": False, "activity": {"latest_night": night}}}
    # 用原始旧数据构造内嵌块，不能先交给新版 render_html 清洗。
    old = f'<script id="pam-wrapped-data" type="application/json">{json.dumps(payload)}</script>'
    guest = render.guest_html(old.encode())
    assert guest is not None
    result = json.loads(render._DATA_SCRIPT_RE.search(guest.decode()).group(1))
    assert result["census"]["activity"]["latest_night"] == {**night, "text": expected}


@pytest.mark.parametrize("remaining", [1, 2, 3])
def test_night_excerpt_keeps_only_whole_joined_emoji(tmp_path, remaining):
    prefix = "请" * (census.LATEST_NIGHT_CHARS - remaining)
    data = _night_report(tmp_path, prefix + "👩‍💻继续")
    assert data["activity"]["latest_night"]["text"] == prefix + ("👩‍💻" if remaining == 3 else "")


def test_night_keeps_the_scrubbed_event_not_raw_pool(tmp_path):
    data = _night_report(tmp_path, "发给 hello@example.com 看一下")
    payload = render.boot_payload(data, {})["census"]
    assert payload["activity"]["latest_night"]["text"] == f"发给 {privacy.MASK} 看一下"
    assert "prompt_pool" not in payload
