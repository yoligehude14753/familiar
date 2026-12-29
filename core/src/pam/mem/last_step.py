# 接过来的目标停在最后一步（T-079，决定 R3-33；docs/design/loop.md「等你最后一步」；接口 proto/CONTRACT.md goals.last_step）。
# 从别的 AI 工具接过来的目标（loop_cfg.origin）做到只差最后一步时 goal.loop_finish 交出四样：做了什么 / 产物在哪 / 最后一步是什么 / 点了会发生什么。
# 这时 loop 记 finished、reason=last_step，四样存进 loop_state.last_step，目标仍是 active（「等你定」）；主聊天出一张差一步的主动卡（kind=last_step），
# 按钮「替我做最后一步」「不要」。点卡、目标页的按钮（goals.last_step）、在聊天里紧跟着回「好 / 不用」都走主动卡同一条路（proactive_exits.act）：
#   替我做最后一步 = 确认：最后一步作为他的话进主聊天照常做，不花钱的对外动作内容和卡上一致就不再出审批卡，花钱的照常出付款卡（R3-14）；
#   不要 = 不做。两种点了之后目标都结束（做 → completed，不要 → retired），不写「已结束：做到了」、不再挂进行中；做没做成看卡上那一行。
# 老数据（这一版之前交出的：reason=done、没有 last_step）从目标时间线里「说已经做完了」那条按四行拆出来，点按钮时才补出卡。
# 要他回应的最多挂 loop.handoff_asks_max 条（用户 11-13 10:13 定的：最多推三个，他回了再发；11-20 改成前 10 个）：接过来的目标发进聊天、要他回应的消息
# （这张最后一步的卡，和 loop 停下来问他的那一条：卡住了 / 一直出错）他还没理的满了，后面的先攒着（卡记 last_step.held，目标页照常是「等你定」、
# 能点；问他的那一条存在 loops 的 HELD_KV 里），他理了其中一条才放下一条（release，每拍一次）。目标照常在后台推进、照常停在等他的那一步。
# 按项目说（用户 11-13 10:18：理解清楚整个项目的进度和欠缺再出一条，不是发现什么推什么）：目标归在某个项目下面（work_graph 整条链最上面那一层）时，
# 最后一步的卡和停下来问他的那一条都不单发，先记在目标上；有空位时把这个项目下面所有接过来的事、读会话理出的现状、上次发的那一条摆给模型
# （steps/handoff_project，后台档一次调用），由它定现在说不说、怎么说：说就在主聊天发一条（标签是这个项目，点了去目标页），没有新东西就不发。
# 上面的「最多挂几条」按这种项目的一条算；归不到项目的照旧一件一张。
# 先弄清楚再推进（用户 11-13 10:23）：每圈的输入里摆着工作文件里「项目是干什么的 / 已经做了什么 / 还缺什么 / 之前为什么停了」四项写了没有（known_lines），
# 怎么查、查清前不交出由 loop_round_handoff 那一段说，程序不判断写得够不够。
# 用法：install(app)（App 装配时，在 proactive_exits 之后）；loops._decide 调 hand_over；loops.views 调 view / source。
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import weakref
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, jsonx, locale as i18n
from ..base.shown_path import project_label
from ..store.db import dumps, missing_table, now
from ..store.events import PROACTIVE_OFFER_ACTED
from ..jobs import bg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.last_step")
KIND = "last_step"  # proactive_exits.kind
HANDOFF_NOTICE_KIND = "handoff_goal"  # 接手时那张「跟上你在做的事」通知卡（history_loop._tell）：交出最后一步时回写它的「做了」，定了之后收起
STEP_KEY = "last_step_at"  # 通知卡 payload 里记它代理的那一步（last_step.at）：from_notice 只认这一步
REASON = "last_step"  # goals.loop_reason
FIELDS = ("did", "where", "step", "effect")
BUTTONS = ("button", "no")  # 卡上两个按钮的字：模型交出时写（goal.loop_finish 的 button / no），没写就没有这个按钮；不属于四行正文
ASKS = ("waiting", "stuck", "failing")  # loops._deliver 的 state 里要他回应的几种：停下等他定 / 卡住了 / 一直出错
ASK_LOOPS = ("stalled", "failing")  # 这几种消息发出时 loop 停在哪；他续上、不要了就不再是这两种
PROJ_GOALS, PROJ_DIRS = 20, 8  # 给模型看的一个项目下面最多几件接过来的事、几个工作目录的现状（等他的排前面；只是输入长度的上限）
# 接过来的目标工作文件里要先写清的四项（小标题照第一个名字写；英文界面下模型写成英文的也认）
KNOW = (("项目是干什么的", "what this project is"), ("已经做了什么", "what is done"), ("还缺什么", "what is missing"), ("之前为什么停了", "why it stopped"))
_HEAD = re.compile(r"^[\s#>*\-·•\d.、)]+")
_busy: "weakref.WeakSet[App]" = weakref.WeakSet()  # 正在写项目那一条的 App：一次只写一个项目（弱引用：App 没了就自动清，不靠 id() 复用）
_retry: "weakref.WeakKeyDictionary[App, dict[str, float]]" = weakref.WeakKeyDictionary()  # 这个项目上次没写成：过一阵再试
TEXT_MAX = 1200  # 项目那一条最长多少字（提示词里只写了「一个项目只发一条」，模型多写的在这里截）


def _flag(v: Any) -> bool:
    """模型交回的 send：只认真正的「是」。字符串 "false" / "no" / "否" 是真值但意思是不说。"""
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "是")
    return v is True
