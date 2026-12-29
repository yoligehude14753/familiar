# 年度报告的隐私层（CONTRACT v3.3 §0 铁律 3/4）：只有**静默**清洗，界面不出现任何脱敏开关与免责提示。
# 口径：
#   - clean 只换「值」不删句子：机器密钥走 pam.guard.credentials.redact_secrets，
#     凭证 / 资金 / 证件词走 pam.mem.about_you._SECRET，再补那两个模块不管的几类
#     （卡号、6 位验证码、邮箱、手机号、内网与中转 URL、本机绝对路径）—— 老规则不够严的地方只叠加，不改它们；
#   - display_census / safe_census：v3.3 起是**同一个行为** —— 所有字符串过 clean，再把家目录用户名换成「我」；
#     不再有 Project A/B/C、不再抽象凌晨原话、不再取整成本（函数名保留，只为 rpc / render 的旧调用点）；
#   - project_name：cwd → 人话化 basename（`_pm_deliverable_assets` → `Pm Deliverable Assets`）；
#   - 占位项目名（is_placeholder_project / placeholder_project_name）：**唯一真相源** —— 目录名等于没起名
#     （Project / Project A / Unknown / 未命名 / **Agent 的默认工作目录 Default Workspace 一族** /
#     纯数字 / 纯哈希 / 空串）时不许上屏。census 的 `projects.top`
#     用它整行剔除（宁可少一行），themes 的标题闸用它整条不做；引用不到项目名的地方给 PLACEHOLDER_PROJECT_NAME
#     那句人话。两边各写一份清单就是「主题挡住了、卡片上照样裸出 Project」那张票的成因，所以只此一份；
#   - audit：只扫 5 类 —— 密钥 / 验证码 / 卡号 / 绝对路径 / 用户名（`Project A` 之类不再算泄漏）。
# 硬红线：展示前不许出现完整本机绝对路径（/Users/…、C:\…）、任何密钥形状与家目录用户名。
from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..base import respath
from ..guard.credentials import redact_secrets, replace_spans, secret_spans
from ..mem.about_you import _SECRET
from ..runtime.netpolicy import is_public

log = logging.getLogger("pam.annual_report.privacy")

# 年报会跨越改名日期。系统注入和模板关键词按同一份历史名称识别，用户的项目名保持原样。
HISTORIC_PRODUCT_NAMES = frozenset(
    name.casefold() for name in json.loads(respath.pkg_file("data", "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"]
)

MASK = "[已隐去]"

# 年报读取自己所在会话时的内部用途标记。只说明「这条用户输入触发了年报控制动作」，
# 不改正文、可见性、原始来源；只挡在历史语料之外，用户仍能在聊天里看到原句。
REPORT_CONTROL_META_KEY = "annual_report_control"
# 仅内部 census/state 的 Prompt 文本 → 原消息事件 ID 集合映射；渲染前剥离，不进公开返回/HTML。
PROMPT_EVENT_INDEX_KEY = "_prompt_event_ids"
ME = "我"  # 家目录用户名在展示字段里的替身（CONTRACT v3.3 §5：用户名不进任何展示字段）
# 换完名字后「我 这一年」里那个空格在中文里多余：紧跟中文时挤掉（英文语境里「我」前面的空格不动）
_ME_SPACE = re.compile(rf"{ME}\s+(?=[\u4e00-\u9fff])")

# 本机绝对路径：三平台常见根，一路吃到空白 / 引号 / 中文标点为止（路径里可以有冒号，Windows 盘符要用）
_ABS_PATH = re.compile(
    r"/(?:Users|home|root|private|var/folders|tmp|opt/homebrew|mnt/[a-z])(?:/[^\s\"'`<>，。；：、）】|]*)*"
    r"|[A-Za-z]:\\[^\s\"'`<>，。；、）】|]*"
)
# URL：内网 / 中转的那一类整段换掉（官方站点的链接留着，报告里引用个文档地址不算泄漏）
_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"'）】,，。]+")
# guard 的阈值按「真密钥长度」定（ghp_ 要 20 位以上）。年终报告里出现的是别人贴的样例与假串，阈值放宽一档再扫一遍。
_LOOSE_SECRET = re.compile(
    r"\b(?:sk|rk)-(?:ant-|proj-)?[A-Za-z0-9_-]{6,}"
    r"|\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{6,}"
    r"|\bAKIA[0-9A-Z]{8,}"
    r"|\bxox[bporase]-[A-Za-z0-9-]{6,}"
    r"|\bglpat-[A-Za-z0-9_-]{6,}"
    r"|\bxapp-[A-Za-z0-9-]{6,}"
    r"|\bhf_[A-Za-z0-9]{8,}"
    r"|(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{6,})"
)
_CARD = re.compile(r"(?<![\d.])\d{16,19}(?!\d)")  # 连续 16–19 位数字：银行卡 / 信用卡（排除小数点后的浮点尾数）
_LONG_DIGITS = re.compile(r"(?<!\d)\d{6,}(?!\d)")  # 凭证上下文里的长数字
_CODE6 = re.compile(r"(?<!\d)\d{6}(?!\d)")  # 6 位纯数字验证码（要前后文有说法才算）
_CODE_CONTEXT = re.compile(r"验证码|校验码|动态码|安全码|\b(?:code|otp|passcode|verification)\b", re.I)
_CODE_WINDOW = 24  # 说法与数字之间隔多远还算同一句（「验证码已发到手机，748219」）
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
# 中文可以紧贴标识符，不能用 Unicode 的 \b。短英文复合词不属于机器标识。
MACHINE_TOKEN = re.compile(
    r"(?<![a-z0-9])(?=[a-z0-9_-]{23,}[a-z0-9])"
    # 小数点后的版本尾段（如 qwen3.8-flash-…）不能单独算一个长标识。
    r"(?:(?<!\d\.)(?:[a-z0-9]+(?:[-_]+[a-z0-9]+)+)|[a-f0-9]{24,}|(?=[a-z]*\d)[a-z0-9]{24,})"
    r"(?![a-z0-9])", re.I | re.ASCII)
