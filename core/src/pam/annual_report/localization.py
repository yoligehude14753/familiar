# 年度报告的本地化单一入口：可见术语、字段文案、标题与字段级语言契约都在这里。
#
# 约定：
#   - 一份报告只有一种目标语言；默认由 App / Core 的实例语言决定，用户明确指定时也必须沿用
#     调用方的 lang，不按聊天输入语言自动切换，也不做双语界面。
#   - 面向用户的中文优先自然中文（「对话」「使用的工具」）；Agent、Token、Prompt 等准确技术术语
#     只在技术明细里保留，不做全局替换。英文报告正常保留 Sessions / Agents / Tokens。
#   - 用户原话、真实项目名、工具品牌名、模型名、代码 / 文件 / 命令与技术标识逐字保留。
#   - 本地化按字段生效：这里描述每个字段要说哪种语言、用什么固定词；校验也只针对对应可见字段，
#     不把某个英文词设成全局禁词，更不在渲染后对整页 HTML 做字符串替换。
#
# 词表与规则文本放在同目录 localization.json（资源与代码分离）；本模块是唯一读取 / 校验入口。
from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


_REQUEST = re.compile(
    r'^(?:你(?:们)?(?:是不是|知道|能不能|可以帮|有没有|的知识库)|是不是|能不能|可不可以|请(?:你|把|帮|先|将|检查|打开|执行|直接)|'
    r'帮我|打开|执行|运行|恢复(?:停止|中断)|继续[，,：:\s]*(?:恢复|执行|运行|检查)|不要联网|怎么|如何|为什么|有没有|'
    r'please\b|(?:can|could|would|will|do|did|are) you\b|(?:open|run|execute|restart|resume|check) (?:the |my |this )|'
    r'(?:what|how|why|where|when) (?:is|are|do|does|can|did)\b)', re.I,
)


def is_raw_request(value: Any) -> bool:
    """Identify task prompts before clipping or stripping question punctuation, in either report language."""
    body = str(value or '').strip(' \n\t“”「」\'"')
    lead = re.sub(r'^[^：:]{1,12}[：:]\s*', '', body).lstrip('“「"')
    return bool(_REQUEST.match(body) or _REQUEST.match(lead) or re.search(r'[?？吗][。.!！]*$', body))

_PERSONAL = re.compile(
    r'^(?:(?:今年|今天|昨天|昨晚|那天|后来|这次|这一年|原来)[，, ]*)?'
    r'(?:我(?:们)?(?:也|才|真的|终于|慢慢|渐渐|突然|还是|已经|第一次|一直|曾经)*'
    r'(?:发现|意识到|明白|懂了|学会|感到|感觉|记得|还记得|敢|做到了|完成了|写完了|坚持了|'
    r'很开心|很高兴|很感激|很感谢|很庆幸|很喜欢|喜欢上|不再|开始相信|把.{1,16}了|把.{1,16}给)|'
    r'(?:谢谢|感谢)你(?:一直|陪|让我|在|帮我.{1,12}了))'
    r"|^(?:(?:this year|today|yesterday|last night|at last|finally)[, ]+)?"
    r"(?:i|we)(?:['’]ve| have)? (?:finally |really |just |slowly |still |first )*"
    r"(?:reali[sz]ed|noticed|learn(?:ed|t)|felt|remember|discovered|understood|managed to|"
    r"finished|built|wrote|spent|moved|found|appreciate|love|enjoyed|stopped|started)\b"
    r"|^(?:i(?:['’]m| am| was)|we(?:['’]re| are| were)) (?:so |really )?(?:proud|grateful|thankful|glad|happy|relieved)\b"
    r"|^thank(?:s| you) for (?:being|helping|staying|listening|teaching)\b", re.I,
)
_DIRECTIVE = re.compile(
    r'请|帮我|麻烦|能否|能不能|你需要|给我|翻译|总结|[?？]|'
    r'\b(?:please|(?:can|could|would|will) you|help me|i (?:need|want) you|translate|summari[sz]e)\b', re.I,
)


def is_personal_quote(value: str) -> bool:
    """Require an experiential statement, not just the absence of a known request prefix."""
    body = value.strip(' \n\t“”「」\'"')
    if not _PERSONAL.match(body) or is_raw_request(body) or _DIRECTIVE.search(body):
        return False
    clauses = re.split(r'[。!！;；:：\n,，]+|\.(?=\s)', body)
    return all(_PERSONAL.match(part.strip()) or re.match(r'^(?:然后去|第二天再)', part.strip())
               for part in clauses[1:] if part.strip())


LANGUAGES: tuple[str, str] = ("zh", "en")
DEFAULT_LANGUAGE = "zh"

