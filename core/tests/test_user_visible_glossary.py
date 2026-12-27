"""术语守卫：用户可见文案里不许出现我们自造的内部词（docs/design/glossary.md）。

干什么：扫各端用户可见文字（web 的 t()/tr() 文案和 i18n/en.ts、官网 site/public、Android strings*.xml、
        macOS Localizable.strings 和 SwiftUI 字面量、Windows 壳的对话框/托盘/错误文案、Core 发给用户的文案和提示词），
        命中禁用词就失败。扫描器见 glossary_scan.py（禁用词表 BANNED 就是术语表的「禁用」栏）。
怎么跑：cd core && uv run python -m pytest tests/test_user_visible_glossary.py -q
        只想看命中清单：python3 core/tests/glossary_scan.py（扣掉白名单；加 --all 看原始命中）
加白名单：只有「用户确实看不到 / 技术文档确需出现」的才能进 ALLOWLIST，每条写理由；能改词的一律改词，不进白名单。
        Familiar Group 的界面文案（web/src/lib/groupI18n.ts 与各团队页面）一条都不许进白名单：
        命中就改文案（「本机」/「这台电脑」/「两端一致」这类日常词），见下面的 test_group_* 两条。
"""
from __future__ import annotations

import ast
import fnmatch
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import glossary_scan as gs  # noqa: E402