_DIGITS_ANY = re.compile(r"\d+")

# 保留文档域：真实文本里出现它们的地方基本就是内网 / 中转的样例地址（CONTRACT §6 的 secret-relay.internal.example）
_DOC_SUFFIXES = (".example", ".test", ".invalid")
# 名字里带这些标记的当内网 / 中转（relay.xxx、api-proxy.xxx、oneapi.xxx）
_RELAY_LABELS = frozenset({"relay", "proxy", "mirror", "gateway", "gw", "oneapi", "newapi", "one-api", "new-api",
                           "tunnel", "jump", "intranet", "internal", "lan"})

# 英文按词判：chrome 里的 hr 不算；中文按片段包含判
_ZH_SENSITIVE = ("工资", "薪酬", "薪资", "薪水", "奖金", "绩效", "考勤", "报销", "人事", "招聘", "合同", "客户",
                 "身份证", "护照", "密钥", "密码", "银行卡", "信用卡", "财务", "发票", "税务", "病历", "医疗",
                 "社保", "公积金", "离职", "裁员", "投标", "标书", "隐私", "实名")
_EN_SENSITIVE = frozenset({
    "payroll", "payrolls", "salary", "salaries", "compensation", "bonus", "hr", "recruit", "recruiting", "hiring",
    "contract", "contracts", "client", "clients", "customer", "customers", "secret", "secrets", "confidential",
    "private", "pii", "kyc", "idcard", "passport", "finance", "financial", "ledger", "invoice", "invoices",
    "tax", "taxes", "medical", "patient", "patients", "resume", "resumes", "candidate", "bank", "billing",
    "payment", "payments", "payout", "payouts",
})
_ASCII_RUN = re.compile(r"[A-Za-z]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]*|[a-z]+")
_ZH_RUN = re.compile(r"[\u4e00-\u9fff]+")

# 目录名切词：下划线 / 连字符 / 空格 / 点都是分隔（`_pm_deliverable_assets` → pm / deliverable / assets）
_TOKEN_SPLIT = re.compile(r"[\s_.\-]+")
# 纯哈希段（`9f3a1c2d`、`a1b2c3`）：目录命名习惯里的噪声，人话化时丢掉
_HEX_TOKEN = re.compile(r"[0-9a-f]+")


# ---------------------------------------------------------------- 值级脱敏


def private_host(host: str) -> bool:
    """这个域名 / IP 是不是本机或内网：环回、私网、链路本地、单段主机名、.local / .internal / .lan 这类内网后缀。
    空 host（相对 URL、file:）也算内网。中转站不算内网（见 relay_host）。"""
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    # 报告中的通配符与本地域名也要隐藏。这里只按字面判断，不查询 DNS。
    return "*" in h or h.endswith(".localdomain") or not is_public(h)


def relay_host(host: str) -> bool:
    """这个域名是不是中转 / 样例地址：名字里带 relay / proxy / mirror / gateway / oneapi 这类标记，
    或是 .example / .test / .invalid 这类保留文档域（真实文本里出现基本就是内网中转样例）。"""
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    if not h:
        return False
    if h.endswith(_DOC_SUFFIXES):
        return True
    return any(label in _RELAY_LABELS for label in h.split("."))


def _credential_words(text: str) -> bool:
    """这段里有没有凭证 / 资金 / 证件词：直接问 about_you._SECRET，但先把数字抽掉——
    它自带 `\\b\\d{6,}\\b` 那一条是「整句不要」的判法，留着当门会自己触发自己。"""
    return bool(_SECRET.search(_DIGITS_ANY.sub(" ", text)))


def _mask_url(m: re.Match) -> str:
    """内网 / 中转 URL 整段换掉；官方站点的链接原样留着。"""
    raw = m.group(0)
    try:
        host = urlsplit(raw).hostname or ""
    except ValueError:  # 端口不是数字这类坏 URL：形似 URL 就当敏感
        return MASK
    return MASK if (private_host(host) or relay_host(host)) else raw


