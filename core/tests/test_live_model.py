# 真模型跑核心链路（live：PAM_LIVE=1 才跑，默认跳过）。每条用例一个临时数据目录里的真 Core，模型走 PAM_LIVE_BASE_URL。
#   PAM_LIVE=1 PAM_LIVE_BASE_URL=http://127.0.0.1:18199/v1 PAM_LIVE_MODEL=qwen3.8-flash-next-gyro-gyro-s \
#     uv run pytest -q -p no:cacheprovider -s tests/test_live_model.py
# 模型服务是共用的（daheng Strata 同时服务 daheng 自己的 Core）：provider 并发限 2，整轮上游请求数到 PAM_LIVE_MAX_REQUESTS（默认 150）就跳过剩下的用例。
# 每条用例的耗时、首字时间、prompt / completion tokens 汇总写到仓库根目录 .xj-cursor/live-model-run-<时间>.md（不入库）。
# 每次发给模型的完整输入写到 .xj-cursor/live-model-requests-<时间>.jsonl（不入库），每行带用例名。
from __future__ import annotations

import asyncio
import inspect
import io
import json
import os
import re
import time
from pathlib import Path

import pytest

from conftest import TEST_LOCAL_TOKEN, close_app, drain_heavy
from pam.app import App
from pam.conf.config import QWEN, ROLES, Provider, load_config
from pam.model import llm as llm_module
from pam.model.llm import LLMError
from test_conn_protocol import hello
from test_gateway import WS, client, login  # noqa: F401  （client 是夹具，依赖本文件的 app）

pytestmark = pytest.mark.live

BASE_URL = os.environ.get("PAM_LIVE_BASE_URL", "http://127.0.0.1:18199/v1")
MODEL = os.environ.get("PAM_LIVE_MODEL", QWEN)
MAX_REQUESTS = int(os.environ.get("PAM_LIVE_MAX_REQUESTS", "150"))
PROVIDER_CONCURRENCY = 2
TURN_TIMEOUT_S = 240.0
REPO_ROOT = Path(__file__).resolve().parents[2]

START, DONE, PATCH, TURN_DONE = "delta.message_start", "delta.message_done", "delta.message_patch", "delta.turn_done"


class RequestBudget:
    """整轮上游请求计数（LLMClient._once 每次调用算一次）、同时在途的最大值，以及每次请求带的 response_format。"""

    def __init__(self) -> None:
        self.total = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.response_formats: list[dict | None] = []


BUDGET = RequestBudget()
RESULTS: dict[str, dict] = {}
# 每次发给模型的完整输入（系统提示、历史、工具结果、工具定义）逐行存下：模型跑偏时能对着它查输入里有没有线索。模型服务自己的日志只记 token 数，不记内容。
REQUEST_CAPTURE_PATH = REPO_ROOT / ".xj-cursor" / f"live-model-requests-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
CURRENT_TEST_NAME = {"name": ""}


class OutcomeCollector:
    """pytest 插件：记下每条用例 call 阶段的结果和失败原文，给汇总报告用。"""

    def pytest_runtest_logreport(self, report):
        if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
            entry = RESULTS.setdefault(report.nodeid.rsplit("::", 1)[-1], {})
            entry["outcome"] = report.outcome
            if report.failed:
                entry["error"] = str(report.longrepr)[-3000:]
            elif report.skipped:
                entry["error"] = str(report.longrepr[-1]) if isinstance(report.longrepr, tuple) else str(report.longrepr)


@pytest.fixture(scope="module", autouse=True)
def live_report(request):
    collector = OutcomeCollector()
    request.config.pluginmanager.register(collector, "live-model-outcomes")
    started_at = time.strftime("%Y%m%d-%H%M%S")
    yield
    request.config.pluginmanager.unregister(collector)
    write_report(started_at)


