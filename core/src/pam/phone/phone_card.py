# 聊天里的手机任务卡（docs/design/phone-card.md；卡面照 Mika capsule/CapsuleCardContent.kt 的任务卡，出处 third_party/mika/phone-card.md）：
# 一件手机任务在聊天里只一张卡——标题是这件事、副标题是状态 + 用时，左边后台屏最新一帧，右边每步一句人话，按状态放问题 / 审批 / 要你做的事 / 排队，
# 结束收成一行、能展开看全部步骤。这里只出卡片的数据，任务本身（Run）不加字段：每步那句话、标题、谁在看、最新一帧记在本模块的表里。
#   view(app, run)：卡片此刻的样子。状态一变（走了一步、要你选 / 批 / 做、排上了、结束了）push() 随 delta.tool_progress 的 phone 字段推给
#     发起这次 phone.use 的工具卡（只推在线端）；工具结束时 final() 的结果进 tool 消息 meta（同联网步骤的 web 字段），chat.history 带出。
#   每步那句话：操作器每步回的 thought（「看到了什么、下一步为什么这样做」；llm.proxy 经 saw()、截图模式 phone.vision.step 经 note() 记下），
#     去掉元素编号和坐标；没有 thought 就用动作的说法（phone_use.act_text）。
#   小画面：端上卡片在屏上时每 WATCH_S 秒内调一次 phone.tasks.watch；有人看时 phone.task.progress 回 frame=true，手机隔一会儿经 phone.task.frame
#     传一帧后台屏（和上一帧一样不传，同 Mika CapsulePreview.previewFrames），没人看了回 watch=false 手机就停。帧只在内存、只给 phone.tasks.frame。
#   结束时卡片落数据目录 phone-runs/<run_id>/card.json（留作排查：这件任务在哪块屏上做、结束时有没有挪回主屏）。
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import TYPE_CHECKING, Any

from ..base import jsonx
from ..base import locale as i18n
from ..store.events import DELTA_TOOL_PROGRESS

if TYPE_CHECKING:
    from ..app import App
    from .phone_use import Run

log = logging.getLogger("pam.phone_card")

WATCH_S = 20           # 端上每 WATCH_S / 2 秒续一次；过了 WATCH_S 没续就当没人看
FRAME_MAX_B64 = 400_000
STEP_MAX = 80
TITLE_MAX = 18

_SAID: dict[str, str] = {}                              # run_id -> 这一步还没配上进展的 thought
_TITLE: dict[str, str] = {}                             # run_id -> 模型给的短名
_WATCH: dict[str, float] = {}                           # run_id -> 看到几时
_FRAME: dict[str, tuple[str, int, int, int]] = {}       # run_id -> (jpeg_b64, w, h, ts_ms)
_ENDED: dict[str, int] = {}                             # run_id -> 结束时刻 ms
_SCREEN: dict[str, str] = {}                            # run_id -> 手机在哪块屏上做：display（后台屏）/ foreground（用户的屏幕前台）
_STEERED: dict[str, list[dict]] = {}                    # run_id -> 聊天里直接送进这件任务的话 [{id, text, as: steer/stop, state, after, ts_ms}]（id = 来源消息 id 或稳定条目 id）

# 只给模型看的东西：元素编号 @e12、坐标 (120,340)、「元素 12」
_REFS = re.compile(r"\s*(?:@e?\d+|\(\s*\d+\s*,\s*\d+\s*\)(?:\s*→\s*\(\s*\d+\s*,\s*\d+\s*\))?|[（(]?(?:元素|节点|ref)\s*#?\d+[)）]?)", re.I)
_THOUGHT = re.compile(r'"thought"\s*:\s*"((?:[^"\\]|\\.)*)"')


def plain(text: str) -> str:
    """一句给用户看的话：去掉编号、坐标和多余空白，最多 STEP_MAX 字。"""
    t = re.sub(r"\s+", " ", _REFS.sub("", str(text or ""))).strip(" ，,；;:：")
    return t[:STEP_MAX] + ("…" if len(t) > STEP_MAX else "")