# 四行的写法（loop_round_handoff.md 让模型这么写；老数据也按这个拆）：标签后接中文或英文冒号
_LABELS = {
    "did": ("做了什么", "what i did", "done"),
    "where": ("产物在哪", "where it is", "output"),
    "step": ("最后一步是什么", "最后一步", "last step"),
    "effect": ("点了会发生什么", "点了（或照做了）会发生什么", "照做了会发生什么", "点了会怎样", "what happens"),
}
_LINE = re.compile(r"^\s*(?:[-*·•]\s*|\d+[.、)]\s*)?(?P<k>[^:：]{1,24})[:：]\s*(?P<v>.*)$")


def parse(text: str) -> dict:
    """把「做了什么：… / 产物在哪：… / 最后一步是什么：… / 点了会发生什么：…」拆成四样；没认出标签的行接在上一样后面。一样都没认出 → did = 全文。"""
    out: dict[str, str] = {}
    cur = ""
    for line in str(text or "").splitlines():
        m = _LINE.match(line)
        key = ""
        if m:
            k = m.group("k").strip().lower()
            key = next((f for f, labels in _LABELS.items() if any(k == x or k.startswith(x) for x in labels)), "")
        if key:
            cur = key
            out[key] = m.group("v").strip()
        elif cur and line.strip():
            out[cur] = (out[cur] + " " + line.strip()).strip()
    if not out:
        return {"did": str(text or "").strip()}
    return out


def fields(result: str, given: dict | None = None) -> dict:
    """goal.loop_finish 的四个字段优先，没给的从 result 里拆。result 本身是对他说的那一两句（不是带标签的四行）时记成 say：卡上显示它，四样留在目标页。"""
    got = {k: str((given or {}).get(k) or "").strip() for k in FIELDS}
    p = parse(result)
    if not all(got.values()):
        got = {k: got[k] or str(p.get(k) or "").strip() for k in FIELDS}
    say = str(result or "").strip() if set(p) == {"did"} and got.get("step") and str(result or "").strip() != got.get("did") else ""
    btn = {k: str((given or {}).get(k) or "").strip()[:20] for k in BUTTONS}
    return {**{k: v[:600] for k, v in got.items() if v}, **({"say": say[:600]} if say else {}), **{k: v for k, v in btn.items() if v}}


def text_of(app: "App", ls: dict) -> str:
    lang = i18n.effective(app)
    return "\n".join(i18n.t(f"last_step.{k}", lang, v=ls[k]) for k in FIELDS if ls.get(k))


def _cfg(g: dict) -> dict:
    try:
        return json.loads(g.get("loop_cfg") or "{}")
    except ValueError:
        return {}


def _state(g: dict) -> dict:
    try:
        return json.loads(g.get("loop_state") or "{}")
    except ValueError:
        return {}


# ---------- 交出 ----------
def hand_over(app: "App", g: dict, ls: dict, patch: dict, at: float) -> None:
    """loops._decide：接过来的目标这一圈 loop_finish 了、说得出最后一步。loop 停在「等你定」，记时间线，出卡（出不了就把四行发到它的对话）。"""
    gid = g["goal_id"]
    st = json.loads(patch["loop_state"]) if patch.get("loop_state") else _state(g)
    held = bool(project(app, g)) or room(app) <= 0  # 归在某个项目下面：等这个项目一起说；要他回应的已经挂满：他理了其中一条再发（release）
    st["last_step"] = {**ls, "at": at, **({"held": True} if held else {})}
    app.loops._set(gid, emit=False, **{**patch, "loop": "finished", "loop_reason": REASON, "loop_next_at": None, "loop_wake_at": None, "loop_state": dumps(st)})
    lang = i18n.effective(app)
    app.goals.add_update(gid, i18n.t("goal.update_last_step", lang), text_of(app, ls)[:800], source="proactive")
    if not held:
        _send(app, {**g, "loop_state": dumps(st)}, st["last_step"], at)
    _follow_up_notice(app, g, st["last_step"])


def _follow_up_notice(app: "App", g: dict, ls: dict) -> None:
    """接手时那张通知卡有了下文、有了能点的选项：「做了」那一行改成「做到只差最后一步了，等你定：…」，按钮从「撤销」换成这一步的两个——
    去做的字是模型交出时写的 button，不要的字用模型写的 no，没写就沿用卡上原来的「撤销」（两样都是这件事不做了、目标收起）。
    点了走 from_notice，和最后一步那张卡、目标页的按钮是同一个决定。最后一步的卡先攒着没发的（held）也照改：这张通知卡上就能定。
    模型没写 button 的（这条规则之前交出的）只改字，按钮还是「撤销」。
    通知卡上记下它代理的是哪一步（STEP_KEY = 这一步交出的时刻 at，每次交出整份换新）：点的时候只认这一步，目标续上、换了一步都拒，
    不按 goal_id 现取「现在等着的那一步」——否则他点旧通知会批准一个没看过的新动作。"""
    exits = getattr(app, "proactive_exits", None)
    if exits is None:
        return
    label = str(ls.get("button") or "").strip()
    did = i18n.t("loop.projects.told.last_step", i18n.effective(app), step=ls.get("step") or ls.get("did") or "")
    if not label:
        exits.rewrite_notice(g["goal_id"], HANDOFF_NOTICE_KIND, did)
        return
    exits.rewrite_notice(g["goal_id"], HANDOFF_NOTICE_KIND, did, button=(label, "confirm"), do=_do(app, g, ls),
                         dismiss=str(ls.get("no") or "").strip() or exits.program_button("undo")[0],
                         extra={"last_step": True, STEP_KEY: ls.get("at")})


