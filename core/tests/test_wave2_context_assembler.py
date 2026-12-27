# W2-T5 / W1-F：ContextAssembler 命名块、静态 / 易变隔离、确定性 manifest、goal_loop & extra_system 接线、失败规则单一来源。
from __future__ import annotations

import json

from pam import prompts
from pam.turn.context_assembler import (BLOCK_SPECS, BlockSpec, ContextAssembler, TurnContext,
                                        named_block_names)


def _kw(**extra):
    base = {
        "identity_name": "Familiar", "user_call_name": "你", "tz": "Asia/Shanghai",
        "now": "2026-12-09 09:00 周三", "time_tag_example": "[2026-12-09 周三 09:00 Asia/Shanghai]",
        "device_tag_example": "[2026-12-08 17:00 周一 America/Los_Angeles]",
        "tz_label": "时区：", "tz_fixed_note": "", "capability_manifest": "CAPABILITY_MANIFEST_BODY",
        "supervisor_snapshot": '{"schema":"capability-manifest/v2"}',
        "memory_hits": "（无）", "goals": "（无）", "tracking": "（无）",
        "skills_list": "（无）", "connectors_list": "（无）", "runtime_files": "",
        "output_cards": True, "mac_online": "", "phone_paired": "",
    }
    base.update(extra)
    return base


def test_named_blocks_registry_and_manifest_are_complete_and_deterministic():
    names = set(named_block_names())
    assert {"core-identity", "core-rules", "time-policy", "capability-manifest", "skill-catalog",
            "runtime-context", "memory-context", "time-context", "work-context", "turn-directives"} <= names
    assert all(isinstance(s, BlockSpec) for s in BLOCK_SPECS)

    kw = _kw()
    ctx = ContextAssembler().assemble(TurnContext(
        layout="user_chat", origin="chat", lang="zh", vars=kw,
        directives="# 本轮指令\n- 跟着他说话", sections={
            "capability-manifest": kw["capability_manifest"],
            "runtime-context": "他的设备此刻的实时状态",
            "supervisor-snapshot": kw["supervisor_snapshot"],
        },
    ))
    system_names = {b.name for b in ctx.system_blocks}
    turn_names = {b.name for b in ctx.turn_blocks}
    assert {"core-identity", "core-rules", "time-policy", "capability-manifest", "skill-catalog"} <= system_names
    assert {"time-context", "memory-context", "runtime-context", "work-context", "turn-directives"} <= turn_names
    assert "runtime-context" not in system_names and "time-context" not in system_names
    assert all(b.cache_class in ("static", "config", "session") for b in ctx.system_blocks)
    assert all(b.cache_class in ("session", "turn") for b in ctx.turn_blocks)
    assert ctx.manifest["schema"] == "context-assembler/v1" and ctx.manifest["layout"] == "user_chat"
    assert ctx.manifest["system_prefix_sha256"] and ctx.manifest["turn_context_sha256"] and ctx.manifest["tools_sha256"]
    assert any(b["name"] == "time-context" and b["persist"] for b in ctx.manifest["blocks"])
    # 确定性：同一输入两次装配逐字节一致
    again = ContextAssembler().assemble(TurnContext(
        layout="user_chat", origin="chat", lang="zh", vars=kw,
        directives="# 本轮指令\n- 跟着他说话", sections={
            "capability-manifest": kw["capability_manifest"],
            "runtime-context": "他的设备此刻的实时状态",
            "supervisor-snapshot": kw["supervisor_snapshot"],
        },
    ))
    assert again.manifest == ctx.manifest and again.system_text == ctx.system_text and again.turn_text == ctx.turn_text
    assert "{{" not in ctx.system_text and "{{" not in ctx.turn_text


