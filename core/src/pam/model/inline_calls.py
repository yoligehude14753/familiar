# 正文里内嵌的工具调用：Qwen / Hermes 的 <tool_call>、<function=X> 和 Muse-Glimmer 的 ATEM 消息。
# 上游（Strata、vLLM hermes / qwen3_coder parser）认不出的调用（工具名不在本次 tools 里、JSON 残缺、没闭合、<parameter=NAME> 开头等）
# 会原样留在 content；上游解析掉调用后也可能剩一个孤立的 </tool_call>。这里按字符流做状态机，跨分片的半截标签先扣住：
# - 完整的调用体（含没闭合但能解析的）→ calls，从正文里去掉；
# - 孤立 / 残缺的标签（只有闭合标签、<tool_call> 后面不是调用体、调用体解析不出）不进正文；
# - ``` 围栏和 `行内代码` 里的标签原样保留（用户在讨论这些格式）。
# 第一个解析成功的调用之后的正文是模型没等工具结果写的：记进 tail，不再推流（同 vLLM hermes parser 只把调用前的文字当 content）。
# 用法：p = InlineCalls(); vis = p.feed(chunk)（可推给端的正文）；vis += p.finish()；p.calls -> [(name, args)]；p.head 是调用之前的正文。
from __future__ import annotations

import json
import re
from typing import Any

TEXT, FENCE, CODE, CALL, FN, ATEM = "text", "fence", "code", "call", "fn", "atem"
_WORDS = ("tool_call", "function", "parameter")
_NAME = re.compile(r"[\w.\-:]+")
_NAME_PART = re.compile(r"[\w.\-:]*")
MAX_TAG = 120  # 超过这么长还没有 > 的就不是标签
_JSON_START = "{["
_MARKERS = ("|message|", "|eom|", "|eot|", "|start|")
# 服务可能去掉特殊 token，留下 " to=self…assistant to=user42"。工具名只在后跟消息头或调用体时识别。
_RECIPIENT = r"(?P<recipient>[a-zA-Z0-9_.-]+(?=\s*(?:<\|message\|>|<atem:function_calls>))|self|user|commentary)"
_HEADER = re.compile(r"\s*(?:<\|start\|>)?(?:assistant )?to=" + _RECIPIENT)
_NEXT_HEADER = re.compile(r"(?:assistant |<\|eom\|>\s*)to=" + _RECIPIENT)
_NEXT_FRAME = re.compile(r"(?:<\|start\|>assistant |<\|eom\|>\s*(?:assistant )?)to=" + _RECIPIENT)
_HEADER_STARTS = ("to=", "assistant to=", "<|start|>assistant to=")
_PARTIAL_RECIPIENT = re.compile(r"[a-zA-Z0-9_.-]*\s*(?:<[|\w:]*)?")
_INVOKE = re.compile(r"""<atem:invoke\s+name=(["'])([\w.:-]+)\1\s*>(.*?)</atem:invoke>""", re.S)
_PARAM = re.compile(r"""<atem:parameter\s+name=(["'])([^"']+)\1\s*>(.*?)</atem:parameter>""", re.S)


def _classify(inner: str) -> tuple[str, bool, str] | None:
    """< 与 > 之间的内容 -> (词, 是否闭合标签, 名字)；不是这几种标签返回 None。容忍空白：< /tool_call >、<function = x>。"""
    s = inner.strip()
    close = s.startswith("/")
    if close:
        s = s[1:].strip()
    low = s.lower()
    if low.startswith("atem:") or low in _MARKERS:
        return low.split()[0], close, ""
    if low == "tool_call":
        return "tool_call", close, ""
    for w in ("function", "parameter"):
        if not low.startswith(w):
            continue
        rest = s[len(w):].strip()
        if not rest:
            return (w, True, "") if close else None
        if close or not rest.startswith("="):
            return None
        name = rest[1:].strip()
        return (w, False, name) if _NAME.fullmatch(name) else None
    return None


def _maybe_tag(partial: str) -> bool:
    """< 之后、还没等到 > 的这一段有没有可能长成上面那几种标签（是就先扣住，等下一片）。"""
    s = partial.lstrip()
    if s.startswith("/"):
        s = s[1:].lstrip()
    low = s.rstrip().lower()
    if low.startswith("atem:") or any(w.startswith(low) for w in ("atem:", *_MARKERS)):
        return True
    for w in _WORDS:
        if w.startswith(low) and (low == w or low == s.lower()):  # 词后面出现空白时词得已经完整（< /tool_call >）
            return True
        if w != "tool_call" and low.startswith(w):
            rest = s[len(w):].lstrip()
            if not rest or (rest[0] == "=" and _NAME_PART.fullmatch(rest[1:].strip()) is not None):
                return True
    return False