def _code_spans(text: str) -> list[tuple[int, int]]:
    """6 位纯数字验证码的位置：前后 _CODE_WINDOW 个字符里有「验证码 / 校验码 / code / otp」才算（订单号、年份不算）。"""
    return [m.span() for m in _CODE6.finditer(text)
            if _CODE_CONTEXT.search(text[max(0, m.start() - _CODE_WINDOW): m.end() + _CODE_WINDOW])]


def _mask_codes(text: str) -> str:
    """把验证码形状的数字换成占位（说法留着：报告里能看出「这里本来有个验证码」）。"""
    return replace_spans(text, _code_spans(text), lambda _v: MASK)


def clean(text: str) -> str:
    """一段文字里的值级隐私换成 [已隐去]：密钥（复用 guard 的规则再放宽一档）、卡号、验证码、邮箱、手机号、
    内网与中转 URL、本机绝对路径。幂等：跑两遍结果一样（占位符里没有数字、@、斜杠，不会被二次命中）。"""
    if not text or not isinstance(text, str):
        return ""
    out = _URL.sub(_mask_url, text)
    out = _ABS_PATH.sub(MASK, out)
    out = redact_secrets(out)  # pam.guard 的机器密钥规则（自带占位符，先跑）
    out = _LOOSE_SECRET.sub(MASK, out)
    out = _EMAIL.sub(MASK, out)
    out = _CARD.sub(MASK, out)
    if _credential_words(out):  # 与 about_you.unsafe 同口径：出现凭证 / 资金词，长数字一律当敏感值
        out = _LONG_DIGITS.sub(MASK, out)
    out = _mask_codes(out)
    return _PHONE.sub(MASK, out)


# ---------------------------------------------------------------- 用户名


def home_user() -> str:
    """当前家目录的用户名（`Path.home().name`）。取不到（HOME 未设 / 家目录不存在）就返回空串，
    调用方按「没有用户名可去」处理。audit 与 display 都走这一个入口，判据只有一份。"""
    try:
        return str(Path.home().name or "")
    except (RuntimeError, OSError):  # 没有家目录（容器 / 服务账号）：不算错误，只是无可去之名
        return ""


@lru_cache(maxsize=8)
def _user_pattern(name: str) -> re.Pattern[str]:
    """用户名的匹配：前后不许粘着字母数字下划线（`dev` 不许吃掉 `device`、`dev_tools`），大小写不敏感。"""
    # 服务账号 ai 与年报常用词同名。只在真正的家目录 / 登录名语境里认作用户名：
    # `/home/ai/...`、`/Users/ai/...`、`C:\Users\ai\...`、`user=ai`。
    # 不把 HTML / JS 正则里的 `ai/i`、`AI\s` 之类任意斜杠相邻的 ai 当成账号。
    if name.casefold() == "ai":
        return re.compile(
            r"(?:(?<=/home/)ai(?=[/\\]|$)"
            r"|(?<=/Users/)ai(?=[/\\]|$)"
            r"|(?<=:\\Users\\)ai(?=[/\\]|$)"
            r"|(?<=user=)ai\b)",
            re.I,
        )
    return re.compile(rf"(?<![A-Za-z0-9_.\-]){re.escape(name)}(?![A-Za-z0-9_\-])", re.I)


def mask_user(text: str) -> str:
    """把家目录用户名换成「我」。太短的名字（1 个字）不动：那样会把普通词打散，得不偿失。"""
    name = home_user()
    if not text or not isinstance(text, str) or len(name) < 2:
        return text or ""
    return _ME_SPACE.sub(ME, _user_pattern(name).sub(ME, text))


def scrub_text(text: str) -> str:
    """展示字段的统一处理：先值级脱敏（clean），再抹掉家目录用户名。幂等。"""
    return mask_user(clean(text))


# ---------------------------------------------------------------- 模板句 / 系统提示（v5 U2）