@pytest.fixture
def app(tmp_path: Path, request, monkeypatch):
    """真模型的 App：provider 指向 PAM_LIVE_BASE_URL，所有角色用 PAM_LIVE_MODEL，按默认配置关 thinking、用 json_schema 交结构化结果。"""
    if BUDGET.total >= MAX_REQUESTS:
        pytest.skip(f"整轮上游请求已到 {BUDGET.total}（上限 {MAX_REQUESTS}），不再跑")
    cfg = load_config(tmp_path / "pam")
    cfg.providers = [Provider("live-strata", BASE_URL, None, [MODEL], concurrency=PROVIDER_CONCURRENCY)]
    for role in ROLES:
        cfg.models[role] = MODEL
    if MODEL != QWEN:
        cfg.fallback = [MODEL]
    cfg.model_options.setdefault(MODEL, {"chat_template_kwargs": {"enable_thinking": False}})
    cfg.structured_output.setdefault(MODEL, "json_schema")
    cfg.include_machine_status = False
    cfg.relay_auto = False
    cfg.engine_autosetup = False
    cfg.approval_timeout_s = 30
    for marker in request.node.iter_markers("cfg"):
        for field_name, value in marker.kwargs.items():
            setattr(cfg, field_name, value)
    policies_dir = cfg.data_dir / "design" / "policies"
    policies_dir.mkdir(parents=True, exist_ok=True)
    # 设置 › 模型「思考模式」默认开会把 chat 角色的 enable_thinking 改写成 true；这里按默认配置的写法关掉
    (policies_dir / "trace.toml").write_text("[thinking]\ndefault_on = false\n", encoding="utf-8")
    install_request_counter(monkeypatch)
    CURRENT_TEST_NAME["name"] = request.node.name
    live_app = App(cfg)
    live_app.local_token = TEST_LOCAL_TOKEN
    live_app.init()
    live_app.ws.flush()
    yield live_app
    drain_heavy(live_app)
    close_app(live_app)


def install_request_counter(monkeypatch) -> None:
    original_once = llm_module.LLMClient._once
    once_signature = inspect.signature(original_once)

    async def counted_once(self, *args, **kwargs):
        if BUDGET.total >= MAX_REQUESTS:
            raise LLMError(f"live 用例的上游请求预算用完（{MAX_REQUESTS}）", None, "config")
        bound = once_signature.bind(self, *args, **kwargs)
        BUDGET.response_formats.append(bound.arguments.get("response_format"))
        capture_request(bound.arguments)
        BUDGET.total += 1
        BUDGET.in_flight += 1
        BUDGET.max_in_flight = max(BUDGET.max_in_flight, BUDGET.in_flight)
        try:
            return await original_once(self, *args, **kwargs)
        finally:
            BUDGET.in_flight -= 1

    monkeypatch.setattr(llm_module.LLMClient, "_once", counted_once)


def capture_request(call_arguments: dict) -> None:
    record = {
        "test": CURRENT_TEST_NAME["name"],
        "ts": time.time(),
        "model": call_arguments.get("model"),
        "response_format": call_arguments.get("response_format"),
        "messages": call_arguments.get("messages"),
        "tools": call_arguments.get("tools"),
    }
    REQUEST_CAPTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with REQUEST_CAPTURE_PATH.open("a", encoding="utf-8") as capture_file:
        capture_file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


@pytest.fixture
def metrics(app, request):
    """每条用例的耗时、请求数和 usage 表里的 tokens / 首字时间，用例收尾时记进 RESULTS。"""
    record: dict = {"notes": []}
    requests_before = BUDGET.total
    started = time.monotonic()
    yield record
    rows = app.db.all("SELECT role, status, prompt_tokens, completion_tokens, estimated, ttft_ms, dur_ms FROM usage ORDER BY id")
    ttfts = [row["ttft_ms"] for row in rows if row["ttft_ms"] is not None]
    entry = RESULTS.setdefault(request.node.name, {})
    entry.update(
        seconds=round(time.monotonic() - started, 1),
        requests=BUDGET.total - requests_before,
        usage_rows=len(rows),
        prompt_tokens=sum(int(row["prompt_tokens"] or 0) for row in rows),
        completion_tokens=sum(int(row["completion_tokens"] or 0) for row in rows),
        estimated_rows=sum(1 for row in rows if row["estimated"]),
        first_ttft_ms=ttfts[0] if ttfts else None,
        max_ttft_ms=max(ttfts) if ttfts else None,
        roles=sorted({str(row["role"]) for row in rows}),
        notes=record["notes"],
        client_first_text_ms=record.get("client_first_text_ms"),
    )