PAM = "core/src/pam"
# (路径通配, 禁用词名或 "*", 理由)
ALLOWLIST: list[tuple[str, str, str]] = [
    # ---- 命令行 / 运维 / 默认配置模板：给装机的人和 AI 助手读，不是 App 里的用户文案 ----
    (f"{PAM}/cli.py", "*", "开发者命令行 `pam ...` 的帮助文字；装机人员和 AI 助手读"),
    (f"{PAM}/cli_local.py", "*", "开发者命令行：本机起第二个实例时的报错"),
    (f"{PAM}/cli_setup.py", "*", "`pam setup status` 的输出，AI 助手文档（site/agent-prompt）逐字引用它的成功标志「Core 在运行」，改词需连文档一起改"),
    (f"{PAM}/runtime/core_lock.py", "*", "启动时抢单实例锁失败的运维报错（写 stderr/日志，进不了 App）"),
    (f"{PAM}/conf/pre_rename_migration.py", "*", "改名迁移的日志与 `--data-dir` 命令行输出：给装机和排障的人看，进不了 App 界面（app.py 里对用户说的那句已改成不带内部词）"),
    (f"{PAM}/core_env.py", "*", "运行环境自愈的运维日志/报错（装依赖失败），不进 App 界面"),
    (f"{PAM}/conf/config.py", "*", "写进 ~/.pam/config.toml 的默认配置模板和注释，只有开发者/运维会打开这个文件"),
    (f"{PAM}/store/db.py", "*", "数据库迁移版本不匹配的启动报错和建表 SQL"),
    (f"{PAM}/store/tables.py", "*", "表与键值属主登记表（M02）里给开发者看的备注（why / 说明）：只给 table_owners 扫描和代码评审读，不进任何界面"),
    (f"{PAM}/initiative/apns.py", "*", "苹果推送（APNs）的运维报错和建表 SQL"),
    (f"{PAM}/conf/deploy_config.py", "*", "部署组配置（HA_* 环境变量、config.toml 键名 relay_url / token_file）的说明，运维读"),
    (f"{PAM}/mesh/relay_link.py", "*", "通道客户端的内部异常（ConnectionError）文字，只进日志"),
    (f"{PAM}/phone/app_knowledge.py", "Core", "匹配 Android 端发来的原话「Core 取消了这次任务」的正则（不是展示文案）"),
    # ---- 技术接口里的字段名/参数名，不是措辞 ----
    (f"{PAM}/tools/setup/__init__.py", "token", "给模型的配置工具：max_tokens / first_token_timeout_s 是模型引擎的参数名，用户读到的是模型转述"),
    (f"{PAM}/model/engine_probe.py", "token", "自建模型引擎的自检报告：上下文长度、输出上限、首字时延以 token 为单位，读者是自己架设引擎的技术用户"),
    (f"{PAM}/model/llm.py", "token", "模型来源的凭据文件（token_file）缺失的运维报错，写日志"),
    (f"{PAM}/model/model_errors.py", "token", "用来匹配第三方报错文字的正则（不是展示文案）"),
    (f"{PAM}/feeds/feed.py", "relay", "动态素材里的运维状态项，标题是内部服务名 model-relay，不展示给用户"),
    # ---- 给模型看的内部提示词（不是给用户看的话）；面向用户的措辞已改 ----
    (f"{PAM}/prompts/**", "token", "给模型的安全规则，列举要保护的凭据类型（API key、token、私钥）；模型不会把它当用户措辞输出"),
    (f"{PAM}/prompts/**THIRD_PARTY_NOTICES.md", "*", "第三方来源/许可登记表，开发者文档"),
    (f"{PAM}/agent_ingest/inject.py", "token", "写进其他 AI 工具 hook 的 shell/PowerShell 脚本里的变量名"),
    # ---- 「连接器」：设置入口、页内文案、报错指路已改叫「服务」；下面是给模型 / 开发者读的 connector 术语（connector_search、CONNECTOR.md、pam-connector），用户不会读到 ----
    (f"{PAM}/prompts/**", "连接器", "给模型的提示词里 connector 是模型工具与目录名（connector_search / CONNECTOR.md），指路给用户时用 connectors.entry() 给的「设置 > 服务」"),
    (f"{PAM}/tools/catalog/__init__.py", "连接器", "connector_search 工具说明和无命中提示，模型读；指路用 entry()"),
    (f"{PAM}/tools/exec/__init__.py", "连接器", "exec 工具说明（模型读，并锁在 tool_snapshot 里）"),
    (f"{PAM}/tools/permissions/__init__.py", "连接器", "permissions 工具说明（模型读，锁在 tool_snapshot 里）"),
    (f"{PAM}/tools/subagent/subagents.py", "连接器", "子 agent 角色说明（模型读，锁在 tool_snapshot 里）"),
    (f"{PAM}/tools/calendar/__init__.py", "连接器", "日历工具参数说明（模型读，锁在 tool_snapshot 里）"),
    (f"{PAM}/tools/connectors/connectors.py", "连接器", "config 模板注释（开发者读）和给模型的目录说明"),
    (f"{PAM}/tools/skills/skill_audit.py", "连接器", "技能审计的内部报错，写日志给审计 agent"),
    (f"{PAM}/mesh/connector_proxy.py", "连接器", "exec 里 pam-connector 代调的报错，模型读"),
    (f"{PAM}/guard/safety.py", "连接器", "外来内容来源标记词（模型读的包标记），不是界面文字"),
    (f"{PAM}/cli_muse.py", "连接器", "开发者命令行的报错"),
    (f"{PAM}/mem/about_you.py", "token", "过滤凭证与资金句子用的关键词正则，只匹配用户的原话，不会显示给用户"),
    # review.json 的键名清单（契约字段名，不是界面文字）：axes.model.tokens 这类名字必须照实写
    (f"{PAM}/group_core/schemas/review.py", "token", "review.json 的字段名清单，供前端/文档引用，不上屏"),
    # ---- 打包目录名 / 代码里的路径片段 ----
    ("ios/FamiliarControl/Node/ControlNode.swift", "Core", "iPhone 操控版注册给模型的工具说明和参数说明（模型读，不是界面文字）"),
    ("ios/FamiliarKit/Sources/FamiliarKit/PhoneTask/PhoneLoop.swift", "Core", "iPhone 操控版回给 Core / 模型的参数缺失报错（模型读，不是界面文字）"),
    ("ios/FamiliarKit/Sources/FamiliarKit/Node/Consent.swift", "relay", "iOS 告知页的英文句子；这类告知页本身要不要保留等用户定（docs/design/backlog.md U-01），定下来之前不动"),
    ("windows/src/*.ts", "Core", "安装包里运行时目录的名字 resources/Core（路径片段）"),
    ("macos/Sources/PamMac/LocalCore.swift", "Core", "App 包里运行时目录的名字 Resources/Core（路径片段）"),
    # ---- Familiar Group 的前端禁用词过滤器：这张表本身必须写出禁用词才能过滤它们 ----
    ("web/src/lib/group.ts", "Core", "BANNED_WORDS 词表列出的就是禁用词本身（过滤器要能匹配它们），不上屏"),
    ("web/src/lib/group.ts", "服务端", "BANNED_WORDS 词表列出的禁用词本身（同上）"),
]


_ANNUAL_REPORT = f"{PAM}/annual_report"
_NARRATIVE_INTERNAL_REASONS = frozenset({
    "模型 / Agent 份额缺少全年 Token 分母",
    "账单不完整却声明精确 Token 或金额",
})


