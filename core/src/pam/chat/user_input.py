# 统一收话口（docs/design/user-input-gate.md，proto/CONTRACT.md「用户输入来源」）。
# 用户本人发起的任何输入——打字、点卡片 / 选项 / 按钮、命令行——先变成一条带结构化来源的用户消息，再进同一条路：
#   校验 → 打码 → 盖来源章 → 去重 → 路由（混合模式）→ 手机任务分拣 / 忙时排队 → 入库 → 开轮（主模型带着上下文调工具）。
# 谁来「理解」这句话（是不是确认、是不是拒绝）不在这里：这里只收、只标来源、只排队，理解交给主模型。
#
# 来源字段（存在消息 meta.input，不动 meta.origin——它记的是这一轮走哪条通道 chat / idea / feed…，八处读它做历史查询与分档）：
#   {"origin": "user" | "outside", "via": "typed|click|cli|browser_steer", "ref": {…可选，点的是哪张卡 / 哪个选项 / 哪个点子}}
#   via=browser_steer：用户在浏览器窗口上对那件任务说的话（ref.browser_task = 窗口 id）。
#   origin=user：用户本人发起；outside：别人 / 外部内容——永远不算 user_driven，只当外来内容。
#   tainted: true（可选）：正文带了外部来源的文字（引用数据）——气泡是用户亲手点的，但模型看到的材料不是他写的，
#   这样的输入不算 user_driven（不放行改设置 / 删除 / 授权类工具）。
#   tool_api.user_driven 只读这一个字段。
#
# 引用直接放进正文，来源的 tainted 按正文中的外部内容标记计算。
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from ..guard import credentials
from ..base.input_source import USER
from ..base.rpc_base import RpcError

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.user_input")

OUTSIDE = "outside"
TYPED, CLICK, CLI, BROWSER_STEER = "typed", "click", "cli", "browser_steer"
VIAS = (TYPED, CLICK, CLI, BROWSER_STEER)
ORIGINS = (USER, OUTSIDE)
META_KEY = "input"  # 消息 meta 里放来源的键
REF_MAX = 8  # ref 最多几个字段：它是「点了什么」的定位信息，不是载荷
# 一条用户消息的正文上限（字）。0.3.8 冒烟 C4：20 万字被照收，入库 / 索引把事件循环卡住近 1 秒，模型的回复也不对。
# 取值：Android 把单次粘贴 / 分享超过 15000 字的文字转成 txt 附件（ui/LongText.kt ATTACH_FROM），这里留 4 倍给手打加多次粘贴；
# 更长的内容走文件上传。
CHAT_TEXT_MAX = 60_000


def check_chat_text(text: str) -> None:
    """chat.stream 正文超过 CHAT_TEXT_MAX 字 -> text_too_long（message 直接给用户看）。"""
    if len(text) > CHAT_TEXT_MAX:
        raise RpcError("text_too_long", f"这条消息太长了（{len(text)} 字，最多 {CHAT_TEXT_MAX} 字），请把内容存成文件，用附件发送")


def untrusted(label: str, text: str, lang: str = "zh") -> str:
    """外部来源的文字包成不可信数据（沿用 safety.wrap_external 的外部内容标记，里面伪造的标记先被清掉）。"""
    from ..guard import safety

    return safety.wrap_external(str(text or ""), label, lang)


def source(via: str, ref: dict | None = None, origin: str = USER, tainted: bool = False) -> dict:
    """一条输入的来源：{origin, via, ref?}。via / origin 不在表里是调用方写错了，直接 ValueError。"""
    if via not in VIAS:
        raise ValueError(f"via 取 {'/'.join(VIAS)}：{via!r}")
    if origin not in ORIGINS:
        raise ValueError(f"origin 取 {'/'.join(ORIGINS)}：{origin!r}")
    if ref is not None and (not isinstance(ref, dict) or len(ref) > REF_MAX):
        raise ValueError(f"ref 必须是不超过 {REF_MAX} 个字段的对象")
    return {"origin": origin, "via": via, **({"ref": dict(ref)} if ref else {}), **({"tainted": True} if tainted else {})}