# ---------- 经网关的 v2 读者连接跑一个回合 ----------
async def open_reader(client, app):  # noqa: F811
    token = (await login(client, app))["access_token"]
    connection, hello_ok = await hello(client, token, stream_modes=["v2"], connection_role="reader")
    assert hello_ok.get("type") == "hello_ok", hello_ok
    return connection


def streamed_text_of(frames: list[dict], message_id: str) -> str:
    """快照里的前缀 + 之后按字节偏移接上的 stream.frame（同 test_resume_disconnect.texts）。"""
    text = ""
    for frame in frames:
        if frame.get("message_id") != message_id:
            continue
        if "channels" in frame and "text" in frame["channels"]:
            text = frame["channels"]["text"]["text"]
        elif frame.get("type") == "stream.frame" and frame.get("channel") == "text" and frame.get("start") == len(text.encode("utf-8")):
            text += frame["text"]
    return text


async def run_turn(connection, text: str, *, session_id: str | None = None, side: bool = False, record: dict | None = None) -> dict:
    """发一句话，见到助手 message_start 就取快照订阅，等到这个会话的 turn_done；回各条助手消息的流式正文和终态。"""
    params: dict = {"text": text}
    if side:
        params["side"] = True
    elif session_id:
        params["session_id"] = session_id
    first_index = len(connection.frames)
    sent_at = time.monotonic()
    ack = await connection.req("chat.stream", params, timeout=30)
    assert ack.get("ok"), ack
    sid = ack["result"]["session_id"]
    subscribed: list[str] = []
    first_text_at: float | None = None
    deadline = sent_at + TURN_TIMEOUT_S

    def frames_since_start() -> list[dict]:
        return connection.frames[first_index:]

    while True:
        for frame in frames_since_start():
            payload = frame.get("payload") or {}
            if frame.get("event") == START and payload.get("session_id") == sid and payload.get("role") == "assistant" \
                    and payload["message_id"] not in subscribed:
                subscribed.append(payload["message_id"])
                snapshot = await connection.req("chat.stream.snapshot", {"session_id": sid, "message_id": payload["message_id"],
                                                                         "request_id": f"live-{payload['message_id']}"}, timeout=30)
                if snapshot.get("ok"):
                    connection.frames.append(snapshot["result"])
            if first_text_at is None and frame.get("type") == "stream.frame" and frame.get("channel") == "text" and frame.get("message_id") in subscribed:
                first_text_at = time.monotonic()
        turn_done = next((f for f in frames_since_start() if f.get("event") == TURN_DONE and (f.get("payload") or {}).get("session_id") == sid), None)
        if turn_done is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"{TURN_TIMEOUT_S:.0f} 秒内等不到 turn_done；最近的帧 {[f.get('event') or f.get('type') for f in connection.frames[-15:]]}")
        known = len(connection.frames)
        await connection.until(lambda _frame: len(connection.frames) > known, timeout=remaining)
    if record is not None and first_text_at is not None:
        record.setdefault("client_first_text_ms", int((first_text_at - sent_at) * 1000))
    frames = frames_since_start()
    done_by_message = {f["payload"]["message_id"]: f["payload"] for f in frames if f.get("event") == DONE and f["payload"].get("session_id", sid) == sid}
    return {
        "session_id": sid,
        "message_ids": subscribed,
        "streamed": {mid: streamed_text_of(frames, mid) for mid in subscribed},
        "done": done_by_message,
        "turn_done": turn_done["payload"],
        "seconds": round(time.monotonic() - sent_at, 1),
    }


def final_reply(turn: dict) -> tuple[str, str]:
    """最后一条有正文的助手消息：（message_id，流式拼出来的正文）。"""
    for message_id in reversed(turn["message_ids"]):
        if turn["streamed"].get(message_id, "").strip():
            return message_id, turn["streamed"][message_id]
    return (turn["message_ids"][-1] if turn["message_ids"] else ""), ""