# 结构化信号①：消息信封标签（方括号 / XML 壳 / `System:` 行首）。只认「派单 / 系统 / 任务」这一族，
# 人也会自己打的 `[图片]`、`[链接]`、`[截图]` 不在其中 —— 判据宁可窄，也不要误杀他的口语。
# 图片前缀连同该条输入按噪声丢弃，避免附件说明进入关键词和原话池。
_PROMPT_WRAPPER = re.compile(r"^\[image\s+\d+\s*:|\bsender\s*\(untrusted metadata\)\s*[:：]", re.I)
_SHELL_TAG = re.compile(
    r"^\s*(?:"
    r"[\[【(（]\s*(?:子任务|子代理|子线程|子\s*[Aa]gent|系统|系统提示|任务|派单|指令|提示词|"
    r"[Ss]ub[-\s]?[Aa]gent|[Ss]ub[-\s]?[Tt]ask|[Ss]ystem|[Tt]ask|[Pp]rompt|[Ii]nstructions?)\s*[\]】)）]"
    r"|<\/?(?:system|system[-\s]?reminder|task|tasks|scheduled[-_\s]?(?:task|run)|instructions?|function_calls|tool_use|tool_result|"
    r"agent_notification|cross-session-message|available_subagent_models|dynamic_tool_catalog|"
    r"commit_attribution_message|antml:[\w:.\-]+)\b"
    r"|(?:system|assistant|tool)\s*[:：]"
    r"|role\s*[:：]\s*(?:system|tool|assistant)\b"
    r")",
    re.I,
)
# 结构化信号①b：Familiar 自己的定时任务 / 目标推进 / 运行时触发信封。
# 现场：`[定时任务运行] 这次是按计划运行。 这件事怎么来的：你自己建的跟进，他没交代过。`
# 被当成用户原话，占住了凌晨原话并污染话题词。这些都是程序写给执行者的任务单，不是他本人的话；
# 只认明确的内部标签与固定触发句，不按「运行 / 任务 / 跟进 / 交代」这类普通词封杀，免得误伤真人聊天。
_TRIGGER_ENVELOPE = re.compile(
    r"^\s*(?:"
    r"[\[【(（]\s*(?:定时任务运行|目标推进|运行时|补充指示|手机任务(?:\s+[^\]】)）]*)?)\s*[\]】)）]"
    r"|[\[【(（]\s*scheduled[-\s]?(?:task|run)(?:[-\s]?run)?\s*[\]】)）]"
    r"|这次是(?:按计划运行|上次失败后接着做|上次中断后接着做|用户批准后接着做|上次失败后的重试)[。.]"
    r"|这次是(?:用户刚在界面上点了立即运行|前几次运行都没成功)"
    r"|this\s+is\s+(?:a\s+)?scheduled\s+(?:run|task)\b"
    r")"
    # Claude Code 等外部工具的定时任务自动运行声明句：整句只认固定句式，不碰用户讨论「scheduled task / automated」的真人英文。
    r"|this\s+is\s+an?\s+automated\s+(?:run|execution)\s+of\s+(?:a\s+)?scheduled\s+(?:task|job)\b"
    r"|the\s+user\s+is\s+not\s+present\s+to\s+answer\s+questions\b",
    re.I,
)
# 外部工具把回执也存成 user。只认开头的机器信封，正文提及后台任务、工具或值守不算。
_AGENT_CALLBACK = re.compile(
    r"^(?:"
    r"background job (bash|workflow)-[\w.-]+\s+\(\1:"
    r"|background subagent \S+ (?:"
    r"finished and will do no further work unless you send it more\."
    r"|(?:failed|was stopped) before it finished\.(?=$| it left | its closing message| summary:)"
    r"|(?:finished|completed|failed|exited|returned|timed out)\b[.:]? (?:status|summary|result|error|exit code):"
    r")"
    r"|\[schedule (?:reminder\b[^\]]*|change)\]"
    r"|(?:agent \S+|another (?:agent|[^:]{1,64} session)) sent a message:"
    r"|message type: \S+ sender:"
    r"|background \(from the session that started this one\)"
    r"|\[request interrupted by user(?: for tool use)?\]"
    r"|this session is being continued from a previous conversation\b"
    r"|this is an automatically generated checkpoint condensing an earlier span of the conversation"
    r"|please continue with the conversation based on the summarized context above\."
    r"|your previous response was interrupted\. continue from where you left off\."
    r"|repeated tool call detected: - tool: \S+ - consecutive_calls:"
    r'|the working directory changed from ".*?" to ".*?"\.$'
    r"|(?:<user_query>)?briefly inform the user about the task result and perform any follow-up actions \(if needed\)"
    r"|perform any necessary follow-up actions in response to the subagent completion above"
    r"|the (?:beginning of the )?above subagent result is already visible to the user"
    r"|automation: .+? automation id: \S+ automation memory:"
    r"|\.?\s*(?:you must follow these steps in order:|do not create a new automation for any trigger time, trigger date, or recurrence)"
    r"|你是.{1,64}的第二重值守[，,](?:定时启动|替代「[^」]+」的缺口)。工作目录[^。]{0,120}。本轮目标[:：]"
    r"|（原文已过期删除，只留出处：agent\."
    r")",
    re.I,
)
# 结构化信号②：工具调用壳（键名本身就是证据，不需要看语义）
_TOOL_SHELL = re.compile(
    r"\"type\"\s*:\s*\"tool|tool_use_id|tool_result\b|<\/?function_calls\b|<\/?invoke\s+name=",
    re.I,
)
# 结构化信号③：英文自述模板开头（所有系统提示词的第一句都是这种自述句式）
_EN_TEMPLATE = re.compile(
    r"^\s*(?:you are\b|you're\b|your (?:task|role|job|goal|responsibility)\b|"
    r"as an? (?:ai|assistant|model)\b|follow these instructions\b)",
    re.I,
)
# 结构化信号③b：Markdown 标题开头的系统提示块。现场那种 `# Unified Memory & Skill Tidy (...) You are performing ...`
# 标题在第一行，`_EN_TEMPLATE` 只锚整段行首的 `You are` 会整条漏掉；行首标题块按机器/模板提示整条挡掉。
_MD_HEADING = re.compile(r"^\s*#{1,6}\s")
# 英文系统提示自述（`You are performing ...` / `You are an AI ...`）：可能紧跟 Markdown 标题或标题行之后而不在整段
# 行首（`# Unified Memory ... You are performing ...` / `Unified Memory ... You are performing ...`），
# 只认这两类强系统提示词组，不扫正文里的普通 `you are`，避免误杀真人英文短句。
_EN_SYSTEM_PROMPT = re.compile(
    r"\b(?:you are performing\b|you are an? (?:ai|assistant|expert|model)\b)",
    re.I,
)
# 文本兜底信号④：第二人称规约口气（模板在对「执行者」下命令，人说话是商量 / 交代）
_INSTRUCTION_TONE = re.compile(
    r"你不用|你不能|你不许|你不得|你不必|你不要|你必须|你需要|你应该|你的任务|你的角色|你的职责|你的目标是|"
    r"请你不要|请不要|禁止你|不要自己|不许自己|不准自己|不准你|"
    r"(?i:\byou (?:must|should|shall|may not|must not|should not|cannot|can't|need to|are required|"
    r"are not allowed|will not|do not)\b)"
    r"|(?i:\byour (?:task|role|job|goal|responsibility)\b)",
)
INSTRUCTION_TONE_MIN = 40  # 口气判据的字数门：口语短、规约长（详见 is_instruction_like 的 docstring）