def test_static_system_blocks_do_not_change_with_turn_vars():
    sys_vars = _kw(device_tag_example="[FIXED EXAMPLE]", tz="以本轮上下文里的「时间与时区」为准")
    first_vars = _kw(tz="Asia/Shanghai", now="09:00", memory_hits="记忆 A", goals="目标 A")
    second_vars = _kw(tz="America/Los_Angeles", now="18:00", memory_hits="记忆 B", goals="目标 B")
    first = ContextAssembler().assemble(TurnContext(
        layout="user_chat", vars=first_vars, system_vars=sys_vars, directives="# 本轮指令\n- A",
        sections={"capability-manifest": sys_vars["capability_manifest"]},
    ))
    second = ContextAssembler().assemble(TurnContext(
        layout="user_chat", vars=second_vars, system_vars=sys_vars, directives="# 本轮指令\n- B",
        sections={"capability-manifest": sys_vars["capability_manifest"]},
    ))
    assert first.system_text == second.system_text
    assert first.manifest["system_prefix_sha256"] == second.manifest["system_prefix_sha256"]
    assert first.manifest["turn_context_sha256"] != second.manifest["turn_context_sha256"]
    by1 = {b["name"]: b for b in first.manifest["blocks"]}
    by2 = {b["name"]: b for b in second.manifest["blocks"]}
    assert by1["time-context"]["sha256"] != by2["time-context"]["sha256"]
    assert by1["memory-context"]["sha256"] != by2["memory-context"]["sha256"]
    assert by1["work-context"]["sha256"] != by2["work-context"]["sha256"]


def test_custom_specs_caps_and_disabled_blocks():
    specs = (
        BlockSpec("tiny", "turn", "turn", "custom", max_chars=5),
        BlockSpec("off", "turn", "turn", "custom", enabled=lambda _ctx: False),
    )
    asm = ContextAssembler(specs=specs).assemble(TurnContext(layout="pipeline_step", sections={"tiny": "1234567890"}))
    [tiny] = [b for b in asm.turn_blocks if b.name == "tiny"]
    [off] = [b for b in asm.turn_blocks if b.name == "off"]
    assert tiny.included and tiny.truncated and tiny.chars == 5 and tiny.content == "12345" and tiny.sha256
    assert not off.included and off.skip_reason == "disabled" and off.chars == 0
    manifest = {b["name"]: b for b in asm.manifest["blocks"]}
    assert manifest["tiny"]["truncated"] is True and manifest["off"]["skip_reason"] == "disabled"
    assert json.loads(json.dumps(asm.manifest)) == asm.manifest  # JSON 可序列化


def test_preview_never_invokes_impure_callables_and_marks_unpreviewable():
    calls: list[str] = []

    def impure_source(_ctx):
        calls.append("source")
        return "side-effect content"

    def impure_enabled(_ctx):
        calls.append("enabled")
        return True

    specs = (
        BlockSpec("pure-block", "turn", "turn", lambda _ctx: "safe content", pure=True),
        BlockSpec("impure-block", "turn", "turn", impure_source, pure=False),
        BlockSpec("impure-enabled", "turn", "turn", "static content", enabled=impure_enabled, pure=False),
    )
    asm = ContextAssembler(specs=specs)
    preview = asm.preview(TurnContext(layout="pipeline_step"))
    assert calls == []
    blocks = {b.name: b for b in preview.turn_blocks}
    assert blocks["pure-block"].included and blocks["pure-block"].content == "safe content"
    assert not blocks["impure-block"].included and blocks["impure-block"].skip_reason == "unpreviewable"
    assert blocks["impure-block"].content == "" and blocks["impure-block"].chars == 0
    assert not blocks["impure-enabled"].included and blocks["impure-enabled"].skip_reason == "unpreviewable"
    manifest = {b["name"]: b for b in preview.manifest["blocks"]}
    assert manifest["impure-block"]["skip_reason"] == "unpreviewable" and manifest["impure-block"]["included"] is False
    assert manifest["impure-enabled"]["skip_reason"] == "unpreviewable"

    full = asm.assemble(TurnContext(layout="pipeline_step"))
    assert calls == ["source", "enabled"]  # 正式拼装仍执行非纯块
    assert {b.name: b for b in full.turn_blocks}["impure-block"].included