def saw(run: "Run | None", reply: str) -> None:
    """llm.proxy：操作器这一步的模型回复（JSON 动作）里的 thought，等手机报这一步进展时配上。"""
    m = _THOUGHT.search(reply or "")
    if m is None:
        return
    try:
        note(run, json.loads(f'"{m.group(1)}"'))
    except ValueError:
        pass


def note(run: "Run | None", thought: str) -> None:
    """截图模式 phone.vision.step 解析出的 thought。"""
    if run is not None and (t := plain(thought)):
        _SAID[run.run_id] = t


def on_step(app: "App", run: "Run", step: int, text: str, where: str | None, lang: str) -> str:
    """手机报了一步：这一步在卡上的那句话（thought 优先，没有用动作的说法）。"""
    from .phone_use import act_text

    return _SAID.pop(run.run_id, "") or plain(act_text(text, lang))


def named(run: "Run", title: Any) -> None:
    if isinstance(title, str) and title.strip():
        _TITLE[run.run_id] = title.strip()[:40]


def title_of(run: "Run") -> str:
    """卡片标题「美团 · 复购桶装水」：模型给了 title 用它；没给从 goal 里取一小段（去掉开头的「打开 X」「在 X 里」）。"""
    app = (run.app or next((p.get("app") for p in reversed(run.progress) if p.get("app")), None) or "").strip()
    t = _TITLE.get(run.run_id, "")
    if not t:
        g = re.sub(r"^(?:请|帮我|帮忙)?\s*(?:打开|进入|在)\s*[「“\"]?[^，,。\s→>」”\"]{1,12}[」”\"]?\s*(?:里|上|App|app)?\s*[，,→>]?\s*", "", run.goal.strip())
        t = re.split(r"[，,。；;\n→>]", g, maxsplit=1)[0].strip() or run.goal.strip()
    t = t[:TITLE_MAX] + ("…" if len(t) > TITLE_MAX else "")
    return f"{app[:12]} · {t}" if app and not t.startswith(app) else t


def steer(run: "Run", text: str, how: str, state: str = "queued", *, source_message_id: str | None = None) -> str:  # default-ok: None = 任务卡插话没有来源用户消息时生成条目 id
    """聊天里的一句话转给了这件任务（how = steer 补充 / 改要求，stop 喊停；state 同 chat.steer.updated 的状态词），卡上在当时那一步后面记一行；
    这一行写什么字由端上按 state 显示，Core 不写死（M46）。按来源消息 id（没有就生成稳定条目 id）索引，不再按正文匹配。返回条目 id。"""
    entry_id = str(source_message_id) if source_message_id else f"steer_{uuid.uuid4().hex[:8]}"
    _STEERED.setdefault(run.run_id, []).append({"id": entry_id, "text": str(text or "").strip()[:200], "as": how, "state": state,
                                                "after": len(run.progress), "ts_ms": int(time.time() * 1000)})
    return entry_id


def steer_state(run_id: str, entry_id: str, state: str) -> bool:
    """这条来源消息对应的那一行状态变了（任务取走了 / 被停作废）：按 id 改卡上对应那一行。找到返回 True。"""
    key = str(entry_id or "")
    if not key:
        return False
    for s in _STEERED.get(run_id, []):
        if s.get("id") == key and s["state"] != state:
            s["state"] = state
            return True
    return False


def steer_settle(run_id: str, state: str) -> bool:
    """这件任务上还排着（queued）的话统一改成这个状态（被停作废 / 收尾后留给下一件）。有改动返回 True。"""
    hit = False
    for s in _STEERED.get(run_id, []):
        if s["state"] == "queued":
            s["state"], hit = state, True
    return hit


def steered(run: "Run") -> list[dict]:
    return _STEERED.get(run.run_id, [])


def _steer_step(n: int, s: dict) -> dict:
    return {"n": n, "text": plain(s["text"]), "ts_ms": s["ts_ms"], "kind": "steer", "as": s["as"], "state": s["state"]}


