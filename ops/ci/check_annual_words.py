#!/usr/bin/env python3
"""年度报告文案门禁（CONTRACT v3.3 §0）：说人话 + 禁用词，防止后面的人把黑话写回来。

为什么要有这份门禁
  §0 第 4 条把一批黑话写成了「出现即为 bug，评测会扫」：`AI 分身`、`热敏小票`、`邮票`、
  `置信度`、`Bonjour` 这些词在旧版文案里到处都是，改版后只要有人从旧文件里「参考一下」，
  黑话就会顺着 prompt / 模板 / 叙事文案回流。人工 review 抓不住「又抄回来了」，所以做成脚本。

扫描面（相对仓库根，不存在就跳过并在报告里点名）
  * core/src/pam/annual_report/**                    Python 模块 + templates/wrapped.html + 数据 JSON
  * core/src/pam/tools/annual_report/**              工具描述（会直接进模型/用户视野）
  * core/src/pam/prompts/steps/annual_report*.md      步骤提示词正文
  * web/src/i18n/*.ts                                国际化词表（只扫 annual 相关键所在的段）

两条规则
  1. 禁用词（§0 黑名单）出现在**会被用户看到的文本**里 -> 命中。
     用户可见文本 = 含中文的字符串字面量 / markdown 正文 / i18n 的词条（键与值）/
     HTML 文本节点 / 模板里 JS 与 CSS 的字符串值 / `_zh`·`_en` 常量里的 ASCII 文案。
     **代码注释、docstring、`log.*` 日志、markdown 围栏代码块与 HTML 注释都不查**：
     它们本来就不是文案，查它们只会制造噪声，真噪声一多，门禁就会被加白名单加废。
 2. JSON 内部键名形态（`tokens.cache_hit_ratio`、`cost.cache_savings_usd`、
    `activity.latest_night` 这种 a.b.c）出现在用户可见文本里 -> 命中。
     判别刻意保守：至少两段、每段小写标识符，且**要么含下划线、要么首段是已知的数据块名**；
     文件后缀（.py/.json/.md …）与域名后缀（.com/.ai …）整类排除，
     这样 `pam/annual_report/rpc.py`、`example.com`、`e.g.` 都不会误报。
     另外只在**像文案**的文本里查（含中文 / 带空格 / HTML 文本节点 / i18n 词条 / _zh·_en 常量）：
     模板里 `get(d, "tokens.total", 0)` 这种取数路径是代码不是文案，
     见一个报一个的话，真正的「把 cost.cache_savings_usd 印在卡片上」会被淹掉。
     另：markdown 默认不查键名形态——提示词必须点名数据字段才能约束模型，
     要把说明书也一起管就用 `--keyform-md`。

沿用 ops/ci/check_brand.py 的约定
  * 纯标准库（tokenize 拆 Python 字符串，自己写 JS/CSS/HTML 的最小扫描器），不联网、不加依赖；
  * fail-closed：读不了的文件、tokenize 报语法错、baseline 腐化一律非 0，绝不静默放过；
  * 白名单只许「确实必须出现」时登记，每条带 reason；门槛是「允许」不是「忽略」，
    被允许的命中仍然计数并打印（`命中 X 处（允许 Y 处）`）。
  * 还有一种「必须列举」的例外：过滤表、提示词里的「这些词不许出现」清单，天然要把
    黑名单抄一遍。这种在**那条语句**里挂一条 `# annual-words: ignore 理由` / `// annual-words: ignore`
    / `<!-- annual-words: ignore -->` 就豁免（粒度只到这条语句，行上一行也认），
    理由写在注释里、diff 里看得见；豁免条数在 `--verbose` 与 `--json` 里报出来。

退出码
  0 干净；1 有未被允许的命中；2 读不了文件 / 语法错 / baseline 格式错（fail-closed）。

用法
  python3 ops/ci/check_annual_words.py                 # 全量扫描，打印全部命中 + 汇总
  python3 ops/ci/check_annual_words.py --count         # 只打汇总（预提交钩子用）
  python3 ops/ci/check_annual_words.py --list          # 显式列出全部命中（有命中仍退出 1）
  python3 ops/ci/check_annual_words.py --verbose       # 每条命中附上原句片段
  python3 ops/ci/check_annual_words.py --json          # 机读报告（path/line/kind/word/allowed）
  python3 ops/ci/check_annual_words.py --path core/src/pam/annual_report/render.py
                                                       # 只扫指定文件/目录（调试单个文件用）
  python3 ops/ci/check_annual_words.py --baseline -     # 不用允许清单（只看裸命中）
  python3 ops/ci/check_annual_words.py --keyform-md     # 连提示词里的 a.b.c 字段名也查
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

EXIT_CLEAN = 0
EXIT_HITS = 1
EXIT_ERROR = 2

CI_DIR = Path(__file__).resolve().parent
REPO_ROOT = CI_DIR.parent.parent
BASELINE_NAME = "annual_words_baseline.json"

# 扫描面：目录、通配符、单文件都行；相对仓库根。顺序 = 报告顺序。
SCAN_TARGETS: tuple[str, ...] = (
    "core/src/pam/annual_report",
    "core/src/pam/tools/annual_report",
    "core/src/pam/prompts/steps/annual_report*.md",
    "web/src/i18n/*.ts",
)

SCAN_SUFFIXES = frozenset({".py", ".md", ".html", ".htm", ".json", ".ts", ".tsx", ".js", ".jsx"})

# §0 第 4 条的黑名单，原样抄。空格放宽成「可有可无」（旧文案里 `AI分身` 与 `AI 分身` 都有）。
BANNED_WORDS: tuple[str, ...] = (
    "AI 分身",
    "数字分身",
    "热敏小票",
    "跨平台武器库",
    "武器库",
    "邮票",
    "指挥句式",
    "含估算来源",
    "含代理价",
    "置信度",
    "硅谷 VC",
    "VC 尽调",
    "深夜咨询师",
    "确诊病历体",
    "Bonjour",
    # v4.2 §3.2 新增：卡 5 的「后台策略词」不许上屏（skin 只控视觉），产品术语统一叫 Session。
    "损友锐评",
    "离谱夸夸榜",
    "人物侧写",
    "年度确诊单",
    "会话",
)

# CJK：汉字（含扩展 A、兼容区）与中文标点一起算「这条字符串是中文文案」。
RE_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _banned_pattern(word: str) -> re.Pattern[str]:
    """黑名单词 -> 正则：词内空格可有可无，英文不分大小写（Bonjour/bonjour、VC/vc 都算）。"""
    pieces = [re.escape(piece) for piece in word.split()]
    return re.compile(r"\s*".join(pieces), re.IGNORECASE)


BANNED = tuple((word, _banned_pattern(word)) for word in BANNED_WORDS)

# JSON 键名形态：a.b.c，每段小写标识符（允许数字与下划线，但不许以数字开头）。
RE_DOTTED = re.compile(r"(?<![\w./\\$@-])([a-z][a-z0-9_]*)((?:\.[a-z][a-z0-9_]*)+)(?![\w/])")
# 首段是 census/narrative 的数据块名：即使整串不含下划线（`sessions.total`）也算键名形态。
KNOWN_KEY_BLOCKS = frozenset(
    {
        "tokens", "cost", "activity", "projects", "channels", "models", "agents", "sessions",
        "badges", "themes", "prompts", "angles", "census", "narrative", "semantics", "keywords",
        "archetype", "pricing", "report", "wrapped", "display", "safe",
    }
)
KEY_TAIL_FILE_SUFFIXES = frozenset(
    {
        "py", "md", "html", "htm", "json", "ts", "tsx", "js", "jsx", "css", "toml", "yaml", "yml",
        "txt", "csv", "sh", "lock", "png", "jpg", "jpeg", "svg", "gif", "ipynb", "rst", "ini",
        "db", "sqlite", "sqlite3", "jsonl", "ndjson", "log", "bak", "tmp", "cfg", "conf", "env",
        "rs", "go", "swift", "kt", "java", "rb", "lua", "php", "c", "cc", "cpp", "h", "hpp",
    }
)
KEY_TAIL_TLDS = frozenset(
    {"com", "org", "net", "io", "dev", "ai", "app", "cn", "co", "me", "so", "gg", "tv", "xyz", "info", "edu", "gov"}
)

# `_zh` / `_en` 常量、("zh", …) / ("en", …) 键元组、`"zh":` 值所在语句：ASCII 文案也属于用户可见。
# 只认「语句自己那几行」，不往上回溯十几行——否则远处常量名里的 _ZH 会把整段数据表都染成文案。
RE_ZH_EN_CONTEXT = re.compile(
    r"(?m)^\s*(?:\w*(?:_zh|_en)\w*|_zh\w*|_en\w*)\s*[:=]"
    r"|\(\s*[\"'](?:zh|en)[\"']\s*,"
    r"|[\"'](?:zh|en)[\"']\s*:",
    re.IGNORECASE,
)
# 日志语句：log.warning / logger.debug … 的输出不是给人看的文案，别拿它当泄漏报。
LOG_NAMES = frozenset({"log", "logger", "LOG", "LOGGER", "logging", "_log", "_logger"})

# 行内抑制标记：写完就得按清单列举禁用词的地方（过滤表、提示词里的「这些词不许出现」）
# 在语句里挂一条 `# annual-words: ignore 理由`，粒度就是这一条语句，diff 里看得见。
RE_SUPPRESS_MARKER = re.compile(r"annual-words:\s*ignore|禁用词豁免", re.IGNORECASE)

# 转义写法：`\\u4e00` / `\\xE5` / `&#20221;`，出现在字符串里时先解一层再匹配（防止用转义绕门禁）。
RE_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|&#\d{1,7};|&#[xX][0-9a-fA-F]{1,6};")

RE_HTML_BLOCK = re.compile(
    r"<!--.*?-->|<script\b[^>]*>(?P<js>.*?)</script>|<style\b[^>]*>(?P<css>.*?)</style>",
    re.DOTALL | re.IGNORECASE,
)
RE_HTML_TEXT_NODE = re.compile(r">([^<]+)<")
RE_CSS_CONTENT = re.compile(r"content\s*:\s*([\"'])(?P<value>(?:\\.|(?!\1).)*)\1")
RE_JSON_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
RE_MD_FENCE = re.compile(r"^\s*(```|~~~)")

# i18n 段：`// ---- 年度报告（U28）…` 这种分隔注释开头，到下一条 `// ----` 分隔注释为止。
RE_I18N_SECTION = re.compile(r"^\s*//[^\n]*?-{2,}")
RE_I18N_ANNUAL_MARK = re.compile(r"annual|年度报告|年终总结|年度总结", re.IGNORECASE)


@dataclass
class Unit:
    """一条「会被用户看到的文本」。行号是它在文件里的起始行（1 基）。"""

    path: str
    line: int
    text: str
    # 明确就是文案（markdown 正文 / HTML 文本节点 / i18n 词条 / _zh·_en 常量）。
    # 内部键名形态只在这类单元与「含中文 / 含空格」的单元里查，见模块 docstring 第 2 条。
    copy: bool = False
    # 是否参与「内部键名形态」检查。提示词/文档里点名数据字段（`tokens.cache_hit_ratio`
    # 出现在「不许输出这些键名」的规则里）是说明书，不是泄漏，默认不查（--keyform-md 可改）。
    keyform: bool = True
    # 这条文本在源码里占的行区间（Python 语句可能跨多行）：行内抑制注释按区间判断。
    span: tuple[int, int] | None = None

    @property
    def lines(self) -> tuple[int, int]:
        return self.span or (self.line, self.line)


@dataclass
class Hit:
    path: str
    line: int
    kind: str  # banned（禁用词）/ keyform（内部键名形态）
    word: str  # 命中的禁用词，或命中的键名串
    snippet: str = ""
    allowed: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.path, self.word)

    def render(self, verbose: bool = False) -> str:
        label = "禁用词" if self.kind == "banned" else "内部键名"
        line = f"{self.path}:{self.line} {label}「{self.word}」（第 {self.line} 行）"
        if verbose and self.snippet:
            line += f"  —— {self.snippet}"
        return line


@dataclass
class Report:
    scanned: int = 0
    hits: list[Hit] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    docstrings: int = 0
    comments: int = 0
    logs: int = 0
    suppressed: int = 0

    @property
    def allowed(self) -> list[Hit]:
        return [hit for hit in self.hits if hit.allowed]

    @property
    def blocked(self) -> list[Hit]:
        return [hit for hit in self.hits if not hit.allowed]


class GateError(Exception):
    """读不了 / 语法错 / 配置坏：一律退出 2，不静默通过。"""


# ---------------------------------------------------------------- 文本判定


def _iter_banned(text: str) -> list[tuple[int, str]]:
    """返回 [(命中偏移, 黑名单词)]。`跨平台武器库` 与 `武器库` 重叠时只报长的那个。"""
    found: list[tuple[int, int, str]] = []
    for word, pattern in BANNED:
        for match in pattern.finditer(text):
            found.append((match.start(), match.end(), word))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    out: list[tuple[int, str]] = []
    last_end = -1
    for start, end, word in found:
        if start < last_end:  # 被更长的命中盖住了
            continue
        out.append((start, word))
        last_end = end
    return out


def _iter_keyform(text: str) -> list[tuple[int, str]]:
    """返回 [(命中偏移, a.b.c 形态的键名)]。判别规则见模块 docstring 第 2 条。"""
    out: list[tuple[int, str]] = []
    for match in RE_DOTTED.finditer(text):
        whole = match.group(0)
        segments = whole.split(".")
        tail = segments[-1]
        if tail in KEY_TAIL_FILE_SUFFIXES or tail in KEY_TAIL_TLDS:
            continue
        if len(tail) < 2:  # e.g / i.e 这种单字母结尾
            continue
        if "www" in segments:
            continue
        has_underscore = "_" in whole
        if not has_underscore and segments[0] not in KNOWN_KEY_BLOCKS:
            continue
        out.append((match.start(), whole))
    return out


def _decode_with_map(raw: str) -> tuple[str, list[int]]:
    """解一层 \\uXXXX / \\xNN / HTML 实体，并记录「解码后第 i 个字符来自原始第几个字符」。"""
    out: list[str] = []
    index_map: list[int] = []
    i = 0
    while i < len(raw):
        match = RE_ESCAPE.match(raw, i)
        if match is None:
            out.append(raw[i])
            index_map.append(i)
            i += 1
            continue
        token = match.group(0)
        try:
            if token.startswith("\\u") or token.startswith("\\x"):
                char = chr(int(token[2:], 16))
            elif token[:3].lower() == "&#x":
                char = chr(int(token[3:-1], 16))
            else:
                char = chr(int(token[2:-1]))
        except (ValueError, OverflowError):
            char = ""
        if not char:
            out.append(raw[i])
            index_map.append(i)
            i += 1
            continue
        out.append(char)
        index_map.append(i)
        i = match.end()
    return "".join(out), index_map


def _line_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset)


def _unit_hits(unit: Unit, path: str) -> list[Hit]:
    """一条文本单元 -> 命中。原文匹配一遍，含转义写法时再解一层补一遍。"""
    hits: list[Hit] = []
    seen: set[tuple[int, str, str]] = set()
    # 「像文案」：显式文案 / 含中文 / 含空格（取数路径与标识符都不会有空格）。
    copy_like = unit.keyform and (
        unit.copy or RE_CJK.search(unit.text) is not None or " " in unit.text.strip()
    )

    def collect(text: str, line_base: int) -> None:
        for start, word in _iter_banned(text):
            hits.append(Hit(path, line_base + _line_offset(text, start), "banned", word))
        if copy_like:
            for start, key in _iter_keyform(text):
                hits.append(Hit(path, line_base + _line_offset(text, start), "keyform", key))

    collect(unit.text, unit.line)
    if RE_ESCAPE.search(unit.text):
        decoded, index_map = _decode_with_map(unit.text)
        if decoded != unit.text:
            for start, word in _iter_banned(decoded):
                raw_start = index_map[start] if start < len(index_map) else 0
                key = (unit.line + _line_offset(unit.text, raw_start), "banned", word)
                if key in seen:
                    continue
                seen.add(key)
                hits.append(Hit(path, key[0], "banned", word))
            if copy_like:
                for start, key_name in _iter_keyform(decoded):
                    raw_start = index_map[start] if start < len(index_map) else 0
                    key = (unit.line + _line_offset(unit.text, raw_start), "keyform", key_name)
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append(Hit(path, key[0], "keyform", key_name))

    # 同一行重复出现的同一个词只报一次（多个提取器给出同一处的兜底）。
    unique: list[Hit] = []
    seen_lines: set[tuple[int, str]] = set()
    for hit in sorted(hits, key=lambda h: (h.line, h.word)):
        marker = (hit.line, hit.word)
        if marker in seen_lines:
            continue
        seen_lines.add(marker)
        unique.append(hit)
    return unique


def _snippet(text: str, needle: str, width: int = 24) -> str:
    pos = text.find(needle)
    if pos < 0:
        return " ".join(text.split())[:80]
    raw = text[max(0, pos - width) : pos + len(needle) + width]
    return " ".join(raw.split())


# ---------------------------------------------------------------- Python 提取器

_STRINGISH = frozenset(
    {
        tokenize.STRING,
        getattr(tokenize, "FSTRING_START", tokenize.STRING),
        getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING),
        getattr(tokenize, "FSTRING_END", tokenize.STRING),
    }
)
_IGNORED_TOKENS = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


def _statements(tokens: list[tokenize.TokenInfo]) -> list[list[tokenize.TokenInfo]]:
    """按 NEWLINE 切成逻辑行；注释/NL/缩进一律丢掉。"""
    out: list[list[tokenize.TokenInfo]] = []
    current: list[tokenize.TokenInfo] = []
    for token in tokens:
        if token.type == tokenize.NEWLINE:
            if current:
                out.append(current)
                current = []
            continue
        if token.type in _IGNORED_TOKENS:
            continue
        current.append(token)
    if current:
        out.append(current)
    return out


def _is_key_position(statement: list[tokenize.TokenInfo], index: int) -> bool:
    """字符串是不是字典的键（`{"zh": …}`、`("zh", "bonjour"): {…}` 里的那个键）。

    键是代码里的查表标识，不是给人看的文案：`("zh", "bonjour")` 这种风格 id 不该被当成
    「出现 Bonjour」报出来，否则每个人都得给四个风格加白名单。
    """
    j = index + 1
    while j < len(statement):
        token = statement[j]
        if token.type == tokenize.OP and token.string == ")":
            j += 1
            continue
        return token.type == tokenize.OP and token.string == ":"
    return False


def _statement_context(lines: list[str], statement: list[tokenize.TokenInfo]) -> str:
    """语句自己覆盖的源码行：用来判断 `_zh` / `_en` / ("zh", …) 上下文。

    只看本语句、不往回跨语句：`_TEMPLATES = {"zh": _TEXT_ZH …}` 的下一条语句要是也吃进
    前一条的 `_ZH`，一张纯数据的槽位表就会被整片误判成文案（实测就是这里漏进来的）。
    """
    first_line = statement[0].start[0]
    last_line = statement[-1].end[0]
    return "\n".join(lines[first_line - 1 : last_line])


def _is_log_statement(statement: list[tokenize.TokenInfo]) -> bool:
    """`log.debug(...)` / `logger.warning(...)`：开发日志，不是文案。"""
    if len(statement) < 3:
        return False
    head = statement[0]
    return (
        head.type == tokenize.NAME
        and head.string in LOG_NAMES
        and statement[1].type == tokenize.OP
        and statement[1].string == "."
    )

def extract_python(rel: str, text: str, report: Report) -> list[Unit]:
    lines = text.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise GateError(f"{rel} 拆不了 token（{exc}）：语法本身就该修，不跳过") from exc

    report.comments += sum(1 for token in tokens if token.type == tokenize.COMMENT)

    units: list[Unit] = []
    for statement in _statements(tokens):
        stringish = [token for token in statement if token.type in _STRINGISH]
        if not stringish:
            continue
        if len(stringish) == len(statement):  # 纯字符串语句 = docstring，不查
            report.docstrings += 1
            continue
        if _is_log_statement(statement):  # log.debug / logger.warning：开发日志不是文案
            report.logs += 1
            continue
        context = _statement_context(lines, statement)
        context_visible = RE_ZH_EN_CONTEXT.search(context) is not None
        span = (statement[0].start[0], statement[-1].end[0])
        for token in statement:
            if token.type not in _STRINGISH:
                continue
            index = statement.index(token)
            if _is_key_position(statement, index):
                continue
            body = token.string
            if not context_visible and RE_CJK.search(body) is None:
                continue  # 纯 ASCII 且不在 _zh/_en 上下文里：字段名 / 日志键 / 标识符
            units.append(Unit(rel, token.start[0], body, copy=context_visible, span=span))
    return units


# ---------------------------------------------------------------- JS / CSS / HTML 提取器

_REGEX_PREV_CHARS = set("(,=:[!&|?{};+-*%~^<>")


def extract_js_strings(text: str, base_line: int, include_keys: bool = False) -> list[Unit]:
    """扫 JS 字符串字面量：跳过注释与正则字面量，跳过对象键（键不是文案）。

    include_keys=True 用于 i18n 词表：那份文件里中文键就是「源文案」，键与值都要查。
    """
    units: list[Unit] = []
    i = 0
    line = base_line
    prev_significant = ""
    length = len(text)
    while i < length:
        char = text[i]
        if char == "\n":
            line += 1
            i += 1
            continue
        if char == "/" and i + 1 < length:
            nxt = text[i + 1]
            if nxt == "/":
                while i < length and text[i] != "\n":
                    i += 1
                continue
            if nxt == "*":
                end = text.find("*/", i + 2)
                end = length if end < 0 else end + 2
                line += text.count("\n", i, end)
                i = end
                continue
            if prev_significant in _REGEX_PREV_CHARS or prev_significant == "":
                # 正则字面量：跳到未转义的结束斜杠（跳过字符类里的斜杠）
                j = i + 1
                in_class = False
                while j < length:
                    if text[j] == "\\":
                        j += 2
                        continue
                    if text[j] == "[":
                        in_class = True
                    elif text[j] == "]":
                        in_class = False
                    elif text[j] == "/" and not in_class:
                        break
                    elif text[j] == "\n":
                        break
                    j += 1
                if j < length and text[j] == "/":
                    line += text.count("\n", i, j + 1)
                    prev_significant = "/"
                    i = j + 1
                    continue
        if char in "'\"`":
            quote = char
            start_line = line
            j = i + 1
            buf: list[str] = []
            while j < length:
                if text[j] == "\\":
                    buf.append(text[j : j + 2])
                    if j + 1 < length and text[j + 1] == "\n":
                        line += 1
                    j += 2
                    continue
                if text[j] == quote:
                    break
                if text[j] == "\n":
                    if quote != "`":
                        break  # 单双引号字符串不许裸换行：这里收尾，按字面量结束处理
                    line += 1
                buf.append(text[j])
                j += 1
            body = "".join(buf)
            is_key = False
            k = j + 1
            while k < length and text[k] in " \t":
                k += 1
            if k < length and text[k] == ":" and prev_significant in "{[,:":
                is_key = True
            if include_keys or not is_key:
                units.append(Unit("", start_line, body))
            prev_significant = quote
            i = j + 1
            continue
        if not char.isspace():
            prev_significant = char
        i += 1
    return units


def extract_html(rel: str, text: str) -> list[Unit]:
    """HTML 文本节点 + <script> 里的字符串值 + <style> 里的 content 值。注释整段跳过。"""
    units: list[Unit] = []
    blocks: list[tuple[int, int]] = []  # 已被当作 script/style/comment 处理掉的区间

    for match in RE_HTML_BLOCK.finditer(text):
        blocks.append((match.start(), match.end()))
        js_start = match.start("js")
        css_start = match.start("css")
        if js_start >= 0:
            js_text = match.group("js")
            base_line = text.count("\n", 0, js_start) + 1
            for unit in extract_js_strings(js_text, base_line):
                units.append(Unit(rel, unit.line, unit.text))
            continue
        if css_start >= 0:
            css_text = match.group("css")
            css_base_line = text.count("\n", 0, css_start) + 1
            blanked = _blank_css_comments(css_text)
            for content in RE_CSS_CONTENT.finditer(blanked):
                value = content.group("value")
                if not value:
                    continue
                line = css_base_line + text.count("\n", 0, css_start + content.start("value"))
                units.append(Unit(rel, line, value, copy=True))
            continue

    def inside_block(offset: int) -> bool:
        return any(start <= offset < end for start, end in blocks)

    for node in RE_HTML_TEXT_NODE.finditer(text):
        body = node.group(1)
        if not body.strip():
            continue
        if inside_block(node.start(1)):
            continue
        line = text.count("\n", 0, node.start(1)) + 1
        units.append(Unit(rel, line, body, copy=True))
    return units


def _blank_css_comments(text: str) -> str:
    """CSS 注释换成等长空白（保留换行），行号与偏移都不变。"""

    def repl(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    return re.sub(r"/\*.*?\*/", repl, text, flags=re.DOTALL)


# ---------------------------------------------------------------- markdown / JSON / i18n


def extract_markdown(rel: str, text: str, keyform: bool = False) -> list[Unit]:
    """markdown 正文：围栏代码块（``` / ~~~）与 HTML 注释（<!-- -->）不是正文，跳过。"""
    units: list[Unit] = []
    in_fence = False
    in_comment = False
    for number, raw in enumerate(text.splitlines(), 1):
        if in_comment:
            if "-->" in raw:
                in_comment = False
            continue
        if RE_MD_FENCE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence or not raw.strip():
            continue
        if "<!--" in raw:
            if "-->" not in raw[raw.index("<!--") :]:
                in_comment = True
            raw = raw[: raw.index("<!--")] if "-->" not in raw else raw[: raw.index("<!--")] + raw[raw.index("-->") + 3 :]
            if not raw.strip():
                continue
        units.append(Unit(rel, number, raw, copy=True, keyform=keyform))
    return units


def extract_json(rel: str, text: str) -> list[Unit]:
    """JSON 只取字符串**值**（后面不是 `:` 的那些），键名不是给人看的。"""
    units: list[Unit] = []
    for match in RE_JSON_STRING.finditer(text):
        tail = match.end()
        while tail < len(text) and text[tail] in " \t\r\n":
            tail += 1
        if tail < len(text) and text[tail] == ":":
            continue
        raw = match.group(1)
        if not raw:
            continue
        try:
            body = json.loads(f'"{raw}"')
        except json.JSONDecodeError:
            body = raw
        line = text.count("\n", 0, match.start()) + 1
        units.append(Unit(rel, line, body))
    return units


def _i18n_annual_spans(text: str) -> list[tuple[int, int]] | None:
    """i18n 文件里 annual 相关的行区间（1 基闭区间）。None = 这份文件没有 annual 键，整份跳过。

    词表是 `// ---- 段落名` 分隔的，annual 段就是「注释头含 annual/年度报告」到「下一条分隔注释」。
    没有分隔注释时（扁平词表尾部追加的那一段）延到文件尾。
    """
    lines = text.splitlines()
    spans: list[tuple[int, int]] = []
    starts: list[int] = []
    for number, raw in enumerate(lines, 1):
        if RE_I18N_SECTION.match(raw) and RE_I18N_ANNUAL_MARK.search(raw):
            starts.append(number)
    if not starts:
        # 退一步：键名本身含 annual（`annualReport: {`）
        key_line = None
        for number, raw in enumerate(lines, 1):
            if re.search(r"annual", raw, re.IGNORECASE) and re.search(r"[:=]", raw):
                key_line = number
                break
        if key_line is None:
            return None
        return [(key_line, len(lines))]
    for index, start in enumerate(starts):
        end = len(lines)
        for number in range(start + 1, len(lines) + 1):
            raw = lines[number - 1]
            if RE_I18N_SECTION.match(raw) and not RE_I18N_ANNUAL_MARK.search(raw):
                end = number - 1
                break
        spans.append((start, end))
    return spans


# ---------------------------------------------------------------- 扫描面


def _expand_target(target: str) -> list[Path]:
    """把 `dir` / `dir/**/*.md` / `file.py` 展开成文件清单。绝对路径（自测用）也认。"""
    base = Path(target) if Path(target).is_absolute() else REPO_ROOT / target
    if any(ch in target for ch in "*?["):
        parent, _, pattern = str(base).rpartition("/")
        root = Path(parent) if parent else REPO_ROOT
        return sorted(item for item in root.glob(pattern) if item.is_file())
    if base.is_file():
        return [base]
    if base.is_dir():
        return sorted(item for item in base.rglob("*") if item.is_file())
    return []


def _display_path(path: Path) -> str:
    """报告里显示的路径：仓库内用相对路径，仓库外（自测夹具）用绝对路径。"""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def collect_files(targets: list[str], report: Report) -> list[Path]:
    seen: dict[str, Path] = {}
    for target in targets:
        found = _expand_target(target)
        if not found:
            report.skipped.append(f"{target}（不存在）")
            continue
        for path in found:
            rel = _display_path(path)
            seen.setdefault(rel, path)
    files: list[Path] = []
    for rel in sorted(seen):
        path = seen[rel]
        if "__pycache__" in path.parts or ".git" in path.parts:
            report.skipped.append(f"{rel}（缓存目录）")
            continue
        if path.suffix.lower() not in SCAN_SUFFIXES:
            report.skipped.append(f"{rel}（非文本类型 {path.suffix or '无后缀'}）")
            continue
        files.append(path)
    return files


def scan_file(rel: str, text: str, report: Report, keyform_md: bool = False) -> list[Unit]:
    suffix = Path(rel).suffix.lower()
    if suffix == ".py":
        return extract_python(rel, text, report)
    if suffix in {".md"}:
        return extract_markdown(rel, text, keyform=keyform_md)
    if suffix in {".html", ".htm"}:
        return extract_html(rel, text)
    if suffix == ".json":
        return extract_json(rel, text)
    if suffix in {".ts", ".tsx", ".js", ".jsx"}:
        spans = _i18n_annual_spans(text) if "/i18n/" in f"/{rel}" else None
        if spans is None and "/i18n/" in f"/{rel}":
            report.skipped.append(f"{rel}（无 annual 键，整份跳过）")
            return []
        # i18n 词表：中文键就是源文案（本仓就这么存的），键与值都查。
        units = extract_js_strings(text, 1, include_keys="/i18n/" in f"/{rel}")
        if not spans:
            return [Unit(rel, unit.line, unit.text) for unit in units]

        def in_span(line: int) -> bool:
            return any(start <= line <= end for start, end in spans)

        # 词条值就是文案：跨行字符串按起始行判（段边界是注释行，字符串不会跨过它）。
        kept: list[Unit] = [Unit(rel, unit.line, unit.text, copy=True) for unit in units if in_span(unit.line)]
        return kept
    report.skipped.append(f"{rel}（未识别的类型）")
    return []


# ---------------------------------------------------------------- baseline


def load_baseline(path: Path | None) -> dict[tuple[str, str], str]:
    """允许清单：{"allowed": [{"path","word","reason"}]} -> {(path, word): reason}。"""
    if path is None:
        return {}
    if not path.exists():
        raise GateError(f"允许清单不存在：{path}（要么删掉 --baseline，要么把文件补齐）")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"读不到 {path}：{exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GateError(f"{path} 不是合法 JSON（第 {exc.lineno} 行）：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise GateError(f"{path} 顶层必须是对象")
    entries = data.get("allowed")
    if entries is None:
        raise GateError(f'{path} 缺 "allowed" 数组（起步就是 {{"allowed": []}}）')
    if not isinstance(entries, list):
        raise GateError(f'{path} 的 "allowed" 必须是数组')
    allowed: dict[tuple[str, str], str] = {}
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise GateError(f"{path} 第 {index} 条不是对象")
        raw_path = entry.get("path")
        word = entry.get("word")
        reason = entry.get("reason")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise GateError(f"{path} 第 {index} 条缺 path")
        if not isinstance(word, str) or not word.strip():
            raise GateError(f"{path} 第 {index} 条缺 word")
        if not isinstance(reason, str) or len(reason.strip()) < 4:
            raise GateError(f"{path} 第 {index} 条（{raw_path} / {word}）缺 reason：允许必须写清为什么非出现不可")
        if ".." in raw_path.split("/"):
            raise GateError(f"{path} 第 {index} 条：path 里不许有 ..（仓库内写相对路径）")
        if (raw_path, word) in allowed:
            raise GateError(f"{path} 第 {index} 条重复：{raw_path} / {word}")
        allowed[(raw_path, word)] = reason
    return allowed


# ---------------------------------------------------------------- 主流程


def run(paths: list[str], baseline_path: Path | None, report: Report, keyform_md: bool = False) -> None:
    allowed = load_baseline(baseline_path)
    files = collect_files(paths, report)
    seen_hits: set[tuple[str, int, str, str]] = set()
    for path in files:
        rel = _display_path(path)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise GateError(f"读不了 {rel}：{exc}") from exc
        if b"\x00" in raw:
            report.skipped.append(f"{rel}（二进制，含 NUL）")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GateError(f"{rel} 不是 UTF-8（{exc}）：文案文件都该是 UTF-8") from exc
        units = scan_file(rel, text, report, keyform_md=keyform_md)
        if Path(rel).suffix.lower() in SCAN_SUFFIXES and not units and "/i18n/" in f"/{rel}":
            continue  # i18n 无 annual 键：已在 scan_file 里记进 skipped
        report.scanned += 1
        marker_lines = {
            number for number, line in enumerate(text.splitlines(), 1) if RE_SUPPRESS_MARKER.search(line)
        }
        for unit in units:
            first, last = unit.lines
            if marker_lines and any(first - 1 <= number <= last for number in marker_lines):
                report.suppressed += 1
                continue
            for hit in _unit_hits(unit, rel):
                # 同一行同一处（多个提取器可能都看到它）只报一次：清单是「要改的位置」清单。
                marker = (hit.path, hit.line, hit.kind, hit.word)
                if marker in seen_hits:
                    continue
                seen_hits.add(marker)
                hit.snippet = _snippet(unit.text, hit.word)
                if hit.key in allowed:
                    hit.allowed = True
                report.hits.append(hit)
    report.hits.sort(key=lambda hit: (hit.path, hit.line, hit.kind, hit.word))


def _summary(report: Report) -> str:
    return f"扫描 {report.scanned} 个文件，命中 {len(report.hits)} 处（允许 {len(report.allowed)} 处）"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="年度报告文案门禁：CONTRACT v3.3 §0 的禁用词与内部键名，出现在用户可见文本里就失败。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "扫描面（默认）：\n"
            + "".join(f"  {target}\n" for target in SCAN_TARGETS)
            + "\n"
            "只查会被用户看到的文本：中文字符串字面量 / markdown 正文 / i18n 词条值 /\n"
            "HTML 文本节点 / 模板内 JS 与 CSS 的字符串值。代码注释与 docstring 不查。\n"
            "\n"
            "退出码：0 干净；1 有未被允许的命中；2 读不了文件 / 语法错 / 允许清单格式错。\n"
            "\n"
            "允许清单 ops/ci/annual_words_baseline.json 形如：\n"
            '  {"allowed": [{"path": "a/b.py", "word": "邮票", "reason": "第三方接口字段名"}]}\n'
            "允许只对「确实必须出现」开放：命中仍然计数，汇总行里显示为「允许 Y 处」。\n"
            "\n"
            "必须整份列举禁用词的地方（过滤表 / 提示词的黑名单行），在语句里挂一条\n"
            "  # annual-words: ignore 理由      （md/html 用 <!-- annual-words: ignore 理由 -->）\n"
            "就豁免这一条语句，理由随注释进 diff；豁免条数在 --verbose / --json 里可见。\n"
        ),
    )
    parser.add_argument("--list", action="store_true", help="列出全部命中（默认就列；留着给显式脚本用）")
    parser.add_argument("--count", action="store_true", help="只打汇总行，不列命中")
    parser.add_argument("--verbose", "-v", action="store_true", help="每条命中附上原句片段")
    parser.add_argument("--json", action="store_true", help="机读报告（stdout 输出 JSON）")
    parser.add_argument(
        "--baseline",
        metavar="PATH",
        default=str(CI_DIR / BASELINE_NAME),
        help=f"允许清单路径（默认 ops/ci/{BASELINE_NAME}；给 - 表示不用允许清单）",
    )
    parser.add_argument(
        "--path",
        action="append",
        metavar="PATH",
        help="只扫指定文件/目录/通配符（相对仓库根，绝对路径也认；可重复；调试/自测用）",
    )
    parser.add_argument(
        "--keyform-md",
        action="store_true",
        help="连提示词/文档里的 `a.b.c` 字段名也一起查（默认不查：说明书里必须能点名数据字段）",
    )
    args = parser.parse_args(argv)

    baseline_path: Path | None = Path(args.baseline)
    if args.baseline == "-":
        baseline_path = None

    report = Report()
    try:
        run(args.path or list(SCAN_TARGETS), baseline_path, report, keyform_md=args.keyform_md)
    except GateError as exc:
        print(f"✗ 年度报告文案门禁失败（fail-closed）：{exc}", file=sys.stderr)
        return EXIT_ERROR

    blocked = report.blocked
    allowed = report.allowed

    if args.json:
        payload = {
            "scanned": report.scanned,
            "hits": len(report.hits),
            "allowed": len(allowed),
            "blocked": len(blocked),
            "skipped": report.skipped,
            "docstrings_skipped": report.docstrings,
            "comments_skipped": report.comments,
            "logs_skipped": report.logs,
            "suppressed_by_marker": report.suppressed,
            "items": [
                {
                    "path": hit.path,
                    "line": hit.line,
                    "kind": hit.kind,
                    "word": hit.word,
                    "allowed": hit.allowed,
                    "message": hit.render(),
                }
                for hit in report.hits
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return EXIT_HITS if blocked else EXIT_CLEAN

    print("扫描面：" + "、".join(args.path or list(SCAN_TARGETS)))
    print(f"规则：禁用词 {len(BANNED_WORDS)} 个（§0 第 4 条）+ 内部键名形态（a.b.c）")
    if report.skipped:
        preview = "；".join(report.skipped[:6])
        more = " …" if len(report.skipped) > 6 else ""
        print(f"· 跳过 {len(report.skipped)} 项：{preview}{more}")
    if args.verbose:
        print(
            f"· 未查：docstring {report.docstrings} 处、注释 {report.comments} 行、"
            f"日志语句 {report.logs} 处（本来就不是文案）"
        )
        if report.suppressed:
            print(f"· 行内标记豁免 {report.suppressed} 条文本（`annual-words: ignore`）")

    if not args.count:
        for hit in report.hits:
            mark = "（已允许）" if hit.allowed else ""
            print(hit.render(verbose=args.verbose) + mark)

    print(_summary(report))

    if blocked:
        print(f"✗ 未允许命中 {len(blocked)} 处：改文案；确属必须出现的，写进 ops/ci/{BASELINE_NAME}（每条带 reason）。", file=sys.stderr)
        for hit in blocked[:15]:
            print(f"  {hit.render()}", file=sys.stderr)
        if len(blocked) > 15:
            print(f"  …还有 {len(blocked) - 15} 处（用 --count 看总数，--json 取全量）", file=sys.stderr)
        return EXIT_HITS
    if allowed:
        print(f"年度报告文案检查通过：仅剩 {len(allowed)} 处已登记的允许命中。")
    else:
        print("年度报告文案检查通过：禁用词与内部键名 0 处。")
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main())