def test_goal_loop_has_time_memory_and_work_context():
    ctx_names = prompts.CONTEXT["goal_loop"]
    assert {"context/now", "context/time_context", "context/memory_hits", "context/goals"} <= set(ctx_names)
    ctx = prompts.context("goal_loop", {
        "now": "2026-12-09 09:00 周三", "tz": "Asia/Shanghai",
        "time_tag_example": "[2026-12-09 周三 09:00 Asia/Shanghai]",
        "device_tag_example": "[2026-12-08 17:00 周一 America/Los_Angeles]",
        "tz_label": "时区：", "tz_fixed_note": "", "memory_hits": "MEM_HIT", "goals": "GOAL_ITEM",
    })
    assert "现在：" in ctx and "# 时间与时区" in ctx and "MEM_HIT" in ctx and "GOAL_ITEM" in ctx
    assert "Asia/Shanghai" in ctx


def test_extra_system_reaches_subagent_and_workflow_context(app):
    """子 agent / 工作流（layout=subagent）的 extra_system 在本轮上下文的 context/extra 里，不再被丢掉。"""
    assert "context/extra" in prompts.CONTEXT["subagent"]
    system, turn = app.agent.prompt.build_prompt("main", "请合成", None, extra="SUBAGENT_EXTRA_SYSTEM", layout="subagent")
    assert "SUBAGENT_EXTRA_SYSTEM" in turn and "SUBAGENT_EXTRA_SYSTEM" not in system
    _sys, workflow_turn = app.agent.prompt.build_prompt("main", "工作流步骤", None, extra="WORKFLOW_EXTRA_SYSTEM", layout="subagent")
    assert "WORKFLOW_EXTRA_SYSTEM" in workflow_turn


def test_failure_rule_has_one_canonical_source_in_tools_and_skills():
    tools = prompts.load("blocks/shared/tools")
    skills = prompts.load("blocks/shared/skills_connectors")
    for text in (tools, skills):
        assert "这一轮每个领域走哪条通道" in text
        assert "到这里就停" not in text and "不换办法绕过去" not in text
        assert "无论…都…" not in text
    # tools.md 不再说「不等于这件事做不了」直接换；skills_connectors 不再说停住不换
    assert "不等于这件事做不了" not in tools
    assert "不把它换成另一件能做的事" not in skills
    assert "只有 not_configured" in tools and "只有 kind=not_configured" in skills


def test_assembled_prompt_has_named_blocks_and_no_unresolved_placeholders(app):
    system, turn = app.agent.prompt.build_prompt("main", "你好", None)
    asm = app.agent.prompt.last_assembly
    assert asm is not None
    names = {b["name"] for b in asm.manifest["blocks"]}
    assert {"core-identity", "core-rules", "time-policy", "capability-manifest", "skill-catalog",
            "time-context", "memory-context", "work-context", "turn-directives"} <= names
    assert "{{" not in system and "{{" not in turn
    # 整个上一轮不变的系统提示里不带动态时区 / 记忆 / 手头工作
    assert "记忆要点（每轮直接带上的" not in system and "现在：" not in system