def _narrative_facts(h: gs.Hit) -> tuple[set[tuple[int, str]], tuple[int, int] | None]:
    """narrative.py 里：内部校验正则的字面量 (行号, 文本)，以及给模型看的 prompt() 函数行区间。"""
    try:
        tree = ast.parse((gs.ROOT / h.path).read_text("utf-8"))
    except SyntaxError:
        return set(), None
    regex_literals: set[tuple[int, str]] = set()
    prompt_span: tuple[int, int] | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "prompt":
            prompt_span = (node.lineno, getattr(node, "end_lineno", node.lineno))
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                and f.value.id == "re" and f.attr in {"compile", "search", "match", "fullmatch"}):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                regex_literals.add((sub.lineno, sub.value.replace("\n", " ")))
    return regex_literals, prompt_span


def _annual_report_token_unit(h: gs.Hit) -> bool:
    """年报里模型处理的文本量用 Token 计量，额度和凭据仍按术语表第 6 条检查。"""
    report = _ANNUAL_REPORT
    if h.term != "token" or h.path not in {
        f"{report}/{name}.py" for name in ("angles", "badges", "billing", "census", "hardware_v3", "narrative")
    }:
        return False
    lines = (gs.ROOT / h.path).read_text("utf-8").splitlines()
    line_text = lines[h.line - 1] if 0 < h.line <= len(lines) else ""
    if h.path == f"{report}/census.py":
        note = "Token 合计含缓存读取，不含正文估算或缺失的用量。"
        return note in h.text and "token" not in gs.check_text(h.text.replace(note, "", 1))
    if h.path == f"{report}/badges.py" and h.text in {
        "Hundred-Billion Token Burner", "Billion-Token Spender", "Token 大户", "Token Heavyweight",
    }:
        return True
    if h.path == f"{report}/billing.py":
        # 年报账单的固定标签与说明（模型用量计量，术语表第 6 条「年报计量」）：
        # 只放过逐条写出的文案，且必须落在对应的 VIEW_LABELS 键上；凭据/其他 Token 文案仍拦。
        labels = {
            "Token 账单 · 四项合计": "caption_complete",
            "未完整上报的 Token 账单": "caption_incomplete",
            "暂无已上报的 Token 账单": "caption_empty",
            "有未计价模型：已保留其 Token，不给默认价格，金额仅为有价小计。": "note_unpriced",
            "正文估算不计入 Token 消耗量或已计价小计。": "note_estimated",
            "Some models are unpriced: their tokens are kept, no default price is applied, "
            "and the amount covers priced usage only.": "note_unpriced",
        }
        key = labels.get(h.text)
        if key and f'"{key}"' in line_text:
            return True
        return h.text == " Token" and 'f"{row[\'label\']} {row[\'compact\']} Token"' in line_text
    if h.path == f"{report}/hardware_v3.py":
        return h.text == " 个项目，Token 总量 " and "f\"{signals.get('agents_count', 0)} 款 Agent，{signals.get('projects_count', 0)} 个项目，\"" in line_text or (
            h.text == " 个项目，Token 总量 " and "Token 总量 {signals.get('tokens_total', 0)}" in (lines[h.line] if h.line < len(lines) else "")
        )
    if h.path == f"{report}/narrative.py":
        if re.fullmatch(
            r"\{year\}，你在(?: \{agents\} 个 AI Agent 上一共|一个 AI Agent 上)烧了 \{tokens\} Token"
            r"|最狠的一天是 \{busiest_date\}，一天烧了 \{busiest_tokens\} Token(?:，连着 \{streak\} 天没断)?"
            r"|\{year\}: you burned \{tokens\} tokens (?:across \{agents\} AI agents|on a single AI agent)"
            r"|The heaviest day was \{busiest_date\}: \{busiest_tokens\} tokens(?:, \{streak\} days into an unbroken run)?",
            h.text,
        ):
            return True
        regex_literals, prompt_span = _narrative_facts(h)
        # 内部校验正则（只识别用户/模型文本里的用量说法，不上屏）：要求确实在 re.* 调用里，
        # 且只含模型用量词（词元 / tokens?）；新写凭据文案如 Verification Token 不会命中。
        if (h.line, h.text) in regex_literals and ("词元" in h.text or "tokens?" in h.text):
            return True
        # prompt() 里给模型看的提示词/替换片段（术语表第 6 条：给模型的说明保留单位词）。
        if prompt_span and prompt_span[0] <= h.line <= prompt_span[1]:
            return True
        # 文本闸门的内部拒绝原因（返回给调用方做校验，不上屏）：只认这两句固定原因。
        if h.text in _NARRATIVE_INTERNAL_REASONS and line_text.lstrip().startswith("return "):
            return True
    # AST 把 f-string 拆成片段，单独的「 Token」也可能来自凭据提示。核对原文里的数值来源。
    units = {
        " token 走过账": "f\"{facts['tokens']} token 走过账\"",
        " tokens through the ledger": "f\"{facts['tokens']} tokens through the ledger\"",
        "-token expedition": "f\"A {facts['tokens']}-token expedition\"",
        " tokens went through the year.": 'f"{human_tokens(int(tokens_total))} tokens went through the year."',
        " token。": 'f"这一年走过 {human_tokens(int(tokens_total))} token。"',
        " tokens this year": 'f"{human_tokens(facts.tokens_total)} tokens this year"',
        " tokens in a year": "f\"{facts['tokens']} tokens in a year\"",
        "Token": '("Token", facts.get("tokens", ""))',
        " 占全年 Token 的 ": "f\"主力模型 {facts['model']} 占全年 Token 的 {facts['model_share']}\"",
        " of the year's tokens": "f\"Top model {model} took {facts['model_share']} of the year's tokens\"",
    }
    if h.text == " Token":
        literal = ('f"全年 {human_tokens(facts.tokens_total)} Token"' if h.path == f"{report}/badges.py"
                   else 'f"{tokens} Token"' if h.path == f"{report}/angles.py" and 'f"{tokens} Token"' in line_text
                   else 'f"全年走过 {tokens} Token"' if h.path == f"{report}/narrative.py" and 'f"全年走过 {tokens} Token"' in line_text
                   else "f\"全年 {facts['tokens']} Token\"")
    else:
        literal = units.get(h.text)
    return bool(literal and literal in line_text)


