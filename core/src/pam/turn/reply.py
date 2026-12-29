# 回复后处理（B:reply-style，docs/design/reply.md）：分气泡记号 <message_break/> 的拆分与清理。
# 用法：split_breaks(text, max_segments) / strip_breaks(text) / BreakStream 流式识别 / soft_cut(text, soft, hard)
# 参数只经 design.policy("reply") 读：message_breaks.enabled、message_breaks.max_segments。
from __future__ import annotations

import re

from ..base import design

MARK = "<message_break/>"  # 契约常量：Core 拆分、web stripTokens、Android Md 清理三处一起改
BREAK_RE = re.compile(r"[ \t]*<message_break\s*/>[ \t]*")
_FENCE = re.compile(r"^[ \t]*```", re.M)
BREAK = object()  # BreakStream.feed 产出的分段信号


def _in_fence(prefix: str) -> bool:
    return len(_FENCE.findall(prefix)) % 2 == 1


_EMOTION_NOTE = re.compile(
    r"""[—–-]\s*wait,\s*["'“‘][\w-]+["'”’]\s+is(?:n['’]t| not) a valid emotion(?: tag)?\.\s*"""
    r"Valid(?: emotions)?\s*:\s*[a-z, \t\n]+[.。]\s*No strong emotion(?: here)?,?\s*so omit(?: it)?\.",
    re.I,
)


def strip_emotion_notes(text: str, prefix: str = "") -> str:
    """只去掉模型自纠情绪标签的旁白，保留两侧正文和代码示例。"""
    return _EMOTION_NOTE.sub(lambda m: m[0] if _in_fence(prefix + text[:m.start()]) else "", text)


class EmotionFilter:
    """在情绪标签过滤后识别跨块的自纠旁白，普通文字直接输出。"""

    def __init__(self, tags):
        self.tags = tags
        self.pending = ""
        self.seen = ""

    def feed(self, chunk: str) -> str:
        text = strip_emotion_notes(self.pending + self.tags.feed(chunk), self.seen)
        self.pending = ""
        # 只扣留可能长成自纠旁白的末尾。普通破折号、列表和「wait, ...」直接放行。
        for match in re.finditer("[—–-]", text):
            if len(text) - match.start() > 320:
                continue
            tail = text[match.end():].lstrip().lower()
            if "wait,".startswith(tail.rstrip()) or re.match(r"""wait,\s*["'“‘]""", tail):
                self.pending = text[match.start():]
                text = text[:match.start()]
                break
        self.seen += text
        return text

    def flush(self) -> str:
        text, self.pending = self.pending + self.tags.flush(), ""
        return strip_emotion_notes(text, self.seen)


def policy_enabled() -> bool:
    return bool(design.policy("reply").get("message_breaks.enabled", True))


def max_segments() -> int:
    return max(1, int(design.policy("reply").get("message_breaks.max_segments", 4)))


def split_breaks(text: str, limit: int | None = None) -> list[str]:
    """按记号拆成几段：代码块里的不算；空段丢弃；超过 limit 的并进最后一段（段间空一行）。没有可拆的返回 [原文去首尾空白]。"""
    limit = max_segments() if limit is None else max(1, limit)
    segs, cur, pos = [], [], 0
    for m in BREAK_RE.finditer(text or ""):
        if _in_fence(text[: m.start()]):
            continue
        cur.append(text[pos:m.start()])
        pos = m.end()
        piece = "".join(cur).strip()
        if piece and len(segs) < limit - 1:
            segs.append(piece)
            cur = []
        elif piece:
            cur.append("\n\n")
    cur.append((text or "")[pos:])
    tail = squeeze_blank_lines("".join(cur)).strip()
    if tail or not segs:
        segs.append(tail)
    return segs


def squeeze_blank_lines(text: str) -> str:
    """连续的空行压成一行；代码块（``` 围栏）里的原样保留，代码里的空行有意义（OG-F7）。"""
    kept, inside_fence, blank_run = [], False, 0
    for line in text.split("\n"):
        if _FENCE.match(line):
            inside_fence = not inside_fence
        if line == "" and not inside_fence:
            blank_run += 1
            if blank_run > 1:
                continue
        else:
            blank_run = 0
        kept.append(line)
    return "\n".join(kept)


