# 会话级的「同一个查询反复发」抑制（6F 跑批 CORE-EVIDENCE-A2-QUERY）。
# 病灶：V2-A04 一轮里 phone.* 被调 21 次（phone.call_log 2、phone.use 13、phone.sms 5、phone.alarm 1），都是 1–3 步的小 run，
# 一遍遍重新查同一个目标；session_state 的熔断只管「同屏同控件重复点」，管不到「同一个查询反复发」（V2-A07 0 次、V2-A03 10 次、V2-C01/C02 各 9 次）。
# 这里只做一件事：**同一会话里同一个查询键第二次起不真跑**，把上次的结果摘要交回去，并告诉模型这一条已经查过。
# 不碰判据、不看用例关键词、不改首次调用的行为：第 1 次照原样真跑，结果一个字不改；cached / repeat / hint / 都是纯增量字段，老调用方读不到新东西。
#   键 = 工具名 + 规范化参数（参数里的空白归一、超长的文字截断）+ 当前屏。
#        当前屏只对**不挪页面的只读查询**有意义（短信、通话记录、相册、通知栏…）：中间跑过一件手机任务、页面换了，
#        同样的查询就重新真跑一次（页面可能变了），不会被上一次的缓存糊住。
#        phone.use 不在这一层做「第 2 次起不真跑」：它只抑制**在途**（上一次那次 run 还没结束），判据与回包都在 phone_use._use /
#        _in_flight（回的是那件**现在的**样子 + hint，不是上一次的摘要——那件还在跑，摘要是旧的）。这里只留一份「phone.use 的哪些
#        action 算查」：**只有 run**。status 不进（R3：它不派单、不改手机，同一轮里由 phone_use._poll_cap 按次计数；进了缓存就会
#        被命中绕过 _poll_cap，同一轮的空转护栏失效——test_phone_center 的 poll_limit 那条）。
#        run 只收**只读派单**（readonly is True / goal 以「只读」开头，判据只此一份 phone_use._readonly_run）：写操作的结果不是
#        「查到了什么」，是「做了什么」，把它当这一次的交回 = 没做却说做了（见 phone_use._repeat_key）。
#   第 2 次调用：回上次结果的摘要 + cached=true / repeat=N / hint（第 3 次起 repeat 递增）。
#   另外一份账（note_end / ended，8L 之后加的）：**同一个语义键上一次在同一屏、同一个屏签名上收成了 infeasible**
#   → 这一次不派新单，回那一件的结局 + no_rerun（V2-A01 同一个 goal 连派 3 次、每次 0 点击）。它只管「原地重来」：
#   屏换了 / 这一屏刷新过（签名变了）就放行；在途的那一件仍由 phone_use._in_flight_dup 管，两条闸互不替代。
#   这一份账**落盘**（17 轮 P2）：Core 一重启内存就清，同一个 goal 会被重新派一轮（真机上重启很常见）。表在 store.db
#   （phone_ended，属主是本模块，建表走 DB.ensure，不升库版本），TTL 默认 24h（env PAM_PHONE_ENDED_TTL_HOURS >
#   policies/runs.toml 的 [phone] ended_ttl_hours > 24），每会话上限仍是 MAX_KEYS（先来先出）+ 全库上限。
#   库里只放哈希：语义键本来就是 sha1；屏号 / 屏签名也只存 sha1（签名里带这一屏的控件名 = 屏幕原文），见 nav_state.digest。
#   缓存里只放结果摘要和关键事实（标量 + 浅层结构、长文本截断、整屏控件 / 截图这类大块直接去掉），不存整屏 JSON。
#   refresh=true：显式绕过。页面确实可能变了时用——这一键的缓存清掉、真跑一次、把这次的摘要换成新的。
#   失败的结果不缓存：可能是瞬断（手机刚好在重连），钉住一个错等于把它变成这一会话的永久错误；
#   同一轮里反复失败有 turn/loopguard 管，不归这里。
# 清理：换评测用例（runtime_rpc._reset_case 与 phone_nav.reset() 同一处）、删会话 / 按停止（phone_use.user_stopped）时 reset()：
#   给会话 id 只清这个会话的（内存 + 库里这个会话的行），不传 = 全部清（内存 + 库里全部）。**Core 重启不走 reset()**，
#   所以重启后「已收尾」的那几条还在——那正是这里要的。TTL 到期的行在每次写库时顺手删掉，读的时候再判一次。
# 并发：peek → 真跑 → 记账之间没有锁（两次完全同时的同键调用可能都真跑一次）。宁可多跑一次，也不让后来的一次读到半截结果。
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import weakref
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