def _steps(run: "Run", app: "App | None" = None) -> list[dict]:
    notes = steered(run)
    out: list[dict] = []
    for i, p in enumerate(run.progress):
        out += [_steer_step(i, s) for s in notes if s["after"] == i]
        text = plain(p.get("line") or p.get("text") or "")
        if text:
            out.append({"n": int(p.get("step") or 0), "text": text, "ts_ms": p.get("ts_ms")})
    out += [_steer_step(len(run.progress), s) for s in notes if s["after"] >= len(run.progress)]
    return out


def _options(app: "App", pid: str | None) -> list[str]:
    """那张选项卡上的按钮文字（排队的三按钮、交给你的好了 / 不做了），卡上画同样的按钮、点了走同一张卡。"""
    if not pid:
        return []
    try:
        opts = app.presentations.get(pid)["data"].get("options") or []
    except Exception:  # noqa: BLE001  卡片库里没有（测试替身、已清理）
        return []
    return [str(o.get("text") or "") for o in opts if isinstance(o, dict) and o.get("text")][:8]


def view(app: "App", run: "Run") -> dict:
    """卡片此刻的样子。state 取 working / choose / approve / hands_on / queued / done / not_done / stopping。"""
    from . import phone_use as pu

    v = pu._view(run, app)
    finished = run.state != "running"
    state = "stopping" if run.stopping and not finished else str(v.get("kind") or "working")
    if finished:  # 已结束的任务只有两种卡：做完了 / 没做成。needs_user 收尾（停在等你接手）不是还在等选，画成没做成 + 那句话（原先画成「等你选」且没按钮、停不掉）
        state = "done" if state == "done" else "not_done"
    out: dict[str, Any] = {"run_id": run.run_id, "title": title_of(run), "app": run.app, "state": state, "started_ms": int(run.started * 1000),
                           "steps": _steps(run, app)}
    if run.card:
        out["message_id"], out["tool_call_id"] = run.card
    if run.held and not finished:
        out["held"] = run.held  # 后台总暂停扣着：卡上写「已暂停后台」，恢复后接着做
    if finished:
        out["ended_ms"] = _ENDED.get(run.run_id) or int(time.time() * 1000)
    if (f := _FRAME.get(run.run_id)) is not None and not finished:
        out["frame_ts"], out["frame_w"], out["frame_h"] = f[3], f[1], f[2]
    elif not finished and (note := frame_note(run, app)):
        out["frame_note"] = note
    p = run.inbox.pending
    if state == "choose" and not (v.get("options") or p is not None and p.card):
        state = out["state"] = "hands_on"  # 没有可点的选项就不叫「等你选」：写成要你来 + 问题，用户在聊天里答（契约：等你选的卡必须带选项）
        v = {**v, "reason": v.get("question") or (p.question if p else "")}
    if state == "choose":
        out["question"] = str(v.get("question") or "")[:300]
        out["options"] = [str(o) for o in (v.get("options") or [])][:8]
        if p is not None and p.card:
            out["option_card"], out["card_options"] = p.card, _options(app, p.card)  # 卡上的按钮和选项卡同一份：问句卡不会只剩「停止」
    elif state == "hands_on":
        out["reason"] = str(v.get("reason") or v.get("question") or (p.question if p else "") or "")[:300]
        out["foreground"] = bool(v.get("foreground"))  # 手机确认挪到了主屏才为 true（phone_use._handover_where）
        out["locked"] = v.get("locked") is True
        if p is not None and p.card:
            out["option_card"], out["card_options"] = p.card, _options(app, p.card)
    elif state == "approve":
        w = v.get("waiting_approval") or {}
        out["approval_id"] = v.get("approval_id") or w.get("approval_id")
        out["label"] = w.get("label") or ""
    elif state == "queued":
        out["position"] = int(v.get("position") or 0)
        who = v.get("busy_with") or (v.get("ahead") or [None])[0]
        if isinstance(who, dict):
            out["ahead"] = {"session": who.get("session") or "", "goal": str(who.get("goal") or "")[:60], "doing": pu._doing(who)}
        if run.choice:
            out["option_card"], out["card_options"] = run.choice, _options(app, run.choice)
    elif state in ("done", "not_done"):
        res = run.result or run.parked or {}
        out["line"] = str(res.get("answer") or "")[:200] if state == "done" else plain(res.get("message") or "")
        out["outcome"] = res.get("outcome")
    out.update(where_fields(run, finished))
    return {**out, **display(out)}