_ELLIPSIS_ONLY = re.compile(r"^[\s.。…·•\-—_~*'\"“”‘’`]+$")
_MASK_ONLY = re.compile(
    r"^(?:\[?(?:已隐去|已脱敏|已隐藏|已省略|省略|略|redacted|masked|hidden|omitted|ellipsis)\]?)+$",
    re.I,
)


def is_non_evidence_text(text: Any) -> bool:
    """文本本身是否只是占位/省略号，或宿主/工具的派单信封，不能作为用户历史证据。

    只认结构形态，不按业务词封杀：普通短句、真实重复和用户原话里的业务词都原样保留。
    省略号、纯标点、脱敏占位单独判；其余交给唯一的 `is_instruction_like`。
    """
    body = " ".join(str(text or "").split())
    if not body:
        return True
    compact = re.sub(r"\s+", "", body).strip("[]()（）【】<>《》\"'“”‘’")
    if not compact or _ELLIPSIS_ONLY.fullmatch(body) or _ELLIPSIS_ONLY.fullmatch(compact) or _MASK_ONLY.fullmatch(compact):
        return True
    return is_instruction_like(body)


def is_instruction_like(text: str) -> bool:
    """这句话是不是「写给执行者的模板 / 系统提示」，而不是他本人对 Agent 说的话（v5 U2）。

    现场：p3「凌晨」那屏引用的原话是 `[子任务] 他没有开口…你不用、也不能自己写文件` —— 子任务派单模板
    混进了原话池，被当成「他这一年说过的话」印在卡上。它不是用户输入，是宿主 / 派单器写的信封，所以要在
    **采集端（census 的入池口）** 挡住，而不是上屏前打码：在池子里，它还会污染高频 Prompt、关键词语料、
    项目名归纳与「用户平均字数」这笔账。

    判据分四类。前两类是**结构化信号**（信封与键名，命中即机器，不看语义也能判）：
      1) 信封标签开头 / 包裹：`[子任务]`、`[系统]`、`[任务]`、`[subagent]`、`<system-reminder>`、`<task>`、
         `System:`、`role: system`，以及 Familiar 自己的定时任务 / 目标推进 / 运行时触发信封
         （`[定时任务运行] 这次是按计划运行。`、`[目标推进]`、`[Scheduled task]` 等）。人不会给自己的话贴
         「派单 / 系统 / 定时任务运行」这类标签；这几种标签在真实语料里只出现在宿主注入与后台任务单上。
         （`[图片]` / `[链接]` 这类人也打的不在其中；单说「按计划运行 / 跟进」的普通聊天也不在其中。）
      2) 工具调用壳：`"type": "tool_use"`、`tool_use_id`、`tool_result`、`<function_calls>`、`<invoke name=`。
         工具回执与调用参数是程序写的，键名本身就是证据。
    后两类是**文本兜底**（结构化信号缺席时才用得上）：
      3) 英文自述模板开头：`You are …` / `Your task is …` / `Your role is …`。所有系统提示的第一句都是这种
         自述句式；中文用户不会用英文向自己的 Agent 自述身份。
      4) 第二人称规约口气 + 长度 > `INSTRUCTION_TONE_MIN`（40 字）：`你不用 / 你不能 / 你必须 / 你的任务 /
         请不要` 这类。为什么必须再加长度门 —— 人话里也有「你别动」「你不用管了」「你不能这么写吧」，但它们
         都短；模板句是成段的规约。这道门就是「保住口语、挡住规约」的边界（现场那句是靠信号①挡下的，不靠它）。
    """
    body = " ".join(str(text or "").split())
    if not body:
        return False
    # [user] 只在识别内层信封时忽略，正文里的同名 CSS 选择器必须保留。
    body = body.removeprefix("[user] ").lstrip()
    if _PROMPT_WRAPPER.search(body):
        return True
    if _SHELL_TAG.match(body) or _TRIGGER_ENVELOPE.match(body) or _AGENT_CALLBACK.match(body) or _TOOL_SHELL.search(body):
        return True
    if _MD_HEADING.match(body):
        return True
    if _EN_TEMPLATE.match(body) or _EN_SYSTEM_PROMPT.search(body):
        return True
    return len(body) > INSTRUCTION_TONE_MIN and bool(_INSTRUCTION_TONE.search(body))