log = logging.getLogger("pam.phone.query_cache")

HINT = "这一条本会话已经查过（第 {n} 次），结果在上面；换个目标或直接回答，别重复查"

# 哪些工具的哪些 action 算「查」：参数一样就是同一个查询，第 2 次不真跑。
# 判据只看 action 名，不看关键词：读一条历史、看一屏状态是查；send / draft / tap / reply / set / save / upload / navigate
# 这些写操作一个都不进来——参数一样也可能是另一次真动作（发两次一样的短信、点两下同一个按钮都不是重复查询）。
# 还有一类不进来：**动态进度**（上传 / 保存 / 转写走到哪一步了）。它读的也是「一屏状态」，但那一屏每次都可能已经变了，
# 缓存命中就是拿第一次那一格快照当这一会话的答案，见下面 DYNAMIC_PROGRESS 那段说明。
QUERY_ACTIONS: dict[str, frozenset[str]] = {
    "phone.sms": frozenset({"search", "get_attachment"}),
    "phone.call_log": frozenset({"search"}),
    "phone.photos": frozenset({"search", "meta_summary"}),  # upload_status / save_status 是动态进度，不进来（CORE-076）
    # phone.audio 整条不在表里：它只有一个 list，而 list 每条都带「转到第几段、共多少字」，本身就是动态进度
    "phone.location": frozenset({"get", "geofence_list"}),
    "phone.alarm": frozenset({"list"}),
    "phone.notifications": frozenset({"list"}),
    "phone.health": frozenset({"read"}),
    "phone.use": frozenset({"run"}),
}
"""phone.use 只有 run 算查（而且只收只读派单，见 phone_use._repeat_key）：status 不在这里——R3：status 不派单、不改手机，
同一轮里由 phone_use._poll_cap 每次都计数；放进这张表就会被缓存命中绕过 _poll_cap，空转护栏当场失效。"""

DYNAMIC_PROGRESS = ("phone.audio:list", "phone.photos:upload_status", "phone.photos:save_status")
"""动态进度查询，一个都不进 QUERY_ACTIONS（CORE-076）：它们查的不是「手机里有什么」，是「后台那件做到哪一步了」。
同一会话里两次一样的调用本来就该看到两个不同的答案（上传在传、转写在排队、保存正在下载），缓存命中就把第一次那一格快照
钉成这一会话的永久答案：模型看到 running 就一直 running、看到 transcribed=false 就认定这段录音还没转，
而 HINT 还在叫他「这一条本会话已经查过…别重复查」——他要么停在旧事实上答用户，要么被这句推着不看就交差。
静态内容查询照旧留在表里（phone.photos 的 search / meta_summary 查的是相册里有什么，前后两次答案只会在手机真被改过时才变，
那时屏事实也变了、键跟着换），所以 phone.photos 只摘这两个动态 action、不整条删。

为什么不改成「短 TTL」：这一层只有一份账，_Entry 不带时间戳、也没有过期判据（ENDED_TTL 那份管的是「已收尾的派单」，另一件事）。
挂短 TTL 就要给整张表引第二种生命周期：几点算新、过期那一次交不交旧摘要、交的时候叫什么字段——都是新判据；
而进度类查询隔几秒照样在变，TTL 只是把「钉在旧快照上」推迟几秒。这三条的真身是「必须真跑」，不是「缓存得短一点」。
这份元组只给测试与排障认「哪几个是动态进度」，运行时的判据仍然只有上面那张表（不在表里 = 不缓存）。"""

DROP_ARGS = ("refresh", "wait_s")
"""不进键的参数：refresh 是绕过开关本身；wait_s 只是这次愿意等多久（等 30 秒和等 120 秒查的是同一件事）。"""

MAX_KEYS = 64
"""一个会话留多少条键（先来先出）。一例里几十次查询够用了，也不会跟着会话无限涨。"""

