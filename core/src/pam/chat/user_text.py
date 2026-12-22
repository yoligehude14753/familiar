# 面向用户的文本（bugs-0.3.9.1 Mac 第二轮 M17 / M23 / M24）：进入三端展示的标题、摘要、原因、提示在 Core 出口过一遍。
# 线上看到的：目标页「主动发现」写「背景[clm_475caae047df]显示他刚收到…」，三张卡同一句；产物标题「art 42e3ae60ac38 下载文件夹视频总览 预览」；
# 动态写「这帖没过审稿（ungrounded）」；记忆条目「他偏好…」「助手为用户制作了…」。
# 规则和系统通知正文（presentations.notify_line，claude/fix-0392-notif-ingest 的 notify_title / notify_text）同一口径：
# 去掉 [[…]] 记号、内部 id（art_0123abcd… / [clm_…] / 文件名里拆开的「art 42e3ae60ac38」）、IANA 时区名、留下的空括号；
# 另去掉 Markdown 记号、括号里的英文内部字段（（ungrounded））、日志标记（[运行时] [warn]）、同一句的重复。
# 用法：clean(text, n=None)；title(text)：标题（单行、不取句）；dedupe_sentences(text)；
# 对用户说的话用「你 / 我」，由产出那段文字的提示词要求模型这样写（M45：不再用正则换人称，代码不兜底）；

#       measure(text, lang) / fit(text, n, lang)：按上限收短，在句子、分句、词的边界上收，不硬截（上限由调用方从 policy 取）。
from __future__ import annotations

import re

from .presentations import plain_preview

_ANY_TOKEN = re.compile(r"\[\[[^\[\]\n]{0,200}\]\]")
# 后面跟扩展名的是文件名（montage_20261110.mp4：日期全是数字也像十六进制），内部 id 不带扩展名
_INTERNAL_ID = re.compile(r"(?<![A-Za-z0-9_])[a-z]{2,12}_[0-9a-f]{8,}(?![A-Za-z0-9_])(?!\.[A-Za-z0-9]{1,5}(?![A-Za-z0-9]))")
# 文件名里的下划线换成空格后拆开的 id（「art 42e3ae60ac38 下载文件夹…」），只认 Core 自己的前缀，免得误删正文里的十六进制
_SPLIT_ID = re.compile(r"(?<![A-Za-z0-9])(?:art|clm|pw|msg|ses|job|run|wf|mem|inv|insrun|share|upl|prs|item|goal|idea|unit)[\s-]+[0-9a-f]{8,}(?![A-Za-z0-9])")
_BRACKET_ID = re.compile(r"[\[【]\s*(?:[a-z]{2,12}_[0-9a-f]{6,}\s*[,，、]?\s*)+[\]】]")
_EMPTY_PAREN = re.compile(r"[（(]\s*[，,;；:：、]?\s*[)）]")
_TZ_ID = re.compile(r"[，,、]?\s*(?<![A-Za-z])(?:Africa|America|Antarctica|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)/[A-Za-z_]+(?:/[A-Za-z_]+)?")
_LOG_MARK = re.compile(r"\[(?:运行时|runtime|warn|warning|error|debug|info|todo|log)\][:：]?\s*", re.I)
# 中文句子里括号包着的英文内部字段（ungrounded、off_brief、drop_reason=…）：用户看不懂，去掉
_ASCII_FIELD = re.compile(r"(?<!\$)[（(]\s*[a-z][a-z0-9_]*(?:\s*[=:]\s*[a-z0-9_.\-]+)?\s*[)）]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_SENT = re.compile(r"(?<=[。！？!?；;])\s*|\n+")
_PUNCT_SPACE = re.compile(r"\s+(?=[（），。！？；：、」』])|(?<=[（），。！？；：、「『])\s+")

def strip_internal(s: str) -> str:
    s = _ANY_TOKEN.sub("", s or "")
    s = _BRACKET_ID.sub("", s)
    s = _SPLIT_ID.sub("", s)
    s = _INTERNAL_ID.sub("", s)
    s = _TZ_ID.sub("", s)
    s = _LOG_MARK.sub("", s)
    if _CJK.search(s):
        s = _ASCII_FIELD.sub("", s)
    return _EMPTY_PAREN.sub("", s)


def dedupe_sentences(s: str) -> str:
    """同一句（去掉空白和标点后相同）只留第一次出现的。"""
    seen: set[str] = set()
    out: list[str] = []
    for part in _SENT.split(s):
        key = re.sub(r"[\s。！？!?；;，,、.]+", "", part)
        if not key:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(part.strip())
    sep = "" if _CJK.search(s) else " "
    return sep.join(out)


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = _PUNCT_SPACE.sub("", s)
    return re.sub(r"^[，,、;；:：\s]+", "", s).strip()


def clean(text: str | None, n: int | None = None) -> str:
    """标题 / 摘要 / 原因进三端前：去内部记号和 Markdown、去重复句，截到 n 字。"""
    s = plain_preview(strip_internal(text or ""), 100_000)
    s = _tidy(strip_internal(s))
    s = _tidy(dedupe_sentences(s))
    if n and len(s) > n:
        s = s[: n - 1].rstrip() + "…"
    return s


_WIDE = 0x2E80  # 从这个码位起按一个字宽算（汉字、假名、全角标点）
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])|(?<=[a-z0-9)\"'’”]{2}\.)(?=\s)")  # 英文句点前要有两个小写字母或数字，「U.S.」「Dr.」不算句末
_CLAUSE = re.compile(r"[，、：,:]|——|\s[-–—]\s")
_WORD_CHAR = re.compile(r"[A-Za-z0-9]")