def tool_names(app, sid: str) -> list[str]:
    names = []
    for row in app.db.all("SELECT tool_calls FROM messages WHERE session_id=? AND tool_calls IS NOT NULL AND tool_calls!='' ORDER BY created_at, rowid", (sid,)):
        for call in json.loads(row["tool_calls"] or "[]") or []:
            function = call.get("function") or {}
            name = (call.get("name") or function.get("name") or "").replace("__", ".")
            raw_arguments = call.get("arguments") or function.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else dict(raw_arguments)
            except (ValueError, TypeError):
                arguments = {}
            action = arguments.get("action") if isinstance(arguments, dict) else None
            names.append(f"{name}.{action}" if action else name)  # 线上是按动作合并的工具（file + action=read），展开成 file.read
    return names


def model_steps(app, sid: str) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM usage WHERE session_id=? AND role='chat' AND status='ok'", (sid,))["n"]


def chinese_ratio(text: str) -> float:
    visible = [ch for ch in text if not ch.isspace()]
    return sum(1 for ch in visible if "\u4e00" <= ch <= "\u9fff") / max(1, len(visible))


# ---------- a. 普通聊天一个回合 ----------
async def test_a_plain_chat_turn_via_v2_reader(client, app, metrics):  # noqa: F811
    connection = await open_reader(client, app)
    try:
        turn = await run_turn(connection, "用两句话介绍一下杭州西湖，不要用列表。", side=True, record=metrics)
    finally:
        await connection.ws.close()
    sid = turn["session_id"]
    message_id, streamed = final_reply(turn)
    metrics["notes"].append(f"回复 {len(streamed)} 字：{streamed[:60]!r}")
    assert streamed.strip(), turn
    done = turn["done"].get(message_id)
    assert done is not None, f"没有收到 {message_id} 的 delta.message_done：{list(turn['done'])}"
    metrics["notes"].append(f"message_done.status={done.get('status')} turn_done={json.dumps(turn['turn_done'], ensure_ascii=False)[:160]}")
    assert done.get("status") == "complete", done  # CONTRACT：message_done.status 是 complete / tool_calls / …，回合的 done 在 turn_done
    assert turn["turn_done"].get("status") == "done", turn["turn_done"]
    stored = app.db.one("SELECT content FROM messages WHERE message_id=?", (message_id,))
    assert stored and stored["content"].strip() == streamed.strip()
    usage_rows = app.db.all("SELECT prompt_tokens, completion_tokens, estimated FROM usage WHERE session_id=? AND role='chat' AND status='ok'", (sid,))
    assert usage_rows, "回合没有记 usage"
    assert all(int(row["prompt_tokens"] or 0) > 0 and int(row["completion_tokens"] or 0) > 0 and not row["estimated"] for row in usage_rows), usage_rows


# ---------- b. 工具调用回合 ----------
async def test_b_tool_call_turn_reads_workspace_file(client, app, metrics):  # noqa: F811
    app.ws.write("notes/live_secret.md", "# 暗号\n\n今天的暗号是：青柠-4127。\n")
    connection = await open_reader(client, app)
    try:
        turn = await run_turn(connection, "请用读文件的工具读取工作区里的 notes/live_secret.md，然后告诉我里面写的暗号是什么。", side=True, record=metrics)
    finally:
        await connection.ws.close()
    sid = turn["session_id"]
    names = tool_names(app, sid)
    _, reply = final_reply(turn)
    metrics["notes"].append(f"工具：{names}；回复：{reply[:80]!r}")
    assert any(name in ("file.read", "file.get") or name.startswith("file.") for name in names), names
    tool_results = app.db.all("SELECT content FROM messages WHERE session_id=? AND role='tool'", (sid,))
    assert any("4127" in (row["content"] or "") for row in tool_results), "工具结果没有交回文件内容"
    assert "4127" in reply, reply