# ---------- 已收尾记录落盘（17 轮 P2） ----------
ENDED_TTL_HOURS = 24
"""已收尾记录（同 goal + 同屏 + 同签名 → 不重派）留多久：默认 24h，内存和库里同一个口径（两处过期的时间必须一样）。
过了就当没记过（放行）——「一天之内这一屏都没人动过」这个前提已经不成立，再拦就是拿旧事实挡新的一轮。"""

ENDED_TTL_ENV = "PAM_PHONE_ENDED_TTL_HOURS"
"""TTL 的环境变量覆盖（评测 / 测试用，与 budget 的 PAM_PHONE_TURN_BUDGET 同一个口径）。"""

ENDED_TTL_POLICY = "phone.ended_ttl_hours"
"""TTL 的家：policies/runs.toml 的 [phone] ended_ttl_hours（和 turn_budget / session_budget 并列）。"""

ENDED_MAX = MAX_KEYS
"""一个会话在库里最多留多少条已收尾记录（与内存的 MAX_KEYS 同一个数、同一个先来先出）。"""

ENDED_ROWS_MAX = 512
"""全库最多留多少条：这条账是按会话记的，会话一多不能跟着无限涨（超了按 at 先来先出，一次只删溢出的那几行）。"""

ENDED_TABLE = "phone_ended"
"""已收尾记录的表（属主是本模块；建表语句留在本文件、执行走 DB.ensure）。
新表不升库版本：旧 Familiar 打开这份库只是不认它（db.py 的「加法不升版本」口径）。"""

ENDED_DDL = (f"CREATE TABLE IF NOT EXISTS {ENDED_TABLE} ("
             "session_id TEXT NOT NULL, key TEXT NOT NULL, outcome TEXT NOT NULL,"
             " screen_h TEXT NOT NULL, sig_h TEXT NOT NULL, run_id TEXT NOT NULL, at REAL NOT NULL,"
             " PRIMARY KEY (session_id, key))",
             f"CREATE INDEX IF NOT EXISTS ix_{ENDED_TABLE}_at ON {ENDED_TABLE}(at)")
"""主键 (session_id, key) = 一个会话里一个语义键一行（和内存的 _ENDED[sid][key] 一一对应）；
屏号 / 屏签名只存 sha1（见 nav_state.digest：签名里带这一屏的控件名，那是屏幕原文）；at 给 TTL 和先来先出用。"""

BLIND_MAX = 1
"""Familiar 重启后「这一眼还没有屏事实」时，同一个键最多再拦几次：1 次。

重启后导航状态是空的，_ended_dup 拿不到「这一屏现在是什么样」，只能拿上一个进程落盘的最后一屏来比
（nav_state.base_of）。这一比能救回一趟白跑的派单（重启后立刻原样重派），但**证明不了**「世界没变」：
手机可能在 Familiar 不在的时候被手动点过。所以只拦一次——模型收到 no_rerun 之后仍要派，就让它真跑
（那时它会先看一眼现状，屏签名也就有了）。"""

STORE_ERRORS = sqlite3.Error, OSError, AttributeError, TypeError, KeyError, ValueError
"""落盘出错的全部形状：一律当「这次没有库」（放行 / 少记一条），去重坏一下最多多派一次，绝不带崩手机工具。"""

TEXT_MAX = 240
"""摘要里一段文字留多长：模型上下文里已经有完整结果，这里只要够认出「就是那一条」。"""

DEPTH_MAX = 3
ITEMS_MAX = 5
SIZE_MAX = 1600
"""一条摘要的 JSON 上限（字节）：超了先丢最大的那几个结构字段，留下的都是标量事实。"""

HEAVY = frozenset({"screen", "actionable_controls", "controls", "page", "vision", "progress", "screenshot", "frames", "raw", "debug"})
"""整屏 / 截图 / 控件表这类大块不进摘要：要的是「查到了什么」，不是把一屏再存一遍（6F 的 V2-A04 那几屏一屏就好几 KB）。"""

TRACE = ("cached", "repeat", "hint")
"""回给模型的那几个增量字段不往摘要里记（记了会一层套一层）。"""


@dataclass
class _Entry:
    n: int
    summary: dict


