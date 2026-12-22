# Familiar 自己发进聊天的消息顶上的那个标签（用户 11-12 23:36：「没有状态，或者说分类…醒目的告诉我背景信息，不然根本不知道这个是什么」）。
# 哪一类 + 哪一件 + 状态 + 来路 + 点了去哪，全由程序按消息 meta 和库里的记录拼，模型不写。chat.history 每条现算（标题改了跟着变），
# 发出去那一刻 bot_message 也带一份（通知标题用 text）。设计见 docs/design/loop.md「聊天里的标签」，字段见 proto/CONTRACT.md chat.history。
#
#   {kind, cat, chain?, title?, status?, tone?, from?, open?, text}
#   kind   goal / proactive / task / follow / reminder：端上只用它选图标
#   cat    类别的叫法，用他在界面里见过的词：目标 / 主动发现 / 主动消息 / 定时任务 / 跟进 / 提醒
#   chain  这件事上面的整条链，从大到小、不含它自己（用户 11-13：标签显示整条链，「Familiar 开发 › … › 这件事」）：[{name, node_id}] 是归出来的大事
#          （work_graph，名字他改过就是他的名字，点了去目标页那一组）；任务挂在目标下面时链的最后一项是那个目标 {name, goal_id}。没归过不带
#   title  哪一件：目标名、任务名、卡上的主题；没有就不带（系统内置任务、主动消息没有对应类别时）
#   status 状态的叫法；tone = ok / warn / bad / accent / ""（配色）
#   from   来路整行「来自：功能 · 在哪 · 什么时候」（同主动卡 proactive_exits.from_line），没有记录就不带
#   open   点了去哪：{type: goal, id} / {type: task, id, run_id?} / {type: goals}（目标列表）/ {type: discovery}（目标页的「主动发现」）
#   text   通知标题用的一行：「类别 · 哪一件 · 状态」，有链时哪一件写成「最上层 › 这件事」；到点提醒只写「提醒」（提醒的事本身就是通知正文，标题不再重复）
#   mute   {label, done}：这条消息上的「这类事以后不用管」（pro-dedup，用户 11-13）；done = 他点过且还生效。只有 Familiar 自己起头的消息带：
#          目标推进的话、主动消息、Familiar 自己建的跟进和内置任务的结果；主动卡的也在这条消息的 ⋯ 菜单里（不在卡上；卡上的 item.mute 只给「主动发现」列表用），他建的定时任务和提醒没有
# 没有可用 meta 的旧消息、普通回复、系统提示返回 None：端上不画标签。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ..base import locale as i18n

if TYPE_CHECKING:
    from ..app import App

TITLE_MAX = 60  # 标签里的标题；端上一行放不下自己省略
NOTE_TITLE_MAX = 24  # 通知标题里的那一段
NOTE_TOP_MAX = 12  # 通知标题里最上层那一段

CAT = {"goal": ("目标", "Goal"), "proactive": ("主动发现", "Found for you"), "message": ("主动消息", "Proactive message"),
       "task": ("定时任务", "Scheduled task"), "follow": ("跟进", "Follow-up"), "reminder": ("提醒", "Reminder")}
# 状态：（中文, 英文, 配色）
STATUS = {
    "progress": ("进行中", "In progress", "accent"), "waiting": ("等你定", "Your call", "warn"), "done": ("做完了", "Done", "ok"),
    "stuck": ("卡住了", "Stuck", "warn"), "failing": ("出错了", "Hit errors", "bad"), "deadline": ("到期停了", "Deadline passed", ""),
    "suggest": ("建议", "Suggestion", "accent"), "acted": ("已处理", "Handled", ""), "declined": ("你说了不要", "You said no to this", ""),
    "doing": ("在办", "In progress", "accent"), "stopped": ("被停下", "Stopped", "warn"), "failed": ("没办成", "Didn't go through", "bad"),
    "needs_you": ("要你处理", "Needs you", "warn"),
    "undone": ("已撤销", "Undone", ""), "expired": ("已过期", "Expired", ""), "ended": ("已结束", "Ended", ""), "gone": ("已删除", "Deleted", ""),
}
# 目标推进时发的那条当时是哪一种（loops._deliver 的 state，记在消息 meta.tell_state）
GOAL_STATES = ("progress", "waiting", "done", "stuck", "failing", "deadline")
# 主动卡上一项：还没处理的按出口，处理过的按状态
EXIT_STATE = {"done": "done", "one_step": "waiting", "suggest": "suggest"}
_INTERNAL_TITLE = re.compile(
    r"(?:(?:staged\s+)?sip|(?:loop\s+)?glp|(?:AGENTS\.md\s+)?agp|goal|job|run|idea|pci)_(?:[0-9a-f]{12}|[0-9a-f]{8,11}…)"
    r"|(?:staged\s+sip|loop\s+glp|AGENTS\.md\s+agp)_[0-9a-f]{1,7}…"  # 旧通知连同 muted: 前缀一起截到 24 字
    r"|contentless:[a-z0-9_]+(?:\.[a-z0-9_]+)+", re.I,
)
_PROPOSAL_HINTS = {
    "你点了我才做；先不给也行", "Nothing happens until you tap; it's fine to say no",
    "你点开始才会开；随时能停", "Nothing starts until you tap Start; you can stop it any time",
    "从你们最近的对话里总结的；你点采纳才会写进去", "Drawn from your recent conversation; nothing is written until you adopt it",
}