# ---------- c. 多步回合加步数预算 ----------
@pytest.mark.cfg(max_steps=6)
async def test_c_multi_step_tool_loop_finishes_within_budget(client, app, metrics):  # noqa: F811
    app.ws.write("notes/step1.md", "# 第一步\n\n这里没有答案。下一步请读取 notes/step2.md。\n")
    app.ws.write("notes/step2.md", "# 第二步\n\n最终答案：仓库房间号是 B-7731。\n")
    connection = await open_reader(client, app)
    try:
        turn = await run_turn(connection, "先读取 notes/step1.md，按里面的指引继续读下一个文件，最后告诉我仓库房间号。必须用读文件的工具，不要猜。",
                              side=True, record=metrics)
    finally:
        await connection.ws.close()
    sid = turn["session_id"]
    names = tool_names(app, sid)
    steps = model_steps(app, sid)
    _, reply = final_reply(turn)
    metrics["notes"].append(f"模型步数 {steps}（预算 {app.cfg.max_steps}），工具：{names}；回复：{reply[:80]!r}")
    assert len([name for name in names if name.startswith("file.")]) >= 2, names
    assert steps >= 3, steps
    assert steps <= app.cfg.max_steps
    final_done = turn["done"].get(final_reply(turn)[0]) or {}
    assert final_done.get("status") == "complete", final_done
    assert turn["turn_done"].get("status") == "done", turn["turn_done"]
    assert "7731" in reply, reply


# ---------- d. 压缩 ----------
FACT_EXCHANGES = [
    ("先记一下：我女儿叫林小满，今年七岁，在读小学一年级。", "好的，记住了：你女儿林小满，七岁，小学一年级。"),
    ("我的车是一辆白色的比亚迪海豹，车牌号京A·7Q9K2。", "明白，白色比亚迪海豹，车牌京A·7Q9K2。"),
]
FILLER_TOPICS = ["周末想去郊外徒步，路线怎么选比较好", "最近在学做红烧肉，火候总掌握不好", "想给阳台种点香草，薄荷和罗勒哪个好养",
                 "下个月要搬家，打包的顺序有什么讲究", "孩子写作业拖拉，有什么温和的办法"]


def seed_long_history(app, sid: str) -> None:
    """不调模型，直接往会话里写一段够长的历史（压缩只看历史，不看历史是怎么来的）。"""
    filler_answer = "这个可以分几步来看：先想清楚目标和时间，再按轻重缓急排顺序，最后留一点余量应对意外。" * 8
    exchanges = FACT_EXCHANGES + [(f"聊点别的：{topic}？", filler_answer) for topic in FILLER_TOPICS]
    for user_text, assistant_text in exchanges:
        app.session_store.add_message(sid, "user", user_text)
        app.session_store.add_message(sid, "assistant", assistant_text)


async def test_d_compaction_summary_then_recall(client, app, metrics):  # noqa: F811
    policies_dir = app.cfg.data_dir / "design" / "policies"
    (policies_dir / "context.toml").write_text("[compaction]\ntrigger_chars = 1200\nkeep_recent = 2\n", encoding="utf-8")
    sid = app.session_store.new_session("side", title="live 压缩")
    seed_long_history(app, sid)
    info = await app.agent.maybe_compact(sid)
    metrics["notes"].append(f"maybe_compact -> {json.dumps(info, ensure_ascii=False, default=str)[:200]}")
    assert info and not info.get("failed") and info.get("compacted", 0) > 0, info
    compaction = app.db.one("SELECT summary_text, replaced FROM compactions WHERE session_id=?", (sid,))
    summary = compaction["summary_text"]
    metrics["notes"].append(f"摘要 {len(summary)} 字，中文占比 {chinese_ratio(summary):.0%}：{summary[:120]!r}")
    assert summary.strip() and chinese_ratio(summary) >= 0.3, summary
    compacted = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND compacted=1", (sid,))["n"]
    assert compacted == compaction["replaced"] > 0
    assert "小满" in summary, "摘要里没有早前的事实（女儿名字），回忆这一步只能靠记忆刷写"
    connection = await open_reader(client, app)
    try:
        turn = await run_turn(connection, "我女儿叫什么名字？只回答名字。", session_id=sid, record=metrics)
    finally:
        await connection.ws.close()
    _, reply = final_reply(turn)
    metrics["notes"].append(f"压缩后回忆：{reply[:80]!r}")
    assert "小满" in reply, reply