@dataclass
class _Ended:
    """上一次在同一个屏上派出去的那件、结局是什么（只记 infeasible）：同屏同目标再派就是原地重来。"""
    outcome: str
    screen: str
    signature: str
    run_id: str
    n: int = 1
    at: float = 0.0
    """记下它的时刻：和落盘那份同一个 TTL（过期当没记过）。0 = 没带时刻（不到期）。"""


_SESSIONS: dict[str, dict[str, _Entry]] = {}
_ENDED: dict[str, dict[str, _Ended]] = {}
"""session -> 语义键 -> 上一次的结局（8L V2-A01：同一个 goal 连派 3 次、每次 0 点击全 infeasible）。

只收 **infeasible**：那一种说的是「这一屏我没做下去」，而且手机连屏都没动（签名没变）——同屏同目标再派一次 run
就是拿同一份屏幕再问一遍同一个问题（A01 三次、M09 七个 run 零点击）。done 是「做完了，再看一眼」，
failed 可能是断线 / 无障碍被关（换一台 / 开一下就好），stopped 是用户喊停：这三种再派都是另一件事，不进这里。
在途的那一件不在这里（那是 "只抑制在途" 那条闸，见 phone_use._in_flight_dup）。
这一份是**内存态**，同一份内容还落盘在 store.db 的 phone_ended 里（见 note_end / ended）：Familiar 重启后内存清空，
库里的那一条接着用，同一个 goal 就不会被重新派一轮。"""

_BLIND: dict[tuple[str, str], int] = {}
"""(会话, 语义键) -> 重启之后「还没有屏事实」时已经拦过几次（上限 BLIND_MAX）：超了就放行，别把「世界真变了」挡回去。"""

_DB_HITS: dict[tuple[str, str], int] = {}
"""(会话, 语义键) -> 这条 record 从库里命中过几次（内存那份 _Ended.n 的镜像）：repeat 计数的连续性与内存那条一致。"""

_ENSURED: "weakref.WeakSet[Any]" = weakref.WeakSet()
"""已经给哪几个 DB 建过 phone_ended（每个库一份：App 换库 / 测试换 tmp 库都要重新建）。"""


def refresh_of(a: dict | None) -> bool:
    """这次调用是不是显式要求「重查一遍」：refresh=true（也认 JSON 里常见的 "true" / "1" 写法）。"""
    v = (a or {}).get("refresh")
    return v is True or (isinstance(v, str) and v.strip().lower() in ("true", "1", "yes"))


def is_query(tool: str, args: dict | None) -> bool:
    """这个工具 + 这个 action 算不算一次「查」。"""
    return str((args or {}).get("action") or "") in QUERY_ACTIONS.get(tool, ())