def measure(s: str, lang: str = "zh") -> int:
    """给用户看的文本占多少字（长度上限按这个口径比）：中文实例里汉字、全角标点各算 1，字母、数字、半角标点两个算 1（界面上约半个字宽）；
    英文实例按字符数。"""
    if lang == "en":
        return len(s)
    half = sum(1 for c in s if ord(c) < _WIDE)
    return len(s) - half + (half + 1) // 2


def fit(text: str | None, n: int, lang: str = "zh", sentences: int | None = None) -> str:
    """收短到 n 字以内（measure 的口径），不从词中间截：留开头放得下的整句（sentences 限制最多几句）；只有一句且超了，先看去掉句末句号够不够，再退到分句处
    （逗号、顿号、冒号、破折号）并加省略号；分句也放不下或剩得太短，退到词的边界加省略号（汉字之间、英文单词和数字之外）。"""
    s = (text or "").strip()
    if not s or n <= 0:
        return ""
    parts = [p for p in _SENT_SPLIT.split(s) if p.strip()]
    if measure(s, lang) <= n and (not sentences or len(parts) <= sentences):
        return s
    if len(parts) == 1 and measure(s.rstrip("。."), lang) <= n:
        return s.rstrip("。.")  # 只多出句末的句号：去掉句号就够了
    out = ""
    for i, p in enumerate(parts):
        if (sentences and i >= sentences) or measure((out + p).strip(), lang) > n:
            break
        out += p
    if out.strip():
        return out.strip()
    first = parts[0].strip()
    head = ""
    for m in _CLAUSE.finditer(first):
        cand = first[: m.start()].rstrip()
        if measure(cand, lang) + 1 > n:
            break
        head = cand
    if measure(head, lang) * 2 >= n:
        return head + "…"
    cut = len(first)
    while cut > 0 and (measure(first[:cut], lang) + 1 > n or (cut < len(first) and _WORD_CHAR.match(first[cut - 1]) and _WORD_CHAR.match(first[cut]))):
        cut -= 1
    return first[:cut].rstrip(" ，、：,:;；—–-") + "…" if cut else ""


def title(text: str | None, n: int = 80) -> str:
    """标题：单行；去掉内部 id 之后什么都没剩就原样返回（总比空白强）。"""
    s = clean(text, n)
    return s or (text or "").strip()[:n]