# 卡的任务状态词：统一词表（plan/tasks/M44.md 第 4 节，jobs/registry.py）；业务阶段 state（working / choose / …）另留着，两者不混
TASK_STATE = {"working": "running", "stopping": "running", "choose": "awaiting_user", "approve": "awaiting_user", "hands_on": "awaiting_user",
              "queued": "queued", "done": "succeeded"}
OUTCOME_KINDS = ("stopped", "interrupted", "uncertain", "failed")


def display(card: dict, now_ms: int | None = None) -> dict:
    """端上画卡要的结构化值（只给枚举和数，不给句子）：
    task_state 统一状态词（暂停后台扣着的是 paused；没做成的按结局分 cancelled / failed）；ended 是否结束；elapsed_ms 用时（结束的到 ended_ms、进行中的到此刻）；
    shows_screen 要不要画小画面和步骤（进行中且不在排队）；outcome_kind 没做成的结局（stopped / interrupted / uncertain / failed，只有 not_done 才有）；
    steps_total 手机走过的步数（不含聊天里送进去的话）。"""
    state = str(card.get("state") or "working")
    ended = state in ("done", "not_done")
    kind = None
    if state == "not_done":
        o = str(card.get("outcome") or "")
        kind = o if o in OUTCOME_KINDS else "failed"
    if state == "not_done":
        task = "cancelled" if kind in ("stopped", "interrupted") else "failed"
    elif card.get("held") and not ended:
        task = "paused"
    else:
        task = TASK_STATE.get(state, "running")
    end = card.get("ended_ms") if ended else None
    t = int(end or now_ms or time.time() * 1000)
    return {"task_state": task, "ended": ended, "elapsed_ms": max(0, t - int(card.get("started_ms") or t)), "shows_screen": not ended and state != "queued",
            "outcome_kind": kind, "steps_total": sum(1 for x in card.get("steps") or [] if x.get("kind") != "steer")}


DISPLAY_NAMES = {"display": "background", "foreground": "main"}


def where_fields(run: "Run", finished: bool) -> dict[str, Any]:
    """这件任务实际在哪块屏上做、结束时那个 App 有没有被挪到用户的主屏（落进 card.json，查录屏 / 闪屏问题不用猜）：
    display: background（后台屏）/ main（用户的主屏）；returned_to_main: 结束时 App 被挪到了主屏（交给用户亲手做 / 用户明确要看）。
    进行中按手机报的 screen；结束后以手机结果里的 channel / returned_to_main 为准，旧版手机不报就没有这两个字段。"""
    res = (run.result or run.parked or {}) if finished else {}
    name = DISPLAY_NAMES.get(res.get("channel")) or DISPLAY_NAMES.get(_SCREEN.get(run.run_id, ""))
    out: dict[str, Any] = {"display": name} if name else {}
    if finished and isinstance(res.get("returned_to_main"), bool):
        out["returned_to_main"] = res["returned_to_main"]
    sp = res.get("screen_policy")  # 手机的选屏策略结果（virtual / main_consent / main_away / ask_consent / refuse + 原因码）：查「为什么落主屏」不用猜
    if finished and isinstance(sp, dict) and isinstance(sp.get("action"), str):
        out["screen_policy"] = {"action": sp["action"], "reason": str(sp.get("reason") or "")}
    return out