def stamp(meta: dict | None, via: str, ref: dict | None = None, *, origin: str = USER, text: str = "") -> dict:
    """正文是唯一内容，meta 只记来源与定位。"""
    from ..guard.safety import has_external

    return {**(meta or {}), META_KEY: source(via, ref, origin, tainted=has_external(text))}


def of(meta: Any) -> dict | None:
    """读一条消息 meta 里的来源；没有（旧消息、系统消息）为 None。meta 可以是 dict，也可以是库里取出的 JSON 字符串。"""
    if isinstance(meta, str):
        import json

        try:
            meta = json.loads(meta or "{}")
        except ValueError:
            return None
    src = meta.get(META_KEY) if isinstance(meta, dict) else None
    return src if isinstance(src, dict) and src.get("origin") in ORIGINS and src.get("via") in VIAS else None


def default_source(origin: str, hidden: bool) -> dict | None:
    """没经过统一入口、直接 run_turn 的用户回合：chat 通道补成打字来源。隐藏输入（交回、投递、续跑）不是用户的话，没有来源。"""
    if hidden or origin != "chat":
        return None
    return source(TYPED)


def is_slash(text: str) -> bool:
    """首词在斜杠命令名单里才算命令（不在名单的 /xxx、/路径 都是普通消息）。"""
    from ..base.turn_context import SLASH

    t = text.strip()
    return t.startswith("/") and t.split()[0].lower() in SLASH


def scrub(text: str) -> tuple[str, list[str]]:
    """第 2 步：密码 / 验证码打码。旁聊标题、转给云端、入库之前就要换掉的入口先调它（再进 prepare 是幂等的）。"""
    return credentials.redact(text)


@dataclass
class Prepared:
    text: str
    meta: dict
    masked: list[str]


def prepare(text: str, *, via: str, ref: dict | None = None, origin: str = USER,
            meta: dict | None = None, has_attachments: bool = False) -> Prepared:
    """预处理（纯函数，不碰库）：校验长度和非空 → 打码 → 盖来源章。顺序固定，见 docs/design/user-input-gate.md §3。"""
    source(via, ref, origin)  # 先验 via / origin / ref，写错的调用方立刻知道
    check_chat_text(text)
    text, masked = scrub(text)
    if not text.strip() and not has_attachments:
        raise RpcError("bad_request", "缺少参数：text")
    meta = {k: v for k, v in (meta or {}).items() if k != META_KEY}  # 来源由入口重算
    if masked:
        meta["credential_masked"] = list(dict.fromkeys([*(meta.get("credential_masked") or []), *masked]))
    return Prepared(text, stamp(meta, via, ref, origin=origin, text=text), masked)


async def route_hybrid(app: "App", params: dict, sid: str, conn: Any, rpc: Any) -> dict | None:
    """第 5 步：混合模式。会话归云端 / 另一台时把这一条转过去，返回对方的回执；归本机返回 None 照常往下。
    只有 chat.stream 过这一步：它在斜杠命令、引用检查之前——转走的那条这些都不在本机做。"""
    from ..hybrid.remote import RemoteError
    try:
        return await app.hybrid.handle_chat({**params, "session_id": sid, "side": False}, conn, rpc)
    except RemoteError as e:
        raise RpcError(e.code, str(e)) from e


def own_turn(meta: dict | None) -> bool:
    """需要独立记录执行结果的主动卡、点子、首屏直接动作必须单独开轮。"""
    m = meta or {}
    if m.get("proactive_item") or m.get("idea_anchor") or isinstance(m.get("direct_action"), dict):
        return True
    from . import first_screen

    return first_screen.direct_action_of(meta=None, run=m) is not None



BUSY_MODES = ("queue", "steer", "interrupt")  # 回复进行中再发话：排队（默认）/ 并进当前这一轮（界面上叫「插入」）/ 立即发送（停掉这一轮再发）