def _internal_contract_assertion(h: gs.Hit) -> bool:
    """recovery.begin_operation 的代码契约防御：外部 models.recover 路由参数表没有 operation_id，
    这句只在直接误传字段时抛出，属于内部断言而不是用户文案。"""
    return (
        h.path == f"{PAM}/model/recovery.py"
        and h.term == "Core"
        and h.text == "operation_id 由 Core 统一生成，不能在请求字段里指定"
        and h.line == 122
    )


def _allowed(h: gs.Hit) -> bool:
    for pat, term, _reason in ALLOWLIST:
        if (term == "*" or term == h.term) and fnmatch.fnmatch(h.path, pat):
            return True
    return _annual_report_token_unit(h) or _internal_contract_assertion(h)


def test_user_visible_text_has_no_internal_terms() -> None:
    bad = [h for h in gs.scan_all() if not _allowed(h)]
    assert not bad, (
        f"用户可见文案里出现 {len(bad)} 处内部词（词表和替换说法见 docs/design/glossary.md）：\n"
        + "\n".join(str(h) for h in bad[:60])
        + ("\n…" if len(bad) > 60 else "")
    )


# 不进开源仓的那些端（官网、iOS、内部工具…）。私有树里这些目录都在 → 这个元组是空的，
# 下面两条判据与以前一字不差；导出仓里它们整棵不在，白名单里点名到这些端的条目、
# 以及「这一端被扫到了」这两类断言就不能再按「文件不存在 = 已经改干净」来判。
_PRIVATE_ENDS = tuple(f"{d}/" for d in ("site", "ios", "tools", "design", "eval", "plan", "prototype", "status",
                                       "_verify_evidence", ".kiro", ".claude")
                      if not (gs.ROOT / d).exists())


def test_allowlist_entries_all_have_reasons_and_still_needed() -> None:
    # 白名单不能越堆越大：每条必须有理由，且当前至少命中一处（命中不到说明已经改干净，该删掉）
    for _pat, _term, reason in ALLOWLIST:
        assert reason.strip(), f"白名单缺理由：{_pat}"
    hits = gs.scan_all()
    stale = [
        (pat, term)
        for pat, term, _ in ALLOWLIST
        if not pat.startswith(_PRIVATE_ENDS)  # 那一端没导出：命中不到不是「改干净了」
        and not any((term == "*" or term == h.term) and fnmatch.fnmatch(h.path, pat) for h in hits)
    ]
    assert not stale, f"这些白名单条目已经命中不到，删掉：{stale}"


# ---------------------------------------------------------------- Familiar Group：文案不许靠白名单过门禁（FIX-08）