def push(app: "App", run: "Run") -> None:
    """卡片变了：推给发起这次 phone.use 的那张工具卡（只推在线端、不落库）。"""
    if run.card is None:
        return
    mid, cid = run.card
    last = run.progress[-1] if run.progress else None
    try:
        c = view(app, run)
    except Exception:  # 卡片出不来不影响任务
        log.exception("phone %s 卡片没算出来", run.run_id)
        return
    _emit_card(app, run.session_id, mid, cid, c, **({"doing": last["doing"], "step": last["step"]} if last and last.get("doing") else {}))


def final(app: "App", res: Any) -> dict | None:
    """phone.use 这次调用结束时对应那件任务的卡（进 tool 消息 meta）；结果里没有 run_id（status 列表、出错）为 None。"""
    from .phone_use import _by_id

    if not isinstance(res, dict):
        return None
    rid = str(res.get("run_id") or res.get("replied_to") or "")
    run = _by_id(rid) if rid else None
    return view(app, run) if run is not None else None


def fresh(app: "App", saved: Any) -> dict | None:
    """结果行里存的卡（这次调用结束那一刻）：任务还在（之后又走了几步、等你选完接着做）就换成此刻的样子；
    不在了（Core 重启过）照账本画结局：接不回的画成「中断了」，不再一直「进行中」（T-281）。"""
    from .phone_use import _by_id

    if not isinstance(saved, dict):
        return None
    run = _by_id(str(saved.get("run_id") or ""))
    if run is not None:
        return view(app, run)
    from . import phone_tasks

    row = phone_tasks.lookup(app, str(saved.get("run_id") or ""))
    return ended_row(saved, row) if row else saved


INTERRUPTED_LINE = {"zh": "Familiar 重启时这件没接回来，中断了", "en": "Familiar restarted and couldn't pick this back up"}


def ended_row(saved: dict, row: dict, lang: str = "zh") -> dict:
    """还画着「进行中 / 等你选」的旧卡，账上这件已经结束：照账本的结局画（interrupted 写「中断了」，uncertain 写不确定）。"""
    if saved.get("state") in ("done", "not_done") or row.get("status") in ("queued", "running", "paused"):  # 账上还在途（统一词的在办几个）：不是已经结束的
        return saved
    outcome = str(row.get("outcome") or "failed")
    line = INTERRUPTED_LINE.get(lang, INTERRUPTED_LINE["zh"]) if outcome == "interrupted" else plain(row.get("message") or "")
    at = float(row.get("ended_at") or row.get("updated_at") or 0)
    out = {**saved, "state": "done" if outcome == "done" else "not_done", "outcome": outcome, "line": line}
    for k in ("question", "options", "option_card", "card_options", "approval_id", "label", "reason", "position", "ahead", "frame_ts", "frame_note"):
        out.pop(k, None)
    if at:
        out["ended_ms"] = int(at * 1000)
    return {**out, **display(out)}


def saved_card(app: "App", run_id: str) -> dict | None:
    """这件任务在聊天里那张卡（最近一次 phone.use 结果行 meta 里存的）：Core 重启后接回的任务凭它找回原来的卡。"""
    try:
        row = app.db.one(f"SELECT meta FROM messages WHERE role='tool' AND {jsonx.sql_meta('meta', '$.phone.run_id')}=? ORDER BY created_at DESC LIMIT 1", (run_id,))
        card = json.loads(row["meta"] or "{}").get("phone") if row else None
    except Exception:  # noqa: BLE001  测试替身没有消息表
        return None
    return card if isinstance(card, dict) else None


def relink(app: "App", run: "Run") -> bool:
    """Core 重启后接回 / 照旧排上的任务：挂回原来那张卡（run.card），接着实时推。"""
    c = saved_card(app, run.run_id)
    if run.card is None and c and c.get("message_id") and c.get("tool_call_id"):
        run.card = (str(c["message_id"]), str(c["tool_call_id"]))
    if run.card is None:
        return False
    push(app, run)
    return True