# ---------- e. 结构化输出（memory.forget_judge，json_schema 管线步骤） ----------
async def test_e_structured_output_forget_judge(app, metrics):
    from pam.datalife import cascade

    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES"
                  "('clm_ex','fact','用户的前任叫阿杰','live','我前任叫阿杰','kept','r',1),"
                  "('clm_coffee','preference','用户每天早上喝一杯美式咖啡','live','我每天早上喝美式','kept','r',1)")
    snapshot = {"text": "用户：我前任叫阿杰，这条消息我删了，以后别再记着他。",
                "claims": [{"claim_id": "clm_ex", "text": "用户的前任叫阿杰"}, {"claim_id": "clm_coffee", "text": "用户每天早上喝一杯美式咖啡"}],
                "people": []}
    formats_before = len(BUDGET.response_formats)
    result = await cascade.judge_forget(app, snapshot)
    sent_formats = [fmt for fmt in BUDGET.response_formats[formats_before:] if fmt]
    metrics["notes"].append(f"judge_forget -> {result}；response_format 类型：{[fmt.get('type') for fmt in sent_formats]}")
    # memory.forget_judge 在 llm_kinds 里没有 require=["json_schema"]：按设计走提示词方式要 JSON、本地 llm_json.extract 解析（json_schema 路径见用例 f）
    assert result.get("judged") is True, result
    retracted = {row["claim_id"] for row in app.db.all("SELECT claim_id FROM memory_claims WHERE status!='kept'")}
    metrics["notes"].append(f"被撤回的记忆：{sorted(retracted)}")
    assert "clm_coffee" not in retracted


# ---------- f. 媒体识别统一入口 ----------
def make_test_image() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (480, 240), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((20, 40, 180, 200), fill="red")
    try:
        font = ImageFont.load_default(size=48)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((210, 90), "CODE 4127", fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def test_f_media_recognition_unified_entry(client, app, metrics):  # noqa: F811
    from pam.ingest import recognition
    from test_uploads import upload

    token = (await login(client, app))["access_token"]
    formats_before = len(BUDGET.response_formats)
    response = await upload(client, token, ("live-test.png", make_test_image(), "image/png"))
    file_id = (await response.json())["files"][0]["file_id"]
    for _ in range(600):
        found = recognition.result_for(app, recognition.UPLOAD, file_id)
        if found and found["status"] != recognition.QUEUED:
            break
        kicked = recognition._KICKED.get(id(app))
        if kicked is not None and not kicked.done():
            await asyncio.wait_for(asyncio.shield(kicked), 180)
        else:
            await asyncio.sleep(0.2)
    found = recognition.result_for(app, recognition.UPLOAD, file_id)
    metrics["notes"].append(f"media_results：{ {k: found[k] for k in ('status', 'text', 'caption', 'sensitive', 'error', 'attempts')} if found else None }")
    assert found is not None, "上传的图片没有进识别队列"
    assert found["status"] == recognition.DONE, found
    assert (found["caption"] or found["text"]).strip(), found
    sent_types = [(fmt or {}).get("type") for fmt in BUDGET.response_formats[formats_before:]]
    metrics["notes"].append(f"识别期间各次请求的 response_format：{sent_types}")
    assert "json_schema" in sent_types, "识别这一步没有按 json_schema 交结构化结果"
    if "4127" not in (found["text"] or ""):
        metrics["notes"].append("图上的字没有识别出 4127（只记录，不判失败）")


# ---------- g. 遗忘：删 a 那样的一条回复 ----------
async def test_g_forget_message_removes_body_and_stream_events(client, app, metrics):  # noqa: F811
    connection = await open_reader(client, app)
    try:
        turn = await run_turn(connection, "用一句话说说秋天的桂花。", side=True, record=metrics)
        sid = turn["session_id"]
        message_id, streamed = final_reply(turn)
        assert streamed.strip()
        events_before = app.db.all("SELECT type FROM events WHERE session_id=? AND payload LIKE ?", (sid, f"%{message_id}%"))
        metrics["notes"].append(f"删除前引用这条的事件：{sorted({row['type'] for row in events_before})}")
        deleted = await connection.req("messages.delete", {"message_id": message_id}, timeout=120)
        assert deleted.get("ok"), deleted
    finally:
        await connection.ws.close()
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (message_id,))
    leftovers = app.db.all("SELECT type, payload FROM events WHERE session_id=? AND type IN (?,?,?) AND payload LIKE ?",
                           (sid, DONE, PATCH, START, f"%{message_id}%"))
    metrics["notes"].append(f"删除后残留：{[row['type'] for row in leftovers]}")
    assert not leftovers, leftovers
    body_hits = app.db.all("SELECT type FROM events WHERE payload LIKE ?", (f"%{streamed.strip()[:20]}%",))
    assert not body_hits, f"正文还留在补推表：{[row['type'] for row in body_hits]}"