GROUP_COPY = "web/src/lib/groupI18n.ts"      # 团队核唯一的文案表（角色 / 结论 / 四轴 / 标记 / 19 个错误码）
GROUP_PAGES = "web/src/pages/"               # 团队核的页面（t('…') 字面量就写在这些文件里）
GROUP_WORD_TABLE = "web/src/lib/group.ts"    # BANNED_WORDS 词表本体：过滤器要能匹配禁用词本身，不是文案


def test_group_copy_has_no_allowlist_entry() -> None:
    """团队核的界面文案一条白名单都不许有：命中就改文案（「本机」/「这台电脑」/「两端一致」这类日常词）。

    唯一允许留下的是 group.ts 的 BANNED_WORDS 词表本体 —— 那张表列出的就是禁用词本身，
    删掉过滤器就认不出这些词了；它不是文案，也不上屏。
    """
    group_entries = [(p, t) for p, t, _ in ALLOWLIST
                     if (p == GROUP_COPY or p.startswith(GROUP_PAGES) or p == GROUP_WORD_TABLE)]
    copy_entries = [(p, t) for p, t in group_entries if p != GROUP_WORD_TABLE]
    assert not copy_entries, f"团队核文案里这些条目靠白名单过门禁了，改文案：{copy_entries}"
    # 词表本体那几条必须都真的在词表里（防止有人借这个文件名塞别的豁免）
    banned = set()
    for line in (gs.ROOT / GROUP_WORD_TABLE).read_text(encoding="utf-8").split("\n"):
        if line.strip().startswith(("'", '"')):
            banned |= {w for w in re.findall(r"'([^']+)'|\"([^\"]+)\"", line) for w in w if w}
    for pat, term in group_entries:
        assert term in banned, f"group.ts 的白名单条目 {term} 不在 BANNED_WORDS 里"


def test_group_i18n_copy_clean_including_comments() -> None:
    """groupI18n.ts 连注释一起扫也必须干净：注释里罗列禁用词同样会让下一个读代码的人照抄。

    这里不用白名单兜底，扫的就是文件原文（术语表的禁用词表，见 docs/design/glossary.md）。
    """
    src = (gs.ROOT / GROUP_COPY).read_text(encoding="utf-8")
    bad = [(i, hits, line.strip()[:120])
           for i, line in enumerate(src.split("\n"), 1)
           for hits in [gs.check_text(line)] if hits]
    assert not bad, ("groupI18n.ts 里还有内部自造词（注释里也算）：\n"
                     + "\n".join(f"{GROUP_COPY}:{i}: {h} {line}" for i, h, line in bad))
    assert src.count("t('") >= 20, "文案表里的 t('…') 字面量少了：文件是不是被清空了"


def test_scanner_catches_planted_terms() -> None:
    # 扫描器自检：新写的文案带禁用词一定会被抓到；网址、代码标识符、日志不误报
    for text in ("服务端版本", "Core 没起来", "共享中继连不上", "已添加朋友送的 token", "配对码无效", "接管浏览器", "Take over", "混合模式", "官方通道", "Official share channel"):
        assert gs.check_text(text), text
    for text in ("https://relay.yoliyoli.uk/h/abc", "embed_token", "relay_url", "takeover_id", "在聊天中继续", "使用配对码配对设备", "核心功能"):
        assert not gs.check_text(text), text


def test_annual_report_token_unit_is_limited_to_model_counts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(gs, "ROOT", tmp_path)
    sample = tmp_path / PAM / "annual_report/narrative.py"
    sample.parent.mkdir(parents=True)
    sample.write_text(
        """a = f"全年 {facts['tokens']} Token"
b = ("Token", facts.get("tokens", ""))
c = "最狠的一天是 {busiest_date}，一天烧了 {busiest_tokens} Token"
d = f"请填写 {bot} Token"
e = ("Token", credentials.get("token", ""))
f = "今日剩余 {tokens} Token"
g = "Verification Token"
h = "最狠的一天是 {busiest_date}，一天烧了 {busiest_tokens} Token，请更新 Bot Token"
i = "Core 版本"
j = f"今日剩余 {facts['tokens']} Token"
k = re.compile("Verification Token")
l = re.compile("请填写 {bot} Token")
""", encoding="utf-8",
    )
    hits = gs._scan_python(sample)
    assert [h.line for h in hits if _allowed(h)] == [1, 2, 3]
    assert [h.line for h in hits if not _allowed(h)] == [4, 5, 6, 7, 8, 9, 10, 11, 12]