def _send(app: "App", g: dict, ls: dict, at: float) -> None:
    if not _post(app, g, ls):
        app.loops._deliver(g, i18n.t("last_step.text", i18n.effective(app), title=g["title"], body=text_of(app, ls)), at, force=True, end="done")


def _do(app: "App", g: dict, ls: dict) -> str:
    """点了「去做」之后作为他的话进主聊天的那一句：最后一步 + 是哪个目标、产物在哪。"""
    lang = i18n.effective(app)
    step, title = ls.get("step") or ls.get("did") or g["title"], g["title"]
    where = (ls.get("where") or "").strip()
    if not where:
        return f"{step} (goal “{title}” found in another AI tool)" if lang == "en" else f"{step}（从别的 AI 工具发现的目标「{title}」）"
    return i18n.t("last_step.do", lang, step=step, title=title, where=where)


def _post(app: "App", g: dict, ls: dict) -> dict | None:
    """出那张差一步的卡（同一个目标只出一张）：看到了 = 从哪接过来的，做了 = 四行，要做的 = 最后一步（确认后作为他的话进主聊天）。记下 item_id。"""
    ex = getattr(app, "proactive_exits", None)
    if ex is None:
        return None
    from ..initiative.proactive_exits import fit_say, from_line

    lang = i18n.effective(app)
    src = source(app, g, _cfg(g)) or {}
    seen = i18n.t("last_step.seen", lang, tool=src.get("tool") or "AI", title=g["title"])
    do = _do(app, g, ls)
    # 卡上那一行是对他说的一两句（say）；做了什么 / 产物在哪 / 最后一步 / 点了会怎样四样留在目标页和时间线。老数据没有 say 的照旧四行
    did = fit_say(ls["say"], lang == "en") if ls.get("say") else text_of(app, ls)
    item = ex.post(exit="one_step", seen=seen, did=did, button=(str(ls.get("button") or "").strip(), "confirm"), why=from_line(provenance(app, g), lang == "en"),
                   dismiss=str(ls.get("no") or "").strip() or None, topic=g["title"], kind=KIND, goal_id=g["goal_id"], do=do, own=True)
    if item and item.get("goal_id") == g["goal_id"]:
        _remember(app, g["goal_id"], item_id=item["item_id"], held=False)
        return item
    return None


# ---------- 要他回应的最多挂几条 ----------
def _answered(app: "App", mid: str) -> bool:
    """这条消息他理了没有，只看已有的事实、不看他说了什么（同主动卡「理了」的口径）：紧跟着的下一条是他说的，或他引用这条回了话。"""
    db = app.db
    m = db.one("SELECT session_id, created_at FROM messages WHERE message_id=?", (mid,))
    if not m:
        return True
    nxt = db.one("SELECT role FROM messages WHERE session_id=? AND created_at>? AND role IN ('user','assistant') AND content!=''"
                 " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%') ORDER BY created_at, rowid LIMIT 1", (m["session_id"], m["created_at"]))
    if nxt and nxt["role"] == "user":
        return True
    return bool(db.one("SELECT 1 AS x FROM messages WHERE role='user' AND reply_target=? LIMIT 1", (mid,)))


def asks_open(app: "App") -> int:
    """接过来的目标发进聊天、要他回应、他还没理的有几条。算数的：最后一步的卡还没点、那个目标还开着；loop 停下来问他的那一条发出后目标还停在那里。
    不算的：他点了 / 说了不要、紧跟着回了话或引用它回了话、那条消息已经不在他现在的对话里（删了，或清空时没带过来）。"""
    from ..chat import chat_clear
    from ..tasking import loops

    db = app.db
    n = 0
    ex = getattr(app, "proactive_exits", None)
    if ex is not None:
        for r in db.all("SELECT e.message_id, e.presentation_id FROM proactive_exits e JOIN goals g ON g.goal_id=e.goal_id"
                        " WHERE e.kind=? AND e.status='new' AND g.status='active'", (KIND,)):
            n += not ex.gone(r) and not (r["message_id"] and _answered(app, r["message_id"]))
    q = ",".join("?" * len(ASK_LOOPS))
    for g in db.all(f"SELECT goal_id FROM goals WHERE status='active' AND loop IN ({q}) AND json_extract(loop_cfg,'$.origin') IS NOT NULL", ASK_LOOPS):
        mid = loops.told(db, g["goal_id"]).get("ask")
        n += bool(mid) and chat_clear.shown(app, mid) and not _answered(app, mid)
    sent = {k: v for k, v in loops.handoff_projects(db).items() if v.get("mid")}
    if sent:  # 按项目说的那一条：这个项目下面还有事等着他、那条消息还在、他没理
        from . import work_graph

        sn = work_graph.snap(app)
        candidates = db.all(
            f"SELECT goal_id,status,loop,loop_reason,loop_cfg,loop_state FROM goals "
            f"WHERE status='active' AND (loop IN ({q}) OR (loop='finished' AND loop_reason=?)) "
            "AND json_extract(loop_cfg,'$.origin') IS NOT NULL", (*ASK_LOOPS, REASON))
        live = {(project(app, g, sn) or {}).get("node_id") for g in candidates if _waits(g)}
        n += sum((sn.resolve(nid) or nid) in live and chat_clear.shown(app, p["mid"]) and not _answered(app, p["mid"]) for nid, p in sent.items())
    return n


