# 用户在聊天里发来的凭据打码（MEITUAN-RUN-1824 第 11 条：用户在主聊天里写「你可以输是 xxxxxx，你直接使用密码」，原文入了库、也发给了模型）。
# 认的是「说法 + 值」：前面有「密码 / 支付密码 / 银行卡密码 / 登录密码 / 验证码 / 口令 / PIN / password …」，或「你可以输 / 帮我输」且这条消息里提到了密码、
# 验证码、支付这类字样，后面紧跟 4–8 位数字或带数字的口令串。只换掉值，说法留着（「密码是（已隐去的密码）」），「他给过密码」这件事还在。
# 光有数字不打码：订单号、金额、件数、日期、取件码不是凭据；数字后面跟着单位（年 / 元 / 次 / 位 …）的也不算。
# 入口：rpc chat.send、agent.run_turn、agent.queue.queue_input 入库和发给模型前各过一遍（幂等）；memory.looks_secret 用 found() 兜底，记忆和观察不存这类句子；
# 现查短信（sms.search、device.invoke 的 message.search）、读邮件（mail_tool list / search / get）返回前用 redact_all 过一遍。
# 开关与占位文字：policies/safety.toml [chat_credentials]。
# 另一半是机器密钥（API key、token、私钥、带密码的连接串、KEY=值）：SECRET_PATTERNS / redact_secrets，入库前统一打码，
# 邮件短信解析（ingest/parsers）和其他 AI 工具的会话（agent_ingest/obs）共用这一份，不各写一套；这部分不受上面的开关控制。
# 输入框发送前提醒（web lib/credentialHint.ts、Android ui/CredentialHint.kt）照抄这里的判法；三边测试读同一份正反例 tests/data/credential_cases.json，改这里要一起改。
from __future__ import annotations

import re

from ..base import design

_CODE_KEY = r"(?:短信|手机|登录|动态)?(?:验证码|校验码|动态码|安全码)|\b(?:otp|verification code|security code|one[- ]time code)\b"
_PW_KEY = (r"(?:支付|银行卡|信用卡|储蓄卡|交易|登录|登陆|开机|锁屏|解锁|取款|账户|账号|网银|微信|支付宝|钱包|App|app|手机|电脑|wifi|WiFi|WIFI|Wi-Fi)?"
           r"(?:密码|口令)|PIN码?|\b(?:password|passwd|passcode|pwd|pin)\b")
# 「你可以输 / 帮我输 / 你直接填」：本身不算凭据说法，要这条消息里另有 _CONTEXT 才认
_WEAK_KEY = r"(?:(?:你|您)(?:可以|就|直接|帮我|替我|给我|先)?|帮我|替我)(?:输入?|填(?:入|上)?)"
_CONTEXT = re.compile(r"密码|口令|验证码|校验码|动态码|支付|付款|指纹|\b(?:password|passcode|pin|otp)\b", re.I)
_GAP = r"(?:\s*(?:is|was|:)\s*|[\s:：=，,、是为就也成用的了]{0,6})[\"'“‘「『（(\[]?\s*"
_UNIT = r"(?!\s*(?:年|月|日|号|位|元|块|毛|角|次|个|分钟|分|秒|岁|%|％|天|小时|件|斤|公斤|克|kg|g\b|ml|米|km|楼|层|室|栋|单元|折|人|台|张|条|家))"
# 值域（C5-01）：4–12 位数字（以前只到 8 位，「密码是 123456789」这种 9 位密码就漏了）、含数字的 6–32 位混合串，
# 以及强上下文里的纯字母口令（下面 _STONG_LETTER）。全角逗号不是千分位：「验证码 482913，5 分钟内有效」
_DIGITS = rf"(?<![\d.¥$￥])\d{{4,12}}(?![\d.,]\d|\d){_UNIT}"
_MIXED = r"(?=[A-Za-z0-9!@#$%^&*_\-+=.]*\d)(?=[A-Za-z0-9!@#$%^&*_\-+=.]*[A-Za-z])[A-Za-z0-9!@#$%^&*_\-+=.]{6,32}(?![A-Za-z0-9!@#$%^&*_\-+=.])"
# 纯字母口令只在**强上下文**认：说法与值之间要有系词 / 冒号 / 等号（是、为、就是、等于、is、was、equals、: ： =），
# 而且值本身像口令（6–32 位，可带 ._- ）。光靠一个空格不算——「password manager」「密码 管理器」不是凭据。
_LINK = r"(?:\s*(?:是|为|就是|就等于|等于)\s*|\s*(?:is|was|equals)\s*|\s*[:：=]\s*)"
_LETTER = r"[A-Za-z][A-Za-z._\-]{5,31}"
_STRONG = re.compile(rf"(?P<key>{_CODE_KEY}|{_PW_KEY}){_GAP}(?P<val>{_DIGITS}|{_MIXED})", re.I)
_STONG_LETTER = re.compile(rf"(?P<key>{_PW_KEY}){_LINK}(?P<val>{_LETTER})(?![A-Za-z0-9_])", re.I)
_WEAK = re.compile(rf"(?P<key>{_WEAK_KEY}){_GAP}(?P<val>{_DIGITS})", re.I)
_IS_CODE = re.compile(_CODE_KEY, re.I)
_CJK = re.compile(r"[\u4e00-\u9fff]")
_PAIRS = {"（）", "()", "「」", "『』", "“”", "‘’", '""', "''", "[]"}