_JSON_PATH = Path(__file__).with_name("localization.json")
_DATA: dict[str, Any] = json.loads(_JSON_PATH.read_text(encoding="utf-8"))
_TERMS: dict[str, dict[str, str]] = _DATA["terms"]
_METRIC_LABELS: dict[str, dict[str, str]] = _DATA["metric_labels"]
_TEMPLATE_COPY: dict[str, dict[str, Any]] = _DATA["template_copy"]
_FIELD_RULES: dict[str, dict[str, dict[str, str]]] = _DATA["field_rules"]
_ZH_COMMON: str = _DATA["zh_common"]
_ZH_STAGE_FIELDS: dict[str, str] = _DATA["zh_stage_fields"]
EN_PROSE_RULE: str = _DATA["en_prose_rule"]
_EN_STAGE_RULES: dict[str, str] = _DATA["en_stage_rules"]
_LANGUAGE_PROTECTION: dict[str, Any] = _DATA["language_protection"]
_PROTECTED_TERMS: tuple[str, ...] = tuple(
    sorted({str(item) for item in _LANGUAGE_PROTECTION["protected_terms"] if str(item).strip()},
           key=len, reverse=True)
)
_BRAND_PREFIXES: tuple[str, ...] = tuple(
    str(item) for item in _LANGUAGE_PROTECTION["brand_prefixes"] if str(item).strip()
)

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U0003347f]+")
_LATIN_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"(?i)\b(?:https?|ftp|file)://[^\s<>\"'）】]+")
_IDENTIFIER = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+"
    r"|[A-Za-z][A-Za-z0-9]*\.[A-Za-z][A-Za-z0-9.]*"
    r"|[A-Za-z0-9_]+(?:\s*[*/+^=]\s*[A-Za-z0-9_]+)+)"
    r"(?![A-Za-z0-9_])"
)


def _literal_pattern(term: str) -> re.Pattern[str]:
    raw = re.escape(term)
    left = r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]", term) else ""
    right = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", term) else ""
    flags = re.I if term.isascii() else 0
    return re.compile(left + raw + right, flags)


_STATIC_PATTERNS: tuple[re.Pattern[str], ...] = tuple(_literal_pattern(term) for term in _PROTECTED_TERMS)
_PREFIX_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(r"(?<![A-Za-z0-9_])" + re.escape(prefix)
               + r"(?:\s+(?:\d+(?:\.\d+)?|[A-Z][A-Za-z0-9-]*)){0,4}(?![A-Za-z0-9_])",
               re.I)
    for prefix in _BRAND_PREFIXES
)


_QUOTE_DELIMITERS = {
    "「": "」",
    "『": "』",
    "“": "”",
    '"': '"',
    "‘": "’",
    "'": "'",
}


def _quoted_segments(text: str) -> list[tuple[int, int]]:
    """Return match ranges for segments wrapped in actual quotation delimiters."""
    ranges: list[tuple[int, int]] = []
    length = len(text)

    def scan(start: int, end: int) -> None:
        index = start
        while index < end:
            opener = text[index]
            closer = _QUOTE_DELIMITERS.get(opener)
            if closer is None:
                index += 1
                continue
            if (opener == "'" and 0 < index < length - 1
                    and text[index - 1].isascii() and text[index - 1].isalnum()
                    and text[index + 1].isascii() and text[index + 1].isalnum()):
                index += 1
                continue
            if opener == closer:
                found = -1
                probe = index + 1
                while probe < end:
                    if text[probe] == "\\" and probe + 1 < end:
                        probe += 2
                        continue
                    if text[probe] == closer:
                        if (opener == "'" and probe + 1 < length
                                and text[probe - 1].isascii() and text[probe - 1].isalnum()
                                and text[probe + 1].isascii() and text[probe + 1].isalnum()):
                            probe += 1
                            continue
                        found = probe
                        break
                    probe += 1
            else:
                found = text.find(closer, index + 1, end)
            if found < 0:
                index += 1
                continue
            ranges.append((index, found + 1))
            scan(index + 1, found)
            index = found + 1

    scan(0, length)
    return ranges


def format_prose(text: str, transform: Callable[[str], str]) -> str:
    """仅排版引号外的正文，保留原话内的单位、标点和日期。"""
    parts = []
    pos = 0
    for start, end in _quoted_segments(text):
        if start >= pos:
            parts.extend((transform(text[pos:start]), text[start:end]))
            pos = end
    return "".join(parts) + transform(text[pos:])