# ---------- h. 首字超时与断流 ----------
async def start_blackhole() -> tuple[asyncio.AbstractServer, int]:
    """接受连接、从不回话的本机端口：当作「排队卡住、一直不出第一块」的那条路。"""
    held: list[asyncio.StreamWriter] = []

    async def hold(reader, writer):
        held.append(writer)
        await asyncio.Event().wait()

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_h_first_token_timeout_raises_real_llm_error(app, metrics):
    server, port = await start_blackhole()
    try:
        app.cfg.providers = [Provider("live-strata", BASE_URL, None, [MODEL], concurrency=PROVIDER_CONCURRENCY),
                             Provider("blackhole", f"http://127.0.0.1:{port}/v1", None, [MODEL])]
        app.cfg.probe_ttl_s = 0
        app.cfg.max_retries = 0
        app.cfg.fallback = []
        app.cfg.first_token_timeout_s = 0.05
        app.cfg.solo_first_token_timeout_s = 0.05
        requests_before = BUDGET.total
        started = time.monotonic()
        with llm_module.foreground(True):
            with pytest.raises(LLMError) as caught:
                await app.llm.chat([{"role": "user", "content": "你好，介绍一下你自己。"}], role="chat")
        error = caught.value
        metrics["notes"].append(f"首字超时：{type(error).__name__} kind={error.kind} 用时 {time.monotonic() - started:.2f}s "
                                f"请求 {BUDGET.total - requests_before} 次：{str(error)[:160]}")
        assert error.kind == "timeout", (error.kind, str(error))
        assert BUDGET.total - requests_before >= 2, "真模型那条路没有被尝试"
    finally:
        server.close()


async def test_h_stream_cut_by_total_timeout_raises_real_llm_error(app, metrics):
    app.cfg.max_retries = 0
    app.cfg.fallback = []
    received: list[str] = []

    async def on_text(chunk: str) -> None:
        received.append(chunk)

    started = time.monotonic()
    with pytest.raises(LLMError) as caught:
        await app.llm.chat([{"role": "user", "content": "请写一篇一千字左右的散文，题目是《雨后的城市》。"}], role="tasks",
                           on_text=on_text, timeout_s=2.0, max_tokens=1500)
    error = caught.value
    partial = "".join(received)
    metrics["notes"].append(f"断流：{type(error).__name__} kind={error.kind} 用时 {time.monotonic() - started:.2f}s，断前已收 {len(partial)} 字")
    assert error.kind == "timeout", (error.kind, str(error))
    failed_rows = app.db.all("SELECT status, completion_tokens, estimated FROM usage WHERE status='failed'")
    metrics["notes"].append(f"断流后记账：{[dict(row) for row in failed_rows]}")
    if partial:
        assert failed_rows, "已经流出的字没有按估算记一笔 failed"


# ---------- i. 本批修复在真模型回合里生效：握手分角色、control 只拿 RPC 不拿正文、旧版 hello 被拒 ----------
CLIENT_TOO_OLD_CLOSE = 4426


async def connect_with(client, token: str, node_id: str, declaration: dict) -> tuple[WS, dict]:  # noqa: F811
    connection = WS(await client.ws_connect("/v1/ws"))
    await connection.send({"type": "hello", "access_token": token, "node_id": node_id, "platform": "macos", "last_seq": 0, **declaration})
    first_reply = await connection.until(lambda frame: frame.get("type") in ("hello_ok", "error"))
    return connection, first_reply