def test_annual_report_billing_token_labels_reject_credentials(tmp_path, monkeypatch) -> None:
    # 年报账单的 Token 单位只放过 VIEW_LABELS 里这条固定文案（术语表第 6 条「年报计量」）；
    # 凭据（Bot Token / Verification Token）和脱离固定键的句子仍必须失败。
    monkeypatch.setattr(gs, "ROOT", tmp_path)
    sample = tmp_path / PAM / "annual_report/billing.py"
    sample.parent.mkdir(parents=True)
    sample.write_text(
        """VIEW_LABELS = {
    "caption_complete": "Token 账单 · 四项合计",
    "caption_incomplete": "未完整上报的 Token 账单",
    "caption_empty": "暂无已上报的 Token 账单",
    "note_unpriced": "有未计价模型：已保留其 Token，不给默认价格，金额仅为有价小计。",
    "note_unpriced": "Some models are unpriced: their tokens are kept, no default price is applied, and the amount covers priced usage only.",
    "note_unpriced_zh": "有未计价模型：已保留其 Token，不给默认价格，金额仅为有价小计。",
}
a = "Bot Token"
b = "Verification Token"
c = "Token 账单 · 四项合计"
d = f"{row['label']} {row['compact']} Token"
""", encoding="utf-8",
    )
    hits = gs._scan_python(sample)
    assert [h.line for h in hits if _allowed(h)] == [2, 3, 4, 5, 6, 12]
    assert [h.line for h in hits if not _allowed(h)] == [7, 9, 10, 11]


def test_log_lines_are_not_user_copy(tmp_path, monkeypatch) -> None:
    # 总规则 4：日志不算用户可见文字。Windows 壳把入口切换的日志交给注入的 logger
    # （deps.log → console.warn，logLine → %APPDATA%\Familiar\logs\familiar.log），里面照实写「本机核」
    # 是排障要用的；但同一个文件里真正上屏的字面量照拦 —— 不能因为认 logger 就把整行放过。
    monkeypatch.setattr(gs, "ROOT", tmp_path)
    sample = tmp_path / "windows/src/entry-switch.ts"
    sample.parent.mkdir(parents=True)
    sample.write_text(
        "export function f(deps: SwitchDeps) {\n"
        "  deps.log('join: 退休本机核失败（连接不受影响）')\n"
        "  logLine(`route: ${url} 连不上（本机核已退休）→ ${next}`)\n"
        "  return '共享中继连不上'\n"
        "}\n",
        encoding="utf-8",
    )
    hits = gs._scan_c_like(sample)
    assert {h.term for h in hits} == {"共享中继", "中继"}, hits   # 第 4 行的返回串照拦
    assert {h.line for h in hits} == {4}, hits                   # 日志那两行（2、3）不拦


def test_scan_covers_every_end() -> None:
    kinds = {k for k, _ in gs.user_visible_files()}
    # site（官网）不进开源仓：那份树里没有官网页面可扫，扫描器自然产不出这一端。
    assert {"c", "swift", "loc", "axml", "py", "plain"} | (set() if _PRIVATE_ENDS else {"site"}) <= kinds
    paths = {str(p.relative_to(gs.ROOT)) for _, p in gs.user_visible_files()}
    musts = ["web/src/i18n/en.ts", "android/app/src/main/res/values/strings.xml", "macos/Resources/en.lproj/Localizable.strings",
             "core/src/pam/base/locale.py"]
    musts += [p for p in ("site/public/privacy.html", "ios/Familiar/AppModel.swift", "ios/Familiar/RootView.swift")
              if (gs.ROOT / p).exists()]
    for must in musts:
        assert must in paths, must
    assert not [p for p in paths if p.startswith("ios/") and "/Tests/" in p], "iOS 单测不是用户界面，不该被扫"


def test_join_code_has_one_name_in_install_script() -> None:
    # 安装脚本是用户在终端里直接读到的话（`npx @yoliyoli/familiar install`、官网一行命令），不在 gs.scan_all 的范围里：
    # 「加入码」只能叫加入码（术语表第 7 条），脚本里不许再出现配对码 / 接入码；cli/data 是它的随包副本，两份都查
    for rel in ("core/scripts/install_core.sh", "cli/data/install_core.sh"):
        text = (gs.ROOT / rel).read_text("utf-8")
        bad = [f"{rel}:{i}: {line.strip()[:100]}" for i, line in enumerate(text.split("\n"), 1) if "配对码" in line or "接入码" in line]
        assert not bad, "安装脚本里「加入码」被写成了别的叫法：\n" + "\n".join(bad)