def mask_verbatim_quotes(text: str, quote_pool: Iterable[str]) -> str:
    """只遮有成对引号、能逐字回查到同一条用户消息的引文，保留正文原位置。"""
    if not quote_pool or not text:
        return text
    spans = (quote_pool,) if isinstance(quote_pool, str) else tuple(quote_pool)
    chars = list(text)
    for start, end in _quoted_segments(text):
        body = text[start + 1:end - 1].strip()
        # 只允许末尾截断标记。不可反向包含、跨消息拼接，或把省略号当通配符。
        excerpt = re.sub(r"(?:…|[.]{3})$", "", body).rstrip()
        if not excerpt or "…" in excerpt or "..." in excerpt:
            continue
        if any(isinstance(span, str) and (excerpt == span or len(excerpt) >= 2 and excerpt in span)
               for span in spans):
            chars[start:end] = " " * (end - start)
    return "".join(chars)


def _mask_protected(text: str, allowed_terms: Iterable[Any], *, english: bool = False) -> tuple[str, bool]:
    """遮掉专名 / 技术词 / 代码 / 算式，只留下需要判语言的模型正文。

    英文中不能借反引号或 URL 遮去来源不明的汉字。
    """
    dynamic = sorted(
        {str(item).strip() for item in (allowed_terms or ()) if str(item).strip()},
        key=len, reverse=True,
    )

    def technical(match: re.Match[str]) -> str:
        return match[0] if english and _CJK_RUN.search(match[0]) else " "

    # 英文先匹配完整专名，避免先吞掉 my_app版本 中的标识符前缀。中文沿用原顺序。
    def mask_technical(value: str) -> str:
        value = _INLINE_CODE.sub(technical, value)
        value = _URL.sub(technical, value)
        return _IDENTIFIER.sub(" ", value)

    residual = text if english else mask_technical(text)
    for term in dynamic:
        residual = _literal_pattern(term).sub(" ", residual)
    if english:
        residual = mask_technical(residual)
    for pattern in _PREFIX_PATTERNS:
        residual = pattern.sub(" ", residual)
    for pattern in _STATIC_PATTERNS:
        residual = pattern.sub(" ", residual)
    return residual, residual != text


def normalize_language(value: Any, default: str = DEFAULT_LANGUAGE) -> str:
    """语言标签归一：en / en-US / EN_us → en，zh / zh-CN → zh，其余取默认值。"""
    text = str(value or "").strip().lower().replace("_", "-")
    if text.startswith("en"):
        return "en"
    if text.startswith("zh"):
        return "zh"
    return default if default in LANGUAGES else DEFAULT_LANGUAGE


def english_count(value: str, noun: str) -> str:
    """Format a displayed count with a regular English noun."""
    return f"{value} {noun}" if value == "1" else f"{value} {noun}s"


def report_title(year: Any, language: Any = DEFAULT_LANGUAGE) -> str:
    """文件卡与报告页标题；中英文各只有一份固定写法。"""
    lang = normalize_language(language)
    value = str(year or "").strip()
    if lang == "en":
        return f"{value} Year in Review" if value else "Year in Review"
    return f"{value} 年终总结" if value else "年终总结"


def unnamed_project_label(language: Any = DEFAULT_LANGUAGE) -> str:
    """未归类项目的产品展示名（不是用户项目名）；切换目标语言时只换这一项。"""
    return "Everyday, unclassified" if normalize_language(language) == "en" else "几个没命名的目录"


def terms(language: Any = DEFAULT_LANGUAGE) -> dict[str, str]:
    """返回目标语言的固定术语表（新副本，调用方可安全修改）。"""
    return dict(_TERMS[normalize_language(language)])


def term(language: Any, key: str) -> str:
    """取一项固定术语；未知键回空串，由调用方保留自己的兜底。"""
    return terms(language).get(str(key), "")


def metric_label(language: Any, key: str) -> str:
    """P5 底条 / 指标区的固定标签。"""
    return _METRIC_LABELS[normalize_language(language)].get(str(key), "")


def template_copy(language: Any = DEFAULT_LANGUAGE) -> dict[str, Any]:
    """返回目标语言的模板可见文案；每个请求拿到独立副本。"""
    return copy.deepcopy(_TEMPLATE_COPY[normalize_language(language)])


def field_rules(stage: str, language: Any = DEFAULT_LANGUAGE) -> dict[str, str]:
    """返回某个生成阶段的字段级语言规则（新副本）。"""
    lang = normalize_language(language)
    return dict(_FIELD_RULES[lang].get(str(stage), {}))


def prompt_rules(stage: str, language: Any = DEFAULT_LANGUAGE) -> str:
    """渲染给模型的字段级本地化规则（按阶段插入各自 prompt）。"""
    lang = normalize_language(language)
    key = str(stage)
    if lang == "en":
        rules = _EN_STAGE_RULES.get(key, _EN_STAGE_RULES["narrative"])
        if key in ("angles", "narrative"):
            rules += "\n" + EN_PROSE_RULE
        return rules
    fields = _ZH_STAGE_FIELDS.get(key, _ZH_STAGE_FIELDS["narrative"])
    return "## 本地化契约（字段级）\n\n" + _ZH_COMMON + "\n" + fields