async def test_i_fixes_applied_in_real_turn(client, app, metrics):  # noqa: F811
    legacy_token = (await login(client, app, node_id="legacy-node"))["access_token"]
    legacy, legacy_reply = await connect_with(client, legacy_token, "legacy-node", {})
    close_message = await legacy.ws.receive()
    metrics["notes"].append(f"旧版 hello：{legacy_reply.get('type')} code={(legacy_reply.get('error') or {}).get('code', legacy_reply.get('code'))} "
                            f"关闭码 {legacy.ws.close_code}")
    assert legacy_reply.get("type") == "error", legacy_reply
    assert "client_too_old" in json.dumps(legacy_reply), legacy_reply
    assert legacy.ws.close_code == CLIENT_TOO_OLD_CLOSE or close_message.data == CLIENT_TOO_OLD_CLOSE, (legacy.ws.close_code, close_message)

    control_token = (await login(client, app, node_id="control-node"))["access_token"]
    control, control_reply = await connect_with(client, control_token, "control-node", {"connection_role": "control"})
    assert control_reply.get("type") == "hello_ok", control_reply
    reader = await open_reader(client, app)
    try:
        devices = await control.req("devices.list")
        assert devices["ok"], devices

        turn = await run_turn(reader, "用一句话说说秋天的北京。", side=True, record=metrics)
        sid = turn["session_id"]
        message_id, reply = final_reply(turn)
        metrics["notes"].append(f"reader 流式正文 {len(reply)} 字：{reply[:60]!r}")
        assert reply.strip(), turn
        assert turn["turn_done"].get("status") == "done", turn["turn_done"]

        await control.until(lambda frame: frame.get("event") == TURN_DONE and (frame.get("payload") or {}).get("session_id") == sid, timeout=30)
        leaked = [frame for frame in control.frames
                  if frame.get("type") in ("stream.frame", "stream.snapshot") or frame.get("event") in ("delta.text_append", "delta.reasoning")]
        metrics["notes"].append(f"control 收到的正文帧：{len(leaked)}")
        assert not leaked, leaked
        control_snapshot = await control.req("chat.stream.snapshot", {"session_id": sid, "message_id": message_id, "request_id": "live-control"})
        assert control_snapshot["ok"] is False and control_snapshot["error"]["code"] == "stream_client_required", control_snapshot

        history = await control.req("chat.history", {"session_id": sid}, timeout=10)
        assert history["ok"], history
        history_text = json.dumps(history["result"], ensure_ascii=False)
        metrics["notes"].append(f"control 经 chat.history 取到回复：{reply.strip()[:20] in history_text}")
        assert reply.strip()[:20] in history_text, "control 回合结束后取不到正文"
    finally:
        await control.ws.close()
        await reader.ws.close()


# ---------- 汇总报告 ----------
def write_report(started_at: str) -> None:
    if not RESULTS:
        return
    out_dir = REPO_ROOT / ".xj-cursor"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"live-model-run-{started_at}.md"
    lines = [f"# 真模型核心链路 live 跑数（{started_at}）", "",
             f"- 模型：`{MODEL}` @ `{BASE_URL}`，provider 并发 {PROVIDER_CONCURRENCY}",
             f"- 整轮上游请求：{BUDGET.total}（上限 {MAX_REQUESTS}），同时在途最大 {BUDGET.max_in_flight}", "",
             "| 用例 | 结果 | 耗时 s | 请求数 | usage 行 | prompt_tokens | completion_tokens | 估算行 | 首个 ttft ms | 最大 ttft ms | 端上首字 ms | 角色 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    total_prompt = total_completion = 0
    for name, entry in RESULTS.items():
        total_prompt += entry.get("prompt_tokens", 0)
        total_completion += entry.get("completion_tokens", 0)
        lines.append(f"| {name} | {entry.get('outcome', '?')} | {entry.get('seconds', '')} | {entry.get('requests', '')} | {entry.get('usage_rows', '')} | "
                     f"{entry.get('prompt_tokens', '')} | {entry.get('completion_tokens', '')} | {entry.get('estimated_rows', '')} | "
                     f"{entry.get('first_ttft_ms', '')} | {entry.get('max_ttft_ms', '')} | {entry.get('client_first_text_ms', '')} | "
                     f"{', '.join(entry.get('roles', []))} |")
    lines.append(f"| **合计** | | | {BUDGET.total} | | {total_prompt} | {total_completion} | | | | | |")
    lines += ["", "## 逐条记录", ""]
    for name, entry in RESULTS.items():
        lines.append(f"### {name}（{entry.get('outcome', '?')}）")
        lines += [f"- {note}" for note in entry.get("notes", [])]
        if entry.get("error"):
            lines += ["", "```text", re.sub(r"\x1b\[[0-9;]*m", "", entry["error"]), "```"]
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[live] 汇总写到 {path}")