def _lex(s: str, i: int, final: bool) -> tuple[str, int, tuple[str, bool, str] | None]:
    """s[i] == "<"：("tag", 结束位置, 标签) / ("partial", -1, None) 还要等后续 / ("none", i + 1, None) 只是个 <。"""
    j = i + 1
    while j < len(s) and s[j] not in "<>\n" and j - i <= MAX_TAG:
        j += 1
    if j < len(s) and s[j] == ">":
        tag = _classify(s[i + 1:j])
        return ("tag", j + 1, tag) if tag else ("none", i + 1, None)
    if j >= len(s) and _maybe_tag(s[i + 1:]):
        if not final:
            return "partial", -1, None
        if len(s[i + 1:].strip()) >= 3:
            return "cut", len(s), None  # 流在半截标签上结束（<tool_c）：残留，不是正文
    return "none", i + 1, None


def _param_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _atem_calls(body: str) -> list[tuple[str, dict]]:
    """模板允许参数含有未转义的 <、& 和换行。只取完整调用，保留字符串两端空白。"""
    calls = []
    for invoke in _INVOKE.finditer(body):
        name, raw = invoke.group(2, 3)
        if raw.lstrip().startswith("{"):
            args = _param_value(raw)
            if isinstance(args, dict):
                calls.append((name, args))
            continue
        args = {}
        pos = 0
        for param in _PARAM.finditer(raw):
            if raw[pos:param.start()].strip():
                break
            args[param[2]] = _param_value(param[3])
            pos = param.end()
        else:
            if not raw[pos:].strip():
                calls.append((name, args))
    return calls


def _tokens(s: str) -> list[tuple[str, Any]]:
    """调用体切成 [("text", 文本) | ("tag", (词, 闭合, 名字))]。"""
    out: list[tuple[str, Any]] = []
    i = last = 0
    while i < len(s):
        if s[i] != "<":
            i += 1
            continue
        kind, end, tag = _lex(s, i, True)
        if kind == "tag":
            if i > last:
                out.append(("text", s[last:i]))
            out.append(("tag", tag))
            i = last = end
        else:
            i += 1
    if last < len(s):
        out.append(("text", s[last:]))
    return out


def _xml_calls(body: str, name: str | None = None) -> list[tuple[str, dict]]:
    """<function=NAME><parameter=K>V</parameter>…</function>（Qwen3-coder 模板），一个包装里可以有好几个调用；
    也认 <parameter=NAME> 当开头（紧跟着又是 <parameter=…>，Strata 语料里见过）。name：裸 <function=NAME> 已经吃掉了开头。"""
    toks = _tokens(body)
    calls: list[tuple[str | None, dict]] = []
    cur: tuple[str | None, dict] | None = (name, {}) if name else None
    key: str | None = None
    val: list[str] = []

    def close_param() -> None:
        nonlocal key, val
        if cur is not None and key is not None:
            cur[1][key] = _param_value("".join(val).strip())
        key, val = None, []

    def param_opens_next(k: int) -> bool:
        """toks[k] 之后（隔着空白）紧跟的是不是又一个 <parameter=…>：是的话 toks[k] 是调用名，不是参数。"""
        for kind, v in toks[k + 1:]:
            if kind == "tag":
                return v[0] == "parameter" and not v[1]
            if v.strip():
                return False
        return False

    for k, (kind, v) in enumerate(toks):
        if kind == "text":
            if key is not None:
                val.append(v)
            continue
        word, closing, nm = v
        close_param()
        if word == "function" and not closing or word == "parameter" and not closing and param_opens_next(k):
            if cur is not None:
                calls.append(cur)
            cur = (nm, {})
        elif word == "parameter" and not closing:
            if cur is None:
                cur = (None, {})  # 没有调用名的参数：最后丢掉
            key = nm
        elif word in ("function", "tool_call"):
            if cur is not None:
                calls.append(cur)
            cur = None
    close_param()
    if cur is not None:
        calls.append(cur)
    return [(n, a) for n, a in calls if n]


def json_calls(body: str) -> list[tuple[str, dict]]:
    """{"name": NAME, "arguments": {...}}（Hermes 模板）、{"function": {...}}、它们组成的列表；arguments 可以是 JSON 字符串。"""
    from . import llm_json

    v = llm_json.extract(body)
    if v is None:
        return []
    out: list[tuple[str, dict]] = []
    for item in v if isinstance(v, list) else [v]:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name, args = fn.get("name"), fn.get("arguments", fn.get("parameters"))
        if not isinstance(name, str) or not name or args is None:
            continue
        if isinstance(args, str):
            args = _param_value(args)
        out.append((name, args if isinstance(args, dict) else {"_value": args}))
    return out