def asks_max() -> int:
    """要他回应的最多同时挂几条（loop.handoff_asks_max，默认 10）。超出的不丢：先攒着，目标照常「等你定」、目标页能点，有空位时按停下的先后放。"""
    return int(design.policy("goals").get("loop.handoff_asks_max", 10))


def room(app: "App") -> int:
    """还能再发几条要他回应的（≤0 = 挂满了，先攒着）。"""
    return asks_max() - asks_open(app)


def _held(g: dict) -> dict | None:
    """这个目标先攒着、还没对他说的那一样：交出的最后一步，或停下来要问他的那一条；没有返回 None。"""
    st = _state(g)
    if g.get("loop") in ASK_LOOPS:
        return st.get("ask_held") or None
    ls = st.get("last_step") or {}
    return ls if g.get("loop") == "finished" and g.get("loop_reason") == REASON and ls.get("held") else None


def release(app: "App") -> int:
    """先攒着的：有空位了按停下的先后放，放到挂满为止。归不到项目的一件发一张；归在项目下面的交给 project_say（一次一个项目，后台跑）。
    loops.tick 每拍调（Loops.refill）。返回这次单独发了几条。"""
    from ..initiative import proactive_settings as ps
    from ..initiative import restraint

    if restraint.hold(app, gate=ps.outlet_category("goal_loop")):  # 类别关着 / 软预算 / 安静时段仍挡着：先攒着，不丢，放开后按停下的先后放
        return 0
    q = ",".join("?" * len(ASK_LOOPS))
    rows = app.db.all(f"SELECT * FROM goals WHERE status='active' AND ((loop='finished' AND loop_reason=? AND {jsonx.sql_meta_num('loop_state', '$.last_step.held')}=1)"
                      f" OR (loop IN ({q}) AND {jsonx.sql_meta('loop_state', '$.ask_held.at')} IS NOT NULL))", (REASON, *ASK_LOOPS))
    free = room(app) - (app in _busy) if rows else 0  # 正在写的那个项目先占一个位子
    if free <= 0:
        return 0
    from . import work_graph

    sn = work_graph.snap(app) if work_graph.on() else None
    n, nodes = 0, []
    for g in sorted(rows, key=lambda g: float((_held(g) or {}).get("at") or 0)):
        p = project(app, g, sn) if sn else None
        if p:
            nodes += [p["node_id"]] if p["node_id"] not in nodes else []
        elif n < free and g.get("loop") in ASK_LOOPS:  # 存下之后不再归在哪个项目下面了：照单独的发
            a = _seen(app, g["goal_id"]).get("ask_held") or {}
            n += bool(a.get("text")) and app.loops._deliver(g, a["text"], now(), force=True, end="failed", state=a.get("state") or "waiting")
        elif n < free:
            _send(app, g, _remember(app, g["goal_id"], held=False), now())
            n += 1
    if n < free:
        any(_start(app, nid) for nid in nodes)
    return n


# ---------- 按项目说 ----------
def project(app: "App", g: dict, sn: Any = None) -> dict | None:
    """这个目标归在哪个项目下面：整条链最上面那一层（work_graph）；没归过、总开关关着是 None。"""
    from . import work_graph

    if not work_graph.on():
        return None
    chains = work_graph.goal_chains(sn or work_graph.snap(app), g)
    return chains[0][0] if chains and chains[0] else None


def _handoffs(app: "App") -> list[dict]:
    return app.db.all("SELECT goal_id,title,slug,status,loop,loop_reason,loop_cfg,loop_state,updated_at "
                      "FROM goals WHERE status='active' AND json_extract(loop_cfg,'$.origin') IS NOT NULL ORDER BY created_at")


def _waits(g: dict) -> bool:
    """这个目标现在停着等他：最后一步交出了还没定，或 loop 停下来问他。"""
    if g.get("status") != "active":
        return False
    if g.get("loop") in ASK_LOOPS:
        return True
    return g.get("loop") == "finished" and g.get("loop_reason") == REASON and not (_state(g).get("last_step") or {}).get("taken")


def hold_ask(app: "App", g: dict, text: str, at: float, state: str) -> bool:
    """loops._deliver：接过来的目标停下来问他的那一条。归在某个项目下面就不单发，记在目标上（loop_state.ask_held），等这个项目一起说。返回是不是存下了。"""
    if not project(app, g):
        return False
    st = _state(app.loops._row(g["goal_id"]))
    st["ask_held"] = {"text": text[:600], "at": at, "state": state}
    app.loops._set(g["goal_id"], emit=False, loop_state=dumps(st))
    return True


def _seen(app: "App", gid: str) -> dict:
    """这个目标攒着的那一样这次看过了（说了，或定了不说）：不再攒着。返回改之前的状态。"""
    old = _state(app.loops._row(gid))
    st = {k: v for k, v in old.items() if k != "ask_held"}
    if (st.get("last_step") or {}).get("held"):
        st["last_step"] = {**st["last_step"], "held": False}
    app.loops._set(gid, emit=False, loop_state=dumps(st))
    return old


def known(app: "App", g: dict) -> dict[str, str]:
    """工作文件里「项目是干什么的 / 已经做了什么 / 还缺什么 / 之前为什么停了」四项各写了什么（键是 KNOW 里的第一个名字，没写的不在里面）。
    只认小标题在不在、下面有没有字，不判断写得对不对、够不够。"""
    try:
        text = app.ws.path(app.goals.goal_file(g)).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    cur = ""
    for line in text.splitlines():
        s = _HEAD.sub("", line).replace("**", "").strip()
        key = next((names[0] for names in KNOW if any(s.lower().startswith(x) for x in names)), "")
        if key:
            cur = key
            name = next(x for names in KNOW if names[0] == key for x in names if s.lower().startswith(x))
            s = s[len(name):].lstrip(" :：").strip()
        elif line.lstrip().startswith("#"):
            cur = ""
        else:
            s = line.strip()
        if cur and s:
            out[cur] = (out.get(cur, "") + " " + s).strip()
    return out


