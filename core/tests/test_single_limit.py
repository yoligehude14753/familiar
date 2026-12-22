# 任务 05：图片、最终请求预算和工具结果各只有一处限制。
# 运行：cd core && UV_OFFLINE=1 uv run pytest tests/test_single_limit.py -q
# 依赖：现有 pytest 夹具和离线 MockTransport，不连接模型或启动服务。
import json
from types import SimpleNamespace

import httpx
import pytest

from pam.base import textread
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, Tool, ToolContext
from pam.model import context_budget
from pam.model.llm import CtxLimit, LLMClient, LLMError
from pam.model.tokens import estimate_budget
from pam.turn.turn_prompt import PromptBuilder
from test_llm_stream_edge_cases import cfg  # noqa: F401  复用离线模型来源夹具


def image_rows(counts):
    return [{"role": "user", "content": f"图{i}", "meta": json.dumps({"attachments": [
        {"kind": "image", "upload_id": f"{i}-{j}"} for j in range(count)]})} for i, count in enumerate(counts)]


def image_messages(monkeypatch, counts):
    monkeypatch.setattr("pam.ingest.uploads.describe", lambda *a, **kw: "附件说明")
    uploads = SimpleNamespace(image_block=lambda a: {"type": "image_url", "image_url": {"url": "https://image.example/" + a["upload_id"]}})
    return PromptBuilder.to_openai(image_rows(counts), uploads)


@pytest.mark.parametrize("counts,expected", [([1, 1, 1, 2], [1, 1, 1, 2]), ([1, 1, 1, 1, 1], [0, 1, 1, 1, 1])])
def test_image_window_is_decided_during_encoding(monkeypatch, counts, expected):
    messages = image_messages(monkeypatch, counts)
    assert [sum(p.get("type") == "image_url" for p in m["content"]) if isinstance(m["content"], list) else 0 for m in messages] == expected


def fixed_budget(monkeypatch, window, reserve=100):
    monkeypatch.setattr(context_budget, "budget_for", lambda *a: SimpleNamespace(window=window, reserve=reserve))


def response():
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=
                         'data: {"choices":[{"delta":{"content":"好了。"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')


@pytest.mark.parametrize("fixed", ["system", "tools", "response_format", "max_tokens"])
async def test_final_fixed_overflow_never_sends_or_learns(cfg, monkeypatch, fixed):
    fixed_budget(monkeypatch, 1000)
    calls = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: calls.append(req) or response()))
    messages = [{"role": "user", "content": "问"}]
    kwargs = {}
    if fixed == "system":
        messages.insert(0, {"role": "system", "content": "长" * 2000})
    elif fixed == "tools":
        kwargs["tools"] = [{"type": "function", "function": {"name": "t", "description": "长" * 2000}}]
    elif fixed == "response_format":
        kwargs["response_format"] = {"type": "json_schema", "json_schema": {"description": "长" * 2000}}
    else:
        kwargs["max_tokens"] = 1000
    try:
        with pytest.raises(LLMError) as err:
            await llm.chat(messages, **kwargs)
        assert err.value.kind == "too_long" and "window 1000" in str(err.value)
        assert not calls and not llm._ctx_learned
    finally:
        await llm.aclose()


async def test_unknown_ctx_limit_still_checks_and_small_request_sends(cfg, monkeypatch):
    fixed_budget(monkeypatch, 1000)
    calls = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: calls.append(req) or response()))
    assert llm.ctx_limit(cfg.model_for("chat")) is CtxLimit.UNKNOWN
    try:
        await llm.chat([{"role": "user", "content": "短"}])
        with pytest.raises(LLMError, match="too long"):
            await llm.chat([{"role": "user", "content": "长" * 2000}])
        assert len(calls) == 1
    finally:
        await llm.aclose()


