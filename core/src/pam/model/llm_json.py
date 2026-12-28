# 从模型文字里取 JSON、解析 / 校验失败怎么重问：全库只留这一套（UNIFY-SPEC §3；raw/audit/llm-call-sites.md 错乱清单 6、7）。
# 以前：抠 JSON 5 套（llm.extract_json、pipeline.parse_result、phone_vision.first_object / parse_action、phone_knowledge._first_object），现在旧入口已删，只剩这一个；
#   重问 4 套（llm.chat_json 1 次、pipeline 修 1 次 + 换模型 1 次、workflows._structured 2 次、phone_knowledge._reask），同一段输出在不同地方得到不同结果。
# 现在：
#   extract(text, want="any"|"object", repair=False) → dict / list / None   取 JSON（5 套的并集，见下）
#   loads(s)                                                               对一小段文字宽松 json.loads（尾逗号、单引号、字符串里的换行…），失败抛 ValueError
#   parse_with_retry(call, schema, retry, default=…)                       解析 / 校验失败重问（形状重问），次数 / 带不带错误 / 换不换模型读 KindCfg.retry，没配置用 default（= 调用点现状）；调用抛错不重试（归 kind_call.attempts / call_retry）
#   Retrier                                                                 同一套规则的「循环里一步一步问」版本（pipeline 的研究轮循环里用）
# pipeline.parse_result / phone_vision.parse_action
# 还做各自的领域整理（schema 信封 / 伪 finish_step 调用、手机动作的字段归一），只是「抠 JSON」这一步改成调 extract。
#
# extract 能容忍的（取 5 套的并集，逐条在 tests/test_llm_json.py 里钉住）：
#   整段就是 JSON / ``` 围栏里 / 前后带话 / <think>…</think> 里夹着括号 / 第一个括号配平的对象或数组（跳过前面配不上的）/ 字符串里带 } ] 和转义引号 /
#   尾逗号 / 单引号 / Python 写法的 True False None / 字符串里直接换行 / 第一个括号到最后一个括号整段 /
#   repair=True：回复在对象中间断掉（到了 max_tokens）的补上引号和括号再试，也认「断在半个成员上」的（退回最后一个逗号）。
# 不做的：没有引号的键、注释、缺逗号——这些模型很少写错，真写错了宁可当作没取到让上层重问。
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

log = logging.getLogger("pam.llm_json")

if TYPE_CHECKING:
    from .llm_kinds import Retry

_NO = object()
_OPEN = {"{": "}", "[": "]"}
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```[\w-]*\s*(.*?)```", re.S)
MAX_STARTS = 500  # 最多试这么多个起始括号（防止一大段全是 { 的文字把这里拖成平方时间）
_PY = {"True": "true", "False": "false", "None": "null"}


# ---------- 宽松解析一小段 ----------
def _normalize(s: str) -> str:
    """把常见的「不是严格 JSON」的写法改成 JSON：单引号字符串 → 双引号、尾逗号去掉、True / False / None → true / false / null。双引号字符串里的内容原样不动。"""
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == '"':
                    break
                j += 1
            out.append(s[i:j + 1])
            i = j + 1
        elif ch == "'":
            j, buf = i + 1, ['"']
            while j < n and s[j] != "'":
                c = s[j]
                if c == "\\" and j + 1 < n:
                    buf.append("'" if s[j + 1] == "'" else c + s[j + 1])
                    j += 2
                    continue
                buf.append('\\"' if c == '"' else c)
                j += 1
            buf.append('"')
            out.append("".join(buf))
            i = j + 1
        elif ch == ",":
            k = i + 1
            while k < n and s[k] in " \t\r\n":
                k += 1
            if k < n and s[k] in "}]":
                i += 1  # 尾逗号
                continue
            out.append(ch)
            i += 1
        elif ch.isalpha() or ch == "_":
            j = i
            while j < n and (s[j].isalnum() or s[j] == "_"):
                j += 1
            out.append(_PY.get(s[i:j], s[i:j]))
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def loads(s: str) -> Any:
    """比 json.loads 宽松：字符串里直接换行、尾逗号、单引号、Python 写法的 True / False / None 都认。解析不了抛 ValueError（json.JSONDecodeError 是它的子类）。"""
    try:
        return json.loads(s, strict=False)
    except ValueError as first:
        fixed = _normalize(s)
        if fixed != s:
            try:
                return json.loads(fixed, strict=False)
            except ValueError:
                pass
        raise first