# ---------------------------------------------------------------- 项目名


def _basename(cwd: str) -> str:
    """cwd → 末级目录名：三平台都认（/Users/x/proj、C:\\work\\proj、尾部带斜杠都行）。"""
    p = (cwd or "").strip().strip("\"'").replace("\\", "/").rstrip("/")
    return p.rsplit("/", 1)[-1].strip() if p else ""


def _name_tokens(name: str) -> tuple[list[str], list[str]]:
    """项目名切词：英文按驼峰 / 分隔符切小写词（acmePayroll-2026 → acme, payroll），中文按连续片段给。"""
    ascii_tokens = [t.lower() for run in _ASCII_RUN.findall(name or "") for t in _CAMEL.findall(run)]
    return ascii_tokens, _ZH_RUN.findall(name or "")


def is_sensitive_project(name: str) -> bool:
    """项目名敏不敏感：覆盖 工资 / 薪酬 / 合同 / 客户 / 身份证 / 密钥 与 payroll / salary / secret / hr。
    英文按词判（threshold 里的 hr 不算），中文按片段包含判。
    v3.3 起展示与审计都不再拿它做匿名（Project A/B/C 已删），判据留着给上游需要问「这个名字敏不敏感」的地方。"""
    tokens, zh = _name_tokens(name)
    if any(t in _EN_SENSITIVE for t in tokens):
        return True
    return any(word in seg for seg in zh for word in _ZH_SENSITIVE)


def _cap(word: str) -> str:
    """首字母大写，其余原样（`pm` → `Pm`，`API` 仍 `API`，中文不动）。"""
    return word[:1].upper() + word[1:] if word[:1].isascii() and word[:1].islower() else word


def _noise_token(token: str) -> bool:
    """纯数字段（2026）与纯哈希段（9f3a1c2d、a1b2c3）不是名字，人话化时丢掉。"""
    if token.isdigit():
        return True
    low = token.lower()
    return len(low) >= 6 and bool(_HEX_TOKEN.fullmatch(low)) and any(c.isdigit() for c in low)


def project_name(cwd: str, index: int = 0) -> str:
    """cwd → 展示用项目名：**人话化的末级目录名**（`_pm_deliverable_assets` → `Pm Deliverable Assets`、
    `annual-report` → `Annual Report`）：去掉 `_` / `-` / `.` 分隔、丢纯数字与纯哈希段、每词首字母大写。
    `index` 是 v3.3 之前匿名编号（Project A/B/…）留下的对齐参数，现在不参与结果，保留只为旧调用点不改名。"""
    base = _basename(cwd)
    if not base:
        return ""
    words: list[str] = []
    for token in _TOKEN_SPLIT.split(base):
        token = token.strip()
        if not token or _noise_token(token):
            continue
        if token.isascii() and token.isalpha():
            words += [_cap(h) for h in _CAMEL.findall(token) if h]  # 驼峰拆开：acmePayroll → Acme Payroll
        elif token.isascii():
            words.append(_cap(token))  # 带数字的整段原样留（Familiar147 不许被削成 Familiar）：数字本身是名字的一部分
        else:
            words.append(token)  # 中文段原样：人名化不该动中文
    # 整段都是噪声（纯哈希目录）：退回清洗后的原名，别给出一个空项目名
    return " ".join(words) or clean(base)


# ---------------------------------------------------------------- 占位项目名（没起名的目录）