def _enqueue(app: "App", sid: str, text: str, meta: dict, quote: str | None, cmid: str | None, *, run: dict | None, title: str | None,
             extra: dict | None, spawn: Callable | None, busy_mode: str | None = None) -> tuple[dict, str]:
    """第 4、6、7、8 步：忙时排队 / 插入 → 入库（去重与校验在库里那一笔里）→ 开轮。返回 (回执, 模式)，模式 = dup / steered / preempt / queued / start。
    有在途手机 / 浏览器任务时发的话和平时一样：话是不是给任务的由主模型看在途任务清单（task_steer.py）决定。
    busy_mode：回复进行中再发话怎么处理（queue / steer / interrupt）；不给就取设置 reply.busy_send。会话没在忙时不起作用。
    块2（C2-02 / C2-03 / C2-04）：重发判定、正文与附件的上限、messages 与 hybrid_inputs 的落库全在 queue.intake 的同一个写事务里，
    这里不再先查一遍再入队（中间隔着 await 的窗口会放进第二条）；首次回执里会变的那几项（delivery / queued / steer）随行落库，重发原样回它。"""
    from .sessions import on_user_message

    if busy_mode is not None and busy_mode not in BUSY_MODES:
        raise RpcError("bad_request", "mode 只能是 queue / steer / interrupt")
    ag = app.agent
    spawn = spawn or app.hybrid.background
    base = {"session_id": sid, "reply_to_message_id": None, **({"title": title} if title is not None else {}), **(extra or {})}
    delivering = ag.delivering(sid)
    draining = ag.queue.draining()
    limit = max(1, int(ag.turns.limit(sid)))
    active = ag.turns.active_count(sid)
    waiting = ag.queue.startable_count(sid) if not delivering else 0
    # 额度没满却还有排着的（上一拍没来得及开 / 刚释放）：先按额度补满队列，再判这条是直接入槽还是排队。
    if not draining and active < limit and waiting:
        ag.queue.open(sid)
        active = ag.turns.active_count(sid)
        waiting = ag.queue.startable_count(sid)
    full = draining or (active + waiting) >= limit
    delivery, steer_ack = ("queue" if full else "start"), None
    preempt_target = None
    admission = "queue" if full else "start"
    spoke = False
    # 普通排队（queue/start/interrupt）绝不带 steer 目标；只有这下面确认是可见用户回合的 steer 分支才写 steer/steer_turn。
    run = {k: v for k, v in (run or {}).items() if k not in ("steer", "steer_turn", "priority", "admit")}
    from . import first_screen

    direct_action = first_screen.direct_action_of(run, meta)
    # M65：等审批的回合要收到用户的答复，即使仍有空槽也不能另开一轮。
    pending = (app.sentinel.pending_for(sid) if active and not draining and not delivering
               and busy_mode != "interrupt" and not direct_action and not own_turn(meta) else [])
    if direct_action and (full or delivering):
        delivery = "queue"  # 专用触发独立开轮，不能作为补充输入并入正在执行的任务。
    elif delivering and not draining:
        # 回复进行中发话：撤下主动投递回合再开用户这一轮（照旧；投递槽位先被撤下）。
        delivery, admission = "start", "start"
    elif full or pending:
        pick = busy_mode or ag.queue.busy_send_pref()
        input_via = ((meta.get("input") or {}).get("via"))
        approval_click = bool((((meta.get("input") or {}).get("ref")) or {}).get("approval_id"))  # 点审批卡：审批决定已经落库
        if pending:
            pick = "steer"
        if pick == "steer" and (direct_action or own_turn(meta)) and not approval_click:  # 主动卡、点子、直接动作需要单独记录结果：照排队
            pick = "queue"
            steer_ack = {"state": "rejected"} if busy_mode == "steer" else None
        # 点卡（选项卡 / 手机任务卡）和有待批卡时的来人消息仍并入当前可见回合（M65 / 手机卡回调依赖这一步）；普通打字 Steer 走下面的新并发语义。
        steer_merge = pick == "steer" and not draining and (pending or (input_via == "click" and not own_turn(meta) and not direct_action))
        if pick in ("steer", "interrupt") and not draining:
            if steer_merge:
                turn_id = ag.queue.steer_target(sid, pending=pending) if pending else ag.queue.steer_target(sid)
                if turn_id:
                    run = {**(run or {}), "steer": True, "steer_turn": turn_id}
                    delivery, steer_ack = "steer", {"target": {"kind": "turn", "id": turn_id}, "state": "queued"}
                    spoke = True
                elif full:
                    delivery = "queue"
                    admission = "queue"
                    steer_ack = {"state": "rejected"} if pick == "steer" else None
            else:
                # Steer / 立即发送新语义：并发已满时置为高优先级待入槽队列，并定向 cancel 最后一个可抢占的活动用户 turn handle。
                # 这里不清槽、不开新轮；等被 cancel 的 handle 真正收尾释放槽位后，队列 open 优先启动这条插入请求。
                run = {**(run or {}), "priority": "high", "admit": pick}
                delivery = "queue"
                preempt_target = ag.turns.last_preemptible_handle(sid)
                admission = "preempt" if preempt_target is not None else "queued"
                spoke = pick == "steer"
                if pick == "steer":
                    steer_ack = ({"target": {"kind": "turn", "id": preempt_target.turn_id}, "state": "queued"}
                                 if preempt_target is not None else {"state": "rejected"})
        else:
            delivery = "queue"
            admission = "queue"
    # queued 只有一个含义：这句话排在排队列表里、等槽位才处理（delivery == "queue"）。
    queued = delivery == "queue"
    # 首次回执里会变的那几项（重发时原样回它，不重算瞬态）；标题不存：它由会话现查（旁聊标题是会话事实，不是这条消息的）
    anchor = {"delivery": delivery, "admission": admission, **({"queued": True} if queued else {}),
              **({"steer": steer_ack} if steer_ack else {}),
              **({"preempted": preempt_target.turn_id} if preempt_target is not None else {})}
    mid, snapshot, duplicate = ag.queue.intake(sid, text, meta, quote, cmid, run=run, queued=queued, ack=anchor)
    if duplicate:  # 同一个编号已经收过：一行没改，回首次的落库形状（另带 duplicate:true），不开新会话、不再开轮
        return {**base, "message_id": mid, **{k: v for k, v in (snapshot or anchor).items() if k != "title"}, "duplicate": True}, "dup"
    if delivery == "steer":
        mode = "steered"
    elif delivering and not queued:
        mode = "preempt"
    else:
        mode = "queued" if queued else "start"

    def dispatch() -> None:
        on_user_message(app, sid)
        if spoke or delivery == "steer":
            app.sentinel.user_spoke(sid)
        if preempt_target is not None:
            ag.queue.preempt_handle(preempt_target, how="follow_up")
        elif delivering and not queued:
            spawn(ag.queue.preempt_then_kick(sid))
        elif delivery == "start":
            ag.queue.open(sid)

    app.db.after_commit(dispatch)
    return {**base, "message_id": mid, **anchor}, mode  # RC-RPC-4：形状照 Muse ack，ack 时还没有助手消息