def _en(app: "App") -> bool:
    return i18n.effective(app) == "en"


def _clip(s: str | None, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def display_title(value: str | None) -> str:
    # 先去静音标记再匹配整个并卡键。正文、文件名和标题中提到的编号原样保留。
    title = (value or "").strip().removeprefix("muted:").strip()
    return "" if _INTERNAL_TITLE.fullmatch(title) else title


def _display_source(value: str | None) -> str:
    source = (value or "").strip()
    prefix = re.match(r"(?:来自：|From:)\s*", source)
    parts = source[prefix.end() if prefix else 0:].split(" · ")
    origin = " · ".join(s for part in parts if (s := display_title(part)) and s not in _PROPOSAL_HINTS)
    return prefix[0] + origin if prefix and origin else origin


def card_copy(app: "App", item: dict) -> dict:
    """提议的 topic 是并卡键。历史消息、通知和发现列表只显示可读标题，不改执行快照。"""
    kind = item.get("kind")
    topic = display_title(item.get("topic"))
    seen = item.get("seen") or ""
    if not display_title(seen):
        seen = ""
    did = item.get("did") or ""
    why = _display_source(item.get("why"))
    if kind == "im_hint" and (item.get("topic") or "").strip().startswith(("muted:", "contentless:")):
        topic = display_title(seen) or topic
    elif kind == "staged_effect":
        seen = seen.removesuffix("「（这个任务）」")
        # 旧卡由程序拼好时间和确认理由。新卡的正文可能恰好以相同的词开头。
        if (item.get("why") or "").strip() in _PROPOSAL_HINTS or (did.startswith("什么时候：") and "\n为什么先问：" in did):
            did = "\n".join(line for line in did.removeprefix("什么时候：").splitlines() if not line.startswith("为什么先问："))
    elif kind == "goal_loop_proposal":
        seen = "Ongoing goal" if _en(app) else "持续推进"
        topic = topic or display_title(did.partition("\n")[0].removeprefix("目标：").removeprefix("Goal: "))
    elif kind == "agents_proposal":
        seen = "Update working preferences" if _en(app) else "更新做事偏好"
    if not topic and (item.get("topic") or kind in ("staged_effect", "goal_loop_proposal", "agents_proposal", "im_hint")):
        topic = _clip(display_title(seen), TITLE_MAX)
    return {**item, "topic": topic, "seen": seen, "did": did, "why": why}


def card_view(app: "App", data: dict) -> dict:
    """卡片的显示视图（实时卡和历史卡同一份）：只把 items 过一遍 card_copy，不碰消息正文。
    卡片正文只有消息 content 一处；这里拿到的 data 只是端上要画的卡片载荷（tests/test_single_content.py 守着这一点）。"""
    return {**data, "items": [card_copy(app, it) for it in data.get("items") or []]}


def _make(app: "App", kind: str, *, cat: str | None = None, title: str | None = None, state: str | None = None, frm: str | None = None,
          open: dict | None = None, note_title: bool = True, chain: list[dict] | None = None) -> dict:
    en = _en(app)
    # for_meta 用 title 字段是否存在区分用户任务和内置任务，隐藏编号不能改变菜单权限。
    named_task = kind == "task" and bool(title)
    title = _clip(display_title(title), TITLE_MAX)
    st = STATUS.get(state or "")
    out = {"kind": kind, "cat": CAT[cat or kind][1 if en else 0]}
    chain = [{**node, "name": name} for node in chain or [] if (name := display_title(node.get("name")))] if title else None
    if chain:
        out["chain"] = chain
    if title or named_task:
        out["title"] = title
    if st:
        out["status"], out["tone"] = st[1 if en else 0], st[2]
    if source := _display_source(frm):
        out["from"] = source
    if open:
        out["open"] = open
    what = _clip(title, NOTE_TITLE_MAX) if note_title else ""
    if what and chain:  # 通知标题放不下整条链：最上层 + 这件事
        what = f"{_clip(chain[0]['name'], NOTE_TOP_MAX)} › {what}"
    out["text"] = " · ".join(x for x in (out["cat"], what, out.get("status") or "") if x)
    return out


def _chain(app: "App", g: dict, cache: dict | None) -> list[dict]:
    """一个目标上面的整条链（从大到小，不含它自己）；没归过、总开关关着是空。cache：一次 chat.history 里归属只读一遍。"""
    from ..mem import work_graph

    if not work_graph.on():
        return []
    cache = cache if cache is not None else {}
    if "sn" not in cache:
        cache["sn"] = work_graph.snap(app)
    return work_graph.out_fields(work_graph.goal_chains(cache["sn"], g)).get("under") or []


def _node(app: "App", node_id: str, cache: dict | None) -> dict | None:
    """一件大事现在的样子（并掉的跟到并进去的那件，名字用现在的）；不在了、总开关关着是 None。"""
    from ..mem import work_graph

    if not work_graph.on():
        return None
    cache = cache if cache is not None else {}
    if "sn" not in cache:
        cache["sn"] = work_graph.snap(app)
    return cache["sn"].nodes.get(cache["sn"].resolve(node_id) or "")


def _goal(app: "App", gids: list[str], state: str | None, own_from: str | None = None, cache: dict | None = None) -> dict:
    """目标推进时发的话、接过来的目标交出的最后一步、目标下多步计划的一步。几个目标的话合成一条发的（安静时段攒下的）标第一个，点了去目标列表。"""
    rows = [app.db.one("SELECT * FROM goals WHERE goal_id=?", (g,)) for g in gids]
    live = [g for g in rows if g]
    if not live:
        return _make(app, "goal", state="gone")
    g = live[0]
    if len(live) > 1:
        more = f" +{len(live) - 1}" if _en(app) else f" 等 {len(live)} 个"
        first = next((name for row in live if (name := display_title(row["title"]))), "")
        return _make(app, "goal", title=_clip(first, TITLE_MAX - 8) + more if first else "", state=state, open={"type": "goals"})
    frm = own_from
    if frm is None and app.loops.cfg(g).get("origin"):  # 接过来的目标：从哪个工具、什么时候接的（同主动卡「来自」一行的口径）
        from ..mem import last_step
        from ..initiative.proactive_exits import from_line

        frm = from_line(last_step.provenance(app, g), _en(app))
    return _make(app, "goal", title=g["title"], state=state, frm=frm or None, open={"type": "goal", "id": g["goal_id"]}, chain=_chain(app, g, cache))


def _card(app: "App", ids: list[str], cache: dict | None = None) -> dict | None:
    rows = [r for r in (app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (i,)) for i in ids) if r]
    if len(rows) != 1:  # 现在每件事各发一条。早先几件合成一张的旧卡不标：卡里自己有卡头，每项的来路在各自那一行
        return None
    r = rows[0]
    from ..initiative import card_state  # 点过的卡按真实办的情况取标签（不是一律「已处理」）

    state = EXIT_STATE.get(r["exit"]) if r["status"] == "new" else card_state.acted_state(r) if r["status"] == "acted" else r["status"] if r["status"] in STATUS else None
    if r["kind"] == "last_step" and r["goal_id"]:  # 接过来的目标交出的最后一步：是那个目标的事
        return _goal(app, [r["goal_id"]], state, own_from=r["why"] or "", cache=cache)
    shown = card_copy(app, r)
    title = shown["topic"] or display_title(shown["seen"])
    if r["goal_id"] and app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (r["goal_id"],)):
        open_ = {"type": "goal", "id": r["goal_id"]}
    else:
        open_ = {"type": "discovery"} if r["status"] == "new" and r["exit"] != "notice" else None
    return _make(app, "proactive", title=title, state=state, frm=shown["why"] or None, open=open_)