# 引用不到项目名时的那句人话（产品口径：宁可说「几个没命名的目录」，也不把 `Project` 印到卡上）
PLACEHOLDER_PROJECT_NAME = "几个没命名的目录"
# 占位名的判定表：**唯一真相源**。census 的 `projects.top`（整行剔除）与 themes 的主题标题闸（整条不做）
# 都调这一份，不许再各写一份清单——分叉一次，就是「主题侧挡住了、16 人画廊的卡片上照样裸出 Project」。
# 命中集合（先按 _norm_project_name 归一：分隔符 / 空白压成单空格、大小写拉平）：
#   - `Project` 及其变体：`project 2`、`Project A / B / C…`（v3.3 之前那套匿名编号的回流也算）、
#     `project-3`（归一成 `project 3`）；`projectile` 这种真词不算（后缀必须独立成词）；
#   - `Unknown` / `unknown` / `Unnamed` / `未命名` / `未命名项目` / `未知`；
#   - **Agent 的默认工作目录**：`Default Workspace` / `default-workspace` / `DEFAULT_WORKSPACE` /
#     `workspace` / `workspace 2` / 裸 `default`。为什么这几个词也算：它们不是他起的项目名，是宿主 /
#     Agent 出厂就带的默认工作目录（Claude Code 的 `workspace`、Antigravity / DSH 的 `default-workspace`、
#     Cursor 的 `Default Workspace`），一年里能出现几十次；上了卡就等于替他宣布「我这一年没建过项目」，
#     而这恰恰是最容易被当成「今年在忙什么」的那个槽位（p4）印出来的名字；
#   - `项目` / `项目 2` 这类没起名的中文目录，以及 misc / other / todo / tmp / demo / none / n/a 这类通用词
#     （它们在主题标题里与 `Project` 是同一类噪声，两处共用一张表才不会分叉）；
#   - 纯数字（`2026` / `123456`）、纯哈希（`9f3a1c2d`）、空串（见 _noise_project_name）。
_PLACEHOLDER_PROJECT = re.compile(
    r"(?i)^(?:"
    r"project(?:\s+(?:[a-z]|\d{1,4}))?"          # Project / Project A / Project 2（Projectile 不算）
    r"|项目(?:\s*[\d一二三四五六七八九十]*)?"
    # Agent 的默认工作目录一族：分隔符已由 _norm_project_name 压成单空格，所以只处理「词 + 空格」形态
    r"|(?:default\s+)?workspace(?:\s+(?:[a-z]|\d{1,4}))?"
    r"|default"
    r"|unknown|untitled|unnamed|未命名(?:项目)?|未知|待整理|待定|日常|杂项|其他|其它"
    r"|misc|other|miscellaneous|todo|tmp|temp|demo|none|null|n/a"
    r")$"
)  # annual-words: ignore 过滤表本体：这些词必须整份列举，漏一个就裸出一次 Project
# 归一用的分隔符：`_` / `-` / `.` 与各种空白都算词的边界（`Project-2` 与 `project  2` 是同一个占位名）
_PROJECT_SEP = re.compile(r"[\s_\-.]+")


def _norm_project_name(name: Any) -> str:
    """占位名判定前的归一：去首尾、分隔符与空白压成单空格、大小写拉平；空名字给空串。"""
    return _PROJECT_SEP.sub(" ", str(name or "")).strip().casefold()


def _noise_project_name(norm: str) -> bool:
    """归一后的名字是不是「不是名字的数字」：纯数字（`2026` / `123456`）与纯哈希（`9f3a1c2d`）。
    与 census 的项目噪声口径同一个判法（含数字的十六进制才算哈希，`facade` 这种真词不算）。"""
    compact = norm.replace(" ", "")
    if compact.isdigit():
        return True
    return len(compact) >= 6 and bool(_HEX_TOKEN.fullmatch(compact)) and any(c.isdigit() for c in compact)


def is_placeholder_project(name: Any) -> bool:
    """这个名字是不是「等于没起名」的占位名：Project（含 `Project 2` / `Project A/B/C`）/ Unknown /
    未命名（含 `未命名项目`）/ Agent 的默认工作目录（`Default Workspace` / `default-workspace` /
    `workspace` / 裸 `default`，大小写与 `-`·`_`·`.` 分隔符都容错）/ 纯数字 / 纯哈希 / 空串 /
    misc·other·todo·tmp 这类通用词。

    命中即**不许上屏**：`projects.top` 整行剔除（宁可少一行）、主题标题整条不做；
    引用不到项目名的地方一律换成 PLACEHOLDER_PROJECT_NAME 那句人话。`name` 传目录 basename 或
    `project_name()` 的成品都行（两边都是「词 + 空格」的形状）。默认工作目录这一族走的还是**同一条路**
    （`census._aggregate` 的 `unnamed_cwds` → `_unnamed_rollup` 聚合行），不另开一套逻辑。
    """
    norm = _norm_project_name(name)
    if not norm:
        return True  # 空名字（没有 cwd / 目录名是空串）同样是没起名
    return bool(_PLACEHOLDER_PROJECT.match(norm)) or _noise_project_name(norm)


def placeholder_project_name(name: Any, fallback: str = PLACEHOLDER_PROJECT_NAME) -> str:
    """占位名 → 体面的兜底展示名（`几个没命名的目录`）；正常名字原样返回（只去首尾空白，不改写）。

    这是「引用不到项目名」的唯一出口：产品文案里不许出现裸 `Project` / `Unknown` / 纯数字目录名。
    """
    text = str(name or "").strip()
    return fallback if is_placeholder_project(text) else text


# ---------------------------------------------------------------- 展示（v3.3：只有一轨）


def _scrub(obj: Any, fn: Callable[[str], str]) -> None:
    """把 dict / list 里每一段字符串就地换成 fn(它)；键名不动（渲染与评测都按键取值）。"""
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(val, str):
                obj[key] = fn(val)
            else:
                _scrub(val, fn)
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            if isinstance(val, str):
                obj[i] = fn(val)
            else:
                _scrub(val, fn)