def contains_han(text: str) -> bool:
    """提示词过滤和英文正文校验使用同一汉字范围。"""
    return bool(_CJK_RUN.search(text))


def _han_issue(residual: str) -> str:
    """只发送少量未获证实的片段，不回传整封信或已核实的原话。"""
    hits: list[str] = []
    for match in _CJK_RUN.finditer(residual):
        word = match[0][:20]
        if word not in hits:
            hits.append(word)
            if len(hits) == 5:
                break
    for start, end in _quoted_segments(residual):
        body = residual[start + 1:end - 1].strip()
        if contains_han(body) and re.search(r"\S\s*(?:\.{3}|…)\s*\S", body):
            return "unverified quote with internal ellipsis (... or …): " + ", ".join(hits)
    return ", ".join(hits)


def field_language_ok(value: Any, language: Any = DEFAULT_LANGUAGE, *,
                      min_latin: int = 2,
                      allowed_terms: Iterable[Any] = (),
                      quote_pool: Iterable[str] = ()) -> bool:
    """字段级语言校验：模型新写正文必须用目标语言；专名 / 品牌 / 技术词原样保留。

    - 先遮掉品牌、模型/项目/用户提供词、代码、URL 与算式，再统计剩余正文；
    - 英文剩余正文至少要有 ``min_latin`` 个自然英文词，不能靠“Claude Code”两个品牌词
      把整句中文抬进英文报告；
    - 中文剩余正文必须有汉字且不被英文正文压过，允许夹 Agent / Token / Prompt / Session；
    - 只由受保护专名、品牌、技术词或明确列入 ``allowed_terms`` 的真实名称/引用构成的文本
      不算外语正文；未知汉字词不按字符类别或长度猜成专名；
    - 英文报告的专名用 allowed_terms，原话必须单独传 quote_pool，不能当作正文通用豁免。
    """
    return not field_language_issue(value, language, min_latin=min_latin,
                                    allowed_terms=allowed_terms, quote_pool=quote_pool)


def field_language_issue(value: Any, language: Any = DEFAULT_LANGUAGE, *,
                         min_latin: int = 2, allowed_terms: Iterable[Any] = (),
                         quote_pool: Iterable[str] = ()) -> str:
    """校验通过返回空串，失败细节仅供模型修订，不能放入报告或日志。"""
    body = str(value or "").strip()
    if not body:
        return ""
    target = normalize_language(language)
    if target == "en" and quote_pool:
        body = mask_verbatim_quotes(body, quote_pool)
    residual, _masked = _mask_protected(body, allowed_terms, english=target == "en")
    if target == "en":
        # 中文正文在英文报告里没有任何“看长度像专名”的豁免。真实项目 / Agent / 模型名、
        # 品牌 / 技术词、用户原话和行内代码已在上面按明确来源遮掉；遮完仍剩汉字就说明
        # 这是模型新写的未知外语正文（整句或夹在英文里的短词都一样），fail-closed。
        if contains_han(residual):
            return _han_issue(residual)
        words = _LATIN_WORD.findall(residual)
        if not words:
            neutral = re.sub(r"[\s\d\W_]+", "", residual, flags=re.UNICODE)
            if neutral:
                return "missing English prose"
            # 纯受保护引用（含真实中文专名 / 原话）或纯数字 / 标点，不含待判外语正文。
            return ""
        # 真实专名 + 英文句：还必须有目标语言的正文，不接受只挂品牌词的残句。
        if len(words) >= max(1, int(min_latin)):
            return ""
        # 短英文标题常由多个受保护英文术语组成：术语被遮掉后只剩 1 个普通词时，
        # 只要整串原本就有至少 2 个英文词且没有汉字，仍按真实英文正文采信。
        return "" if len(_LATIN_WORD.findall(body)) >= 2 else "incomplete English phrase"
    cjk_count = len(_CJK.findall(residual))
    latin_words = _LATIN_WORD.findall(residual)
    latin_letters = sum(len(word) for word in latin_words)
    return "" if cjk_count * 2 >= latin_letters else "中文正文不足"


__all__ = [
    "LANGUAGES",
    "DEFAULT_LANGUAGE",
    "normalize_language",
    "report_title",
    "unnamed_project_label",
    "terms",
    "term",
    "metric_label",
    "template_copy",
    "field_rules",
    "prompt_rules",
    "contains_han",
    "field_language_ok",
    "field_language_issue",
    "mask_verbatim_quotes",
    "format_prose",
]