def known_lines(app: "App", g: dict) -> str:
    """每圈输入里的那几行事实：四项各写了没有。"""
    if not design.policy("goals").get("goals.goal_file", True):
        return "（没开工作文件，不用写）"
    got = known(app, g)
    return "\n".join(f"- {names[0]}：{'写了' if names[0] in got else '还没写'}" for names in KNOW)


def _goal_facts(app: "App", sn: Any, g: dict) -> str:
    st, cut = _state(g), lambda s, n=300: str(s or "").strip()[:n]
    from . import work_graph

    chain = (work_graph.goal_chains(sn, g) or [[]])[0]
    head = f"### {g['title']}" + (f"（在「{' › '.join(n['name'] for n in chain[1:])}」下面）" if len(chain) > 1 else "")
    ls = st.get("last_step") or {}
    if g.get("loop") in ASK_LOOPS:
        a = st.get("ask_held") or {}
        body = "状态：停下来等他" + ("（还没跟他说过）" if a else "") + f"\n要问他的：{cut(a.get('text') or st.get('blocked')) or '—'}"
    elif _waits(g):
        body = "状态：做到只差最后一步，等他定" + ("（还没跟他说过）" if ls.get("held") else "") + "\n" + text_of(app, ls)
    else:
        body = (f"状态：{'还在做' if g.get('loop') == 'active' else '停着'}\n做到哪：{cut(st.get('progress')) or '—'}"
                + (f"\n下一步：{cut(st.get('next'))}" if st.get("next") else "") + (f"\n卡在：{cut(st.get('blocked'))}" if st.get("blocked") else ""))
    got = known(app, g)
    return "\n".join([head, body, *(f"{k}：{cut(v)}" for k, v in got.items())])


def _dir_facts(app: "App", sn: Any, node_id: str) -> str:
    """这个项目下面各工作目录的现状（history_projects：读他在别的 AI 工具里的会话理出来的），最近有动静的在前。"""
    try:
        rows = app.db.all("SELECT * FROM history_projects ORDER BY last_at DESC LIMIT 300")
    except sqlite3.OperationalError as e:
        if not missing_table(e):
            raise
        return ""
    out = []
    for r in rows:
        ch = sn.chains("dir", r["project"])
        if not (ch and ch[0] and ch[0][0]["node_id"] == node_id):
            continue
        day = datetime.fromtimestamp(float(r["last_at"]), tz=app.tasks.tz).strftime("%Y-%m-%d") if r["last_at"] else "?"
        todo = "；".join(str(x.get("title") or "") for x in json.loads(r["open"] or "[]")[:6])
        parts = [f"{label} {r[k]}" for k, label in (("goal", "目标"), ("progress", "做到"), ("blocker", "卡在"), ("next", "下一步")) if r[k]]
        out.append(f"- {r['name'] or r['project']}（最后有动静 {day}）：" + "；".join([*parts, *([f"还开着的事 {todo}"] if todo else [])]))
        if len(out) >= PROJ_DIRS:
            break
    return "\n".join(out)


def _start(app: "App", node_id: str) -> bool:
    """后台起一次 project_say。已经有一个在写、这个项目刚没写成、后台总暂停、不在事件循环里都不起（下一拍再看）。
    安静时段照起：消息照常进对话，只是不推通知（push 管，用户 11-12）。"""
    if app in _busy or now() < _retry.get(app, {}).get(node_id, 0) or app.background.paused():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(bg.current(), "_loop", None)
        if loop is None or loop.is_closed() or not loop.is_running():
            loop = getattr(app.bus, "_loop", None)
        if loop is None or loop.is_closed() or not loop.is_running():
            return False

    async def run() -> None:
        try:
            await project_say(app, node_id)
            _retry.get(app, {}).pop(node_id, None)
            _fails(app, node_id, reset=True)
        except asyncio.CancelledError:
            raise
        except Exception:  # 没写成：攒着的不动，过一阵再试；连着失败到上限就放弃这一批
            log.warning("handoff project say failed %s", node_id, exc_info=True)
            _retry.setdefault(app, {})[node_id] = now() + float(design.policy("goals").get("loop.fail_resume_s", 1800))
            _count_fail(app, node_id)
        finally:
            _busy.discard(app)

    _busy.add(app)
    from ..tasking.background import OWNER

    def spawn_run() -> None:
        tok = OWNER.set(f"handoff:{node_id}")  # 这一轮和它派出去的事都算 Familiar 发起的（总暂停时停）；登记的任务建的时候复制当前上下文
        try:
            bg.spawn(run(), name="loops.handoff_say", owner=f"handoff:{node_id}")
        finally:
            OWNER.reset(tok)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop.call_soon_threadsafe(spawn_run)  # release() 在工作线程里被 tick 调：把起任务交回事件循环
    else:
        spawn_run()
    return True


def _fails(app: "App", node_id: str, *, reset: bool = False, add: bool = False) -> int:
    """这个项目连续没写成的次数（kv 里，重启不归零）；reset 清零，add 加一。"""
    from ..tasking import loops

    db = app.db
    d = loops.handoff_fails(db)
    n = int(d.get(node_id) or 0)
    if reset and n:
        d.pop(node_id, None)
        loops.mark_handoff_fails(db, d)
        return 0
    if add:
        n += 1
        d[node_id] = n
        loops.mark_handoff_fails(db, d)
    return n