def _emit_card(app: "App", session_id, message_id, tool_call_id, phone: dict, **extra) -> None:
    """在线端上那张手机任务卡当场改画：推一条不入库的工具进度（推进中和接不回改画结局走同一个出口）。"""
    app.bus.emit_ephemeral(DELTA_TOOL_PROGRESS, {"session_id": session_id, "message_id": message_id, "tool_call_id": tool_call_id,
                                                 "name": "phone.use", **extra, "phone": phone})


def redraw(app: "App", row: dict) -> None:
    """接不回的任务：在线端上那张卡当场改画成结局（不用等刷新）。"""
    c = saved_card(app, str(row.get("run_id") or ""))
    if not c or not c.get("message_id") or not c.get("tool_call_id"):
        return
    lang = "en" if str(i18n.effective(app)).startswith("en") else "zh"
    _emit_card(app, row.get("session_id"), c["message_id"], c["tool_call_id"], ended_row(c, row, lang))


def settle_ended(app: "App", run_id: str, run: "Run | None") -> bool:
    """phone.tasks.stop 发现这件任务早已结束（回 not_found 之前）：聊天里那张卡若还画着进行中，Core 自己收成终态并广播（在线端立刻变、刷新后同样）。
    还在内存里的按它的结果画（push）；已不在内存（Core 重启 / 被清）的按账本画（redraw）；账上仍是在途的不碰（那是收尾出口的事）。收了返回 True。"""
    try:
        if run is not None:
            if run.card is None:
                return False
            push(app, run)
            return True
        from . import phone_tasks

        row = phone_tasks.lookup(app, run_id)
        if row is None or row.get("status") in phone_tasks.LIVE:
            return False
        redraw(app, row)
        return True
    except Exception:  # 收卡出错不影响回 not_found
        log.exception("phone %s 结束后的卡没收成", run_id)
        return False


_OPEN = ("working", "choose", "approve", "hands_on", "queued", "stopping")
_RECON = {"at": 0.0}


def reconcile(app: "App", force: bool = False) -> int:
    """对账聊天里的手机任务卡（tool 消息 meta.phone）：卡上还画着进行中 / 等你选，账上这件早已终态 → 照账本收成终态。
    和 initiative/card_state.reconcile（只管主动卡）并列，由 phone_use.list_view（界面每 3 秒轮询手机任务列表）和手机任务重启接回时调；限频 60 秒；只扫最近 50 张还开着的，有改动才写日志。"""
    if not force and time.monotonic() - _RECON["at"] < 60.0:
        return 0
    _RECON["at"] = time.monotonic()
    from . import phone_tasks
    from .phone_use import _by_id

    fixed = 0
    db = phone_tasks._db(app)
    if db is None:
        return 0
    try:
        marks = ",".join("?" * len(_OPEN))
        # meta 读坏的行（world 种子把 meta 砍在半截那种）按「这张卡没有 state」跳过：裸 json_extract 撞上会抛
        # sqlite3.OperationalError: malformed JSON（2026-12-10 ds 线跑批 V2-C03 / V2-C04 / V2-E07 的栈就在这一行）
        rows = db.all(f"SELECT message_id, meta FROM messages WHERE role='tool' AND {jsonx.sql_meta('meta', '$.phone.state')} IN ({marks}) "
                          "ORDER BY created_at DESC LIMIT 50", _OPEN)
        unreadable = db.one("SELECT COUNT(*) AS n FROM messages WHERE role='tool' AND meta IS NOT NULL AND NOT json_valid(meta)")["n"]
        if unreadable:  # 跳过的这几次不静默：读不了的行留在库里，只报数
            log.warning("手机任务卡对账：%d 张 tool 消息的 meta 读不出来（多半是种子把 meta 截断了），这几张这次跳过", unreadable)
        for r in rows:
            saved = jsonx.loads_obj(r["meta"], {}).get("phone")
            if not isinstance(saved, dict):
                continue
            run = _by_id(str(saved.get("run_id") or ""))
            if run is not None and run.state == "running":
                continue
            row = phone_tasks.lookup(app, str(saved.get("run_id") or ""))
            if row is None or row.get("status") in phone_tasks.LIVE:
                continue
            new = ended_row(saved, row)
            if new is not saved:
                app.session_store.message_meta_set([r["message_id"]], {"phone": new}, role="tool")
                fixed += 1
    except Exception:  # 对账出错不挡别的
        log.exception("手机任务卡对账出错")
        return 0
    if fixed:
        log.info("手机任务卡对账：%d 张还画着进行中的卡，账上早已结束，已收成真实结果", fixed)
    return fixed