def dup_ack(app: "App", mid: str, sid: str) -> dict:
    """重发的回执：首次落库时记下的快照（delivery / queued / steer）+ 旁聊标题，另带 duplicate:true。
    不再按此刻的队列状态重算（C2-04：老代码会给一条早就处理完的消息回 delivery=start、queued 丢掉）。"""
    ag = app.agent
    s = ag.app.session_store.session(sid)
    snap = ag.queue.ack_snapshot(mid)
    return {"message_id": mid, "session_id": sid, "reply_to_message_id": None, **snap, "duplicate": True,
            **({"title": s.get("title") or ""} if s["kind"] == "side" and "title" not in snap else {})}


def take(app: "App", sid: str, text: str, *, via: str, ref: dict | None = None, origin: str = USER,
         meta: dict | None = None, quote: str | None = None, cmid: str | None = None, run: dict | None = None, title: str | None = None,
         extra: dict | None = None, has_attachments: bool = False, spawn: Callable | None = None, busy_mode: str | None = None,
         llm_kind: str | None = None) -> dict:
    """用户的一句话（打字 / 点按钮 / 语音 / 命令行 / 渠道）唯一的收法：先入库排队、立刻回执，再开轮——docs/design/chat-queue.md。
    - text：用户和模型读取同一份正文，外部材料用 untrusted() 包好后拼入；
    - via / ref：怎么来的、点的是什么，记在 meta.input（来源字段，origin 默认 user）；
    - cmid：端上带的编号，已收过就原样回执（重发不重复）；
    - llm_kind：这一轮的 LLM 类别（点主动卡的「好，去办」用 proactive.exit_turn）；不给按来源落类别；
    - busy_mode：回复进行中再发话怎么处理（queue / steer / interrupt，不给取设置 reply.busy_send，M39）；
    - 其余同 Rpc._take：主动投递回合在跑先撤下；还有一轮在跑进排队列表；准备重启照收不开轮；闲着马上开一轮。
    返回回执 {session_id, message_id, delivery, queued?, steer?, …extra}。校验不过抛 RpcError。"""
    p = prepare(text, via=via, ref=ref, origin=origin, meta=meta, has_attachments=has_attachments)
    if llm_kind:  # 这一轮在 LLM 任务配置里是哪一种事：和 origin 一样记进排队行，轮到时由 turn_queue.run_input 带给 run_turn
        run = {**(run or {}), "llm_kind": llm_kind}
    ack, _ = _enqueue(app, sid, p.text, p.meta, quote, cmid, run=run, title=title, extra=extra, spawn=spawn, busy_mode=busy_mode)
    return ack