def task_from(app: "App", task: dict) -> dict | None:
    """Familiar 自己建的跟进是看到什么建的：建它的那张工作单记下的来路 {feature, where, place, when}；没记返回 None。"""
    src = task.get("source")
    try:
        src = json.loads(src) if isinstance(src, str) and src else src if isinstance(src, dict) else {}
        r = app.db.one("SELECT brief FROM proactive_work WHERE work_id=?", (src["work_id"],)) if src.get("work_id") else None
        frm = json.loads((r or {}).get("brief") or "{}").get("from")
    except (ValueError, AttributeError):
        return None
    return frm if isinstance(frm, dict) and frm else None


def _task(app: "App", meta: dict, mid: str | None, cache: dict | None = None) -> dict:
    t = app.db.one("SELECT * FROM tasks WHERE job_id=?", (meta["job_id"],))
    if not t:
        return _make(app, "task", state="gone")
    mine = t["kind"] == "agent" and not t["is_heartbeat"] and (t.get("created_by") or "user") in ("user", "assistant")
    kind = "task" if not mine else "reminder" if t.get("remind") else "follow" if t.get("created_by") == "assistant" else "task"
    state = None
    if t.get("finished_reason"):  # 结束了：只标在它最后发的那一条上
        last = app.db.one("SELECT message_id FROM task_runs WHERE job_id=? AND message_id IS NOT NULL ORDER BY started_at DESC, rowid DESC LIMIT 1", (t["job_id"],))
        state = "ended" if mid and last and last["message_id"] == mid else None
    elif kind == "follow" and t["enabled"] == 1:
        state = "progress"
    frm = None
    if kind == "follow":
        from ..initiative.proactive_exits import from_line

        frm = from_line(task_from(app, t), _en(app)) or None
    chain = None
    if mine and t.get("goal_id") and (g := app.db.one("SELECT * FROM goals WHERE goal_id=?", (t["goal_id"],))):  # 挂在目标下面的任务：目标的链 + 那个目标
        chain = [*_chain(app, g, cache), {"goal_id": g["goal_id"], "name": _clip(g["title"], TITLE_MAX)}]
    return _make(app, kind, title=t["title"] if mine else None, state=state, frm=frm, note_title=kind != "reminder", chain=chain,
                 open={"type": "task", "id": t["job_id"], **({"run_id": meta["run_id"]} if meta.get("run_id") else {})})