def norm(v: Any) -> Any:
    """参数归一：文字里的空白归一、超长截断；容器逐层归一（键序交给 json 的 sort_keys）。"""
    if isinstance(v, str):
        return " ".join(v.split())[:TEXT_MAX * 2]
    if isinstance(v, dict):
        return {str(k): norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    return v


def key_of(tool: str, args: dict | None, screen: str = "") -> str:
    """同一个查询的键：工具名 + 规范化参数 + 当前屏（空串 = 这个会话还没观察过屏幕）。"""
    body = {str(k): norm(v) for k, v in (args or {}).items() if k not in DROP_ARGS and v not in (None, "", [], {})}
    raw = json.dumps([tool, body, str(screen or "")], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def screen_of(session_id: str) -> str:
    """这个会话此刻停在手机哪一屏（没观察过就是空串）。只读查询自己不挪页面，所以屏幕进键是安全的一维。"""
    from . import session_state as nav_state

    return nav_state.current_screen(session_id)


async def once(session_id: str, tool: str, key_args: dict | None, run: Callable[[], Awaitable[Any]], *,
               screen: str = "", refresh: bool = False) -> Any:
    """同一会话里同一个查询键：第 1 次真跑并记摘要，第 2 次起直接回摘要 + cached / repeat / hint。
    refresh=True：这一键的缓存清掉、真跑、换成这次的摘要（页面可能变了的正当重查）。
    没有会话 id（单元调用 / 装配不全）时一律真跑：抑制是按会话算的，没有会话就没有「同一个会话」。"""
    sid = str(session_id or "")
    if not sid:
        return await run()
    key = key_of(tool, key_args, screen)
    if refresh:
        forget(sid, key)
        out = await run()
        _record(sid, key, out)
        return out
    hit = _hit(sid, key)
    if hit is not None:
        return hit
    out = await run()
    _record(sid, key, out)
    return out


def wrapped(tool: str, handler: Callable) -> Callable:
    """给只读查询工具套一层：同一个查询第 2 次起不真跑。写操作的 action 原样直通，一个字节都不碰。"""
    async def run(app, ctx, a):
        sid = str(getattr(ctx, "session_id", "") or "") if ctx is not None else ""
        if not sid or not is_query(tool, a):
            return await handler(app, ctx, a)
        return await once(sid, tool, a, lambda: handler(app, ctx, a), screen=screen_of(sid), refresh=refresh_of(a))

    run.__name__ = getattr(handler, "__name__", "handler")
    return run


def forget(session_id: str, key: str) -> None:
    """清掉这一键（refresh 时用：重查过之后，下一次同样的调用按新结果算）。"""
    mine = _SESSIONS.get(str(session_id or ""))
    if mine is None:
        return
    mine.pop(key, None)
    if not mine:
        _SESSIONS.pop(str(session_id or ""), None)


def note_end(session_id: str, key: str, *, outcome: str, screen: str = "", signature: str = "", run_id: str = "") -> None:  # default-ok: 不传屏号 / 签名 = 这一眼没有屏事实，宁可之后放行（宁宽不严的方向在这里是「多派一次」）
    """记下这一次派单的结局（只有 infeasible 会写进来，判据在 phone_use._note_ended 一处）。
    屏号 + 屏签名一起记：重派之前比一遍，这一屏一个字都没动才算「原地重来」，屏换了 / 刷新了都放行。

    内存 + 库两份一起写（库那份用来跨 Core 重启）：空会话 / 空键一律不写（phone_use._note_ended 对 rerun_key 为空
    的派单本来就直接返回，这里再兜一道——空键进库就是拿空键污染后面所有「认不出是同一件事」的派单）；
    屏号或签名读不到的也不写库（判不出「是不是同一屏」，落盘就成了永久拦单），内存那份照旧。"""
    sid = str(session_id or "")
    if not sid or not key:
        return
    mine = _ENDED.setdefault(sid, {})
    if key not in mine and len(mine) >= MAX_KEYS:
        mine.pop(next(iter(mine)))  # 先来先出
    mine[key] = _Ended(outcome=str(outcome or ""), screen=str(screen or ""), signature=str(signature or ""),
                       run_id=str(run_id or ""), at=time.time())
    _DB_HITS.pop((sid, str(key)), None)  # 新写一条：命中计数从头算
    _BLIND.pop((sid, str(key)), None)
    if str(screen or "") and str(signature or ""):
        _put_ended(sid, str(key), outcome=str(outcome or ""), screen=str(screen or ""), signature=str(signature or ""), run_id=str(run_id or ""))


def ended(session_id: str, key: str, *, screen: str = "", signature: str = "") -> dict | None:  # default-ok: 不传屏号 / 签名 = 这一眼没有屏事实，判不出「同一屏」就不拦
    """同一个语义键上一次是不是在同一屏、同一个屏签名上收成了 infeasible：是就回 {run_id, outcome, repeat}。
    屏号或签名对不上（换了页、这一屏刷新过）一律当没记过——那种情况的「再做一次」是另一件事，不是原地重来。

    先查内存（同一进程里最全），未命中再查库（Core 重启后只剩这一份）。回来的 dict 里多一个
    ``suppressed_by``（"memory" / "db"），给排障与报告区分是这一进程记的还是上个进程落盘的。"""
    sid, k = str(session_id or ""), str(key or "")
    if not sid or not k:
        return None
    e = _ENDED.get(sid, {}).get(k)
    if e is not None and _expired(e.at):
        _ENDED.get(sid, {}).pop(k, None)  # 过期当没记过（库里那行由下一次写库顺手删）
        e = None
    if e is not None and e.screen and e.screen == str(screen or "") and e.signature == str(signature or ""):
        e.n += 1
        return {"run_id": e.run_id, "outcome": e.outcome, "screen": e.screen, "repeat": e.n, "suppressed_by": "memory"}
    return _ended_from_db(sid, k, screen=str(screen or ""), signature=str(signature or ""))


def reset(session_id: str | None = None) -> None:  # default-ok: 不传 = 全部清（conftest / clear_world 就这么调），不是漏填会话
    """清掉：换评测用例 / clear_world、删会话、按停止。不传参数 = 全部清（和 phone_nav.reset() 同一个口径）。

    库里的 phone_ended 跟着同一个口径清：给会话 id 只清这个会话的行，不传 = 整表清。
    **Core 重启不走这里**（重启只丢内存，库留着）——那正是落盘这一层的用处：换一例不能继承上一例的「已收尾」，
    但一次重启不能把它丢了。"""
    if session_id is None:
        _SESSIONS.clear()
        _ENDED.clear()
        _BLIND.clear()
        _DB_HITS.clear()
    else:
        sid = str(session_id or "")
        _SESSIONS.pop(sid, None)
        _ENDED.pop(sid, None)
        for book in (_BLIND, _DB_HITS):
            for k in [x for x in book if x[0] == sid]:
                book.pop(k, None)
    _forget_ended(session_id)


def stats(session_id: str | None = None) -> dict[str, int]:  # default-ok: 不传 = 全部会话汇总（排障 / 测试用），不是默认算到某个会话名下
    """这个会话（或全部）记了几个键、一共被查了几次：只给测试与排障看。"""
    rows = [_SESSIONS] if session_id is None else [{k: v for k, v in _SESSIONS.get(str(session_id or ""), {}).items()}]
    keys = sum(len(r) for r in rows)
    return {"keys": keys, "calls": sum(e.n for r in rows for e in r.values())}


def ended_stats(session_id: str | None = None) -> dict[str, int]:  # default-ok: 不传 = 全部会话（排障 / 测试用）
    """已收尾那一份账的规模：内存里几条、库里几条、重启后凭库拦了几次。只给测试与排障看。"""
    if session_id is None:
        mem = sum(len(v) for v in _ENDED.values())
        db_rows = _count_ended(None)
    else:
        sid = str(session_id or "")
        mem = len(_ENDED.get(sid, {}))
        db_rows = _count_ended(sid)
    blind = sum(n for (s, _), n in _BLIND.items() if session_id is None or s == str(session_id or ""))
    return {"memory": mem, "db": db_rows, "blind": blind}


# ---------- 已收尾记录的落盘（TTL / 上限 / 读回 / 清理） ----------
def ttl_hours() -> float:
    """已收尾记录留多久（小时）：env PAM_PHONE_ENDED_TTL_HOURS > policies/runs.toml [phone] ended_ttl_hours > 24。
    每次现取（env 改了下一轮就生效，policy 文件热加载），和 budget.cap() 同一个口径；0 = 一律当过期（等于不落盘）。"""
    for raw in (os.environ.get(ENDED_TTL_ENV), _policy_ttl()):
        n = _as_float(raw)
        if n is not None:
            return max(0.0, n)
    return float(ENDED_TTL_HOURS)


def _policy_ttl() -> Any:
    """policies/runs.toml 的 phone.ended_ttl_hours（读不到就算了：配置表坏了不该让手机工具全挂）。"""
    try:
        from ..base import design

        return design.policy("runs").get(ENDED_TTL_POLICY)
    except (OSError, ImportError, KeyError, TypeError, ValueError, AttributeError):
        return None


def _as_float(v: Any) -> float | None:
    """写成数的才认（"24" / 24 / 24.5 都认；空串、写坏的字、True / False 都不认——那是没写 / 写错，不是 0）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _store() -> Any:
    """落盘用的库：和屏事实共用一个取库入口（nav_state.store()），并保证 phone_ended 这张表在。
    没有库（单测 / 装配不全 / 库关了）就是 None，所有调用方都按「这次没落盘」处理。"""
    from . import session_state as nav_state

    db = nav_state.store()
    if db is None:
        return None
    if db not in _ENSURED:
        try:
            db.ensure(ENDED_DDL)
        except STORE_ERRORS:
            log.warning("已收尾记录建表失败：这一份库不落盘（重启后照旧会多派一次）", exc_info=True)
            return None
        _ENSURED.add(db)
    return db


def _put_ended(sid: str, key: str, *, outcome: str, screen: str, signature: str, run_id: str) -> None:
    """写一条（同会话同键覆盖），顺手做三件清理：TTL 过期、这个会话超出 ENDED_MAX 的先来先出、全库超出 ENDED_ROWS_MAX 的。
    屏号 / 屏签名只存 sha1（nav_state.digest）：签名里带这一屏的控件名，库里不留屏幕原文。"""
    db = _store()
    if db is None:
        return
    now = time.time()
    cutoff = now - ttl_hours() * 3600.0
    try:
        with db.write() as c:
            c.execute(f"INSERT INTO {ENDED_TABLE}(session_id,key,outcome,screen_h,sig_h,run_id,at) VALUES(?,?,?,?,?,?,?) "
                      "ON CONFLICT(session_id,key) DO UPDATE SET outcome=excluded.outcome, screen_h=excluded.screen_h, "
                      "sig_h=excluded.sig_h, run_id=excluded.run_id, at=excluded.at",
                      (sid, key, outcome, _hash(screen), _hash(signature), run_id, now))
            c.execute(f"DELETE FROM {ENDED_TABLE} WHERE at < ?", (cutoff,))
            c.execute(f"DELETE FROM {ENDED_TABLE} WHERE session_id=? AND key NOT IN "
                      f"(SELECT key FROM {ENDED_TABLE} WHERE session_id=? ORDER BY at DESC LIMIT ?)", (sid, sid, ENDED_MAX))
            c.execute(f"DELETE FROM {ENDED_TABLE} WHERE rowid IN "
                      f"(SELECT rowid FROM {ENDED_TABLE} ORDER BY at DESC LIMIT -1 OFFSET ?)", (ENDED_ROWS_MAX,))
    except STORE_ERRORS:
        log.warning("已收尾记录落盘失败（这一条只在内存里，重启后不认）", exc_info=True)


def _ended_from_db(sid: str, key: str, *, screen: str, signature: str) -> dict | None:
    """内存没命中时查库：同一个语义键、同一个屏号 + 屏签名、还没过期才算「原地重来」。

    「这一眼有没有屏事实」两种都认：
      * 有（这一进程观察过这一屏）：拿现在的屏号 + 签名比，和内存那条同一个口径；
      * 没有（Core 刚重启、导航状态还是空的）：拿上一个进程落盘的最后一屏（nav_state.base_of）比，
        并且同一个键在一个进程里最多只拦 BLIND_MAX 次——重启能证明「库里的记录还在」，证明不了「手机没被人动过」。
    任何一步对不上、或者库里读不到，都回 None（放行）：这里的错法只能是「多派一次」。"""
    scr, sig = str(screen or ""), str(signature or "")
    if scr and sig:
        root = (_hash(scr), _hash(sig), True)
    else:
        from . import session_state as nav_state

        base = nav_state.base_of(sid)
        if base is None:
            return None  # 这一眼没有屏事实、上个进程也没落过：判不出「同一屏」，不拦
        root = (base[0], base[1], False)
    db = _store()
    if db is None:
        return None
    try:
        row = db.one(f"SELECT outcome, screen_h, sig_h, run_id, at FROM {ENDED_TABLE} WHERE session_id=? AND key=?", (sid, key))
    except STORE_ERRORS:
        return None
    if row is None or str(row["screen_h"]) != root[0] or str(row["sig_h"]) != root[1]:
        return None
    if _expired(float(row["at"])):
        return None  # 过期的当场当没有（写库时也会顺手删，这里再判一次）
    if not root[2]:
        blind = _BLIND.get((sid, key), 0)
        if blind >= BLIND_MAX:
            return None  # 这个进程已经凭旧记录拦过一次：再不派就是拿旧事实挡新的一轮，放行
        _BLIND[(sid, key)] = blind + 1
    n = _DB_HITS.get((sid, key), 1) + 1
    _DB_HITS[(sid, key)] = n
    log.info("已收尾去重（%s）：会话 %s 的同一个目标上一次收成 %s，这一屏没变，没有重派（run_id=%s）",
             "库里" if not root[2] else "库+当前屏", sid, row["outcome"], row["run_id"])
    return {"run_id": str(row["run_id"]), "outcome": str(row["outcome"]), "screen": scr, "repeat": n,
            "suppressed_by": "db", "restored": not root[2]}


def _forget_ended(session_id: str | None) -> None:  # default-ok: 不传 = 整表清（和 reset() 同一个口径）
    """清库里的已收尾记录（reset 时调）：给会话 id 只清这个会话，不传 = 整表。"""
    db = _store()
    if db is None:
        return
    try:
        with db.write() as c:
            if session_id is None:
                c.execute(f"DELETE FROM {ENDED_TABLE}")
            else:
                c.execute(f"DELETE FROM {ENDED_TABLE} WHERE session_id=?", (str(session_id),))
    except STORE_ERRORS:
        log.warning("已收尾记录清理失败（不影响这一轮派单）", exc_info=True)


def _count_ended(session_id: str | None) -> int:
    """库里这个会话（或全部）有几条已收尾记录：只给测试与排障看。"""
    db = _store()
    if db is None:
        return 0
    try:
        row = (db.one(f"SELECT COUNT(*) AS n FROM {ENDED_TABLE}") if session_id is None
               else db.one(f"SELECT COUNT(*) AS n FROM {ENDED_TABLE} WHERE session_id=?", (str(session_id),)))
    except STORE_ERRORS:
        return 0
    return int((row or {}).get("n") or 0)


def _expired(at: float) -> bool:
    """这一条是不是过了 TTL（同一份口径管内存和库里两处：记忆和落盘过期的时间必须一样）。"""
    return bool(at) and time.time() - float(at) > ttl_hours() * 3600.0


def _hash(v: Any) -> str:
    """落盘前的摘要（和屏事实那边同一个函数：两边算出来的哈希必须是一回事）。

    名字不叫 _digest：本模块那份 _digest 是给模型看的摘要（截断、丢大块），两回事，重名会把摘要那条路改坏。"""
    from . import session_state as nav_state

    return nav_state.digest(v)


# ---------- 内部 ----------
def _hit(sid: str, key: str) -> dict | None:
    e = _SESSIONS.get(sid, {}).get(key)
    if e is None:
        return None
    e.n += 1
    return {**e.summary, "cached": True, "repeat": e.n, "hint": HINT.format(n=e.n)}


def _record(sid: str, key: str, out: Any) -> None:
    if not cacheable(out):
        return
    mine = _SESSIONS.setdefault(sid, {})
    if key not in mine and len(mine) >= MAX_KEYS:
        mine.pop(next(iter(mine)))  # 先来先出
    mine[key] = _Entry(n=1, summary=_summary(out))


def cacheable(out: Any) -> bool:
    """只缓存拿到的结果：失败 / 报错的不缓存（断线、权限这类可能过一会儿就好了，钉住等于把它变成永久错误）。"""
    return isinstance(out, dict) and bool(out) and "error" not in out


def _summary(out: dict) -> dict:
    """结果 → 摘要：标量 + 浅层结构，长文本截断，整屏 / 控件表丢掉；超过 SIZE_MAX 再把最大的结构字段去掉。"""
    d = _digest({k: v for k, v in out.items() if k not in TRACE and k not in HEAVY})
    while len(d) > 1 and _size(d) > SIZE_MAX:
        big = max(d, key=lambda k: _size({k: d[k]}))
        if not isinstance(d[big], (dict, list)):
            break  # 剩下的全是标量：再删就是把事实删掉，留着
        d.pop(big)
    return d


def _digest(v: Any, depth: int = 0) -> Any:
    if depth >= DEPTH_MAX:
        return "…" if isinstance(v, (dict, list)) else _scalar(v)
    if isinstance(v, dict):
        return {str(k): _digest(x, depth + 1) for k, x in v.items() if k not in HEAVY}
    if isinstance(v, (list, tuple)):
        return [_digest(x, depth + 1) for x in list(v)[:ITEMS_MAX]]
    return _scalar(v)


def _scalar(v: Any) -> Any:
    if isinstance(v, str):
        return v if len(v) <= TEXT_MAX else v[:TEXT_MAX] + "…"
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    return str(v)[:TEXT_MAX]


def _size(v: Any) -> int:
    return len(json.dumps(v, ensure_ascii=False, default=str))