def strip_breaks(text: str) -> str:
    """记号换成空行（预览、通知、语音、复制、给不拆的会话）；代码块里的保留。"""
    return "\n\n".join(split_breaks(text, limit=1)) if text and "message_break" in text else (text or "")


class BreakStream:
    """流式识别记号：疑似记号前缀先扣住，确认是记号且后面还有正文时产出 BREAK（结尾的记号直接丢），不是记号就原样放行。split=False 时只删记号、换成空行。"""

    def __init__(self, split: bool = True, limit: int | None = None):
        self.split, self.limit = split, (max_segments() if limit is None else max(1, limit))
        self.buf, self.seen, self.segs, self.blank, self.lead, self.pend = "", "", 1, True, False, False

    def _emit(self, s: str, out: list) -> None:
        if self.lead:
            s = s.lstrip()
            if not s:
                return
            self.lead = False
        if s and self.pend:  # 记号后面真有字了才开下一个气泡：结尾的记号不留空气泡
            self.pend = False
            self.segs += 1
            out.append(BREAK)
        if s:
            self.seen += s
            self.blank = self.blank and not s.strip()
            out.append(s)

    def _mark(self, out: list) -> None:
        if self.blank:
            self.lead = True  # 段首的记号：当没写过
        elif self.split and self.segs < self.limit:
            self.pend = True
            self.blank, self.lead = True, True
        else:
            self._emit("\n\n", out)
            self.lead = True

    def feed(self, t: str) -> list:
        s, out = self.buf + t, []
        self.buf = ""
        while s:
            i = s.find("<")
            if i < 0:
                self._emit(s, out)
                break
            self._emit(s[:i], out)
            s = s[i:]
            m = re.match(r"<message_break\s*/>[ \t]*", s)
            if m and not _in_fence(self.seen):
                # 记号前同一行的空格不推（_emit 已推出去的忽略）
                self._mark(out)
                s = s[m.end():]
                continue
            if not m and _maybe_mark(s):
                self.buf = s
                break
            self._emit(s[0], out)
            s = s[1:]
        return out

    def flush(self) -> list:
        out: list = []
        if self.buf:
            b, self.buf = self.buf, ""
            self._emit(b, out)
        return out


def _maybe_mark(s: str) -> bool:
    """s 以 "<" 开头：还可能是没写完的 <message_break/>（允许 / 前有空格）。"""
    head = "<message_break"
    if len(s) <= len(head):
        return head.startswith(s)
    if not s.startswith(head):
        return False
    rest = s[len(head):]
    return len(rest) <= 8 and re.fullmatch(r"\s*/?", rest) is not None


# 出处：nanoMuse android/src/ios/Agent/Speech/ConversationContextTruncator.swift（GPL-3.0-or-later，commit f86708a）
_SOFT_END = "。！？；…!?;."


def soft_cut(text: str, soft: int, hard: int) -> str:
    """软截断：不超过 soft 原样返回；超过就从 soft 处往后找句末标点在那里切（最多看到 hard），找不到才在 soft 处硬切；切了的末尾加“…”。"""
    t = (text or "").strip()
    if len(t) <= soft:
        return t
    for i in range(soft, min(len(t), hard)):
        if t[i] in _SOFT_END and (t[i] != "." or i + 1 == len(t) or t[i + 1].isspace()):  # 3.14、example.com 里的点不算句末
            return t[:i + 1] + "…"
    return t[:soft] + "…"


def align_segments(cur: dict, text: str, mode: str) -> list[tuple[str, str]]:
    """这一步的正文按流式时开过的气泡对齐成 [(message_id, 正文)]：段数以 split_breaks 为准，多出来的并进最后一个已开的气泡。"""
    mids = [m for m, _ in cur.get("parts") or []] + [cur["mid"]]
    if mode == "raw":
        return [(mids[-1], text or "")]
    if mode == "strip" or len(mids) == 1:
        return [(mids[-1], strip_breaks(text).strip() if "message_break" in (text or "") else (text or ""))]
    segs = split_breaks(text or "", limit=len(mids))
    segs += [""] * (len(mids) - len(segs))
    return list(zip(mids, segs))