def test_mac_online_state_and_connector_status_only_change_turn_runtime_context(app, monkeypatch):
    """Mac 上下线、连接器 connected/not_configured/disconnected 改变只改本轮 runtime-context，系统提示逐字节不变。"""
    app.modules.set("computer_use", True)
    app.modules.set("connectors", True)
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "exec.run"}])
    state = ["not_configured"]

    def prompt_list():
        tail = {"connected": "", "not_configured": "（还没设置好）", "disconnected": "（用户已在设置里断开，不要使用）"}[state[0]]
        return f"- imap_mail（connectors/imap_mail/CONNECTOR.md）：邮箱；对用户叫「邮件」{tail}"

    monkeypatch.setattr(app.connectors, "prompt_list", prompt_list)
    monkeypatch.setattr(app.connectors, "visible", lambda: [
        {"id": "imap_mail", "name": "邮件", "include_in_prompt": True, "state": state[0]}])

    sys_off, turn_off = app.agent.prompt.build_prompt("main", "你好", None)
    assert "他的 Mac 此刻：不在线" in turn_off and "imap_mail" in turn_off and "not_configured" in turn_off
    assert "还没设置好" in turn_off
    assert "用户已在设置里断开，不要使用" not in turn_off
    assert "（还没设置好）" not in sys_off and "他的 Mac 此刻：不在线" not in sys_off

    app.nodes.attach("mac-1", lambda *_a, **_k: None)
    state[0] = "disconnected"
    sys_on, turn_on = app.agent.prompt.build_prompt("main", "你好", None)
    assert sys_on == sys_off  # Mac 上线 + 连接器状态变化都不改系统提示
    assert "他的 Mac 此刻：在线" in turn_on and "imap_mail" in turn_on and "disconnected" in turn_on
    assert "用户已在设置里断开，不要使用" in turn_on
    assert "用户已在设置里断开，不要使用" not in sys_on
    assert turn_on != turn_off


def test_venue_directives_counted_once_in_manifest(app):
    from pam.turn.venue import Facts

    facts = Facts(envs=[{"venue": "computer", "label": "MacBook", "status": "ready",
                         "note": "UNIQUE_VENUE_NOTE_9f3"}])
    _system, turn = app.agent.prompt.build_prompt("main", "你好", None, venue_facts=facts)
    asm = app.agent.prompt.last_assembly
    blocks = {b.name: b for b in asm.turn_blocks}
    assert "UNIQUE_VENUE_NOTE_9f3" in blocks["turn-directives"].content
    assert "UNIQUE_VENUE_NOTE_9f3" not in blocks["runtime-context"].content
    assert sum(b.content.count("UNIQUE_VENUE_NOTE_9f3") for b in asm.turn_blocks) == 1
    assert turn.count("UNIQUE_VENUE_NOTE_9f3") == 1