def for_meta(app: "App", meta: dict | None, mid: str | None = None, cache: dict | None = None) -> dict | None:
    """一条助手消息的标签；不是 Familiar 自己发起的那几类（或 meta 不够）返回 None。一条拆成几段的只标第一段。
    cache：连着算很多条时（chat.history）传同一个 dict，归属只读一遍。"""
    lab = _label(app, meta, mid, cache)
    m = meta or {}
    own = lab and mid and "open" in lab and (lab["kind"] in ("goal", "follow") or (lab["kind"] == "task" and "title" not in lab)
                                           or (lab["kind"] == "proactive" and m.get("category") != "proactive_card"))
    if own:
        from ..initiative import proactive_dont

        lab["mute"] = {"label": proactive_dont.MUTE_LABEL[1 if _en(app) else 0], "done": proactive_dont.find(app.db, "muted", "msg:" + mid) is not None}
    elif lab and mid and m.get("source") == "proactive" and m.get("category") == "proactive_card":  # 主动卡：选项不放卡上，同一个入口在这条消息的 ⋯ 菜单里
        try:
            if mu := app.proactive_exits.card_mute([i for i in (m.get("item_ids") or []) if isinstance(i, str)]):
                lab["mute"] = mu
        except Exception:  # noqa: BLE001 拼不出入口不能连累标签本身
            pass
    return lab


def _label(app: "App", meta: dict | None, mid: str | None = None, cache: dict | None = None) -> dict | None:
    m = meta or {}
    if m.get("segment"):
        return None
    src = m.get("source")
    try:
        if src == "goal_loop" and m.get("goal_id"):
            gids = [g for g in (m.get("goal_ids") or [m["goal_id"]]) if isinstance(g, str)] or [m["goal_id"]]
            if m.get("work_node") and (top := _node(app, m["work_node"], cache)):  # 按项目说的那一条（last_step.project_say）：哪一件 = 这个项目
                from ..initiative.proactive_exits import from_line

                return _make(app, "goal", title=top["name"], state="waiting", open={"type": "goals"},
                             frm=from_line({"feature": i18n.t("loop.preset.projects.title", i18n.effective(app))}, _en(app)) or None)
            return _goal(app, gids, m.get("tell_state") if m.get("tell_state") in GOAL_STATES else None, cache=cache)
        if src == "proactive" and m.get("category") == "proactive_card":
            return _card(app, [i for i in (m.get("item_ids") or []) if isinstance(i, str)], cache)
        if src == "proactive" and m.get("category") == "proactive_plan" and m.get("goal_id"):
            return _goal(app, [m["goal_id"]], None, cache=cache)
        if src == "proactive" and m.get("proactive_category"):  # 主动消息那条线发的话：哪一件 = 设置页里那个类别的名字
            from ..initiative import proactive_settings as ps
            name = ps.CATEGORY_LABELS.get(m.get("category") or "", ("", ""))[1 if _en(app) else 0]  # 设置页类别键就是消息的 category
            return _make(app, "proactive", cat="message", title=name or None)
        if m.get("job_id"):
            return _task(app, m, mid, cache)
    except Exception:  # noqa: BLE001 标签拼不出不能连累消息本身（表还没建的老库、坏 JSON）
        return None
    return None