async def test_expanded_attachments_count_at_final_body(cfg, monkeypatch):
    fixed_budget(monkeypatch, 4000)
    messages = image_messages(monkeypatch, [1])
    monkeypatch.setattr("pam.base.image_fit.fit_messages", lambda messages, *args: messages)
    calls = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: calls.append(req) or response()))
    try:
        # 绕过视觉服务商路由，直接验证发包前的最终正文；附件已经展开成 4096-token 图片块。
        with pytest.raises(LLMError) as err:
            await llm._once_body("https://model.example", None, cfg.model_for("chat"), messages, None,
                                 None, None, None, None, None, None, False, None, cfg.providers[0], None)
        assert err.value.kind == "too_long" and not calls
    finally:
        await llm.aclose()


def exchange(call_id, content):
    return [{"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": call_id, "content": content}]


async def test_final_trim_keeps_whole_tool_groups_and_counts_note(cfg, monkeypatch):
    fixed_budget(monkeypatch, 1800)
    seen = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: seen.append(json.loads(req.content)) or response()))
    messages = [{"role": "system", "content": "固定"}, {"role": "user", "content": "问题"}]
    messages += exchange("old", "旧" * 2000) + exchange("new", "完整正文" * 30)
    try:
        await llm.chat(messages)
        body = seen[0]
        assert [m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"] == ["new"]
        assert next(m["content"] for m in body["messages"] if m["role"] == "tool") == "完整正文" * 30
        assert any("没带上更早的 2 条消息" in str(m["content"]) for m in body["messages"])
        assert estimate_budget(body["messages"], body.get("tools"), request_fields={k: v for k, v in body.items() if k not in ("messages", "tools")}) <= 1700
        assert messages[3]["content"] == "旧" * 2000
    finally:
        await llm.aclose()


@pytest.mark.parametrize("with_tools", [True, False])
async def test_upstream_context_learning_reuses_final_check(cfg, with_tools):
    calls = []

    def handler(req):
        calls.append(json.loads(req.content))
        if len(calls) == 1:
            return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        return response()

    llm = LLMClient(cfg, transport=httpx.MockTransport(handler))
    messages = [{"role": "user", "content": "问题"}]
    messages += exchange("old", "长" * 8000) + exchange("new", "小结果") if with_tools else [{"role": "user", "content": "长" * 8000}]
    try:
        if with_tools:
            assert (await llm.chat(messages, role="flush")).text == "好了。"
            assert len(calls) == 2
            assert [m["tool_call_id"] for m in calls[-1]["messages"] if m["role"] == "tool"] == ["new"]
        else:
            with pytest.raises(LLMError) as err:
                await llm.chat(messages, role="flush")
            assert err.value.kind == "too_long" and len(calls) == 1
        assert llm.learned_ctx(cfg.model_for("flush")) is not None
    finally:
        await llm.aclose()


async def run_tool(app, name, args):
    return await app.tool_executor.exec_tool("call_limit", name, args, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")


@pytest.mark.parametrize("count,expected_last", [(2500, 2000), (1000, 1000)])
async def test_file_page_survives_executor_without_holes(app, count, expected_last):
    lines = [f"line {i:04d} abcdefghijkl" for i in range(1, count + 1)]
    app.ws.path("page.txt").write_text("\n".join(lines))
    out = await run_tool(app, "file.read", {"path": "page.txt", "limit": 2000})
    assert out["status"] == "ok" and len(out["content"]) > 12000
    result = json.loads(out["content"])
    assert result["content"].splitlines() == lines[:expected_last]
    assert result["next_offset"] == (2001 if count == 2500 else None)


async def test_memory_range_next_ref_is_absolute_and_contiguous(app):
    lines = [f"line {i}" for i in range(1, 2501)]
    app.ws.path("memory/page.md").parent.mkdir(exist_ok=True)
    app.ws.path("memory/page.md").write_text("\n".join(lines))
    out = await run_tool(app, "memory.get", {"ref": "memory/page.md#L501-L1500"})
    result = json.loads(out["content"])
    assert result["text"].splitlines() == lines[500:1500]
    assert result["next_ref"] == "memory/page.md#L1501-L2500"
    again = json.loads((await run_tool(app, "memory.get", {"ref": result["next_ref"]}))["content"])
    assert again["text"].splitlines() == lines[1500:] and again["next_ref"] is None


async def test_exec_200kb_result_errors_with_exit_code(app, monkeypatch):
    async def huge(*args):
        return {"output": "x" * 200_000, "exit_code": 7, "output_path": "command.log"}

    monkeypatch.setattr("pam.tools.exec.exec_run_any", huge)
    out = await run_tool(app, "exec.run", {"command": "echo mocked"})
    result = json.loads(out["content"])
    assert out["status"] == "error" and result["error"] == "result_too_large"
    assert result["exit_code"] == 7 and result["output_path"] == "command.log"
    assert result["size_bytes"] >= 200_000 and result["limit_bytes"] == 51200
    assert "output" not in result and "sed -n" in result["how_to_continue"]


async def test_result_limit_uses_final_serialization_and_policy(app):
    app.cfg.data_dir.joinpath("design/policies").mkdir(parents=True, exist_ok=True)
    app.cfg.data_dir.joinpath("design/policies/tools.toml").write_text("result_max_bytes = 3000\n")

    async def escaped(*args):
        return {"text": "\x01" * 600}  # 原文 600 字节，JSON 转义后 3600 字节

    app.tools.register(Tool("escaped", "test", {"type": "object", "properties": {}}, escaped, approval="never"))
    out = await run_tool(app, "escaped", {})
    result = json.loads(out["content"])
    assert out["status"] == "error" and result["limit_bytes"] == 3000 and result["size_bytes"] > 3600


async def test_result_limit_includes_source_wrapper(app, monkeypatch):
    async def near_limit(*args):
        return "x" * 51190

    app.tools.register(Tool("wrapped", "test", {"type": "object", "properties": {}}, near_limit, approval="never"))
    monkeypatch.setattr("pam.guard.safety.external_label", lambda *args: "外部测试来源")
    out = await run_tool(app, "wrapped", {})
    result = json.loads(out["content"])
    assert out["status"] == "error" and result["size_bytes"] > 51200


def test_pagination_accounts_for_escaping_and_single_long_line():
    page = textread.read_lines(("\x01" * 100 + "\n") * 1000, limit=2000)
    assert len(json.dumps(page, ensure_ascii=False).encode()) < 51200
    assert page["content"].split("\n") == ["\x01" * 100] * page["last"]
    single = textread.read_lines('"' * 100000)
    assert single["line_incomplete"] and len(json.dumps(single, ensure_ascii=False).encode()) < 51200


def test_outline_marks_text_docx_pptx_xlsx_and_pdf(tmp_path):
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation
    from pypdf import PdfWriter
    from pam.works.builders import outline_file

    plain = tmp_path / "a.txt"
    plain.write_text("x" * 4100)
    assert outline_file(plain)["chars_total"] == 4100 and outline_file(plain)["truncated"]
    doc = Document()
    for i in range(81):
        doc.add_heading(str(i))
    doc.save(tmp_path / "a.docx")
    d = outline_file(tmp_path / "a.docx")
    assert d["headings_total"] == 81 and len(d["headings"]) == 80 and d["truncated"]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "x" * 121
    slide.placeholders[1].text = "b" * 601
    slide.notes_slide.notes_text_frame.text = "n" * 301
    prs.save(tmp_path / "a.pptx")
    p = outline_file(tmp_path / "a.pptx")
    assert p["slides_total"] == 1 and p["truncated"]
    assert p["slides"][0]["title_chars_total"] == 121 and p["slides"][0]["notes_chars_total"] == 301
    wb = Workbook()
    wb.active.append(["x" * 61])
    for _ in range(10):
        wb.active.append(["row"])
    wb.save(tmp_path / "a.xlsx")
    x = outline_file(tmp_path / "a.xlsx")
    assert x["truncated"] and x["sheets"][0]["sample_chars_total"][0][0] == 61 and x["sheets"][0]["rows"] == 11
    pdf = PdfWriter()
    for _ in range(6):
        pdf.add_blank_page(width=100, height=100)
    pdf.write(tmp_path / "a.pdf")
    f = outline_file(tmp_path / "a.pdf")
    assert f["pages_total"] == 6 and f["truncated"] and "file.read" in f["note"]
