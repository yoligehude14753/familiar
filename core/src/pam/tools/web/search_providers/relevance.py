# 关键词兜底后端（Bing 结果页）的查询改写与相关性过滤。grok 自己做语义排序，不经这里。
# 实测（0.3.9.2 Mac 第三轮 N7，daheng 出口）：服务器抓 Bing 结果页基本只按第一个词做导航式检索，site:、翻页、mkt 参数都不生效，
# 「hermes-agent tool calling local model」直连 cn.bing 回抖音小说、经代理回爱马仕官网；关键实体单独搜（"llama-swap"、python3.14）才对题。
# 所以：variants() 把查询拆成「原句 + 每个关键实体单独一条」并发去搜；filter() 按整句的词覆盖度打分，关键实体一个都没出现的结果丢掉。
# 用法：terms(q) -> [Term]；variants(q) -> [str]；score(terms, title, snippet, url) -> 0..1；filter_results(results, q) -> (留下的, 丢掉几条)
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

THRESHOLD = 0.34  # 整句词覆盖度（按权重）低于它的结果不要
MIN_KEEP = 3  # 过线的不到这么多条时，用命中了关键实体（没有关键实体时命中任意词）的结果按分补齐
ANCHOR_W = 3  # 关键实体的权重；普通词 1
MAX_VARIANTS = 3  # 原句之外最多几条实体子查询

_STOP_EN = {
    "a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "with", "without", "is", "are", "was", "be", "how", "what", "why",
    "which", "who", "when", "where", "does", "do", "can", "should", "vs", "versus", "best", "top", "using", "use", "about", "from",
    "by", "at", "as", "it", "its", "my", "your", "me", "i", "you", "we", "get", "new", "latest", "2024", "2025", "2026",
}
# 中文虚词、指令词：切开词段，不当搜索条件
_FILLER_ZH = re.compile(r"(帮我|帮忙|请|一下|搜索|搜一下|搜|查一下|查查|查找|看看|有没有|有哪些|哪些|什么|怎么样|怎么|如何|为什么|是否|"
                        r"关于|最新的|最新|相关的|相关|的|了|吗|呢|吧|和|与|及|或|在|是|有|对|把|被|给|从|用)")
_ASCII = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#_-]*[A-Za-z0-9+#]|[A-Za-z0-9]")
_CJK = re.compile(r"[\u3400-\u9fff]+")
_OPS = re.compile(r"(?i)(?<!\S)(?:site|inurl|intitle|filetype|ext):\S+|(?<!\S)-\S+|\b(?:OR|AND)\b")


@dataclass
class Term:
    text: str
    forms: tuple[str, ...]  # 命中任一写法就算（llama-swap / llama swap / llamaswap）
    anchor: bool = False
    grams: tuple[str, ...] = ()  # 中文词段的二元组：按命中比例给分

    @property
    def weight(self) -> int:
        return ANCHOR_W if self.anchor else 1


def _is_anchor(tok: str) -> bool:
    """项目名、版本号、型号这类区分度高的词：带 - . _ + # 分隔符（llama-swap、ez-Q、3.14），字母加数字（RTX4090、v2、python3），
    大小写混写（OpenHands、LocalLLaMA），全大写缩写（LLM）。
    纯数字（日期 / 年份 / 序号里的 12、14、2026、4090）一律不算：它们出现在几乎所有结果里，按 ANCHOR_W 加权只会放大噪音
    （WP5：2026-12-14 这类查询曾把 12、14 当关键实体，权重 3）。唯一的例外是版本号形态 3.14。"""
    if re.fullmatch(r"\d+(?:\.\d+)+", tok):  # 版本号：3.14（也认 3-14、3_14，见 _forms）
        return True
    if re.fullmatch(r"[\d.,:/-]+", tok):  # 纯数字 / 日期 / 时间 / 千分位：不当关键实体
        return False
    if re.search(r"[-._+#]", tok):
        return True
    if re.search(r"\d", tok):  # 字母 + 数字：RTX4090、v2、python3、gpt4o
        return True
    return bool(re.search(r"[a-z][A-Z]", tok) or (tok.isupper() and len(tok) >= 2))


def _forms(tok: str) -> tuple[str, ...]:
    t = tok.lower()
    if re.fullmatch(r"\d+(?:\.\d+)+", t):  # 版本号 3.14：也认 3-14、3_14
        return (t, t.replace(".", "-"), t.replace(".", "_"))
    if re.search(r"[-._]", t):
        parts = [p for p in re.split(r"[-._]+", t) if p]
        return tuple(dict.fromkeys([t, " ".join(parts), "".join(parts)]))
    return (t,)