DEFAULTS = {"password_zh": "（已隐去的密码）", "code_zh": "（已隐去的验证码）", "password_en": "(password removed)", "code_en": "(code removed)"}


def _pol() -> dict:
    return design.policy("safety").get("chat_credentials", {}) or {}


def enabled() -> bool:
    return bool(_pol().get("enabled", True))


def _hits(text: str) -> list[tuple[int, int, str]]:
    """[(值的起点, 终点, password|code)]，按位置排、不重叠。"""
    t = text or ""
    out = [(m.start("val"), m.end("val"), "code" if _IS_CODE.search(m.group("key")) else "password") for m in _STRONG.finditer(t)]
    out += [(m.start("val"), m.end("val"), "password") for m in _STONG_LETTER.finditer(t)]
    if _CONTEXT.search(t):
        out += [(m.start("val"), m.end("val"), "password") for m in _WEAK.finditer(t)]
    out.sort()
    keep: list[tuple[int, int, str]] = []
    for a, b, kind in out:
        if a and b < len(t) and t[a - 1] + t[b] in _PAIRS:  # 「密码（382915）」：括号连同值一起换，不留成双层括号
            a, b = a - 1, b + 1
        h = (a, b, kind)
        if not keep or h[0] >= keep[-1][1]:
            keep.append(h)
    return keep


def found(text: str) -> bool:
    return bool(_hits(text))


def redact(text: str) -> tuple[str, list[str]]:
    """把凭据的值换成占位文字；返回 (新文本, 打码的种类按出现顺序去重：password / code)。没有命中原样返回、种类为空。关掉时不动。"""
    if not text or not enabled():
        return text, []
    hits = _hits(text)
    if not hits:
        return text, []
    lang = "zh" if _CJK.search(text) else "en"
    pol = _pol()
    parts, pos = [], 0
    for a, b, kind in hits:
        parts += [text[pos:a], str(pol.get(f"{kind}_{lang}") or DEFAULTS[f"{kind}_{lang}"])]
        pos = b
    parts.append(text[pos:])
    return "".join(parts), list(dict.fromkeys(k for _, _, k in hits))


def redact_all(value):
    """结果里每一段文字都过 redact（dict / list 逐层），给模型看的现查短信、读邮件用：验证码由用户本人在页面上输，不经模型转交。"""
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, dict):
        return {k: redact_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_all(v) for v in value]
    return value


# 带名为 v / w 的组的规则只换值（「API_KEY=…」「Bearer …」「://user:…@」的说法留着），其余整段换
SECRET_PATTERNS = [
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\btvly-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bbearer\s+(?P<v>[A-Za-z0-9._~+/=-]{16,})"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:(?P<v>[^\s@/]+)@[^\s]+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    # 以下照抄 Multica server/pkg/redact/redact.go（commit 6ccbdd178ac7dcaf970acfc9a3836be2ca864c49，Multica License = Apache-2.0 + 附加条款，
    # Copyright Multica，原文见 third_party/multica/LICENSE）：上面没覆盖到的几类
    re.compile(r"(?i)(?:aws_secret_access_key|secret_?access_?key)\s*[=:]\s*(?P<v>[A-Za-z0-9/+=]{40})"),
    re.compile(r"\bxox[bporase]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"\bxapp-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}\b"),
    re.compile(r"(?i)(?:postgres|mysql|mongodb|redis|amqp)(?:ql)?://[^:\s]+:(?P<v>[^@\s]+)@"),
]