def _count_fail(app: "App", node_id: str) -> None:
    """没写成记一次；到 loop.say_fail_give_up 次就放弃这一批：把这个项目下攒着的都记成看过了（目标页照常能点），留一条 ERROR 日志，不再无限重试。"""
    n = _fails(app, node_id, add=True)
    cap = int(design.policy("goals").get("loop.say_fail_give_up", 5))
    if not cap or n < cap:
        return
    from . import work_graph

    sn = work_graph.snap(app)
    gids = [g["goal_id"] for g in _handoffs(app) if (project(app, g, sn) or {}).get("node_id") == node_id and _held(g)]
    for gid in gids:
        _seen(app, gid)
    _fails(app, node_id, reset=True)
    log.error("项目 %s 连续 %d 次没写成，这一批放弃（%d 件记成看过了，目标页照常能点）", node_id, n, len(gids))


async def project_say(app: "App", node_id: str) -> str | None:
    """一个项目下面有接过来的事停下来等他、还没跟他说：把整个项目的情况摆给模型，现在说不说、怎么说由它定。
    说 → 主聊天发一条（meta.work_node，标签是这个项目）；不说 → 不发。两种都把这次摆出来的记成看过了，目标页照常能点。返回发出的 message_id。"""
    from . import work_graph

    def read_project():
        sn = work_graph.snap(app)
        return sn, _handoffs(app) if node_id in sn.nodes else []

    sn, rows = await bg.current().thread(read_project, kind="goal_read", name="goal.handoffs")
    node = sn.nodes.get(node_id)
    if not node:
        return None
    mine = [g for g in rows if (project(app, g, sn) or {}).get("node_id") == node_id]
    fresh = [g["goal_id"] for g in mine if _held(g)]
    if not fresh:
        return None
    from ..initiative import proactive_settings as ps
    from ..initiative import restraint

    # 先占位再写：写这一条要等一次模型，release() 里那次只读判断到这里已经过时了（G07-F2）；挡着就照旧攒着，下一拍再看
    slot, blocked = restraint.reserve(app, f"handoff:{node_id}", run_id=None, urgent=False, priority=None, category="D",
                                      gate=ps.outlet_category("goal_loop"))
    if blocked:
        return None
    try:
        mid = await _project_say_reserved(app, node_id, sn, mine, fresh)
    except BaseException:
        restraint.release(app, slot)
        raise
    if mid is None:
        restraint.release(app, slot)
    else:
        restraint.settle(app, slot, "delivered", mid, priority=None, key=f"handoff:{node_id}:{mid}")
    return mid