def _try(s: str) -> Any:
    try:
        return loads(s)
    except (ValueError, RecursionError):
        return _NO


def _fits(v: Any, want: str) -> bool:
    return isinstance(v, dict) or (want == "any" and isinstance(v, list))


# ---------- 找配平的一段 ----------
def _scan(t: str, s: int) -> tuple[str, int, list[str], bool, tuple[int, tuple[str, ...]] | None]:
    """从 t[s]（是 { 或 [）往后配括号。返回 (状态, 结尾, 还没关的括号, 是否停在字符串里, 最后一个逗号的位置与当时没关的括号)：
    状态 ok = 配平了（结尾是不含的下标）、bad = 括号对不上、open = 一直到结尾都没配平。字符串只认双引号（单引号写法靠最后「第一个括号到最后一个括号」那一步兜）。"""
    stack: list[str] = []
    in_str = esc = False
    comma: tuple[int, tuple[str, ...]] | None = None
    for i in range(s, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in _OPEN:
            stack.append(_OPEN[ch])
        elif ch in "}]":
            if not stack or stack.pop() != ch:
                return "bad", i, stack, False, comma
            if not stack:
                return "ok", i + 1, stack, False, comma
        elif ch == ",":
            comma = (i, tuple(stack))
    return "open", len(t), stack, in_str, comma


def _repair(t: str, s: int) -> Any:
    """t[s:] 在对象 / 数组中间断掉（到了 max_tokens）：补上引号和括号；断在半个成员上的，退回最后一个逗号再补。补不出来返回 _NO。"""
    kind, _, stack, in_str, comma = _scan(t, s)
    if kind != "open":
        return _NO
    body = t[s:] + ('"' if in_str else "")
    cands = [body + "".join(reversed(stack)), body.rstrip().rstrip(",:").rstrip() + "".join(reversed(stack))]
    if comma is not None:
        cands.append(t[s:comma[0]] + "".join(reversed(comma[1])))
    for c in cands:
        v = _try(c)
        if v is not _NO and isinstance(v, (dict, list)):
            return v
    return _NO


def _extract(t: str, want: str, repair: bool) -> Any:
    v = _try(t)
    if _fits(v, want):
        return v
    for m in _FENCE.finditer(t):
        v = _try(m.group(1).strip())
        if _fits(v, want):
            return v
    first, tried = -1, 0
    for i, ch in enumerate(t):
        if ch == "{" or (ch == "[" and want == "any"):
            if first < 0:
                first = i
            tried += 1
            if tried > MAX_STARTS:
                break
            kind, end, *_ = _scan(t, i)
            if kind == "ok":
                v = _try(t[i:end])
                if _fits(v, want):
                    return v
    if first < 0:
        # 本地模型（如 Qwen3.8 nothink）偶发吞掉开头 "{"，形如 '"outcome": "no_change"}'；严格 json.loads 通过才认
        if t.startswith('"') and want in ("any", "object"):
            end = t.rfind("}")
            if end > 0:
                try:
                    v = json.loads("{" + t[:end + 1])
                except ValueError:
                    v = _NO
                if _fits(v, want):
                    return v
        return None
    if repair:
        v = _repair(t, first)
        if _fits(v, want):
            return v
    last = max(t.rfind("}"), t.rfind("]") if want == "any" else -1)  # 第一个括号到最后一个括号整段
    if last > first:
        v = _try(t[first:last + 1])
        if _fits(v, want):
            return v
    return None


def extract(text: Any, *, want: str = "any", repair: bool = False) -> dict | list | None:
    """从模型输出里取 JSON：整段 → ``` 围栏 → 第一个配平的 {…}（want="any" 时也认 […]）→ 第一个括号到最后一个括号。取不到返回 None（不抛错）。
    want="object" 只要对象（dict），遇到数组就接着往后找对象；repair=True 再试补全被截断的回复。
    有 <think>…</think>（不分大小写）时只从去掉思考块后的正文里取，绝不把思考块里的 JSON 当结果。"""
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t:
        return None
    cleaned = _THINK.sub("", t).strip()
    if _THINK.search(t):
        return _extract(cleaned, want, repair) if cleaned else None
    for cand in dict.fromkeys([cleaned, t]):
        if cand:
            v = _extract(cand, want, repair)
            if v is not None:
                return v
    return None


# ---------- 重问 ----------
@dataclass(frozen=True)
class Policy:
    """解析 / 校验失败后怎么重问（形状重问；调用本身抛错不在这里重试，归 kind_call.attempts 按 call_retry）。字段对应 KindCfg.retry；没配置的字段用调用点传的 default（= 那个调用点现在的做法）。"""

    max: int = 1  # 带着错误再问几次（0 = 不重试）
    backoff_s: float = 0.0  # 第一次重试前等多久，之后翻倍
    feedback: bool = True  # 重问时把上一次的输出和错误带上让模型改；False = 原样再问一遍
    switch_model: bool = False  # 同一个模型修完（max 次）还不行，换回退模型从头再来一遍（也有 max 次）；只在 max ≥ 1 时有意义


def policy(retry: "Retry | None" = None, default: Policy = Policy()) -> Policy:
    """KindCfg.retry（可为 None）叠在 default 上：retry 里是 None 的字段沿用 default。"""
    if retry is None:
        return default
    g = lambda k, d: d if getattr(retry, k, None) is None else getattr(retry, k)  # noqa: E731
    return Policy(max=g("max", default.max), backoff_s=g("backoff_s", default.backoff_s),
                  feedback=g("feedback", default.feedback), switch_model=g("switch_model", default.switch_model))


def shape_of(schema: dict) -> Any:
    """schema 的示意结构（同 jobs.pipeline.skeleton；不带 json_schema 时写进提示词用）。"""
    from ..jobs.pipeline import skeleton

    return skeleton(schema)


def not_json_prompt(errs: list[str]) -> str:
    return f"上面的输出不是合法 JSON（{'; '.join(errs)[:300]}）。请只输出合法 JSON。"


def schema_prompt(errs: list[str], shape: Any, tail: str = "") -> str:
    """结果形状不对时的重问提示：错在哪 + 应有的形状。tail 是调用点自己的补充（如「请重新调用 pam.finish_step」）。"""
    s = shape if isinstance(shape, str) else json.dumps(shape, ensure_ascii=False)
    return (f"结果不符合 schema：{'; '.join(errs)[:800]}。结果必须是一个 JSON 对象，形状如下（... 处填真实内容，不要照抄示例）：\n{s[:1500]}\n{tail}").rstrip()


class Retrier:
    """一次「问—判—再问」里还剩几次机会。循环里一步一步问的调用点（pipeline 的研究轮）用它；回调形式的用 parse_with_retry（内部也是它）。"""

    def __init__(self, pol: Policy):
        self.pol = pol
        self.used = 0

    async def again(self, errs: list[str], shown: str | None, prompt: Callable[[list[str]], str]) -> list[dict] | None:
        """还能再试：返回要追加到对话末尾的消息（feedback 开着 = [上一次的输出, 错误提示]，关着 = []）；机会用完返回 None。
        """
        if self.used >= self.pol.max:
            return None
        self.used += 1
        if self.pol.backoff_s > 0:
            await asyncio.sleep(self.pol.backoff_s * 2 ** (self.used - 1))
        if not self.pol.feedback:
            return []
        msgs = [{"role": "assistant", "content": shown[:4000]}] if shown else []
        return msgs + [{"role": "user", "content": prompt(errs)}]


@dataclass
class Try:
    """parse_with_retry 交给 call 的一次尝试：n = 第几次（0 起）；switch = 该换回退模型从头来；prev / errs = 上一次的回复与错误；fix = 要追加到对话末尾的消息（第一次、换模型从头来时为空）。"""

    n: int = 0
    switch: bool = False
    prev: Any = None
    errs: list[str] = field(default_factory=list)
    fix: list[dict] = field(default_factory=list)


class JsonTruncated(ValueError):
    """chat_json 打开了 apply_params 的 kind：上游把输出截断了（finish_reason=length）且半截 JSON 解析不了。调用点据此跳过这一件事，别当成「模型没交出 JSON」去重问或下一圈重读。"""


COUNTS: dict[tuple[str, str], int] = {}  # (kind, truncated / skipped / timeout_skipped) → 次数（进程内累计，排查用）


def note(kind: str | None, event: str) -> None:
    """记一次「输出被截断 / 跳过 / 连续超时跳过」：日志一行 + 进程内计数。"""
    k = (kind or "", event)
    COUNTS[k] = COUNTS.get(k, 0) + 1
    log.warning("llm_json %s %s（累计 %d 次）", kind, {"truncated": "输出被上游截断", "skipped": "跳过这一件", "timeout_skipped": "连续超时，跳过这一件"}.get(event, event), COUNTS[k])


@dataclass
class Outcome:
    data: Any = None
    errs: list[str] = field(default_factory=list)
    reply: Any = None
    attempts: int = 0
    exc: Exception | None = None  # 最后一次解析时抛的错（没有就是 None）

    @property
    def ok(self) -> bool:
        return not self.errs


def _text_of(reply: Any) -> str:
    return reply if isinstance(reply, str) else str(getattr(reply, "text", "") or "")


async def parse_with_retry(call: Callable[[Try], Awaitable[Any]], schema: dict | None = None, retry: "Retry | None" = None, *,
                           default: Policy = Policy(), parse: Callable[[Any], Any] | None = None, check: Callable[[Any], list[str]] | None = None,
                           shown: Callable[[Any], str] | None = None, prompt: Callable[[list[str]], str] | None = None,
                           first: Any = _NO, first_errs: list[str] | None = None) -> Outcome:
    """问模型 → 取 JSON → 校验 → 不行就按 retry 重问，最后给 Outcome（ok 看 errs 空不空，不抛「解析失败」；call 自己抛的错照常往外抛）。
      call(Try)：问一次，返回回复（字符串或带 .text 的对象，或调用点自己的东西，配 parse / shown）。
      parse(reply)：回复 → 数据，默认 extract(文字)；可以抛 ValueError（错误信息会进重问提示）。
      check(data)：数据 → 错误列表；默认 data 为 None 时「没有交出可解析的 JSON」，给了 schema 就按 pipeline.validate 校验。
      shown(reply)：重问时展示给模型看的「上一次的输出」，默认就是回复的文字。prompt(errs)：重问提示，默认按有没有 schema 选 schema_prompt / not_json_prompt。
      first / first_errs：第一次回复已经拿到了（不再调 call）；first_errs 给了就当它不合格（用在「回复能解析、但内容该退回重问」的场合）。
    retry = KindCfg.retry（可为 None）；没配置的字段用 default。"""
    pol = policy(retry, default)
    sk: Any = None
    if schema is not None:
        from ..jobs.pipeline import skeleton, validate

        sk = skeleton(schema)
    if prompt is None:
        prompt = (lambda errs: schema_prompt(errs, sk)) if schema is not None else not_json_prompt

    def evaluate(reply: Any) -> tuple[Any, list[str], Exception | None]:
        try:
            data = parse(reply) if parse else extract(_text_of(reply))
        except ValueError as e:
            return None, [str(e)[:300] or type(e).__name__], e
        if check is not None:
            return data, list(check(data)), None
        if data is None:
            return data, ["没有交出可解析的 JSON 对象"], None
        return data, (validate(data, schema) if schema is not None else []), None

    out = Outcome()
    for chain in range(2 if (pol.switch_model and pol.max >= 1) else 1):
        rt = Retrier(pol)
        fix: list[dict] = []
        while True:
            use_first = first is not _NO and out.attempts == 0
            if use_first:
                reply = first
            else:
                reply = await call(Try(out.attempts, chain > 0, out.reply, list(out.errs), fix))  # 调用抛错照常往外抛
            out.attempts += 1
            out.reply = reply
            out.data, out.errs, out.exc = evaluate(reply)
            if use_first and first_errs:
                out.errs = list(first_errs)
            if not out.errs:
                return out
            nxt = await rt.again(out.errs, (shown(reply) if shown else _text_of(reply)) or None, prompt)
            if nxt is None:
                break
            fix = nxt
    return out