# KEY=值（API_KEY=…、apiKey: …、client_secret=…、DB_PASSWORD="…"）：名字里得有 key / token / secret / password 这一节，值还得像密钥。
# 认错一次的代价大：Redactor 会把认出来的值封存，之后这个串在哪儿出现都换成代号（「search」被认成值后，web_search 也成了 web_SECRET_…）。
_ASSIGN = re.compile(r"(?<![\w$])(?P<name>[A-Za-z_][\w.-]*?)\s*[=:]\s*(?:(['\"])(?P<v>[^'\"\s]{6,})\2|(?P<w>[A-Za-z0-9_./+=\-:?&%#@]{6,}+)(?![(\w]))")
_NAME_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+")
_SECRET_WORDS = ("key", "token", "secret", "password", "passwd")
# 小写连写的名字（apikey、accesstoken）只认这些前缀：monkey、turkey、hockey 也以 key 结尾
_COMPOUND = re.compile(r"(?:api|access|auth|app|client|secret|private|refresh|session|master|signing|encryption|bearer|admin|root|db|user)(?:key|token|secret|password|passwd)")
# 名字以这些词收尾时，值通常是路径 / 环境变量名 / 配置项 / 计数而非密钥本身（如 secret_path=/Users/...、api_key_env=OPENAI_API_KEY、token_count=12345）
_NON_SECRET_TAIL = frozenset({
    "path", "paths", "file", "files", "dir", "dirs", "folder", "root", "env", "var",
    "name", "names", "field", "header", "prefix", "suffix",
    "host", "port", "hint", "count", "counts", "limit", "max", "min", "len", "length",
    "size", "budget", "usage", "cost", "rate", "ratio", "pct", "share", "mode", "type",
    "kind", "format", "status", "state", "error", "reason", "label", "title", "enabled",
    "disabled", "timeout", "ttl", "at", "ts", "ms", "sec", "seconds", "version", "ver",
    "repo", "branch", "module", "package", "keyfile", "filepath",
})
_PATH_PREFIX_RE = re.compile(r"^(?:/|~/|\./|\.\./|[A-Za-z]:[/\\])")
_FILE_EXT_RE = re.compile(
    r"\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs|md|json|jsonl|toml|yaml|yml|sh|bash|zsh|"
    r"swift|kt|kts|java|go|rs|c|h|cc|cpp|hpp|css|scss|html|htm|xml|svg|sql|sqlite|db|"
    r"txt|log|csv|env|lock|webp|png|jpg|jpeg|gif|ico|pdf|zip|tar|gz|zst|zstd|plist|conf|cfg|ini)$",
    re.I,
)
_PATH_SEG_RE = re.compile(r"(?:^|[/\\])(?:Users|home|var|tmp|opt|etc|usr|src|lib|core|web|docs|tests|guard|pam|Library|Applications|Documents|Desktop|Downloads)[/\\]")
_SLUG_RE = re.compile(r"^[a-z]{2,}(?:-[a-z]{2,})+$")


def looks_non_secret_path_or_slug(v: str) -> bool:
    """文件系统路径、代码/配置相对路径，或纯小写连字符项目/目录名（如 personal-ai-muse、guard/credpaths.py）：
    绝不当成机器密钥封存或扩散，避免把工作区路径打码进 secrets.vault 导致整库会话被误判隐私屏蔽。"""
    if not isinstance(v, str) or not v:
        return True
    if _PATH_PREFIX_RE.match(v):
        return True
    if ("/" in v or "\\" in v) and (_FILE_EXT_RE.search(v) or _PATH_SEG_RE.search(v)):
        return True
    if _FILE_EXT_RE.search(v) and not any(c.isdigit() for c in v):
        return True
    if _SLUG_RE.fullmatch(v):
        return True
    return False