def test_clip_tokens_binary_search_exact_and_fast():
    """回归：_clip_tokens 二分裁剪与原线性裁剪逐字节等价，且 2000 行中英混合提示裁剪不再阻塞事件循环。"""
    import time
    from pam.model import tokens
    from pam.turn.context_assembler import TRUNC_MARKER, _clip_tokens, _fit_prefix_tokens

    def oracle_clip(text: str, limit: int | None) -> tuple[str, bool]:
        if not text or limit is None:
            return text, False
        if limit <= 0:
            return "", True
        if tokens.estimate_text_budget(text) <= limit:
            return text, False
        marker_tokens = tokens.estimate_text_budget(TRUNC_MARKER)
        if limit <= marker_tokens:
            return _fit_prefix_tokens(text, limit).rstrip(), True
        lines = text.splitlines(keepends=True)
        kept: list[str] = []
        for line in lines:
            candidate = "".join([*kept, line]).rstrip()
            if tokens.estimate_text_budget(candidate + TRUNC_MARKER) > limit:
                if kept:
                    base = "".join(kept).rstrip()
                    lo, hi = 0, len(line)
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if tokens.estimate_text_budget(base + line[:mid].rstrip() + TRUNC_MARKER) <= limit:
                            lo = mid
                        else:
                            hi = mid - 1
                    if lo > 0:
                        kept.append(line[:lo].rstrip())
                break
            kept.append(line)
        out = "".join(kept).rstrip()
        if out:
            return out + TRUNC_MARKER, True
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if tokens.estimate_text_budget(text[:mid].rstrip() + TRUNC_MARKER) <= limit:
                lo = mid
            else:
                hi = mid - 1
        out = text[:lo].rstrip()
        if out:
            return out + TRUNC_MARKER, True
        return _fit_prefix_tokens(text, limit).rstrip(), True

    cases = [
        "第一行中文\n   \n第三行 hello world\n第四行とても長い日本語テキスト과 한국어\n第五行结尾",
        "\n\n   \n真正的内容从第四行开始，并且这一行故意写得很长很长用来覆盖行内二次裁剪分支\n下一行",
        "单行超长没有任何换行符" * 20,
        "a\nb\nc\n" + "   \n" * 5,
    ]
    for sample in cases:
        for lim in (0, 1, 5, 10, 20, 40, 80, 150, 500):
            assert _clip_tokens(sample, lim) == oracle_clip(sample, lim)

    # CJK 计数快路径与逐字符定义在混合语料上完全一致
    mixed = "中文汉字、日本語ひらがなカタカナ、한국어한글、ASCII 123! 🚀"
    assert tokens._text_budget_stats(mixed) == (
        len(mixed.encode("utf-8")) - 3 * sum(1 for c in mixed if tokens._is_cjk(c)),
        sum(1 for c in mixed if tokens._is_cjk(c)),
    )

    # 性能回归：2000 行大系统提示（模拟 32K 小窗口裁剪）必须在 100ms 内完成（原实现 >1500ms 卡死事件循环）
    big = "".join(f"第 {i} 行系统规则：请始终遵守工作区安全边界与真实证据约束 rule_{i}\n" for i in range(2000))
    t0 = time.perf_counter()
    clipped, cut = _clip_tokens(big, 8000)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert cut is True and tokens.estimate_text_budget(clipped) <= 8000
    assert elapsed_ms < 100.0, f"_clip_tokens too slow: {elapsed_ms:.1f}ms"


def test_clip_flat_parts_and_segments_no_event_loop_stall():
    """回归：_clip_flat_parts 与 segments._split_oversized 在大文本上 O(N) 完成且结果与原算法一致。"""
    import time
    from pam.model import segments, tokens
    from pam.turn.context_assembler import _Part, _clip_flat_parts, _join_parts

    parts = [
        _Part(f"blk-{i}", "".join(f"规则块 {i} 第 {j} 行：系统提示与工作区约束说明 rule_{i}_{j}\n" for j in range(120)),
              "\n\n" if i else "", 0)
        for i in range(10)
    ]
    t0 = time.perf_counter()
    clipped = _clip_flat_parts(parts, 8000)
    ms_flat = (time.perf_counter() - t0) * 1000.0
    assert tokens.estimate_text_budget(_join_parts(clipped)) <= 8000
    assert ms_flat < 50.0, f"_clip_flat_parts too slow: {ms_flat:.1f}ms"

    big = "".join(f"历史会话记录第 {i} 行：记录工具调用、代码改动与用户反馈内容 item_{i}\n" for i in range(3000))
    t1 = time.perf_counter()
    chunks = segments._split_oversized(big, 4000)
    ms_seg = (time.perf_counter() - t1) * 1000.0
    assert len(chunks) > 5
    assert "".join(chunks) == big
    assert all(tokens.estimate_text_budget(c) <= 4000 for c in chunks)
    assert ms_seg < 50.0, f"_split_oversized too slow: {ms_seg:.1f}ms"


def test_segments_split_oversized_trailing_separator_no_recursion():
    """回归：超预算文本末尾带单个分隔符时不产出空片 / 不递归，且无损切分、每片都在预算内。"""
    from pam.model import segments, tokens

    trailing_sep = "a" * 4096 + "\n"
    out = segments._split_oversized(trailing_sep, 200)
    assert out and all(out) and len(out) > 1
    assert "".join(out) == trailing_sep
    assert all(tokens.estimate_text_budget(piece) <= 200 for piece in out)