def live(app: "App", tool_call_id: str) -> dict | None:
    """chat.history 里还在跑的那次 phone.use：它那件任务此刻的卡。"""
    from .phone_use import RUNS

    run = next((r for r in RUNS.values() if r.card and r.card[1] == tool_call_id), None)
    return view(app, run) if run is not None else None


def ended(app: "App", run: "Run") -> None:
    """任务结束：记下结束时刻，卡片落工作区，帧和看的人清掉。"""
    _ENDED[run.run_id] = int(time.time() * 1000)
    _FRAME.pop(run.run_id, None)
    _WATCH.pop(run.run_id, None)
    _SAID.pop(run.run_id, None)
    if len(_ENDED) > 200:
        for k in sorted(_ENDED, key=_ENDED.get)[:100]:
            _ENDED.pop(k, None)
            _TITLE.pop(k, None)
            _STEERED.pop(k, None)
    try:
        from ..datalife.cascade import phone_run_dir

        base = phone_run_dir(app, run.run_id)
        base.mkdir(parents=True, exist_ok=True)
        (base / "card.json").write_text(json.dumps(view(app, run), ensure_ascii=False), encoding="utf-8")
    except Exception:  # 测试替身没有工作区
        log.debug("phone %s 卡片没落盘", run.run_id, exc_info=True)
    _SCREEN.pop(run.run_id, None)  # 落盘之后再清：没有手机结果（中断）的任务也能写下它在哪块屏上做


# ---------- 小画面 ----------
def watch(run: "Run") -> None:
    """端上这张卡在屏上：续 WATCH_S 秒。"""
    _WATCH[run.run_id] = time.time() + WATCH_S


def watched(run: "Run") -> bool:
    return run.state == "running" and _WATCH.get(run.run_id, 0.0) > time.time()


def put_frame(app: "App", run: "Run", b64: str, w: int, h: int) -> bool:
    """一帧画面：手机传上来的后台屏（phone.task.frame），或截图模式这一步交给模型的那张截图（phone.vision.step，在主屏上做也有）。
    记下，卡片的 frame_ts 跟着变，端上看到变了再来取。"""
    if not b64 or len(b64) > FRAME_MAX_B64:
        return False
    _FRAME[run.run_id] = (b64, max(0, w), max(0, h), int(time.time() * 1000))
    push(app, run)
    return True


def channel(run: "Run", where: Any) -> None:
    """phone.task.progress 的 screen：这件任务在后台屏上做（有画面）还是在用户的屏幕前台做（节点树模式下这里没有画面）。"""
    if where in ("display", "foreground"):
        _SCREEN[run.run_id] = where


FRAME_NOTES = {
    "foreground": {"zh": "在手机屏幕上直接做，画面在手机上；看截图的步骤会显示在这里", "en": "Working on the phone's own screen; screenshot steps show up here"},
    "display": {"zh": "后台屏还没有画面", "en": "The background screen has no picture yet"},
}


def frame_note(run: "Run", app: "App | None" = None) -> str:
    """卡上没有画面时写的原因；不知道在哪块屏上做（旧版手机）为空，端上照旧写「画面稍后出现」。"""
    notes = FRAME_NOTES.get(_SCREEN.get(run.run_id, ""))
    if not notes:
        return ""
    return notes["en" if app is not None and str(i18n.effective(app)).startswith("en") else "zh"]


def frame(run_id: str) -> dict:
    f = _FRAME.get(run_id)
    if f is None:
        return {"frame_ts": 0}
    return {"jpeg_b64": f[0], "w": f[1], "h": f[2], "frame_ts": f[3]}