def _secret_name(name: str) -> tuple[str, bool] | None:
    """名字按 _ - . 和大小写分节，有一节是密钥词就回（那个词, 是不是最后一节）（keyword、keyboard、tokens、secretary 不算）；
    全大写的环境变量写法（APIKEY）照旧按包含算；末尾是路径/文件名/计数等非密文尾节时直接忽略。"""
    parts = _NAME_PARTS.findall(name)
    if parts and parts[-1].lower() in _NON_SECRET_TAIL:
        return None
    for i, part in enumerate(parts):
        low, last = part.lower(), i == len(parts) - 1
        if low in _SECRET_WORDS:
            return low, last
        if _COMPOUND.fullmatch(low):
            return next(w for w in _SECRET_WORDS if low.endswith(w)), last
        if part.isupper() and len(part) > 3:
            hit = next((w for w in _SECRET_WORDS if w.upper() in part), None)
            if hit:
                return hit, last
    return None


def secretish(v: str) -> bool:
    """串本身像机器生成的密钥：带数字，或至少 16 个字符；排除文件路径、源码文件名和纯小写连字符目录/仓库名。"""
    if len(v) < 6 or looks_non_secret_path_or_slug(v):
        return False
    return any(c.isdigit() for c in v) or len(v) >= 16


def _assign_matches(text: str) -> list[tuple[int, int, str]]:
    """强上下文赋值（password/passwd/secret/api_key/token 等名字 = / : 值）里认出的值段 [(起, 止, 原值)]。
    名字本身已经由 _secret_name 排除路径 / 计数等非密钥尾节；这里不再用 looks_non_secret_path_or_slug 跳过值——
    强上下文里的路径样式 / 连字符样式串（API_KEY=/AbCd…、DB_PASSWORD=correct-horse-battery-staple）也可能是真凭据。"""
    out: list[tuple[int, int, str]] = []
    for m in _ASSIGN.finditer(text):
        hit = _secret_name(m.group("name"))
        if not hit:
            continue
        g = "v" if m.group("v") is not None else "w"
        val = m.group(g)
        # 口令可以是普通单词（DB_PASSWORD=hunter），名字以 password 结尾时照旧遮这一处（password_hint 这类不算）；
        # 其余值要像密钥，或者虽然长得像路径 / slug 但出现在强上下文赋值里（强上下文不得被路径/slug 过滤跳过）。
        if (secretish(val) or looks_non_secret_path_or_slug(val)
                or (hit[0] in ("password", "passwd") and hit[1])):
            out.append((m.start(g), m.end(g), val))
    return out


def _assign_spans(text: str) -> list[tuple[int, int]]:
    return [(a, b) for a, b, _ in _assign_matches(text)]


def strong_secret_values(text: str) -> set[str]:
    """这段文字里由强上下文赋值认出的值：Redactor 用它把路径/slug 样式的真凭据也纳入后续扩散遮罩。"""
    return {v for _, _, v in _assign_matches(text or "")}


def secret_spans(text: str) -> list[tuple[int, int]]:
    """按格式认出来的密钥值的位置 [(起, 止)]，按位置排、重叠的并成一段。"""
    out: list[tuple[int, int]] = _assign_spans(text or "")
    for p in SECRET_PATTERNS:
        for m in p.finditer(text or ""):
            g = next((k for k in ("v", "w") if k in p.groupindex and m.group(k) is not None), None)
            out.append(m.span(g) if g else m.span())
    out.sort()
    merged: list[tuple[int, int]] = []
    for a, b in out:
        if merged and a < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def replace_spans(text: str, spans: list[tuple[int, int]], fn) -> str:
    """spans 里每段换成 fn(原值)；fn 返回 None 的那段不动。"""
    parts, pos = [], 0
    for a, b in spans:
        rep = fn(text[a:b])
        if rep is None:
            continue
        parts += [text[pos:a], rep]
        pos = b
    return "".join(parts) + text[pos:] if parts else text


def redact_secrets(text: str, placeholder: str = "[已隐去]") -> str:
    """机器密钥换成占位文字（幂等）"""
    return replace_spans(text, secret_spans(text), lambda v: None if v == placeholder else placeholder)