def parse_body(body: str, name: str | None = None) -> list[tuple[str, dict]]:
    """一个调用体（<tool_call> 与 </tool_call> 之间，或裸 <function=NAME> 之后）-> [(name, args)]；认不出返回 []。"""
    if name:
        return _xml_calls(body, name)
    head = body.lstrip()
    if head[:1] in _JSON_START:
        return json_calls(body)
    return _xml_calls(body)


class InlineCalls:
    """见文件头。feed / finish 之外只读：calls、head（第一个调用之前的正文）、tail（之后的正文）、after、stripped（去掉过标记）。"""

    def __init__(self) -> None:
        self.raw = ""  # 喂进来的全部原文
        self.calls: list[tuple[str, dict]] = []
        self.atem_calls: list[tuple[str, dict]] = []
        self._channel: str | None = None  # None 等待消息头，空串为无通道的普通正文
        self._framed = False
        self.head = ""
        self.tail = ""
        self.after = False  # 已经解析出调用：之后的正文进 tail、不再推流
        self.stripped = False  # 去掉过标签或调用体
        self._buf = ""  # 还没处理的原文（半截标签 / 半截反引号串 / 等 <tool_call> 后面的内容）
        self._state = TEXT
        self._line_start = True
        self._fence = ("", 0)  # 当前围栏：(字符, 长度)
        self._tick = 0  # 当前行内代码的反引号个数
        self._body = ""
        self._fn = ""  # 裸 <function=NAME> 的名字
        self._ws = ""  # 正文尾部的空白先扣住：后面跟的是调用就丢掉
        self._ws_cut = False  # 扣住的空白后面去掉过标签：流结束时不交出
        self._skip_ws = False  # 刚去掉一个孤立标签：紧跟着的空白也去掉，不留空行
        self._out = ""

    # ---- 对外 ----
    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self.raw += chunk
        self._buf += chunk
        self._run(False)
        return self._take()

    def finish(self) -> str:
        self._run(True)
        if self._state in (CALL, FN):
            self._end_call()
        ws, self._ws = self._ws, ""
        if ws and not self._ws_cut:  # 正文本来的结尾空白照常交出；紧挨着去掉的标签的不要
            if self.after:
                self.tail += ws
            else:
                self.head += ws
                self._out += ws
        return self._take()

    @classmethod
    def parse(cls, text: str) -> "InlineCalls":
        p = cls()
        p.feed(text or "")
        p.finish()
        return p

    @property
    def visible(self) -> str:
        return self.head + self.tail

    # ---- 输出 ----
    def _emit(self, s: str) -> None:
        if not s:
            return
        if self._skip_ws:
            s = s.lstrip(" \t\n")
            if not s:
                return
            self._skip_ws = False
        body = s.rstrip(" \t\n")
        if not body:
            self._ws += s
            return
        s, self._ws, self._ws_cut = self._ws + body, s[len(body):], False
        if self.after:
            self.tail += s
        else:
            self.head += s
            self._out += s

    def _take(self) -> str:
        out, self._out = self._out, ""
        return out

    def _drop_tag(self) -> None:
        """去掉一个孤立标签：前面已有空白（或还没有正文）时把紧跟的空白也去掉，否则「完成了。</tool_call>\\n后面」的换行要留着。"""
        self.stripped = True
        self._skip_ws = bool(self._ws) or not (self.head or self.tail)
        self._ws_cut = self._ws_cut or bool(self._ws)

    # ---- 状态机 ----
    def _run(self, final: bool) -> None:
        s = self._buf
        i = 0
        while i < len(s):
            st = self._state
            if self._channel is None or self._channel == "self":
                i = self._read_channel(s, final)
            elif st in (CALL, FN, ATEM):
                i = self._in_call(s, i, final)
            elif st == FENCE:
                i = self._in_fence(s, i, final)
            elif st == CODE:
                i = self._in_code(s, i, final)
            else:
                i = self._in_text(s, i, final)
            if i < 0:  # 要等后续分片
                return
            s = self._buf = s[i:]
            i = 0
        self._buf = ""

    def _read_channel(self, s: str, final: bool) -> int:
        if self._channel == "self":
            # 思考段里的标签、代码块都不能进入工具解析器。只保留足以跨片识别下一消息头的尾部。
            # 有特殊 token 时，以实际消息边界为准，不能把思考里引用的 assistant to=user 当成答案。
            header = (_NEXT_FRAME if self._framed else _NEXT_HEADER).search(s)
            if not header:
                if final:
                    return len(s)
                return len(s) - MAX_TAG if len(s) > MAX_TAG else -1
        else:
            header = _HEADER.match(s)
            if not header:
                head = s.lstrip()
                if not final and len(head) <= MAX_TAG and any(
                    prefix.startswith(head) or head.startswith(prefix) and _PARTIAL_RECIPIENT.fullmatch(head[len(prefix):])
                    for prefix in _HEADER_STARTS
                ):
                    return -1
                self._channel = ""
                return 0
        rest = s[header.end():]
        # 先等消息头完整，区分 to=user42 里的正文与 to=user_lookup<|message|> 里的工具名。
        if not final and len(rest) <= MAX_TAG and _PARTIAL_RECIPIENT.fullmatch(rest):
            return -1
        self._framed = rest.startswith("<|message|>") or "<|start|>" in header[0]
        self.stripped = True
        self._channel = header["recipient"]
        return header.end()

    def _run_len(self, s: str, i: int, final: bool) -> int:
        """s[i] 起同一个字符连续多少个；到片尾还没断且不是最后一片返回 -1（反引号串可能还没完）。"""
        j = i
        while j < len(s) and s[j] == s[i]:
            j += 1
        return -1 if j >= len(s) and not final else j - i

    def _text_char(self, ch: str) -> None:
        self._emit(ch)
        if ch == "\n":
            self._line_start = True
        elif ch not in " \t":
            self._line_start = False

    def _in_text(self, s: str, i: int, final: bool) -> int:
        """返回处理到的位置（之后从这里继续）；-1 = 等后续分片。一次只推进一个记号，状态变了交回 _run。"""
        start = i
        while i < len(s):
            ch = s[i]
            if ch == "a" and self._channel == "commentary" and not self._framed:
                if s.startswith("assistant to=", i):
                    self._emit_text(s[start:i])
                    self._channel = None
                    return i
                if not final and "assistant to=".startswith(s[i:]):
                    self._emit_text(s[start:i])
                    return i if i else -1
            if ch in "`~":
                self._emit_text(s[start:i])  # 先交出前面的字，_line_start 才是这串反引号所在位置的
                start = i
                n = self._run_len(s, i, final)
                if n < 0:
                    return i if i > 0 else -1
                if self._line_start and n >= 3:
                    self._emit(s[i:i + n])
                    self._state, self._fence, self._line_start = FENCE, (ch, n), False
                    return i + n
                if ch == "`":
                    self._emit(s[i:i + n])
                    self._state, self._tick, self._line_start = CODE, n, False
                    return i + n
                i += n
                continue
            if ch == "<":
                kind, end, tag = _lex(s, i, final)
                if kind == "partial":
                    self._emit_text(s[start:i])
                    return i if i > 0 else -1
                if kind == "tag":
                    self._emit_text(s[start:i])
                    return self._text_tag(s, i, end, tag, final)
                if kind == "cut":
                    self._emit_text(s[start:i])
                    self._drop_tag()
                    return end
                i += 1
                continue
            i += 1
        self._emit_text(s[start:i])
        return i

    def _emit_text(self, seg: str) -> None:
        for ch in seg:
            self._text_char(ch)

    def _text_tag(self, s: str, i: int, end: int, tag: tuple[str, bool, str], final: bool) -> int:
        word, closing, name = tag
        if word in _MARKERS:
            if word in ("|eom|", "|start|"):
                self._channel = None
            self._drop_tag()
            return end
        if word == "atem:function_calls" and not closing:
            self._start_call(ATEM, "")
            return end
        if not closing and (word == "tool_call" or word == "function" and not self._line_start):
            # <tool_call> 后面跟着调用体才是调用；行中间的 <function=X> 后面跟着 <parameter=…> / </function> 才是（否则是正文里提到它）
            j = end
            while j < len(s) and s[j] in " \t\r\n":
                j += 1
            if j >= len(s) and not final:
                return i if i > 0 else -1  # 看到后面第一个非空白字符才知道
            body = self._opens_body(s, j, final, word) if j < len(s) else False
            if body is None:
                return i if i > 0 else -1
            if body:
                self._start_call(CALL if word == "tool_call" else FN, name)
                return end
            self._drop_tag()  # 孤立的 <tool_call> / <function=X>
            return end
        if word == "function" and not closing:
            self._start_call(FN, name)  # 行首的裸 <function=X>（没有 <tool_call> 包装）
            return end
        self._drop_tag()  # 孤立的闭合标签、调用体外的 <parameter=X>
        return end

    def _opens_body(self, s: str, j: int, final: bool, word: str) -> bool | None:
        """标签之后的 s[j:] 像不像调用体。<tool_call>：{ / [ 开头，或 <function= / <parameter=；<function=X>：<parameter= 或 </function>。
        None = 还要等后续。"""
        if word == "tool_call" and s[j] in _JSON_START:
            return True
        if s[j] != "<":
            return False
        kind, _, tag = _lex(s, j, final)
        if kind == "partial":
            return None
        if kind != "tag":
            return False
        if word == "tool_call":
            return tag[0] in ("function", "parameter") and not tag[1]
        return tag[0] == "parameter" and not tag[1] or tag[0] == "function" and tag[1]

    def _start_call(self, state: str, name: str) -> None:
        self._ws = ""  # 调用前的空白不进正文
        self._skip_ws = False
        self.stripped = True
        self._state, self._fn, self._body = state, name, ""

    def _in_call(self, s: str, i: int, final: bool) -> int:
        start = i
        while i < len(s):
            if s[i] != "<":
                i += 1
                continue
            kind, end, tag = _lex(s, i, final)
            if kind == "partial":
                self._body += s[start:i]
                return i if i > 0 else -1
            if kind == "cut":
                self._body += s[start:i]
                return end
            if kind != "tag":
                i += 1
                continue
            word, closing, name = tag
            if self._state == ATEM:
                if word == "atem:function_calls" and closing:
                    self._body += s[start:i]
                    self._end_call()
                    return end
                i = end
                continue
            if word == "tool_call" or (self._state == FN and word == "function"):
                # </tool_call> 结束；又一个 <tool_call>（上一个没闭合）或裸调用里又一个 <function=…>：结束当前的，交回正文态重新看这个标签
                self._body += s[start:i]
                self._end_call()
                return end if closing else i
            i = end
        self._body += s[start:i]
        return i

    def _end_call(self) -> None:
        if self._channel in ("user", "commentary"):
            calls = []  # 用户可见消息里的示例不是工具请求
        elif self._state == ATEM:
            calls = _atem_calls(self._body)
            if self._channel:
                calls = [(name, args) for name, args in calls if name == self._channel]
                self._channel = None
            self.atem_calls.extend(calls)
        else:
            calls = parse_body(self._body, self._fn or None)
        if calls:
            self.calls += calls
            self.after = True
        self._state, self._body, self._fn = TEXT, "", ""
        self._line_start = True
        self._skip_ws = True

    def _in_fence(self, s: str, i: int, final: bool) -> int:
        ch0, n0 = self._fence
        start = i
        while i < len(s):
            ch = s[i]
            if ch == ch0 and self._line_start:
                n = self._run_len(s, i, final)
                if n < 0:
                    self._emit(s[start:i])
                    return i if i > 0 else -1
                self._line_start = False
                if n >= n0:
                    self._emit(s[start:i + n])
                    self._state = TEXT
                    return i + n
                i += n
                continue
            if ch == "\n":
                self._line_start = True
            elif ch not in " \t":
                self._line_start = False
            i += 1
        self._emit(s[start:i])
        return i

    def _in_code(self, s: str, i: int, final: bool) -> int:
        start = i
        while i < len(s):
            ch = s[i]
            if ch == "\n":  # 行内代码不跨行：一个落单的反引号不能让后面整段都不认调用
                self._emit(s[start:i + 1])
                self._state, self._line_start = TEXT, True
                return i + 1
            if ch == "`":
                n = self._run_len(s, i, final)
                if n < 0:
                    self._emit(s[start:i])
                    return i if i > 0 else -1
                if n == self._tick:
                    self._emit(s[start:i + n])
                    self._state = TEXT
                    return i + n
                i += n
                continue
            i += 1
        self._emit(s[start:i])
        return i


def parse_pseudo_calls(text: str) -> list[tuple[str, dict]]:
    """Qwen 不走 tool_calls 通道、把调用写进正文的几种写法（按流式状态机解析，代码块里的不算）：
    - <function=NAME><parameter=K>V</parameter>…</function>（Qwen3-coder 模板，可以没有 <tool_call> 包装）
    - <tool_call>{"name": NAME, "arguments": {...}}</tool_call>（Hermes 模板）
    - 正文里就是 {"name": NAME, "arguments": {...}} 或 {"function": {...}}
    返回 [(name, args)]；认不出返回 []。"""
    parsed = InlineCalls.parse(text)
    return parsed.calls if parsed.stripped else json_calls(parsed.visible)