def terms(query: str) -> list[Term]:
    q = _OPS.sub(" ", query or "").replace('"', " ").replace("“", " ").replace("”", " ")
    out: list[Term] = []
    seen = set()
    for tok in _ASCII.findall(q):
        low = tok.lower().rstrip(".")
        if low in seen or low in _STOP_EN or (len(low) < 2 and not low.isdigit()):
            continue
        seen.add(low)
        out.append(Term(low, _forms(low), _is_anchor(tok)))
    for run in _CJK.findall(q):
        for seg in _FILLER_ZH.split(run):
            if not seg or _FILLER_ZH.fullmatch(seg) or len(seg) < 2 or seg in seen:
                continue
            seen.add(seg)
            grams = tuple(seg[i:i + 2] for i in range(len(seg) - 1))
            out.append(Term(seg, (seg,), False, grams))
    return out


def _haystack(title: str, snippet: str, url: str) -> tuple[str, str]:
    p = urlsplit(url or "")
    u = unquote(f"{p.netloc} {p.path} {p.query}")
    text = f"{title} {snippet} {re.sub(r'[/_=&?+%-]+', ' ', u)} {u}".lower()
    return text, re.sub(r"[\s\-._]+", "", text)


def _hit(t: Term, text: str, squashed: str) -> float:
    if t.grams:
        if t.text in text:
            return 1.0
        return sum(1 for g in t.grams if g in text) / len(t.grams) if len(t.grams) > 1 else 0.0
    for f in t.forms:
        if " " not in f and re.search(r"[a-z0-9]", f):
            if re.search(rf"(?<![a-z0-9]){re.escape(f)}", text):  # 词首匹配：llm 认 llms，不认 allm
                return 1.0
            if len(f) >= 6 and f in squashed:
                return 1.0
        elif f in text:
            return 1.0
    return 0.0


def score(ts: list[Term], title: str, snippet: str, url: str) -> tuple[float, bool]:
    """(整句按权重的覆盖度 0..1, 关键实体有没有命中)；没有关键实体时第二项看有没有命中任意词。"""
    if not ts:
        return 1.0, True
    text, squashed = _haystack(title, snippet, url)
    got = total = 0.0
    anchor_hit = False
    for t in ts:
        h = _hit(t, text, squashed)
        got += h * t.weight
        total += t.weight
        if t.anchor and h >= 1:
            anchor_hit = True
    has_anchor = any(t.anchor for t in ts)
    return got / total, anchor_hit if has_anchor else got > 0


def filter_results(results: list, query: str) -> tuple[list, int]:
    """results 是带 title / snippet / url 属性的对象（SearchResult）。返回 (按分从高到低留下的, 丢掉几条)。查询里没有可用的词时原样返回。"""
    ts = terms(query)
    if not ts:
        return list(results), 0
    scored = []
    for i, r in enumerate(results):
        s, ok = score(ts, r.title, r.snippet, r.url)
        scored.append((s, ok, i, r))
    keep = [x for x in scored if x[1] and x[0] >= THRESHOLD]
    if len(keep) < MIN_KEEP:
        extra = sorted((x for x in scored if x[1] and x[0] < THRESHOLD and x[0] > 0), key=lambda x: (-x[0], x[2]))
        keep += extra[:MIN_KEEP - len(keep)]
    keep.sort(key=lambda x: (-x[0], x[2]))
    return [x[3] for x in keep], len(results) - len(keep)


def variants(query: str) -> list[str]:
    """原句 + 关键实体单独一条（版本号和前一个词拼成一个词：Python 3.14 → python3.14）。关键词后端只认第一个词，这样实体页至少能搜到。"""
    q = (query or "").strip()
    out = [q]
    if _OPS.search(q):  # 用户 / 模型写了 site: 这类运算符：照原样搜，不拆
        return out
    toks = _ASCII.findall(_OPS.sub(" ", q))
    for i, tok in enumerate(toks):
        if not _is_anchor(tok):
            continue
        v = tok
        if re.fullmatch(r"\d+(?:\.\d+)+", tok):
            if i == 0 or _is_anchor(toks[i - 1]) or toks[i - 1].lower() in _STOP_EN:
                continue
            v = toks[i - 1] + tok
        elif tok.isupper() and len(tok) <= 4:  # LLM、AI 这类缩写单独搜是噪音
            continue
        if v.lower() != q.lower() and v not in out:
            out.append(v)
        if len(out) > MAX_VARIANTS:
            break
    return out