async def run(app: "App", sid: str, text: str, *, via: str, ref: dict | None = None, origin: str = USER,
              meta: dict | None = None, quote: str | None = None, cmid: str | None = None, run: dict | None = None,
              spawn: Callable | None = None, busy_mode: str | None = None, llm_kind: str | None = None) -> dict:
    """与 take 共用收话入口（同一套去重、排队、插入、开轮），再按消息编号等属于它的回合结果：语音、命令行、点子 / 动态页这类要拿到回复的入口用。
    run：记进排队行 run 列、轮到时原样交给 run_turn 的开轮参数（origin 通道、idea_id、goal_id…），必须可序列化。
    排着的、并进正在跑的那一轮的，都等到属于这条消息的结果才返回。斜杠命令（名单内）不入库，直接执行。"""
    if is_slash(text):
        return await app.agent.run_turn(text, session_id=sid, **(run or {}))
    ack = take(app, sid, text, via=via, ref=ref, origin=origin, meta=meta, quote=quote, cmid=cmid, run=run,
               spawn=spawn, busy_mode=busy_mode, llm_kind=llm_kind)
    return {**await app.agent.queue.result_of(ack["message_id"]), "message_id": ack["message_id"]}


def record(app: "App", sid: str, text: str, *, via: str, ref: dict | None = None, origin: str = USER, meta: dict | None = None,
           message_id: str | None = None) -> tuple[str, str]:
    """只入库、不开轮的收法（群聊：这条用户消息在群会话里存着，由群路由转给各 Bot 的工作会话再开轮）：同样校验 → 打码 → 盖来源章。
    返回 (message_id, 打码后的正文)。"""
    from ..store.events import DELTA_MESSAGE_START, SESSIONS_UPDATED

    p = prepare(text, via=via, ref=ref, origin=origin, meta=meta)
    mid = app.session_store.add_message(sid, "user", p.text, meta={"origin": "chat", **p.meta}, message_id=message_id)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "user", "text": p.text, "origin": "chat"})
    app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})
    return mid, p.text


__all__ = ["source", "stamp", "of", "default_source", "is_slash", "scrub", "prepare", "route_hybrid", "take", "run", "record", "dup_ack",
           "VIAS", "ORIGINS", "OUTSIDE", "TYPED", "CLICK", "CLI", "BROWSER_STEER", "META_KEY",
           "untrusted"]
