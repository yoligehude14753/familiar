# 回复像不像半截停下的：模型报 finish_reason=stop，正文却停在「25² = 6」「15² =」「下面是结果：」这类半行（bugs-0.3.9.2 K6，daheng Strata 上的 Qwen 实测）。
# looks_cut 只认明显的半截（结尾是运算符 / 逗号冒号 / 左括号、算式的值只写了开头几位、代码块没闭合、列表序号后面没内容），
# 没标点结尾的普通短句不算：闲聊常常不带句号。Joiner 把续写的流接到已推出去的正文后面，去掉模型从头重写的部分。
# 用法：why = looks_cut(text)；j = Joiner(text)；rest = j.feed(piece)（None = 先扣住）；tail, dropped = j.finish()
from __future__ import annotations

import os
import re

SOUL_TAG_END = re.compile(r"\[\[soul:[^\]]*\]\]\s*$")
PSEUDO_MARKS = ("<tool_call>", "<function=", "</tool_call>", "</function>")
OPEN_END = tuple("=＝+×÷/(（[【「『“‘《<,，、:：")  # 以这些结尾就是话没说完（"-" 单独看：列表符号或减号）
SQUARE = re.compile(r"(\d+)\s*(?:²|\^\s*2|\*\*\s*2)\s*[=＝]\s*(\d+)$")
SQUARE_OPEN = re.compile(r"\d\s*(?:²|\^\s*2?|\*\*\s*2?)$")  # 「20²」：等号还没写
BINOP = re.compile(r"(\d+)\s*([×xX*+\-])\s*(\d+)\s*[=＝]\s*(\d+)$")
BARE_INDEX = re.compile(r"^(?:\d+[.、)）]|[-*•])$")  # 「23.」「-」：列表这一项刚开头
RESTART_MIN = 12  # 续写开头和已写的开头相同这么多字以上又岔开：是换了说法从头重写，不接
OVERLAP_MIN = 4  # 续写开头和已写结尾重叠至少这么多字才去重（太短的重叠多半是巧合，如一个数字）
SPACE_AFTER = "=+×÷/<>"


def _short_value(expected: int, got: str) -> bool:
    want = str(expected)
    return got != want and want.startswith(got)


def looks_cut(text: str) -> str | None:
    """正文明显停在半截时返回原因（open_end / partial_value / code_fence / bare_item），否则 None。"""
    t = (text or "").rstrip()
    if not t or SOUL_TAG_END.search(t) or any(m in t for m in PSEUDO_MARKS):
        return None  # 写了情绪标签 = 模型自己收的尾；伪工具调用另有转换
    if t.count("```") % 2:
        return "code_fence"
    last = t.splitlines()[-1].strip()
    if BARE_INDEX.match(last):
        return "bare_item"
    if last.endswith(OPEN_END) or (last.endswith("-") and not last.endswith("--")) or SQUARE_OPEN.search(last):
        return "open_end"
    m = SQUARE.search(last)
    if m and _short_value(int(m.group(1)) ** 2, m.group(2)):
        return "partial_value"
    m = BINOP.search(last)
    if m:
        a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
        want = a + b if op == "+" else a - b if op == "-" else a * b
        if want >= 0 and _short_value(want, m.group(4)):
            return "partial_value"
    return None


def _overlap(done: str, more: str) -> int:
    for k in range(min(len(done), len(more), 80), OVERLAP_MIN - 1, -1):
        if done.endswith(more[:k]):
            return k
    return 0


class Joiner:
    """续写的流接在 done 后面：开头可能是从头重写（先扣住，确认后去掉重复的；换了说法就整段不接）、
    或者和结尾重叠几个字（去掉）；接在「=」这类后面补一个空格。feed 返回现在可以推出去的字（None = 还在扣着）。"""

    def __init__(self, done: str):
        self.done, self.buf, self.state, self.out = done, "", "hold", ""

    def _decide(self, final: bool) -> str | None:
        b, d = self.buf.lstrip(), self.done.lstrip()
        common = len(os.path.commonprefix([b, d]))
        if not final and ((common == len(b) and len(b) <= len(d)) or (b and b in self.done[-80:])):
            return None  # 还可能是从头重写，或还可能长成和结尾的重叠（流式第一块常只有「12」）
        if common == len(b) and len(b) <= len(d):  # 写完也只是把已有的开头重抄一遍
            self.state = "drop"
            return ""
        if b.startswith(d):
            rest = b[len(d):]
        elif common >= RESTART_MIN:
            self.state = "drop"
            return ""
        else:
            k = _overlap(self.done, b)
            rest = b[k:] if k else self.buf
            if not k and self.done[-1:] in SPACE_AFTER and rest[:1] and not rest[0].isspace():
                rest = " " + rest
        self.state = "pass"
        return rest

    def feed(self, piece: str) -> str | None:
        if self.state == "drop":
            return None
        if self.state == "pass":
            self.out += piece
            return piece
        self.buf += piece
        rest = self._decide(False)
        if rest is None or self.state == "drop":
            return None
        self.out += rest
        return rest

    def finish(self) -> tuple[str, bool]:
        """-> (还扣着、现在该推出去的字, 这次续写是否整段不接)"""
        if self.state == "hold" and self.buf:
            rest = self._decide(True)
            if self.state == "pass":
                self.out += rest or ""
                return rest or "", False
        return "", self.state == "drop" or not self.out.strip()