async def _project_say_reserved(app: "App", node_id: str, sn: Any, mine: list[dict], fresh: list[str]) -> str | None:
    from ..tasking import loops
    from ..model import model_gate
    from .. import prompts

    node = sn.nodes.get(node_id)
    db = app.db
    last = loops.handoff_projects(db).get(node_id) or {}
    fmt = lambda ts: datetime.fromtimestamp(float(ts), tz=app.tasks.tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    shown = sorted(mine, key=lambda g: (not _waits(g), -float(g.get("updated_at") or 0)))[:PROJ_GOALS]
    task = prompts.render(
        "steps/handoff_project", now=fmt(now()), language=i18n.locale_name(i18n.effective(app)),
        project=node["name"] + (f"：{node['what']}" if node["what"] else "") + ("（名字是他定的）" if node["made_by"] == "user" else "（名字是 Familiar 归类时起的）"),
        goals="\n\n".join(_goal_facts(app, sn, g) for g in shown) + (f"\n\n（另有 {len(mine) - len(shown)} 件没列出）" if len(mine) > len(shown) else ""),
        status=_dir_facts(app, sn, node_id) or "（没有记录）",
        last=f"{fmt(last['at'])}：{last.get('text') or ''}" if last.get("at") else "（还没发过）")
    from . import privacy_scope

    task = privacy_scope.load(app).sanitize_text(task)  # 直接 chat_json 的输入边界：按当前策略清洗；策略读坏 fail closed
    with model_gate.level(model_gate.IDLE):
        out = await app.background.model_call(lambda: app.llm.chat_json([{"role": "user", "content": task}], role="tasks", kind="goal.last_step"))
    if not isinstance(out, dict):
        raise ValueError("项目这一条没写成")
    for gid in fresh:
        _seen(app, gid)
    text = str(out.get("text") or "").strip()[:TEXT_MAX]
    waiting = [g["goal_id"] for g in mine if _waits(app.loops._row(g["goal_id"]))]  # 写的这一会儿他可能已经在目标页定了
    if not _flag(out.get("send")) or not text or not waiting:
        return None
    at = now()
    mid = app.session_store.post_agent_message(app.session_store.main_session_id(), text, meta={
        "source": "goal_loop", "goal_id": waiting[0], "goal_ids": waiting, "work_node": node_id, "tell_state": "waiting"})
    sent = loops.handoff_projects(db)
    sent[node_id] = {"at": at, "text": text, "mid": mid}
    loops.mark_handoff_projects(db, sent)
    return mid


def _remember(app: "App", gid: str, **kv: Any) -> dict:
    g = app.loops._row(gid)
    st = _state(g)
    ls = {**(st.get("last_step") or {}), **kv}
    st["last_step"] = ls
    app.loops._set(gid, emit=False, loop_state=dumps(st))
    return ls


# ---------- 读 ----------
def pending(app: "App", g: dict) -> dict | None:
    """接过来的目标交出、还在等他定（或已经定了）的最后一步；不是这类目标、没交出过返回 None。"""
    if not _cfg(g).get("origin") or g.get("loop") != "finished":
        return None
    return _state(g).get("last_step") or None


def view(app: "App", g: dict, cfg: dict, st: dict) -> dict | None:
    """loop 视图里的 last_step：四样 + state（waiting 等你定 / taken 替你做了 / declined 你说不要）+ 卡上那一行（progress：在做 / 办成了 / 没办成）。时间是秒。"""
    if not cfg.get("origin") or g.get("loop") != "finished":
        return None
    ls = st.get("last_step")
    if not ls:
        return None
    out: dict[str, Any] = {k: ls.get(k) or "" for k in (*FIELDS, *BUTTONS)}  # button / no：目标页两个按钮的字（模型写的，空 = 不显示）
    out.update(at=ls.get("at"), item_id=ls.get("item_id"), taken_at=ls.get("taken_at"),
               state={"do": "taken", "no": "declined"}.get(ls.get("taken") or "", "waiting"), progress=None,
               card_revision=None, action_snapshot=None, active_attempt_id=None)
    if ls.get("item_id") and getattr(app, "proactive_exits", None) is not None:
        card = _card(app, ls["item_id"])
        if card:  # 目标页点「替我做」要带上这一版（goals.last_step 的 card_revision / retry_of）
            out.update(progress=card.get("progress"), card_revision=card.get("card_revision"),
                       action_snapshot=card.get("action_snapshot"), active_attempt_id=card.get("active_attempt_id"))
    return out


def source(app: "App", g: dict, cfg: dict) -> dict | None:
    """从哪接过来的：{tool, project（目录名）, path, since（接过来的时间，秒）}。老目标没记 tool 就从候选里找。"""
    if not cfg.get("origin"):
        return None
    tool = str(cfg.get("tool") or "")
    if not tool and cfg.get("candidate"):
        try:
            r = app.db.one("SELECT items FROM history_candidates WHERE cand_id=?", (cfg["candidate"],))
        except sqlite3.OperationalError as e:  # 候选表还没建
            if not missing_table(e):
                raise
            r = None
        try:
            items = json.loads(r["items"] or "[]") if r else []
            tool = next((str(x.get("tool")) for x in reversed(items) if isinstance(x, dict) and x.get("tool")), "")
        except (ValueError, TypeError):  # 候选里的 items 不是合法 JSON 列表：只是少一个工具名
            tool = ""
    path = str(cfg.get("project") or "")
    return {"tool": tool, "project": project_label(path), "path": path,
            "since": cfg.get("started_at") or g.get("created_at")}


def provenance(app: "App", g: dict) -> dict:
    """接过来的目标的来路（同 proactive_triggers.provenance 的口径）：功能名 = 系统预设目标「跟上你在做的事」，在哪 = 那个 AI 工具（和项目目录名），
    什么时候 = 接过来的时间。给这一圈的提示（loop_round_handoff）当输入，卡上「来自」一行也按它拼。"""
    from datetime import datetime

    from ..initiative import proactive_settings as ps

    lang = i18n.effective(app)
    src = source(app, g, _cfg(g)) or {}
    since = src.get("since")
    when = datetime.fromtimestamp(float(since), ps.tz(app)).strftime("%m-%d %H:%M") if since else ""
    where = " · ".join(x for x in (src.get("tool") or "", src.get("project") or "") if x)
    return {k: v for k, v in {"feature": i18n.t("loop.preset.projects.title", lang), "where": where, "place": src.get("tool") or "", "when": when}.items() if v}


# ---------- 他定了 ----------
async def act(app: "App", goal_id: str, action: str, *, item_id: str | None = None, card_revision: int | None = None,
              request_id: str | None = None, retry_of: str | None = None) -> dict:
    """目标页的「替我做最后一步」（do）/「不要」（no）：和点卡同一条认领（proactive_exits.act 的 confirm，带端上详情里的
    item_id + card_revision + request_id）。卡还没出过（老数据）只出卡、回 item，不执行：他得先看到这一版再点。"""
    if action not in ("do", "no"):
        raise ValueError("action 取 do / no")
    g = app.loops._row(goal_id)
    ls = pending(app, g)
    if not ls:
        raise ValueError("这个目标没有在等你定的最后一步")
    if ls.get("taken") and not (ls["taken"] == "do" and action == "do"):  # 替你做了没办成的还能再点一次（卡上同样能），定过的不能反过来
        raise ValueError("这一步已经定过了")
    iid = ls.get("item_id")
    if not iid:
        item = _post(app, g, ls)
        if not item:
            raise RuntimeError("最后一步的卡没出成，稍后再试")
        if action == "do":  # 他还没见过这一版：只出卡，看过再点
            return {"item": item}
        iid = item["item_id"]
    exits = app.proactive_exits
    if action == "no":
        return await exits.act(iid, "no")
    if item_id is None:
        # 只带 goal_id + card_revision 认不出他看的是哪张卡：每交出一步都出一张新卡、版本都从 1 起，按 goal_id 现取会批准一个没看过的新动作
        from ..initiative.proactive_exits import UPDATE_APP_TO_CONFIRM

        raise ValueError(UPDATE_APP_TO_CONFIRM)
    if item_id != iid:
        raise ValueError("这个目标挂的已经不是这张卡了，请刷新后再看一眼")
    return await exits.act(iid, "confirm", card_revision=card_revision, request_id=request_id, retry_of=retry_of)


async def from_notice(app: "App", notice: dict, action: str, *, card_revision: int | None, request_id: str | None) -> dict:
    """接手通知卡上回写的两个按钮（_follow_up_notice）：confirm = 替我做最后一步，no = 不要。和最后一步那张卡、目标页的按钮是同一个决定：
    认领只落在最后一步那张卡上（两张卡、几台设备同时点也只做一次；同一个 request_id 重传取回原回执），定了之后两张卡一起收起（taken）。
    他在通知卡上看到的得是现在这一版（版本对不上回 stale_card，同点卡）；最后一步的卡先攒着还没出过的，这时出。回执同 proactive.card.act，item 是这张通知卡。"""
    from ..initiative.proactive_exits import UPDATE_APP_TO_CONFIRM

    exits, gid, nid = app.proactive_exits, notice["goal_id"], notice["item_id"]
    g = app.loops._row(gid)
    ls = _bound_step(app, g, notice)
    if action == "no":
        if notice["status"] == "new":
            if ls is not None and not ls.get("taken"):
                await act(app, gid, "no")
            else:  # 这张通知代理的那一步已经不在等他（目标续上了 / 换了一步 / 在别处定过）：只收起这张通知卡，不去定现在那一步
                exits.decline(notice, said="", via="card")
        return {"item": exits.get(nid)}
    if card_revision is None or not request_id:
        raise ValueError(UPDATE_APP_TO_CONFIRM)
    # 同 _claim 的顺序：先认请求去重（同一个 request_id 重传取回原回执，哪怕这张通知已经收起），再校验绑定
    replay = app.db.one("SELECT ack FROM proactive_action_requests WHERE request_id=?", (request_id,))
    if replay:
        from ..base.jsonx import loads_obj

        return {**loads_obj(replay["ack"], {}), "item": exits.get(nid)}
    if notice["status"] != "new" or notice["card_revision"] != card_revision or ls is None:
        # 已经收起的通知、版本对不上、或它代理的那一步已经换了：一律按过期卡拒，绝不按 goal_id 现取「现在等着的那一步」去执行
        return {"item_id": nid, "card_revision": card_revision, "request_id": request_id, "accepted": False, "reason": "stale_card", "item": exits.get(nid)}
    card = _card(app, ls.get("item_id")) or _post(app, g, ls)
    if not card:
        raise RuntimeError("最后一步的卡没出成，稍后再试")
    out = await exits.act(card["item_id"], "confirm", card_revision=card["card_revision"], request_id=request_id)
    return {**out, "item": exits.get(nid)}


def _bound_step(app: "App", g: dict, notice: dict) -> dict | None:
    """这张通知卡代理的那一步，现在还是不是目标在等他定的那一步：是就返回它，不是（目标续上了、交出了新的一步、通知是旧版没记绑定）返回 None。
    绑定按交出时刻（STEP_KEY）比：每次交出 last_step 整份换新、at 跟着变，所以同一个目标前后两步不会被认成同一步。"""
    from ..base.jsonx import loads_obj

    bound_at = loads_obj(notice.get("payload"), {}).get(STEP_KEY)
    if bound_at is None:  # 这一版之前改写的通知没记绑定：认不出它代理的是哪一步，按过期处理，他去最后一步那张卡或目标页上定
        return None
    current = pending(app, g)
    if not current or current.get("at") != bound_at:
        return None
    return current


def _card(app: "App", item_id: str | None) -> dict | None:
    """最后一步那张卡现在的样子；没出过、已经不在了返回 None。"""
    if not item_id:
        return None
    try:
        return app.proactive_exits.get(item_id)
    except KeyError:
        return None


def taken(app: "App", item_id: str, accepted: bool) -> bool:
    """卡被确认 / 说了不要（不管从卡、目标页还是聊天里回的）：记下来，目标结束。返回是不是这类卡。"""
    r = app.db.one("SELECT kind, goal_id FROM proactive_exits WHERE item_id=?", (item_id,))
    if not r or r["kind"] != KIND or not r["goal_id"]:
        return False
    gid = r["goal_id"]
    try:
        g = app.loops._row(gid)
    except KeyError:
        return True
    if (_state(g).get("last_step") or {}).get("taken"):
        return True
    _remember(app, gid, item_id=item_id, taken="do" if accepted else "no", taken_at=now())
    lang = i18n.effective(app)
    app.goals.add_update(gid, i18n.t("goal.update_last_step_do" if accepted else "goal.update_last_step_no", lang), "", source="proactive")
    if g["status"] == "active":
        app.goals.update(gid, status="completed" if accepted else "retired", celebrate=False)
    exits = getattr(app, "proactive_exits", None)
    if exits is not None:  # 接手通知卡跟着收起：卡上是这一步两个按钮的记成他定的那一样，还是「撤销」的记过期
        exits.settle_notices(gid, HANDOFF_NOTICE_KIND, accepted)
    return True


def install(app: "App") -> None:
    def on(ev: dict) -> None:
        if ev.get("event") != PROACTIVE_OFFER_ACTED:
            return
        p = ev.get("payload") or {}
        if not p.get("item_id") or p.get("action") not in ("accepted", "declined"):
            return
        try:
            taken(app, str(p["item_id"]), p["action"] == "accepted")
        except Exception:  # 后台事件：记日志，不影响发事件的一方
            log.exception("last step taken %s", p.get("item_id"))

    app.bus.observe(on)
    app.loops.refill.append(lambda: release(app))