def display_census(census: dict) -> dict:
    """展示态（v3.3 唯一的一轨）：所有字符串过 clean（密钥 / 卡号 / 验证码 / 邮箱 / 手机号 / 内网 URL / 绝对路径），
    再把家目录用户名换成「我」。不再匿名项目名、不再抽象凌晨原话、数值与键名一律不动。"""
    out = copy.deepcopy(census) if isinstance(census, dict) else {}
    if out:
        _scrub(out, scrub_text)
    return out


def safe_census(census: dict) -> dict:
    """v3.3 起与 display_census **完全等价**，仅为对齐保留（rpc / render / 评测还在这个名下调用）。
    原来的「项目名全匿名 + 凌晨原话抽象 + 成本取整」三条晒图态语义已随 CONTRACT v3.3 §0 铁律 3 删除。"""
    return display_census(census)


# ---------------------------------------------------------------- 泄漏审计（5 类）


def _strings(obj: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    """逐段吐出（键路径, 字符串）：audit 要报「哪一处漏了」，路径带到叶子键。"""
    if isinstance(obj, str):
        yield prefix or "$", obj
    elif isinstance(obj, dict):
        for key, val in obj.items():
            yield from _strings(val, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            yield from _strings(val, f"{prefix}[{i}]" if prefix else f"[{i}]")


_HTML_CODE = re.compile(r"<(script|style)\b([^>]*)>.*?</\1\s*>", re.I | re.S)
_JSON_TYPE = re.compile(r"""\btype\s*=\s*["']?application/(?:[\w.-]+\+)?json\b""", re.I)


def _audit_tracks(census: Any) -> list[tuple[str, Any]]:
    """要扫的几处：带 display / safe / html 就扫那几份；都没带就把传入的本身当展示态扫（直接喂 census 也能抓到泄漏）。"""
    if not isinstance(census, dict):
        return []
    display = census.get("display")
    if isinstance(display, dict):
        fallback: Any = display
    else:
        # 没带 display 时把传入的 dict 本身当展示态扫；顶层 html 字段另有 html 轨道，这里跳过免得同处报两遍。
        fallback = {k: v for k, v in census.items() if k not in ("html", "rendered_html", "html_preview")}
    tracks: list[tuple[str, Any]] = [("display", fallback)]
    safe = census.get("safe")
    if isinstance(safe, dict):
        tracks.append(("safe", safe))
    for key in ("html", "rendered_html", "html_preview"):
        if isinstance(census.get(key), str):
            # 模板键名和 CSS 不属于正文。内嵌 JSON 是阅读器实际使用的数据，必须一起审计。
            content = _HTML_CODE.sub(
                lambda m: m[0] if m[1].lower() == "script" and _JSON_TYPE.search(m[2]) else " ",
                census[key])
            tracks.append(("html", unescape(content)))
            break
    return tracks


def _leak(track: str, path: str, kind: str, raw: Any) -> dict:
    """一条泄漏记录：preview 走一遍 clean，报告里不再把那串密钥抄一遍。"""
    return {"track": track, "path": path, "kind": kind, "preview": clean(str(raw))[:40]}


def _leaks_in(track: str, path: str, text: str) -> list[dict]:
    """一段字符串里的泄漏：绝对路径 / 密钥 / 验证码 / 卡号 / 用户名，每类认第一处。
    v3.3 起不再把 `Project A` 之类当泄漏（匿名化本身已废除）。"""
    out: list[dict] = []
    for kind, pat in (("abs_path", _ABS_PATH), ("secret", _LOOSE_SECRET), ("card", _CARD)):
        m = pat.search(text)
        if m:
            out.append(_leak(track, path, kind, m.group(0)))
    spans = secret_spans(text)
    if spans:
        out.append(_leak(track, path, "secret", text[spans[0][0]:spans[0][1]]))
    codes = _code_spans(text)
    if codes:
        out.append(_leak(track, path, "code", text[codes[0][0]:codes[0][1]]))
    name = home_user()
    if len(name) >= 2:
        u = _user_pattern(name).search(text)
        if u:
            out.append(_leak(track, path, "user", u.group(0)))
    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for leak in out:  # 同一串被两套规则同时认出来（sk- 既在 guard 也在放宽的规则里）：只报一次
        key = (leak["kind"], leak["preview"])
        if key not in seen:
            seen.add(key)
            kept.append(leak)
    return kept


def audit(census: dict) -> dict:
    """扫展示态 / 晒图态（v3.3 里是同一份）与渲染后 HTML：只查 5 类 —— 绝对路径 / 密钥形状 / 验证码 / 卡号 / 用户名。
    返回 {"leaks": [{"track", "path", "kind", "preview"}], "checked": 扫过的字符串数}；评测断言 leaks 为空。"""
    leaks: list[dict] = []
    checked = 0
    for track, payload in _audit_tracks(census):
        for path, text in _strings(payload):
            checked += 1
            leaks += _leaks_in(track, path, text)
    if leaks:
        log.debug("年度报告隐私审计：%d 处泄漏（扫了 %d 段文字）", len(leaks), checked)
    return {"leaks": leaks, "checked": checked}
