# 主动链路的出口（主动性设计 2026-11-11 §3–§5；接口 proto/CONTRACT.md「主动出口卡」）：判断之后只有三种出口——
# 做完的（后台做完，主聊天一张卡：看到了什么 / 做了什么 / 打开）、差一步的（备到付款 / 下单 / 对外发送前停下：一句话 + 确认）、
# 建议（拿不准他要不要：和别的卡一样进主聊天，「主动发现」里也列着）；外加一句话的通知（自建跟单 / 目标建了或收了、画像学到会改变做法的规律、模型出问题）。
# 都是同一个条目 Item，主聊天里是 presentation kind proactive_card。
# 不变量：要告诉他的每一件事，都在他当前对话最新的位置有一条他看得见的消息。卡进对话只有一条路：一件事一条消息，发在最新的位置（_post_card）——
# 新的一件事发一条；卡有更新就撤掉原来那条、同一条 item 重新发（bump）；主动消息关着 / 暂停时先存着的，放开时各发各的（flush）。
# 没有「并进当天那张卡」「几件合成一张」「在原处悄悄改内容」（用户 11-13：各自发，有进度就发；被软预算 / 安静时段存着的那几张，放开时合成一张发是例外，用户 Q12）：那几条路会把东西写进他已经看不到的消息里
# （11-12 线上：一天 15 项并进一张清空前的卡）。先前留下的多项卡照常显示，不再往里加。
# 软预算（用户 Q12，restraint.py）：滚动 24 小时非紧急的卡超过「少 / 正常 / 多」三档的条数、或在安静时段，先存着（held_reason），预算腾出来 / 时段结束后合成一张发（flush），紧急（timely）放行；总开关关着 / 暂停时也先存着。事照常做完，做完的结果不丢。没有两条之间的最小间隔。
# 反馈：按钮 open / confirm / go / undo / fix / wrong，次要按钮 = no（文字只用模型写的 dismiss，没写就没有；只收起这一张，同一件事再来消息照常判、照常发），
# 卡上固定的结构化操作只有一个：mute（卡的 mute 字段，文字「不再提醒」在界面文案表 locale.STRINGS "proactive.mute"；记下是哪一类，以后由模型对着清单认；不是卡的消息上也有这个选项：mute_message）。
# 卡上所有按钮文字都由模型生成，代码里没有写死的按钮 / 选项文案（没写出确认按钮的卡不出，宁可不出也不补一个字）。
# 他在主聊天里直接回「下」「这周不买」：不由程序认，开着的卡摘要在本轮上下文里（reply_tools.open_items_text），模型自己判断后调 proactivity.card_accept / card_decline，
# 和点按钮走同一个 accept / decline（UNIFY-SPEC §1）；有后果的两个工具只认用户本人这一轮的消息（reply_tools.source_error，UNIFY-SPEC §2）。
# 没有「连着几张没理就整类先静」「点过不要就多少天不提」这类程序规则（用户 11-13）。
# 用法：app.proactive_exits.post(exit="done", seen=…, did=…, button=("打开", "open"), …)；flush()；await act(item_id, action)；list(exit)
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
from typing import TYPE_CHECKING, Callable

from ..base import card_result, design, locale as i18n
from ..base.turn_context import CURRENT_SESSION
from . import card_guard, card_state, proactive_dont, restraint
from . import proactive_ledger as ledger
from . import proactive_settings as ps
from ..chat import user_input, user_text
from ..base.proposal_handlers import ProposalHandlers
from ..store.db import dumps, missing_table, new_id, now
from ..jobs import bg
from ..runtime import vars as vars_
from ..base.jsonx import loads_obj, sql_meta
from ..store.events import DELTA_PRESENTATION, PROACTIVE_OFFER_ACTED, PROACTIVE_OFFER_READY, PROACTIVE_WORK_DONE
from ..base.rpc_base import Route, RpcError

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.events import EventBus

log = logging.getLogger("pam.proactive_exits")
_SIDE_PENDING: set[asyncio.Task] = set()

KIND = "proactive_card"
UPDATED = "proactive.card.updated"
EXITS = ("done", "one_step", "suggest", "notice")
ACTIONS = ("open", "confirm", "go", "undo", "fix", "ack", "wrong", "renew", "retry")
# 选项原则（用户 11-16：两个选项都是「不对」「不用管」，对的话没处点）：任何一组选项里必须有一个肯定项（open / confirm / go / ack / fix / retry…），
# 「不对」（wrong）、次要的 no、「不再提醒」（mute）都是否定项，不能单独成组；没有肯定项就不出卡上的按钮、只给文字（用户随时可以在输入框直接回）。
# 按钮文字（用户 11-17，说过很多遍）：卡上的按钮和选项没有任何固定文案，文字全由模型出卡时写（button / no 字段）；动作（action）是结构化的。
# 模型没写的按钮不显示（label 为空 = 没有这个按钮，次要按钮也跟着不出）；代码里不留「打开」「知道了」「撤销」这类兜底字。唯一固定的是 mute（不再提醒，结构化操作）。
# 例外只有一处（CORE-207）：「做完了、能打开一份成果」的卡，按钮字模型没写就兜底成本地化的「查看」/「Open」——空字串在端上等于没有按钮，
# 一张「做完了」的卡却点不开成果，比多一个字更糟。别的动作（ack / undo / confirm…）照旧：没写字就没有按钮。
NEGATIVE_ACTIONS = ("wrong",)
# 只有这两个动作会替他去办事：必须带端上展示过的 card_revision 和一次点击的 request_id，按认领时冻结的 action_snapshot 执行（开发清单工单 C）
EXECUTE_ACTIONS = ("confirm", "go")
UPDATE_APP_TO_CONFIRM = "这个版本的 App 不能再替你确认卡上的事了，请更新 App 后在卡片上查看完整操作再确认"
NEEDS_REVIEW = "needs_review"  # 历史卡（card_revision=0、没有 action_snapshot）：端上先调 proactive.card.review 拿到第 1 版再点
STATUSES = ("new", "acted", "declined", "undone", "expired")
SCHEMA = """
CREATE TABLE IF NOT EXISTS proactive_exits (
  item_id TEXT PRIMARY KEY, exit TEXT NOT NULL, seen TEXT NOT NULL DEFAULT '', did TEXT NOT NULL DEFAULT '',
  button_label TEXT NOT NULL DEFAULT '', button_action TEXT NOT NULL DEFAULT '', dismiss_label TEXT, why TEXT NOT NULL DEFAULT '',
  topic TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '', timely INTEGER NOT NULL DEFAULT 0,
  do TEXT NOT NULL DEFAULT '', work_id TEXT, artifact_id TEXT, goal_id TEXT, job_id TEXT, payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'new', held_reason TEXT, presentation_id TEXT, message_id TEXT, said TEXT,
  created_at REAL NOT NULL, delivered_at REAL, acted_at REAL,
  run_state TEXT, run_note TEXT, run_refs TEXT, updated_at REAL, side_session_id TEXT,
  card_revision INTEGER NOT NULL DEFAULT 0, action_snapshot TEXT, active_attempt_id TEXT, deleted_at REAL);
CREATE INDEX IF NOT EXISTS ix_proactive_exits_status ON proactive_exits(status, exit, created_at);
CREATE INDEX IF NOT EXISTS ix_proactive_exits_msg ON proactive_exits(message_id);
CREATE TABLE IF NOT EXISTS proactive_action_attempts (
  attempt_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, card_revision INTEGER NOT NULL,
  snapshot TEXT NOT NULL, session_id TEXT NOT NULL, message_id TEXT NOT NULL,
  via TEXT NOT NULL, state TEXT NOT NULL,
  refs TEXT NOT NULL DEFAULT '{}', reason_code TEXT, retry_of TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_proactive_attempts_item ON proactive_action_attempts(item_id, created_at);
CREATE INDEX IF NOT EXISTS ix_proactive_attempts_retry ON proactive_action_attempts(retry_of);
CREATE UNIQUE INDEX IF NOT EXISTS ux_proactive_attempts_click_msg ON proactive_action_attempts(message_id) WHERE via='click';
CREATE UNIQUE INDEX IF NOT EXISTS ux_proactive_attempts_initial ON proactive_action_attempts(item_id, card_revision) WHERE retry_of IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_proactive_attempts_retry ON proactive_action_attempts(retry_of) WHERE retry_of IS NOT NULL;
CREATE TABLE IF NOT EXISTS proactive_action_requests (
  request_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, card_revision INTEGER NOT NULL,
  action TEXT NOT NULL, retry_of TEXT, attempt_id TEXT NOT NULL, ack TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_proactive_requests_attempt ON proactive_action_requests(attempt_id);
"""
SIDE_FIRST = 3  # 旁聊开头这几句里认是不是在办某张卡；聊开了再说的多半是别的
SIDE_SURE = (6, 0.5)  # 他的话和卡上要做的事共有 ≥6 个三字片段、且占较短一方一半以上：直接挂上；有一点重合的交给模型挑
RUN_LABEL = {"queued": ("排队中", "Queued"), "running": ("在做", "Working on it"), "done": ("办成了", "Done"), "failed": ("没办成", "Didn't get done"),
             "closed": ("已经办好了", "Already taken care of")}
OVERLAP_SAME = 0.6  # 同一来源的两条「看到了」字面重合到这个比例才算同一件事；说法不同的交给判断看已发的卡（exit=update）
OPEN_SQL = "(status='new' OR (status='acted' AND run_state IN ('queued','running')))"  # 还开着的卡：没处理的，或确认了还在做的
# 事情还没了结的卡：问了他还没回、备好了还没发出去、他点了还在办（做完已经给过他的不算；同 proactive_triggers.PRIOR 的 open）
PENDING_SQL = "((status='new' AND (exit!='done' OR delivered_at IS NULL)) OR (status='acted' AND run_state IN ('queued','running')))"
KIND_LABELS = {"event:message": ("别人发来的消息", "Messages to you"), "event:order": ("订单和快递", "Orders and deliveries"), "event:notice": ("App 通知", "App notifications"), "event": ("消息和通知", "Messages and alerts"),
               "media": ("相册里的新照片", "New photos"), "material": ("新文件和资料", "New files and material"), "calendar": ("日程临近", "Upcoming events"),
               "reaction": ("你的反应", "Your reactions"), "feed": ("外部信息", "Outside news"), "background": ("新了解到的你", "New things about you"),
               "studying": ("目标简报", "Goal briefings")}
OPEN = {"model": "settings.models", "source": "settings.data_sources", "permission": "settings.permissions"}
HEAD = {"done": ("做了", "Did"), "one_step": ("备好了", "Ready"), "suggest": ("建议", "Suggest"), "notice": ("", "")}
SELF_GOALS = "proactive.self_goals"  # kv：[{goal_id, until, at}]：Familiar 自己建的目标（主动性设计 §5：他答应了、有日期的事），到期自动收
NOT_TEST = " AND payload NOT LIKE '%\"test\": true%'"  # 测试注入的条目（payload.test）不算他的：不进克制统计、不挡真实的事
MODEL_NOTICE = "proactive.model_notice"  # kv：{key: at}：模型出过的问题说过了没有（同一个问题只说一次，好了就清掉）
MODELS_UPDATED = "models.updated"  # model_sources.EVENT：模型来源变了；这里写字面量，不 import model_sources
_TOPIC_MAX = 40


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def _lines(s: str) -> str:
    """「做了」逐行清洗（去记号），换行留着：最后一步的四行（last_step.py）在卡上一行一样。"""
    return "\n".join(x for x in (user_text.clean(line) for line in str(s or "").splitlines()) if x)


def _topic_title(s: str) -> str:
    """卡片短标题：为省略号留位置，在词边界收短，并丢掉截断后悬空的括号。"""
    text = str(s or "").strip()
    if len(text) < _TOPIC_MAX or (len(text) <= _TOPIC_MAX and text.endswith("…")):
        return text
    # 只看旧入口能留下的前 40 字，再统一按 39 字边界收短：旧库的 topic[:40] 与同一条完整新输入得到同一个标题。
    sample = text[:_TOPIC_MAX]
    clipped = user_text.fit(sample, _TOPIC_MAX - 1, "en").removesuffix("…")
    if not clipped:  # 没有任何词/标点边界的长标识，至少保留可辨认的开头，不能只剩一个省略号。
        clipped = sample[:_TOPIC_MAX - 1]
    pairs = {"(": ")", "（": "）"}
    stack: list[tuple[str, int]] = []
    for i, char in enumerate(clipped):
        if char in pairs:
            stack.append((char, i))
        elif stack and pairs[stack[-1][0]] == char:
            stack.pop()
    if stack:
        before = clipped[:min(i for _, i in stack)]
        # 标题从括号开头、fit 只留下开括号时，改用括号里的可辨认前缀，不能退化成单独一个省略号。
        clipped = before or sample[:_TOPIC_MAX - 1].lstrip("(（ \t\r\n")
    clipped = clipped.rstrip(" \t\r\n,，、:：;；—–-.。!?！？")
    return (clipped or sample[:_TOPIC_MAX - 1].lstrip("(（ \t\r\n")) + "…"


def _topic_key(s: str) -> str:
    """查重键：收短函数的输出可再次输入；旧 40 字库行即使末尾空格被 strip，也和同一长标题匹配。"""
    return _norm(_topic_title(s).removesuffix("…"))


def _shown_topic(row: dict) -> str:
    """从接手通知或产物说明里还原旧卡头，不改变查重键和确认时的执行快照。"""
    topic = row["topic"]
    if not topic or (len(topic) != _TOPIC_MAX and not topic.endswith("…")):
        return topic
    prefix = topic.removesuffix("…").rstrip()
    seen = row["seen"] or ""
    match = (re.fullmatch(r"你在.+?里做到一半的「(.+)」", seen)
             or re.fullmatch(r"“(.+)”, left half done in .+", seen)
             or re.match(r'^[「『"](.+?)[」』"]\s*[:：]', row["did"] or ""))
    if match and prefix and match[1].startswith(prefix):
        return match[1]
    return _topic_title(topic)


def card_limit(key: str, en: bool = False) -> int:
    """主动卡上给他看的两行的长度上限（policies/proactive.toml [card]，英文实例叠加 [card.en]，热改）；口径见 user_text.measure。"""
    d = {"seen_max_chars": (60, 160), "say_max_chars": (80, 220)}[key]
    v = ps.pol().get(f"card.en.{key}" if en else f"card.{key}", d[1 if en else 0])
    return int(v) if isinstance(v, (int, float)) and v > 0 else d[1 if en else 0]


def fit_say(s: str, en: bool = False, key: str = "say_max_chars") -> str:
    """模型写给他看的那一句（key=seen_max_chars 时是「看到了」那一行）收到上限以内：在句子、分句、词的边界上收（user_text.fit），不硬截。"""
    s = user_text.clean(s)
    return user_text.fit(s, card_limit(key, en), "en" if en else "zh") or s


def from_text(frm: dict | None, en: bool = False) -> str:
    """来路（这件事是哪项功能看到的、在哪、什么时候）写成给模型的几行输入；哪一项没有就没有那一行，全没有返回「（没有记录）」。"""
    f = frm or {}
    rows = [(("Feature that noticed it", "哪项功能看到的"), f.get("feature")), (("Where it was seen", "在哪看到的"), f.get("where")),
            (("When", "什么时候"), f.get("when"))]
    return "\n".join(f"- {k[0 if en else 1]}{': ' if en else '：'}{v}" for k, v in rows if v) or ("(none recorded)" if en else "（没有记录）")


def from_line(frm: dict | None, en: bool = False) -> str:
    """卡上「来自：…」那一行：功能名 · 在哪（只到 App / 工具 / 数据来源，不带会话名）· 什么时候。代码按触发记录拼，不让模型写。"""
    f = frm or {}
    bits = [str(x) for x in (f.get("feature"), f.get("place"), f.get("when")) if x]
    return (("From: " if en else "来自：") + " · ".join(bits)) if bits else ""


def first_sentence(s: str, n: int = 80) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    m = re.match(r"(.+?[。！？!?；;])", s)
    return ((m.group(1) if m else s)[:n]).strip()


class ProactiveExits:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus", session_store):
        self.app, self.sessions = app, session_store
        self.menu_fn = None  # (item, mutable) -> 「⋯」菜单项；app 装好后接 chat.card_menu.for_item（同层依赖不新增）
        self.db, self.cfg, self.bus = db, cfg, bus
        self._housekeep_lock = threading.Lock()
        self.proposal_handlers = ProposalHandlers()  # 提议确认卡（改 AGENTS.md、开持续推进…）的处理方法；登记在应用装配时（entry/app_wiring.build_proposals）
        self._wait: set[str] = set()  # 这一轮模型说「要等他回话」的卡（waiting）
        # 点了「确认 / 就这么办」之后这件事做到哪（卡上那一行状态）：run_state ∈ queued / running / done / failed，run_note 一句原因，
        # run_refs = {"_turn": {state, note}, <手机任务 / 浏览器任务 id>: {kind, state, note}}：前台回合和它派出去的事都收尾了才定「办成了 / 没办成」
        # updated_at：同一件事的后续消息改过这张卡（update_card）。run_state=closed：这件事在别处办成了（task_done 收齐），卡上写「已经办好了」
        # side_session_id：他没点卡、在这条旁聊里自己办这件事（match_side 挂上）：卡写「在做：在旁聊里办」，端上能从卡跳过去
        self.db.ensure(SCHEMA, {"proactive_exits": {"run_state": "TEXT", "run_note": "TEXT", "run_refs": "TEXT", "updated_at": "REAL",
                                                    "side_session_id": "TEXT", "card_revision": "INTEGER NOT NULL DEFAULT 0",
                                                    "action_snapshot": "TEXT", "active_attempt_id": "TEXT", "deleted_at": "REAL"}})
        bus.observe(self._on_event)

    def _t(self, zh: str, en: str) -> str:
        return en if self.cfg.language == "en" else zh

    def program_button(self, action: str) -> tuple[str, str]:
        """程序直接发的卡（自建跟进 / 目标、接过来的目标、没处理成的重试、模型或数据源要去设置）没有模型写字：按钮字用固定文案，否则端上不画按钮、卡上点不了。"""
        return i18n.t(f"card.button.{action}", self.cfg.language), action

    # ---------- 收结果 ----------
    def _on_event(self, ev: dict) -> None:
        name, p = ev.get("event"), ev.get("payload") or {}
        try:
            if name == PROACTIVE_WORK_DONE:
                self._from_work(p)
                self._settled(p.get("work_id"))
            elif name == PROACTIVE_OFFER_READY:
                self._from_offer(p)
                self._settled(p.get("work_id"))
            elif name == ps.SETTINGS_UPDATED:
                self.flush()
            elif name == MODELS_UPDATED:
                self.sync_model_cards()
        except Exception:  # 后台事件：记日志，不影响发事件的一方
            log.exception("proactive exit on %s", name)

    def _brief(self, wid: str | None) -> dict:
        tr = getattr(self.app, "proactive", None)
        if not wid or tr is None:
            return {}
        try:
            w = tr.get_work(wid)
        except KeyError:
            return {}
        if w["status"] == "cancelled" and w.get("reason_code") != "skipped":  # 这件事在别处办成了、单被收掉（T-210）：做出来的也不再出卡（判断后没做 skipped 的不算：它只跟上了一件事时照出卡）
            return {"_cancelled": True}
        return {**w["brief"], "_kind": w["brief"].get("signal") or w["kind"], "_origin": w["origin"], "_title": w["trigger"].get("title") or ""}

    def _from_work(self, p: dict) -> dict | None:
        """做完的：proactive_work 做出产物（artifact_id）或只建了跟进（follow，T1 跟住一单）。多步计划的中间步（channel=goal）不进主聊天。"""
        if str(p.get("channel") or "main") == "goal":
            return None
        b = self._brief(p.get("work_id"))
        if b.get("_cancelled"):
            return None
        seen = b.get("seen") or b.get("_title") or p.get("title") or ""
        f, aid = p.get("follow") or {}, p.get("artifact_id")
        track = (self._t(f"跟上了「{f['title']}」", f"Following \"{f['title']}\"") + (self._t(f"，{f['done_when']}为止", f" until {f['done_when']}") if f.get("done_when") else "")
                 if f.get("created") else "")
        en = self.cfg.language == "en"
        if aid:
            say = user_text.fit(user_text.clean(p.get("summary") or ""), card_limit("say_max_chars", en), "en" if en else "zh", 1)
            did = self._t(f"「{p.get('title')}」：", f"\"{p.get('title')}\": ") + say + (self._t(f"；{track}", f"; {track}") if track else "")
            # 打开那份成果的按钮字：判断那一步（proactive_judge 的 button）写的；没写（空串 / 只有空白）就同时区兜底成「查看」/「Open」
            # （CORE-207：label 为空端上就不画按钮，做完了的卡点不开成果；走 _t 这一条 i18n 通道，不写死单语言）
            button = (str(b.get("button") or "").strip() or self._t("查看", "Open"), "open")
        elif track:
            did, button = track, self.program_button("undo")
        else:
            return None
        return self.post(exit="done", seen=seen, did=did, button=button, why=self._why(b), topic=b.get("topic") or p.get("title") or "",
                         kind=b.get("_kind") or p.get("trigger_kind") or "", origin=b.get("_origin") or "", timely=b.get("priority") == "high",
                         work_id=p.get("work_id"), artifact_id=aid, goal_id=p.get("goal_id"), job_id=(f or {}).get("job_id"),
                         payload={"test": True} if b.get("test") else None)

    def _from_offer(self, p: dict) -> dict | None:
        """差一步的：只读核实完、提议写好（proactive_work._run_offer）。"""
        b = self._brief(p.get("work_id"))
        from .proactive_work import offer_action

        if b.get("_cancelled"):
            return None
        action = offer_action(p)
        if action is None:
            raise ValueError("确认提议无效")
        seen = b.get("seen") or (f"{p.get('actor')}：{p.get('body')}" if p.get("actor") and p.get("body") else p.get("topic") or "")
        return self.post(exit="one_step", seen=seen, did=fit_say(action["text"], self.cfg.language == "en"), button=(action["yes"], "confirm"),
                         dismiss=action["no"] or None,  # 次要按钮只用模型写的；没写就没有，卡上固定留的只有 mute（不再提醒）
                         why=self._why(b), topic=p.get("topic") or b.get("topic") or "", kind=b.get("_kind") or p.get("cls") or "event",
                         origin=p.get("origin") or b.get("_origin") or "", timely=b.get("priority") == "high", work_id=p.get("work_id"), do=action["do"],
                         payload={**{k: p.get(k) for k in ("conversation", "actor", "app", "body") if p.get(k)}, **({"test": True} if b.get("test") else {})})

    def _why(self, b: dict) -> str:
        """卡上「来自」一行：判断时记下的来路（brief.from）；老工作单没记的退回触发标题。之前办过的前面带一句上次的情况。"""
        t = str(b.get("_title") or "").strip()
        line = from_line(b.get("from"), self.cfg.language == "en") or (self._t(f"来自：{t[:40]}", f"From: {t[:40]}") if t else "")
        return self.last_note((b.get("again") or {}).get("last"), line)

    def last_note(self, last: str | None, why: str = "") -> str:
        """之前办过 / 提过、这次照常发起的（判断层 brief.again）：卡的来源行带一句上次的情况。"""
        note = self._t(f"上次 {last}", f"Last time: {last}") if last else ""
        return self._t("。", ". ").join(x for x in (note, why) if x)

    # ---------- 出口 ----------
    def post(self, *, exit: str, seen: str, did: str, button: tuple[str, str], dismiss: str | None = None, why: str = "", topic: str = "",
             kind: str = "", origin: str = "", timely: bool = False, work_id: str | None = None, artifact_id: str | None = None,
             goal_id: str | None = None, job_id: str | None = None, do: str = "", payload: dict | None = None, own: bool = False,
             fresh: bool = False) -> dict | None:
        """记一条出口，进主聊天（建议也进；「主动发现」照常列着）：在对话最新的位置新发一条（主动消息关着 / 暂停时先存着，放开了发）。
        同一件事（kind + 主题）的卡还开着就改那张卡并挪到最新，不另出一张（一批里同一件事的几句话也只有一张）；已经了结的不挡这一张。
        own=True：目标自己的结果（接过来的目标的最后一步，last_step.py），不看主动消息模块开没开。
        fresh=True：重放（proactive.replay 不看之前办过的），不按同名改旧卡。"""
        if exit not in EXITS or button[1] not in ACTIONS:
            raise ValueError(f"exit 取 {EXITS}，button.action 取 {ACTIONS}")
        if button[1] in NEGATIVE_ACTIONS:  # 主按钮不能是否定项：肯定项「知道了」当主按钮，原来的「不对」退到次要位置（点了撤回这条认知）
            button, dismiss = ("", "ack"), dismiss or button[0]  # 肯定项（知道了）的文字模型没写：没有主按钮，原来的「不对」也不单独出
        mods = getattr(self.app, "modules", None)
        if not own and mods is not None and not mods.enabled("proactive"):
            return None
        seen, did, guarded = card_guard.guard(self.app, kind=kind, origin=origin, seen=seen, did=did, en=self.cfg.language == "en")
        if guarded:  # 提示词要求过、模型还是写了金额 / 账号 / 工具名：这一行降级成不展示细节（S-07）；只记命中的种类，不记原文
            log.warning("主动卡文案含金额 / 账号 / 工具名，已降级为不展示细节：%s（%s）", topic[:20], guarded)
            payload = {**(payload or {}), "guarded": guarded}
        test = bool((payload or {}).get("test"))
        if exit != "notice" and not fresh and (old := (self._same(kind, topic, test) if topic else None) or self._same_origin(origin, seen, test, work_id)):
            # 同一件事的后续消息：改这张还开着的卡，不另出一张。换内容就整张换（标题、按钮、工单跟正文一起），不留半新半旧。
            # 例外：这张卡已经发到他眼前，而「去做什么」（do / did）换了——端上旧快照点下去发的是同一个 item_id，执行的是库里现在的
            # do：同一个 ID 就成了「看到的是 A、做的却是 B」。这时按新的一件事另发一条（旧卡留着，点它还是它写着的那件事）。
            same = exit == old["exit"]
            updated = self.update_card(old["item_id"], seen=seen, did=did if same else "", do=do if same else "",
                                       swap=dict(topic=topic, button=button, dismiss=dismiss, work_id=work_id, why=why) if same else None)
            if updated:
                return updated
        iid = new_id("pci")
        with self.db.write() as c:
            c.execute("INSERT INTO proactive_exits(item_id,exit,seen,did,button_label,button_action,dismiss_label,why,topic,kind,origin,timely,do,work_id,"
                      "artifact_id,goal_id,job_id,payload,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (iid, exit, user_text.clean(seen)[:300], _lines(did)[:600], button[0][:20], button[1],
                       (dismiss or None) and dismiss[:20], why[:120], _topic_title(topic), kind[:40], origin[:120], int(bool(timely)), do[:800], work_id, artifact_id,
                       goal_id, job_id, dumps(payload or {}), "new", now()))
            inserted = c.execute("SELECT * FROM proactive_exits WHERE item_id=?", (iid,)).fetchone()
            c.execute("UPDATE proactive_exits SET card_revision=1, action_snapshot=? WHERE item_id=?",
                      (dumps(self.build_snapshot(dict(inserted))), iid))
        self._surface(iid)
        self._emit(iid)
        return self.get(iid)

    def _same(self, kind: str, topic: str, test: bool = False) -> dict | None:
        """同一类、同一主题、事情还没了结的那张卡（问了他还没回的、备好了还没发出去的、他点了还在办的）；做完给过他的、他处理过的不算，不看过了几天。
        测试注入的条目不挡他真实的事（test=False 时不看 payload.test 的）。"""
        # 新卡落库前会把 40 字硬截标题收在词边界；查重也走同一形态，否则同一条 40 字标题会因“原文 vs 收短标题”失配而重复出卡。
        t = _topic_key(topic)
        mine = "" if test else NOT_TEST
        for r in self.db.all(f"SELECT * FROM proactive_exits WHERE kind=? AND exit!='notice' AND {PENDING_SQL}{mine} ORDER BY created_at DESC LIMIT 50", (kind,)):
            if _topic_key(r["topic"]) == t and (r["status"] == "new" or not self.gone(r)):  # 兼容库里旧的 40 字硬截标题；没处理、已经不在对话里的照样认
                return self._out(r)
        return None

    def _same_origin(self, origin: str, seen: str, test: bool = False, work_id: str | None = None) -> dict | None:
        """同一个来源（同一个短信号码 / 同一个 App 的通知）又来一条、说的几乎是同一件事：还开着的那张卡。主题名不同（模型两次起名不一样）也认。
        例外：同一批判断拆出的兄弟事件（同一条消息里的两件事，seen 当然一样）是两件事，不并。"""
        from ..base.textsim import overlap

        if not origin.startswith("event:") or not seen:
            return None
        for r in self.open_cards(test, origin=origin):
            if overlap(seen, r["seen"]) >= OVERLAP_SAME and not self._siblings(work_id, (self.db.one("SELECT work_id FROM proactive_exits WHERE item_id=?", (r["item_id"],)) or {}).get("work_id")):
                return r
        return None

    def _batch(self, wid: str | None) -> str:
        """这张工单的触发属于哪一批判断：拆出来的另一件事记着 part_of（第一件的触发），第一件自己就是这一批的根。查不到返回 ""。"""
        if not wid:
            return ""
        r = self.db.one("SELECT t.trigger_id AS tid, t.payload AS payload FROM proactive_work w JOIN proactive_triggers t ON t.trigger_id=w.trigger_id WHERE w.work_id=?", (wid,))
        return (str(loads_obj(r["payload"], {}).get("part_of") or "") or r["tid"]) if r else ""

    def _siblings(self, a: str | None, b: str | None) -> bool:
        """两张不同的工单是不是同一批判断拆出来的两件事。"""
        return bool(a and b and a != b and (batch := self._batch(a)) and batch == self._batch(b))

    @staticmethod
    def is_open(it: dict) -> bool:
        p = it.get("progress") or {}
        return it["status"] == "new" or (it["status"] == "acted" and p.get("state") in ("queued", "running"))

    def gone(self, r: dict) -> str:
        """这张卡现在还在不在他的对话里：""（在；或者本来就不进聊天、还没发出去）/ "deleted"（那条消息或那张卡被删了）/
        "cleared"（留在他清空掉的那段对话里；清空不带任何消息到新界面）。以 chat.history 现在返回的范围为准（chat_clear.shown），只看库里现在的样子、不另记状态：
        哪条路径删的、升级前删的都一样算。不在了的卡不算「还开着」：不给判断当成已经发给他的、不往上并新消息、不就地改（他看不到）。"""
        if not r.get("message_id") or not r.get("presentation_id"):
            return ""
        from ..chat import chat_clear

        if not self.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (r["message_id"],)) or not self.db.one(
                "SELECT 1 AS x FROM presentations WHERE presentation_id=?", (r["presentation_id"],)):
            return "deleted"
        return "" if chat_clear.shown(self.app, r["message_id"]) else "cleared"

    def pending_cards(self, limit: int) -> list[dict]:
        """差一步 / 建议卡里还在等他拍板的（没处理、点了就是去办、已经发进他对话里的），新的在前。"""
        from ..chat import chat_clear

        sid = self.sessions.main_session_id()
        return self.db.all(
            "SELECT e.* FROM proactive_exits e JOIN messages m ON m.message_id=e.message_id"
            " JOIN presentations p ON p.presentation_id=e.presentation_id"
            " WHERE e.status='new' AND e.exit IN ('one_step','suggest') AND e.button_action IN ('confirm','go')"
            f" AND NOT COALESCE({sql_meta('e.payload', '$.test')},0) AND m.session_id=? AND m.created_at>?"
            " ORDER BY e.created_at DESC LIMIT ?", (sid, chat_clear.cut(self.db, sid), limit))

    def mark_deleted(self, *, message_ids=(), presentation_ids=()) -> int:
        """他在聊天里删了这些消息 / 卡：记下删除时间（deleted_at），没处理的主动卡由此进入冷却（见 cooling）。
        只记没处理（new）且还没记过的；清空对话不走这里（清空不是「不想要」）。返回记了几张。"""
        ms, ps_ = [m for m in message_ids if m], [x for x in presentation_ids if x]
        if not ms and not ps_:
            return 0
        conds, args = [], []
        if ms:
            conds.append(f"message_id IN ({','.join('?' * len(ms))})")
            args += ms
        if ps_:
            conds.append(f"presentation_id IN ({','.join('?' * len(ps_))})")
            args += ps_
        with self.db.write() as c:
            return c.execute(f"UPDATE proactive_exits SET deleted_at=? WHERE status='new' AND deleted_at IS NULL AND ({' OR '.join(conds)})",
                             (now(), *args)).rowcount or 0

    def cooling(self, r: dict) -> float:
        """他亲手删掉的没处理的卡还在冷却里：返回冷却到的时间戳，否则 0。冷却内同一件事不再改好重发（删 = 现在不想要）。
        deleted_at 缺值（升级前删的、清空的、从没删过）一律视为未删：照旧「改好重新发」。冷却天数 policies/proactive.toml [backoff] deleted_card_cooldown_days，0 = 不冷却。"""
        at = r.get("deleted_at")
        days = float(ps.pol().get("backoff.deleted_card_cooldown_days", 7) or 0)
        if not at or days <= 0 or r.get("status") != "new":
            return 0
        until = float(at) + days * 86400
        return until if now() < until else 0

    def open_cards(self, test: bool = False, origin: str | None = None, limit: int = 8) -> list[dict]:
        """还开着的卡（没处理的，或确认了还在做的；通知类不算；已经不在他对话里的不算），新的在前，最多 limit 张（不按天数截）：
        给判断看「已经发过他的」、给同来源合并、给办成了收齐用。"""
        card_state.reconcile(self.app)
        mine = "" if test else NOT_TEST
        rows = self.db.all(f"SELECT * FROM proactive_exits WHERE exit!='notice' AND {OPEN_SQL}{' AND origin=?' if origin else ''}{mine}"
                           f" ORDER BY created_at DESC LIMIT {int(limit) * 4}", (origin,) if origin else ())
        return [self._out(r) for r in rows if not self.gone(r)][:int(limit)]

    def update_card(self, iid: str, *, seen: str = "", did: str = "", do: str = "", button: str = "", why: str = "", urgent: bool = False,
                    swap: dict | None = None) -> dict | None:
        """同一件事来了新消息（T-212）：改这张还开着的卡（看到了换成最新那条，没处理的卡连做法一起换），然后把它挪到对话最新的位置
        （bump：还是同一张，通知照这张卡的级别；urgent 升成要紧的）。没有「只在原处改、不挪」的用法：改了他就得在最新的位置看得到；
        内容和卡上一样也照挪（同一件事又来了就让他在最新位置看到）。返回里带 moved（False：主动消息关着 / 暂停，先不发）。
        卡已经不在他的对话里（gone）：还没处理的改好重新发到最新；他点过、正在办的不改（返回 None）。他亲手删掉的卡（deleted）新给的 do/did/按钮直接写进原卡（升 card_revision、重建 action_snapshot，旧快照点击被 _claim 以 stale_card 拒绝）；清空聊天留下的（cleared）已发出的卡改「去做什么」返回 None，调用方另起一单。卡已经处理过 / 收掉了返回 None。
        swap（post 并卡时给）：{topic, button=(文字, 动作), dismiss, work_id, why}，没点的卡把这几项跟正文一起换成新的，不留半新半旧。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r or not self.is_open(self._out(r)):
            return None
        gone = self.gone(r)
        if gone and r["status"] != "new":
            return None
        if gone == "deleted" and self.cooling(r):  # 他自己删的卡在冷却内：同一件事来了新消息也不改好重发（S-22）
            log.info("同一件事有新消息，但他删过那张卡，冷却中，不重发：%s", iid)
            return None
        fresh = r["status"] == "new"
        sets = {"seen": user_text.clean(seen)[:300] if seen else r["seen"],
                "did": _lines(did)[:600] if did and fresh else r["did"],
                "do": do[:800] if do and fresh else r["do"],
                "button_label": button[:20] if button and fresh and r["exit"] == "one_step" else r["button_label"],
                "why": why[:120] if why else r["why"]}
        if swap and fresh:  # 并进来的是另一个说法的新卡：标题、按钮、次要按钮、工单跟正文一起换（这几项新卡没写的保留旧的）
            if swap.get("topic"):
                sets["topic"] = _topic_title(swap["topic"])
            if swap.get("button") and swap["button"][0]:
                sets["button_label"], sets["button_action"] = swap["button"][0][:20], swap["button"][1]
            sets["dismiss_label"] = (swap.get("dismiss") or "")[:20] or None
            sets["work_id"] = swap.get("work_id") or r["work_id"]
            sets["why"] = (swap.get("why") or "")[:120] or sets["why"]
        if fresh and r["delivered_at"] and gone != "deleted":
            # 清空聊天后「主动发现」仍能打开旧卡，其他设备也可能持有快照，改了「去做什么」会让旧快照点出新做法：返回 None，调用方另起一单。
            # 他亲手删掉的卡不在此保护：新的 do/did/按钮写进原卡并升 card_revision、重建 action_snapshot，
            # 持有旧快照的端点击时被 _claim 以 stale_card 拒绝（冷却见上面的 cooling）。
            protected = ("do", "button_action", "button_label") if r["exit"] == "done" else ("do", "did", "button_action", "button_label")
            if any(sets.get(k, r[k]) != r[k] for k in protected):
                return None
        if any(sets[k] != r[k] for k in sets):
            pl = loads_obj(r["payload"], {})
            pl["updates"] = [*(pl.get("updates") or [])[-4:], {"at": int(now() * 1000), "seen": r["seen"]}]
            snapshot = dumps(self.build_snapshot({**r, **sets, "payload": dumps(pl)}))  # 任一可见字段变了就升版，快照跟着这一版重建
            with self.db.write() as c:
                c.execute(f"UPDATE proactive_exits SET {', '.join(f'{k}=?' for k in sets)}, payload=?, updated_at=?, card_revision=card_revision+1,"
                          " action_snapshot=? WHERE item_id=?",
                          (*sets.values(), dumps(pl), now(), snapshot, iid))
        moved = self.bump(iid, urgent=urgent)
        if not moved and not r["presentation_id"] and fresh:  # 还没进过聊天的（以前只列在「主动发现」的建议、被挡着先存着的）：现在发到最新，仍被挡着就接着存
            self._surface(iid)
            moved = bool(self.db.one("SELECT presentation_id FROM proactive_exits WHERE item_id=?", (iid,))["presentation_id"])
        name = r["topic"] or sets["seen"][:20]
        if gone:
            log.info("同一件事有新消息，那张卡已经不在他的对话里：%s（%s，%s）", "重新发到最新" if moved else "先存着，能发的时候再发", name, iid)
        else:
            log.info("同一件事有新消息，改了卡%s：%s（%s）", "，挪到最新" if moved else "（主动消息关着 / 暂停：没挪）", name, iid)
        if not moved:
            self._publish_card_change(iid)
        return {**self.get(iid), "moved": bool(moved)}

    def bump(self, iid: str, urgent: bool = False) -> bool:
        """这张卡有了更新：挪到对话最新的位置。还是同一张——库里还是这一条，原来那条消息撤掉（那条里还有别的项就只去掉这一项），不在原处留东西、不多出一张。
        通知照这张卡的级别（要紧的站外推一次，其余照普通的主动消息）；urgent=True（这次是要紧的新情况）把这张卡升成要紧的。
        原来那条已经不在他的对话里（他删了 / 留在清空掉的那段里）：直接重新发到最新。还没发出去的不动（节制放开时发的就是最新内容）。
        主动消息关着 / 暂停时：还看得见的卡不挪（已经就地改过）；看不见的先存着，放开时由 flush 发。安静时段里照挪，只是不响通知。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r or not r["message_id"] or not r["presentation_id"]:
            return False
        gone = self.gone(r)
        if urgent and not r["timely"]:
            with self.db.write() as c:
                c.execute("UPDATE proactive_exits SET timely=1 WHERE item_id=?", (iid,))
        ask = self._proposal_session(r)  # 提议卡：不受节制，照发回发起它的会话
        if blocked := (None if ask else self._gate(bool(r["timely"]) or urgent)):
            if gone:
                with self.db.write() as c:
                    c.execute("UPDATE proactive_exits SET presentation_id=NULL, message_id=NULL, held_reason=? WHERE item_id=?", (blocked[0], iid))
            return False
        if gone != "deleted":
            self._take_down(r)
        self._post_card(ask or self.sessions.main_session_id(), [iid])
        self._emit(iid)
        return True

    def _take_down(self, r: dict) -> None:
        """把这张卡从它原来那条消息上撤下来（挪到最新之前）：那条里还有别的项就只去掉这一项；只有它自己就整条撤掉，各端收到 message.deleted 把那条去掉。
        不走他删消息那条路（sessions.delete_message）：这不是他删的，不记遗忘、不撤回记忆、不动审批。"""
        from ..store.events import MESSAGE_DELETED, SESSIONS_UPDATED
        from ..store.events import DELETE_EVENTS

        presentations = self.app.presentations
        try:
            pres = presentations.get(r["presentation_id"])
        except KeyError:
            return
        left = [x for x in pres["data"].get("items") or [] if x.get("item_id") != r["item_id"]]
        if left:
            self._save(pres, {**pres["data"], "items": left})
            return
        mid, sid = pres.get("message_id"), pres.get("session_id")
        with self.db.write() as c:
            presentations.drop([pres["presentation_id"]], c=c)
            if mid:
                self.sessions.message_delete([mid], c=c)
                self.app.reactions.drop_for_message(mid, c=c)
                self.bus.drop(types=DELETE_EVENTS, session_id=sid, json_paths=("$.message_id", "$.host_message_id"), json_value=mid, c=c)
        if mid:
            self.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": mid})
            self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})

    def close_done(self, iid: str, said: str = "", note: str = "") -> bool:
        """这件事在别处办成了（T-210）：还开着的卡收掉，卡上写「已经办好了」，按钮不再能点。said：记下的「已办成」那句；note：卡上那一行后面补的原因。
        卡已经处理过 / 收掉了返回 False。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r or not self.is_open(self._out(r)):
            return False
        with self.db.write() as c:
            c.execute("UPDATE proactive_exits SET status=CASE WHEN status='new' THEN 'expired' ELSE status END, said=COALESCE(said, ?), run_state='closed',"
                      " run_note=?, updated_at=? WHERE item_id=?", (said[:80] or None, note[:80] or None, now(), iid))
        self._publish_card_change(iid)
        return True

    def _gate_basic(self) -> tuple[str, float | None] | None:
        """总开关 / 暂停挡着返回 (原因, 到什么时候再看)；这两样对紧急的也一样挡。"""
        if not ps.enabled():
            return "主动消息已关闭", None
        sn = ps.snoozed_until(self.app)
        return ("暂停中", sn.timestamp()) if sn else None

    def _gate(self, timely: bool) -> tuple[str, float | None] | None:
        """卡现在能不能发进对话：总开关 / 暂停，再加软预算（restraint：滚动 24h 条数、安静时段先存着；timely 的紧急卡放行，不占预算）。
        挡着返回 (原因, 到什么时候再看)；超预算 / 安静时段的只是先存着，预算腾出来或时段结束后由 flush 合成一张发出，不丢。"""
        return self._gate_basic() or restraint.hold(self.app, urgent=timely)

    def _purchase_quiet(self, r: dict) -> tuple[str, float | None] | None:
        """买票 / 付款进行中，和它无关的主动卡只存着不弹（买完由 housekeep / 手机任务收尾时 flush 发出）：本机 Cursor / 文件类摄入引出的、目标自己一圈弹出的。
        他在手机上做事的当口，对话里冒出别的事会把交接、验证码这类要紧的话挤走（11-20 买机票：11:42 两条 Cursor 来的卡）。只是晚发，不丢。
        哪些来源算无关在 policies/runs.toml phone.purchase_quiet_origins / purchase_quiet_goal_loops。"""
        from ..jobs import run_center

        origin = str(r.get("origin") or "")
        by_origin = any(origin.startswith(str(x)) for x in run_center.limit("phone.purchase_quiet_origins", ["ingest:agent.", "ingest:mac."]))
        by_goal = bool(run_center.limit("phone.purchase_quiet_goal_loops", True)) and bool(r.get("goal_id")) and not origin.startswith("event:")
        if not (by_origin or by_goal):
            return None
        return ("买票 / 付款进行中，先存着", None) if card_state.buying(self.app) else None

    def _replay_gate(self, wid: str) -> tuple[str, float | None] | None | bool:
        """重放出来的工作单各看各的（proactive_triggers.notify_gate），放行不捎带别的；不是重放的返回 False。"""
        tr = getattr(self.app, "proactive", None)
        try:
            w = tr.get_work(wid) if tr else None
        except KeyError:
            w = None
        if not w or not isinstance(w["trigger"].get("replay"), dict):
            return False
        g = tr.notify_gate(wid)
        return (g["reason"], g["until"]) if g else None

    def _proposal_session(self, r: dict) -> str | None:
        """提议卡（payload 带 proposal_id、kind 已登记）发进**发起它的那个会话**，不是主聊天；不是提议卡返回 None。

        提议卡是他这一轮请求的确认入口，不是「主动消息」：卡不在他眼前，就等于这一步既没落库也没有一张
        能点的卡（6J C04 实测：模型在旁聊 ses_… 里 goal.loop_start，卡被发去 main，他所在的会话里只剩一句
        「点开始」；eval 侧 pending_cards=0、auto_confirmed=0、tasks/goals 双空）。查不到发起会话的
        （后台 / 主动回合自己提的、会话已删）返回 None，调用方照旧发主聊天。
        """
        payload = loads_obj(r.get("payload") or "{}", {})
        pid = str(payload.get("proposal_id") or "")
        if not pid or str(r.get("kind") or "") not in self.proposal_handlers.kinds():
            return None
        sid = ""
        try:
            handler = self.proposal_handlers.for_card(str(r.get("kind") or ""), payload)
            prop = (handler.get(pid) if handler is not None and hasattr(handler, "get") else None) or {}
            sid = str(prop.get("session_id") or "")
        except (LookupError, sqlite3.DatabaseError, RpcError):
            log.debug("提议来源不可用，尝试当前会话", exc_info=True)
        if not sid:  # 各 propose 都是「先出卡、后把提议存进库」：出卡这一刻还查不到，用这一轮的会话兜底
            sid = CURRENT_SESSION.get() or ""
        if not sid:
            return None
        try:
            return self.sessions.visible_session(sid)
        except KeyError:
            return None

    def _surface(self, iid: str) -> None:
        """新的一条进对话（提议卡进发起它的会话，其余进主聊天）：在最新的位置发一条（不往已有的消息里并）。
        主动消息关着 / 暂停 / 超预算 / 安静时段：先存着，放开时 flush 发；**提议卡不受这些节制**（见 `_proposal_session`）。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        ask = self._proposal_session(r)
        rg = self._replay_gate(r["work_id"]) if r["work_id"] else False
        g = (None if ask else self._gate(bool(r["timely"]))) if rg is False else rg
        if g is None and rg is False and not ask:
            g = self._purchase_quiet(r)
        if g:
            with self.db.write() as c:
                c.execute("UPDATE proactive_exits SET held_reason=? WHERE item_id=?", (g[0], iid))
            log.info("主动卡先不发：%s（%s）", r["topic"] or r["seen"][:20], g[0])
            return
        self._post_card(ask or self.sessions.main_session_id(), [iid])

    def receipt(self, iid: str) -> dict | None:
        """内部投递回执，只认已绑定在会话消息上的那张卡。"""
        return self.db.one("SELECT m.message_id, e.held_reason FROM proactive_exits e "
                           "LEFT JOIN presentations p ON p.presentation_id=e.presentation_id AND p.message_id=e.message_id "
                           "LEFT JOIN messages m ON m.message_id=p.message_id AND m.session_id=p.session_id WHERE e.item_id=?", (iid,))

    def _post_card(self, sid: str, ids: list[str]) -> str:
        from ..chat import msg_label
        from ..chat.presentations import token

        rows = [self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (i,)) for i in ids]
        items = [self._out(r) for r in rows]
        pid = self.app.presentations.create(KIND, {"day": ps.now_local(self.app).strftime("%Y-%m-%d"), "items": items}, sid)["presentation_id"]
        text = self.card_text(items)
        single = msg_label.card_copy(self.app, items[0]) if len(items) == 1 else None
        route = "in_app" if ps.user_active(self.app) else "push"
        self.sessions.post_agent_message(sid, f"{text}\n\n{token(pid)}",
                                                meta={"source": "proactive", "category": KIND, "proactive_category": KIND, "route": route, "item_ids": ids,
                                      **({"test": True} if all(loads_obj(r["payload"], {}).get("test") for r in rows) else {}),
                                                      "priority": "high" if any(r["timely"] for r in rows) else "regular",
                                                      "notify_title": (msg_label.display_title(single["seen"]) or single["topic"])[:40] if single else None, "notify_text": text[:120]})
        # 正文可拆成多段，post_agent_message 返回第一段；实际回执以卡片绑定的那一段为准。
        binding = self.db.one("SELECT m.message_id FROM presentations p JOIN messages m ON m.message_id=p.message_id "
                              "WHERE p.presentation_id=? AND p.session_id=? AND m.session_id=?", (pid, sid, sid))
        if not binding:
            raise RuntimeError("主动卡未绑定到会话消息")
        mid = binding["message_id"]
        t = now()
        with self.db.write() as c:
            c.executemany("UPDATE proactive_exits SET presentation_id=?, message_id=?, delivered_at=?, held_reason=NULL WHERE item_id=?", [(pid, mid, t, i) for i in ids])
        ledger.log_outcome(self.app, None, {"key": f"msg:card:{ids[-1]}", "category": "W", "fp_text": items[-1]["topic"] or items[-1]["seen"][:80]}, "delivered",
                           items[-1]["seen"][:200], priority="high" if any(r["timely"] for r in rows) else "regular", message_id=mid)
        tr = getattr(self.app, "proactive", None)
        for r in rows:
            if r["work_id"] and tr is not None:
                try:
                    with self.db.write() as c:
                        c.execute("UPDATE proactive_work SET message_id=?, updated_at=? WHERE work_id=?", (mid, t, r["work_id"]))
                except sqlite3.Error as e:  # best-effort: 卡已经发出去，回填工作单的 message_id 失败只少一个跳转，不能让调用方当成没发、再发一次
                    if not missing_table(e):
                        log.warning("卡片 %s 回填工作单 %s 的 message_id 失败", mid, r["work_id"], exc_info=True)
        return mid

    def card_text(self, items: list[dict]) -> str:
        """给推送和不支持卡片的端看的正文：一项就是「看到了 / 做了」两行，合并的每项一行「做了：…」（卡里一项一项列、各带按钮）。"""
        from ..chat import msg_label

        def did(it: dict) -> str:
            if it.get("kind") == "staged_effect":
                return " · ".join(x for x in (it["seen"], it["did"]) if x)
            head = "" if it.get("kind") == "last_step" else self._t(*HEAD.get(it["exit"], HEAD["done"]))  # 最后一步的四行自带标签
            return f"{head}{self._t('：', ': ')}{it['did']}" if head else it["did"]  # 只换标签后的分隔符：正文 / 引文里的标点原样

        items = [msg_label.card_copy(self.app, it) for it in items]
        if len(items) == 1:
            it = items[0]
            if it.get("kind") == "staged_effect":
                return did(it)
            return "\n".join(x for x in (self._t(f"看到了：{it['seen']}", f"Saw: {it['seen']}") if it["seen"] else "", did(it)) if x)
        return "\n".join(f"· {did(it)}" for it in items)

    def _save(self, pres: dict, data: dict) -> None:
        self.app.presentations.patch(pres["presentation_id"], data=dumps(data))
        if pres.get("message_id"):
            items = data.get("items") or []
            m = self.db.one("SELECT content FROM messages WHERE message_id=?", (pres["message_id"],))  # 正文跟着件数改（推送 / 不支持卡片的端看到的）
            if m:
                tok = m["content"].rsplit("\n\n", 1)[-1]
                self.sessions.message_patch(pres["message_id"], content=f"{self.card_text(items)}\n\n{tok}")
            self.bus.emit(DELTA_PRESENTATION, {"session_id": pres["session_id"], "host_message_id": pres["message_id"], "presentation_id": pres["presentation_id"],
                                                   "kind": KIND, "data": data, "state": pres.get("state") or {}, "inline": False, "update": True})

    def _never_shown(self, sid: str) -> list[dict]:
        """发了、他却从没见过的：没处理的条目挂在一条清空对话之前的消息上，而且是清空之后才挂上去的（先前「并进当天那张卡」留下的），先发早的。
        重新发过一次之后它们挂在新消息上，这里就不再选中——不另记「补发过」。"""
        from ..chat import chat_clear

        at = chat_clear.cut(self.db, sid)
        if not at:
            return []
        rows = self.db.all("SELECT e.* FROM proactive_exits e JOIN messages m ON m.message_id=e.message_id WHERE e.status='new' AND m.session_id=?"
                           " AND m.created_at<=? AND e.delivered_at>? ORDER BY e.created_at LIMIT 10", (sid, at, at))
        return [r for r in rows if self.gone(r)]

    def flush(self) -> int:
        """该在他对话里、现在却不在的条目，各发一条：被总开关 / 暂停挡着先存着的（放开了就发），和发了他却从没见过的（_never_shown）。
        原因不看当时算的时间：他改了设置就立刻按新的来。返回发出几条。"""
        sid, sent = self.sessions.main_session_id(), 0
        # 建议只补发被挡着先存着的（held_reason）：这一版之前的建议只列在「主动发现」，不翻出来一口气发进聊天
        # 过期的不补发：暂停 / 关闭期间存着的事件卡（timely 且是触发来的），恢复后超过 PAM_PROACTIVE_STASH_MAX_AGE_S 的只留在「主动发现」，不进聊天。
        # 在查询里过滤、不改状态：过期的不占 LIMIT 名额，也不用另记一份「已过期」。答应过的提醒是定时任务，不走主动卡，不在这里。
        cutoff = now() - float(vars_.resolve("PAM_PROACTIVE_STASH_MAX_AGE_S", None, self.app))
        rows = self.db.all("SELECT * FROM proactive_exits WHERE (exit!='suggest' OR timely=1 OR held_reason IS NOT NULL) AND status='new' AND presentation_id IS NULL"
                           " AND NOT (timely=1 AND work_id IS NOT NULL AND MAX(created_at, COALESCE(updated_at, 0)) < ?)"
                           " ORDER BY created_at LIMIT 10", (cutoff,)) + self._never_shown(sid)
        merge: list[dict] = []  # 因预算 / 安静时段存着的非紧急卡：放开时合成一张发（算 1 条预算），不丢
        for r in rows:
            if self._gate_basic() or self._purchase_quiet(r):  # 每张卡各看各的，不替别的放行
                continue
            if r["kind"] == "artifact_correction" and not self.app.proactive_work.correction_current(
                    r["artifact_id"], loads_obj(r["payload"], {}).get("sha256")):
                self._finish(r["item_id"], "expired", "")
                continue
            if not r["timely"] and r["held_reason"] in restraint.RESTRAINT_HELD:
                merge.append(r)
                continue
            if g := restraint.hold(self.app, urgent=bool(r["timely"])):  # 预算 / 安静时段仍挡着：留着，原因记成这个，放开时和别的存着的合成一张
                if r["held_reason"] != g[0] and not r["presentation_id"]:
                    with self.db.write() as c:
                        c.execute("UPDATE proactive_exits SET held_reason=? WHERE item_id=?", (g[0], r["item_id"]))
                continue
            if r["presentation_id"]:  # 从那条他看不到的消息上拿下来，免得翻清空前的记录时同一项出现两处
                self._take_down(r)
            self._post_card(sid, [r["item_id"]])
            self._emit(r["item_id"])
            sent += 1
        if merge and not restraint.hold(self.app):
            for r in merge:
                if r["presentation_id"]:
                    self._take_down(r)
            ids = [r["item_id"] for r in merge]
            self._post_card(sid, ids)
            self._emit_each(ids)
            sent += len(ids)
        if sent:
            log.info("发出先存着的 / 他没见过的主动卡 %d 条", sent)
        return sent

    # ---------- 反馈 ----------
    async def act(self, iid: str, action: str, said: str = "", *, card_revision: int | None = None,
                  request_id: str | None = None, retry_of: str | None = None) -> dict:
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r:
            raise KeyError(f"没有这一条：{iid}")
        if r["exit"] == "notice" and action in ("confirm", "no") and loads_obj(r["payload"], {}).get("last_step"):
            # 接手通知卡上回写的最后一步两个按钮：和最后一步那张卡是同一个决定，认领只落在那张卡上（一件事只做一次），不在通知卡上另起一次执行
            from ..mem import last_step

            return await last_step.from_notice(self.app, r, action, card_revision=card_revision, request_id=request_id)
        if action in EXECUTE_ACTIONS and r["status"] == "new" and self.proposal_handlers.for_card(r["kind"], loads_obj(r["payload"], {})) is not None:
            # AGENTS.md / 持续推进提议：采纳就是写那几行 / 开 loop（_accepted 里做），没有「去办」的一轮，不走执行认领
            self._accepted(r, "card")
            self._finish(iid, "acted", said)
            return {"item": self.get(iid)}
        if action in EXECUTE_ACTIONS:
            if card_revision is None or not request_id:
                raise ValueError(UPDATE_APP_TO_CONFIRM)
            return await self._claim(r, action, card_revision=card_revision, request_id=request_id, retry_of=retry_of)
        if action not in (r["button_action"], "no", *(["ack"] if r["button_action"] == "wrong" else []), *(["mute"] if self._mutable(r) else [])):
            raise ValueError(f"这一条的按钮是 {r['button_action']} / no")
        out: dict = {}
        if r["status"] != "new":
            if action == "open" and r["artifact_id"]:
                out["file"] = self._file(r["artifact_id"])
            return {**out, "item": self._out(r)}
        status = "acted"
        if action == "open":
            if r["artifact_id"]:
                out["file"] = self._file(r["artifact_id"])
        elif action == "undo":
            self._undo(r)
            status = "undone"
        elif action == "renew":  # 持续推进快到期：再续一段（pam.loops.renew），已经停了的报错由端提示
            self.app.loops.renew(r["goal_id"])
        elif action == "fix":
            out["open"] = loads_obj(r["payload"], {}).get("open") or OPEN["model"]
        elif action == "retry":  # 没处理成的那条消息：把原来的事件再送进主动链路判一次（后台跑，办完照常出卡）
            self._retry_missed(r)
        elif action == "ack":  # 知道了：只是收下，不改任何东西
            pass
        elif action == "wrong":
            await self._retract(r)
        elif action == "mute":
            status = "declined"
            self._mute(r)
        else:
            if r["exit"] == "notice" and loads_obj(r["payload"], {}).get("claim_ids"):  # 「新了解到的你」上的「不对」：撤回那几条认知
                await self._retract(r)
            self.decline(r, said=said, via="card")  # 和聊天里模型调 card_decline 同一个 decline
            return {**out, "item": self.get(iid)}
        self._finish(iid, status, said)
        return {**out, "item": self.get(iid)}

    async def _claim(self, observed: dict, action: str, *, card_revision: int, request_id: str, retry_of: str | None) -> dict:
        """点卡执行（confirm / go）的唯一入口：同一事务里查请求去重 → 校验展示版本 → 条件认领 → 写 attempt（冻结 action_snapshot）、
        点击消息和排队行、请求回执。执行只读这次 attempt 的快照，不再回读可变的卡行。"""
        iid = observed["item_id"]
        identity = {"item_id": iid, "card_revision": card_revision, "action": action, "retry_of": retry_of}
        ack_base = {"item_id": iid, "card_revision": card_revision, "request_id": request_id}
        with self.db.write() as connection:
            existing = connection.execute(
                "SELECT item_id, card_revision, action, retry_of, attempt_id, ack FROM proactive_action_requests WHERE request_id=?",
                (request_id,)).fetchone()
            if existing:
                if any(existing[key] != value for key, value in identity.items()):
                    raise ValueError(f"request_id {request_id} 已用于别的请求")
                return {**loads_obj(existing["ack"], {}), "item": self.get(iid)}

            def save_ack(ack: dict) -> dict:
                # 拒绝时还没有尝试：attempt_id 列 NOT NULL，留空串
                connection.execute(
                    "INSERT INTO proactive_action_requests(request_id,item_id,card_revision,action,retry_of,attempt_id,ack)"
                    " VALUES(?,?,?,?,?,?,?)", (request_id, iid, card_revision, action, retry_of, ack.get("attempt_id") or "", dumps(ack)))
                return ack

            card_full = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
            if not card_full:
                raise KeyError(f"没有这一条：{iid}")
            if card_full["card_revision"] != card_revision:
                return {**save_ack({**ack_base, "accepted": False, "reason": "stale_card"}), "item": self._out(card_full)}
            if action != card_full["button_action"]:
                raise ValueError(f"这一条的按钮是 {card_full['button_action']} / no")
            shown = self._claim_snapshot(card_full)
            if shown is None:
                return {**save_ack({**ack_base, "accepted": False, "reason": NEEDS_REVIEW}), "item": self._out(card_full)}

            attempt_id = new_id("att")
            if retry_of is not None:
                # 只有确定失败（attempt.state='failed'）才能重来；outcome_unknown 只能核实，不能再执行
                parent = connection.execute(
                    "SELECT state FROM proactive_action_attempts WHERE attempt_id=? AND item_id=?",
                    (retry_of, iid)).fetchone()
                if not parent or parent["state"] != "failed":
                    return {**save_ack({**ack_base, "accepted": False, "reason": "stale_attempt"}), "item": self._out(card_full)}
                claimed = connection.execute(
                    "UPDATE proactive_exits SET active_attempt_id=?, acted_at=?, run_state='queued', run_note=NULL, run_refs='{}'"
                    " WHERE item_id=? AND card_revision=? AND status='acted' AND active_attempt_id=? AND run_state='failed'",
                    (attempt_id, now(), iid, card_revision, retry_of))
            else:
                claimed = connection.execute(
                    "UPDATE proactive_exits SET status='acted', active_attempt_id=?, acted_at=?, run_state='queued', run_note=NULL, run_refs='{}'"
                    " WHERE item_id=? AND card_revision=? AND status='new' AND active_attempt_id IS NULL",
                    (attempt_id, now(), iid, card_revision))
            if claimed.rowcount != 1:
                winner = connection.execute(
                    "SELECT attempt_id, message_id FROM proactive_action_attempts"
                    " WHERE item_id=? AND card_revision=? AND retry_of IS ?",
                    (iid, card_revision, retry_of)).fetchone()
                ack = {**ack_base, "attempt_id": card_full["active_attempt_id"], "message_id": None,
                       "accepted": False, "reason": "already_claimed"}
                if winner:
                    ack.update(winner)
                    # 读卡时已经认领过：这次是后续点击；锁内才看到新尝试才算输锁
                    if observed["active_attempt_id"] == card_full["active_attempt_id"]:
                        ack["reason"] = "already_retried" if retry_of is not None else "already_attempted"
                return {**save_ack(ack), "item": self._out(card_full)}

            snapshot = {**shown, "item_id": iid, "card_revision": card_revision, "action": action, "retry_of": retry_of}
            sid = self.sessions.main_session_id()
            text = snapshot["button_label"] or first_sentence(snapshot["did"], 40) or snapshot["topic"]
            from ..jobs import delegation
            tier = delegation.card_tier()
            lang = i18n.effective(self.app)
            text += "\n\n" + user_input.untrusted(i18n.t("proactive.card_label", lang), snapshot["instruction"], lang)
            ack = user_input.take(self.app, sid, text, via=user_input.CLICK, ref={"card": iid},
                                  meta={"proactive_item": iid, "proactive_attempt": attempt_id, "card_revision": card_revision,
                                        **({"delegated_tier": tier} if tier is not None else {})},
                                  llm_kind="proactive.exit_turn")
            message_id = ack["message_id"]
            self._insert_attempt(connection, attempt_id, snapshot, session_id=sid, message_id=message_id, via="click")
            ack_payload = {
                "item_id": iid, "card_revision": card_revision, "request_id": request_id,
                "attempt_id": attempt_id, "message_id": message_id, "accepted": True,
                "session_id": sid,
            }
            save_ack(ack_payload)

        log.info("proactive.card.claim accepted item_id=%s attempt_id=%s message_id=%s", iid, attempt_id, message_id)
        if card_full["status"] == "new":
            self._accepted(card_full, "card")
        self._root_job(iid, "queued", None)
        self._publish_card_change(iid)
        return {**ack_payload, "item": self.get(iid)}

    @staticmethod
    def _insert_attempt(connection, attempt_id: str, snapshot: dict, *, session_id: str, message_id: str, via: str) -> None:
        created = now()
        connection.execute(
            "INSERT INTO proactive_action_attempts"
            " (attempt_id, item_id, card_revision, snapshot, session_id, message_id, via, state, refs, reason_code, retry_of, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, snapshot["item_id"], snapshot["card_revision"], dumps(snapshot), session_id, message_id,
             via, "queued", "{}", None, snapshot.get("retry_of"), created, created))

    # ---------- 展示版本：卡的身份 = item_id + card_revision，执行内容 = 这一版的 action_snapshot ----------
    @staticmethod
    def _direct_card_action(r: dict) -> dict | None:
        from ..chat import first_screen

        return first_screen.proactive_card_action(r)

    def is_direct_action(self, iid: str) -> bool:
        """这张卡是不是某个 provider 的直接动作卡（认领后不进主模型，交给 provider 执行）。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        return bool(r and self._direct_card_action(dict(r)) is not None)

    @classmethod
    def build_snapshot(cls, r: dict) -> dict:
        """服务端按卡上现在的事实组一版可见快照：端上展示的、执行时交给模型的都取自这里（instruction 即卡上的 do）。"""
        from ..chat import first_screen

        payload = loads_obj(r.get("payload"), {})
        action = cls._direct_card_action(dict(r))
        snap = {"action": r["button_action"], "instruction": r["do"], "button_label": r["button_label"], "seen": r["seen"],
                "did": r["did"], "topic": r["topic"], "exit": r["exit"],
                "actor": str(payload.get("actor") or ""), "conversation": str(payload.get("conversation") or ""),
                **{key: r.get(key) for key in ("work_id", "goal_id", "job_id", "artifact_id")}}
        if action is not None:
            snap["direct_action"] = action
            snap.update(first_screen.proactive_snapshot_fields(action))
        return snap

    @staticmethod
    def _shown_snapshot(r: dict) -> dict | None:
        """这一版能不能执行：card_revision ≥ 1 且有 action_snapshot。历史卡（版本 0）返回 None，要先 review。"""
        if int(r.get("card_revision") or 0) < 1 or not r.get("action_snapshot"):
            return None
        return loads_obj(r["action_snapshot"], {}) or None

    @classmethod
    def _claim_snapshot(cls, r: dict) -> dict | None:
        """点击和口头同意共用：直接动作卡由 provider 校验展示快照并补齐通用动作描述。"""
        from ..chat import first_screen

        shown = cls._shown_snapshot(r)
        if not shown:
            return None
        action = cls._direct_card_action(dict(r))
        if action is None:
            return None if first_screen.snapshot_direct_owner(shown) else shown
        validated = first_screen.validate_proactive_snapshot(shown, dict(r), action)
        if validated is None:
            return None
        return validated

    def attempt_snapshot(self, attempt_id: str | None) -> dict | None:
        """这次执行认领时冻结的快照（执行侧只读它）。"""
        if not attempt_id:
            return None
        row = self.db.one("SELECT snapshot FROM proactive_action_attempts WHERE attempt_id=?", (attempt_id,))
        return loads_obj(row["snapshot"], {}) if row else None

    def visible_revision(self, r: dict) -> int | None:
        """他在对话里实际看到的那一版：卡所在那条消息存的条目上的 card_revision。读不到（没发进对话 / 已被清空或删掉）返回 None。"""
        if not r.get("presentation_id") or self.gone(r):
            return None
        try:
            pres = self.app.presentations.get(r["presentation_id"])
        except KeyError:
            return None
        shown = next((x for x in pres["data"].get("items") or [] if x.get("item_id") == r["item_id"]), None)
        revision = (shown or {}).get("card_revision")
        return revision if isinstance(revision, int) and not isinstance(revision, bool) else None

    def review(self, iid: str) -> dict:
        """proactive.card.review：已升级的端展开一张历史卡（card_revision=0、没有快照）时调。只对还没处理的行做 CAS，
        按现在的事实建第 1 版并返回；并发多次只建一次。已有版本 / 已处理的行原样返回，不改。"""
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r:
            raise KeyError(f"没有这一条：{iid}")
        reviewed = False
        if r["status"] == "new" and self._shown_snapshot(r) is None:
            with self.db.write() as c:
                reviewed = c.execute(
                    "UPDATE proactive_exits SET card_revision=1, action_snapshot=? WHERE item_id=? AND card_revision=0"
                    " AND action_snapshot IS NULL AND status='new'", (dumps(self.build_snapshot(r)), iid)).rowcount == 1
            if reviewed:
                log.info("proactive.card.review 历史卡建第 1 版 item_id=%s", iid)
                self._publish_card_change(iid)
        return {"item": self.get(iid), "reviewed": reviewed}

    # ---------- 接受 / 拒绝：点按钮和聊天里模型判断后调工具走同一个实现 ----------
    def _accepted(self, r: dict, via: str) -> None:
        self.proposal_handlers.accept(r["kind"], loads_obj(r["payload"], {}))  # 提议卡（改 AGENTS.md、开持续推进…）：他点采纳才生效，由登记的处理方法做；没登记的提议种类直接报错
        self.bus.emit(PROACTIVE_OFFER_ACTED, {"item_id": r["item_id"], "work_id": r["work_id"], "action": "accepted", "via": via, "topic": r["topic"],
                                                  "do": r["do"], **loads_obj(r["payload"], {})})

    def accept_in_chat(self, r: dict, said: str, *, message_id: str, shown_revision: int) -> dict:
        """他在聊天里回的话，模型判断是同意这张卡（proactivity.card_accept）：和点按钮同一个认领——同一事务里条件认领、
        建 via='chat' 的 attempt（冻结他看到的那版快照，借用他这句话的 message_id），这一轮本身就是做这件事的回合。
        返回 {"context": …} 放进 ctx.turn["proactive"]；认领不到返回 {"error": …}（版本对不上、历史卡、已被点走）。对外动作照常过审批（M65）。"""
        iid = r["item_id"]
        attempt_id = new_id("att")
        request_id = f"chat.{message_id}.{iid}"
        with self.db.write() as connection:
            # 与点击一致，取认领事务里的服务端卡行，外层传来的行只用来定位卡。
            r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
            if not r or r["card_revision"] != shown_revision:
                return {"error": "stale_card"}
            shown = self._claim_snapshot(r)
            if shown is None or not isinstance(message_id, str) or not message_id.strip() or r["button_action"] not in EXECUTE_ACTIONS:
                return {"error": NEEDS_REVIEW}
            snapshot = {**shown, "item_id": iid, "card_revision": shown_revision, "action": r["button_action"], "retry_of": None}
            claimed = connection.execute(
                "UPDATE proactive_exits SET status='acted', said=COALESCE(?, said), active_attempt_id=?, acted_at=?, run_state='queued',"
                " run_note=NULL, run_refs='{}' WHERE item_id=? AND card_revision=? AND status='new' AND active_attempt_id IS NULL",
                (said[:200] or None, attempt_id, now(), iid, shown_revision))
            if claimed.rowcount != 1:
                return {"error": "already_claimed"}
            self._insert_attempt(connection, attempt_id, snapshot, session_id=self.sessions.main_session_id(), message_id=message_id, via="chat")
            ack = {"item_id": iid, "card_revision": shown_revision, "request_id": request_id, "attempt_id": attempt_id,
                   "message_id": message_id, "accepted": True}
            connection.execute(
                "INSERT INTO proactive_action_requests(request_id,item_id,card_revision,action,retry_of,attempt_id,ack) VALUES(?,?,?,?,?,?,?)",
                (request_id, iid, shown_revision, r["button_action"], None, attempt_id, dumps(ack)))
        self._accepted(r, "chat")
        self._root_job(iid, "queued", None)
        context = self.turn_started(iid, attempt_id)
        self._publish_card_change(iid)
        if context is None:
            return {"error": "stale_attempt"}
        return {"context": context, "attempt_id": attempt_id}

    def decline(self, r: dict, *, said: str, via: str, reason: str = "") -> None:
        """这张卡他不要（先不用）：只收起这一张。via=chat：他在聊天里亲口回的，原话记进记忆（_decline）。"""
        self.proposal_handlers.dismiss(r["kind"], loads_obj(r["payload"], {}))
        self._decline(r, said, chat=via == "chat", reason=reason)
        self._finish(r["item_id"], "declined", said)

    def _finish(self, iid: str, status: str, said: str) -> None:
        with self.db.write() as c:
            c.execute("UPDATE proactive_exits SET status=?, said=?, acted_at=? WHERE item_id=?", (status, said[:200] or None, now(), iid))
        self._publish_card_change(iid)


    async def _retract(self, r: dict) -> None:
        """他说「不对」：这张卡引用的那几条认知撤回，以后不按它做（记忆里那几条标成撤回，不再给判断看）。"""
        ids = loads_obj(r["payload"], {}).get("claim_ids") or []
        if ids:
            from ..mem import memory_ops
            from ..mem.memory_source import retract

            await memory_ops.run(self.app, retract, self.app, ids, "他在主动卡上点了「不对」")  # 等版本库提交、重建索引：放记忆操作线程，同记忆页撤回

    def _file(self, aid: str) -> dict:
        art = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
        if not art:
            raise KeyError("这份产物已经删掉了")
        return self.app.artifacts.card(art)

    # ---------- 确认之后：卡上的状态跟着这件事走（T-055） ----------
    def _set_run(self, iid: str, state: str, note: str | None = None, refs: dict | None = None, *, attempt_id: str | None = None,
                 starting: bool = False) -> bool:
        with self.db.write() as c:
            card = c.execute("SELECT * FROM proactive_exits WHERE item_id=?", (iid,)).fetchone()
            if not card or (attempt_id is not None and card["active_attempt_id"] != attempt_id):
                return False
            evidence = dumps(refs) if refs is not None else None
            if active := card["active_attempt_id"]:
                # 直接动作卡开轮会直接执行，同一认领只准从排队转入运行一次。后续进度仍可更新。
                direct_start = starting and self._direct_card_action(dict(card)) is not None
                if direct_start and card["status"] != "acted":
                    return False
                updated = c.execute(
                    "UPDATE proactive_action_attempts SET state=?, refs=COALESCE(?, refs), updated_at=?"
                    " WHERE attempt_id=? AND item_id=? AND state IN ('queued','running')"
                    " AND (?=0 OR (state='queued' AND card_revision=?))",
                    (state, evidence, now(), active, iid, int(direct_start), card["card_revision"]))
                if not updated.rowcount:
                    return False
            c.execute("UPDATE proactive_exits SET run_state=?, run_note=?, run_refs=COALESCE(?,run_refs) WHERE item_id=?",
                      (state, note, evidence, iid))
        self._publish_card_change(iid)
        self._root_job(iid, state, note)
        return True

    def _root_job(self, iid: str, state: str, note: str | None) -> None:
        """jobs.delegated.root：「好，去办」登记成交办根 job（排队中 → 登记；结果定了 → 收口）。开关关着什么都不做；登记表出错不挡卡上写状态。"""
        try:
            from ..jobs import delegation

            if state == "queued":
                delegation.on_card_queued(self.app, iid)
            else:
                delegation.on_card_settled(self.app, iid, state, note)
        except Exception:
            log.warning("交办根 job：卡 %s 状态 %s 登记出错（不挡卡）", iid, state, exc_info=True)

    def confirm_context(self, iid: str, attempt_id: str) -> dict | None:
        """这一轮做的是哪张卡：sentinel 拿 text 比对要发出去的内容（卡上写了的才算他确认过）。
        卡行只校验认领是否有效，执行内容只取冻结的快照。said 是他批准的做法和按钮字（手机任务选 App 当作他说的话）。"""
        from ..chat import first_screen

        attempt_row = self.db.one(
            "SELECT a.snapshot, a.message_id, a.card_revision, a.via, e.item_id, e.kind, e.exit, e.button_action,"
            " e.button_label, e.artifact_id, e.origin, e.payload, e.card_revision AS exit_revision, e.status AS exit_status"
            " FROM proactive_action_attempts a"
            " JOIN proactive_exits e ON e.item_id=a.item_id AND e.active_attempt_id=a.attempt_id"
            " WHERE a.attempt_id=? AND a.item_id=? AND a.state IN ('queued','running') AND e.status='acted'",
            (attempt_id, iid))
        if not attempt_row:
            return None
        snap = loads_obj(attempt_row["snapshot"], {})
        card = {"item_id": attempt_row["item_id"], "kind": attempt_row["kind"], "exit": attempt_row["exit"],
                "button_action": attempt_row["button_action"], "button_label": attempt_row["button_label"],
                "artifact_id": attempt_row["artifact_id"], "origin": attempt_row["origin"],
                "payload": attempt_row["payload"], "card_revision": attempt_row["exit_revision"],
                "status": attempt_row["exit_status"]}
        action = first_screen.proactive_card_action(card)
        owner = first_screen.snapshot_direct_owner(snap)
        direct: dict = {}
        if action is not None:
            validated = first_screen.validate_proactive_snapshot(snap, card, action)
            if (validated is None or snap.get("item_id") != iid
                    or snap.get("card_revision") != attempt_row["card_revision"]
                    or attempt_row["exit_revision"] != attempt_row["card_revision"]
                    or attempt_row["via"] not in ("click", "chat")
                    or not str(attempt_row["message_id"] or "").strip()):
                return None
            validated_action = validated.get("direct_action") or action
            validated_action = {**validated_action, "message_id": attempt_row["message_id"]}
            direct["direct_action"] = validated_action
            direct.update(first_screen.proactive_context_fields(validated_action,
                                                                {"message_id": attempt_row["message_id"],
                                                                 "via": attempt_row["via"],
                                                                 "card_revision": attempt_row["card_revision"]}))
        elif owner is not None:
            return None
        who = " ".join(str(snap.get(k) or "") for k in ("actor", "conversation") if snap.get(k))
        return {"item_id": iid, "attempt_id": attempt_id, **direct,
                "text": "\n".join(x for x in (snap.get("seen"), snap.get("did"), snap.get("instruction"), who) if x),
                "said": "\n".join(x for x in (snap.get("instruction"), snap.get("button_label")) if x)}

    def turn_started(self, iid: str, attempt_id: str | None) -> dict | None:
        """做卡的这一轮开工：只认带 attempt 的输入（点击认领 / 口头认领）；没有 attempt 的不当成做卡（不从可变卡行补授权）。"""
        if not attempt_id:
            log.warning("卡 %s 的这一轮没有 attempt，不按卡执行", iid)
            return None
        context = self.confirm_context(iid, attempt_id)
        if context is None or not self._set_run(iid, "running", refs={}, attempt_id=attempt_id, starting=True):
            return None
        try:
            from ..jobs import delegation

            delegation.on_card_turn_started(self.app, iid)
        except Exception:
            log.warning("交办根 job：卡 %s 开工登记出错（不挡这一轮）", iid, exc_info=True)
        return context

    def waiting(self, iid: str) -> None:
        """做这件事要先等他回话（模型调 proactivity.card_wait）：这一轮收尾时卡上写「在做：等你回话」，不写「办成了」。"""
        self._wait.add(iid)

    def turn_ended(self, iid: str, status: str, turn_id: str | None, text: str = "", *, attempt_id: str | None = None) -> None:
        """做这张卡的前台回合收尾：被停、出错、审批被拒或超时 → 没办成；派出去的事还在做 → 在做；模型说在等他回话（waiting）→ 在做（等你回话）。
        text 不再用：回复是不是在问他由模型说（card_wait），不按问号判。"""
        if status == "cancelled":  # 他自己停的：记下是停下、几点停的，给判断看的事实照此写（停下不等于不要）
            turn = {"state": "failed", "note": self._t(*card_result.TEXT[card_result.Why.STOPPED]), "why": card_result.Why.STOPPED.value, "at": now()}
        elif status == "error":
            turn = {"state": "failed", "note": self._t("中途出错了", "Something went wrong")}
        else:
            ask = iid in self._wait
            turn = self._approval_outcome(turn_id) or ({"state": "waiting", "note": self._t("等你回话", "Waiting for your reply")} if ask else {"state": "done", "note": None})
        self._wait.discard(iid)
        self._update_refs(iid, "_turn", turn, attempt_id=attempt_id)

    def apply_attempt_report(self, connection, item_id: str, attempt_id: str, ref: str, state: str, evidence: dict) -> None:
        """回调：attempt 结束时更新 attempt state，并按前态条件推进卡片投影。
        ref 须与 attempt 绑定的 message_id 一致，否则拒绝（防串行）。
        终态（done/failed/outcome_unknown）不被迟到的 running 覆盖。"""
        terminal_states = {"done", "failed", "outcome_unknown"}
        valid_states = {"queued", "running", "done", "failed", "outcome_unknown"}
        if state not in valid_states:
            raise ValueError(f"无效 state：{state}")

        attempt_row = connection.execute(
            "SELECT message_id, state FROM proactive_action_attempts WHERE attempt_id=? AND item_id=?",
            (attempt_id, item_id)).fetchone()
        if not attempt_row:
            raise KeyError(f"attempt 不存在：attempt_id={attempt_id} item_id={item_id}")
        if attempt_row["message_id"] != ref:
            raise ValueError(f"ref 与 attempt 绑定的 message_id 不匹配")

        current_attempt_state = attempt_row["state"]
        if current_attempt_state in terminal_states and state == "running":
            return

        updated_at = now()
        connection.execute(
            "UPDATE proactive_action_attempts SET state=?, refs=?, updated_at=? WHERE attempt_id=?",
            (state, dumps(evidence), updated_at, attempt_id))

        if state in terminal_states:
            run_state_map = {"done": "done", "failed": "failed", "outcome_unknown": "failed"}
            projected_run_state = run_state_map[state]
            connection.execute(
                "UPDATE proactive_exits SET run_state=?, updated_at=? WHERE item_id=? AND active_attempt_id=?",
                (projected_run_state, updated_at, item_id, attempt_id))
        elif state == "running":
            connection.execute(
                "UPDATE proactive_exits SET run_state='running', updated_at=? WHERE item_id=? AND active_attempt_id=? AND run_state='queued'",
                (updated_at, item_id, attempt_id))

    def click_dropped(self, iid: str, attempt_id: str | None = None) -> None:
        """点这张卡排进主聊天队列的那一句被他删了（还没开轮）：这件事不会有人做了。卡上写「被停下了」，主按钮可以再点一次（和没办成同一条路），
        交办根 job 一并收口——不然卡一直停在「排队中」、点不了也不会变。"""
        r = self.db.one("SELECT status, run_state FROM proactive_exits WHERE item_id=?", (iid,))
        if r and r["status"] == "acted" and r["run_state"] == "queued":
            note = self._t(*card_result.TEXT[card_result.Why.STOPPED])
            self._set_run(iid, "failed", note, refs={"_turn": {"state": "failed", "note": note, "why": card_result.Why.STOPPED.value, "at": now()}}, attempt_id=attempt_id)

    def attach_run(self, iid: str, ref: str, kind: str, *, attempt_id: str | None = None) -> None:
        """这张卡的回合派出去一件手机任务 / 浏览器任务：等它收尾再定结果。"""
        self._update_refs(iid, ref, {"kind": kind, "state": "running", "note": None}, attempt_id=attempt_id)

    def run_ended(self, iid: str, ref: str, state: str, note: str | None = None, why: str | None = None) -> None:
        """派出去的那件收尾：state ∈ done / failed / waiting（停在要他接手的地方）；why 是 base/card_result.Why 的码（被停下靠它认，不比文案）。
        waiting 记下停下的时刻（at）：等他接手有期限，card_state.reconcile 超过 PAM_PROACTIVE_WAIT_CARD_S 就走这个口收成「没等到你，已放下」。"""
        self._update_refs(iid, ref, {"state": state, "note": note, **({"at": now()} if state == "waiting" else {}), **({"why": why} if why else {})})

    def run_ended_card(self, item_id: str, ref: str, outcome: Callable[[Callable[[str, str], str]], tuple[str, str | None, str | None]]) -> None:
        """手机 / 浏览器任务收尾后把结果写回主动卡（X34 合成一份）：outcome 是调用方自己的状态映射（各家特有的状态不同），
        拿到「中英文取一」的函数 t，返回 (state, note, why)（一般直接用 base/card_result.card 算）；卡上写不上不挡收尾。"""
        try:
            state, note, why = outcome(self._t)
            self.run_ended(item_id, ref, state, note, why)
        except Exception:
            log.exception("proactive card run end")

    def _approval_outcome(self, turn_id: str | None) -> dict | None:
        if not turn_id:
            return None
        rows = self.db.all("SELECT status, card FROM approvals WHERE turn_id=? AND audit=0 AND status IN ('denied','timed_out') ORDER BY decided_at DESC", (turn_id,))
        if not rows:
            return None
        pay = loads_obj(rows[0]["card"], {}).get("kind") == "payment"
        if rows[0]["status"] == "denied":
            return {"state": "failed", "note": self._t("付款你没批准" if pay else "你没批准", "You didn't approve the payment" if pay else "You didn't approve it")}
        return {"state": "failed", "note": self._t("等批准超时了", "The approval timed out")}

    def _update_refs(self, iid: str, key: str, val: dict, *, attempt_id: str | None = None) -> None:
        r = self.db.one("SELECT run_state, run_refs, active_attempt_id FROM proactive_exits WHERE item_id=?", (iid,))
        if not r or r["run_state"] not in ("queued", "running"):
            return
        refs = loads_obj(r["run_refs"], {})
        active = r["active_attempt_id"]
        if attempt_id is not None and attempt_id != active:
            return
        if active and key != "_turn" and key not in refs and "kind" not in val:
            return  # 旧尝试派出的任务晚到，新尝试没有登记这个任务
        refs[key] = {**(refs.get(key) or {}), **val}
        state, note = self._settle(refs)
        self._set_run(iid, state, note, refs, attempt_id=active)

    def _settle(self, refs: dict) -> tuple[str, str | None]:
        turn = refs.get("_turn")
        runs = [v for k, v in refs.items() if k != "_turn" and isinstance(v, dict)]
        bad = next((v for v in runs if v.get("state") == "failed"), None)
        if turn and turn.get("state") == "failed":
            return "failed", turn.get("note")
        if bad:
            return "failed", bad.get("note")
        going = next((v for v in runs if v.get("state") in ("running", "waiting")), None)
        if going:
            where = {"phone": self._t("手机上在办", "Running on your phone"), "browser": self._t("浏览器在办", "Running in the browser")}.get(going.get("kind") or "")
            return "running", going.get("note") or where
        if not turn:
            return "running", None
        if turn.get("state") == "waiting":
            return "running", turn.get("note")
        return "done", None

    # ---------- 他没点卡、在旁聊里自己办同一件事（场景 §7.6 断点 3） ----------
    def side_card(self, sid: str | None) -> str | None:
        """这个会话（或它往上所在的旁聊）挂着的、还在办的卡。"""
        seen: set[str] = set()
        while sid and sid not in seen:
            seen.add(sid)
            r = self.db.one("SELECT item_id FROM proactive_exits WHERE side_session_id=? AND status='acted' AND run_state='running'"
                            " ORDER BY acted_at DESC LIMIT 1", (sid,))
            if r:
                return r["item_id"]
            s = self.db.one("SELECT parent_id FROM sessions WHERE session_id=?", (sid,))
            sid = s["parent_id"] if s else None
        return None

    @staticmethod
    def _side_score(text: str, r: dict) -> tuple[int, float]:
        """他的话和这张卡说的事重合多少：(共有的三字片段数, 占较短一方的比例)，卡上要做的事和看到了 / 做了 / 主题两份取大的。"""
        from ..feeds.ideas import trigrams

        x, best = trigrams(text), (0, 0.0)
        for ref in (r["do"], " ".join(v for v in (r["topic"], r["seen"], r["did"]) if v)):
            y = trigrams(ref or "")
            n = len(x & y)
            if n:
                best = max(best, (n, n / min(len(x), len(y))))
        return best

    def match_side(self, sid: str, text: str) -> str | None:
        """他在旁聊开头几句说的是一张还没处理的差一步 / 建议卡上的事：重合得多直接挂上；有一点像的交给模型挑（后台，不挡这一轮）。
        返回直接挂上的 item_id。"""
        s = self.db.one("SELECT kind FROM sessions WHERE session_id=?", (sid,))
        if not s or s["kind"] != "side" or self.side_card(sid) or not (text or "").strip():
            return None
        n = self.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND role='user' AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%')", (sid,))["n"]
        if n > SIDE_FIRST:
            return None
        rows = self.db.all("SELECT * FROM proactive_exits WHERE status='new' AND exit IN ('one_step','suggest') AND side_session_id IS NULL"
                           " ORDER BY created_at DESC LIMIT 8")
        scored = sorted(((self._side_score(text, r), r) for r in rows), key=lambda x: x[0], reverse=True)
        scored = [(sc, r) for sc, r in scored if sc[0] > 0]
        if not scored:
            return None
        # 只有一张过线才直接挂；两张以上都过线就是并列，不按分数高低猜，交给模型挑
        sure = [x for x in scored if x[0][0] >= SIDE_SURE[0] and x[0][1] >= SIDE_SURE[1]]
        if len(sure) == 1:
            r = sure[0][1]
            return r["item_id"] if self.link_side(r["item_id"], sid) else None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._side_pick(sid, text, [r for _, r in scored[:5]]))
        _SIDE_PENDING.add(task)
        task.add_done_callback(lambda t: (_SIDE_PENDING.discard(t), t.cancelled() or not t.exception() or log.warning("旁聊没认出卡：%r", t.exception())))
        return None

    async def _side_pick(self, sid: str, text: str, rows: list[dict]) -> str | None:
        from .. import prompts
        from ..jobs.pipeline import S, Workflow, obj

        listing = "\n".join(f"- [{r['item_id']}] {r['topic']}｜看到：{r['seen'][:160]}｜{r['did'][:160]}" + (f"｜要做：{r['do'][:160]}" if r["do"] else "")
                            for r in rows)
        from ..conf.switches import Yielded

        wf = Workflow(self.app, "proactive", "side_card")
        for _ in range(3):  # 后台判断给前台让路：等他这一轮说完再问，又被抢就再等
            if not await self.app.background.wait_clear(poll=0.5):
                wf.end("busy", status="failed")
                return None
            try:
                res = await wf.model("side_card", role="proactive_judge", llm_kind="proactive.exit", schema=obj({"card_id": S}, ["card_id"]),
                                     task=prompts.render("steps/side_card", said=text[:600], items=listing))
                break
            except Yielded:
                continue
            except Exception as e:  # noqa: BLE001 模型不可用：不挂，卡照旧
                wf.end("failed", str(e)[:200], status="failed")
                return None
        else:
            wf.end("busy", status="failed")
            return None
        iid = str(res.get("card_id") or "").strip().strip("[]")
        wf.end("ok", iid or "none")
        return iid if iid in {r["item_id"] for r in rows} and self.link_side(iid, sid) else None

    def link_side(self, iid: str, sid: str) -> bool:
        """把这条旁聊挂到卡上：卡算他接了（不再能点、不算没理），写「在做：在旁聊里办」，办成了由 task_done 收成「已经办好了」。"""
        with self.db.write() as c:
            n = c.execute("UPDATE proactive_exits SET status='acted', acted_at=?, side_session_id=? WHERE item_id=? AND status='new' AND side_session_id IS NULL",
                          (now(), sid, iid)).rowcount
        if not n:
            return False
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        log.info("旁聊 %s 在办这张卡：%s（%s）", sid, r["topic"] or r["seen"][:20], iid)
        self.bus.emit(PROACTIVE_OFFER_ACTED, {"item_id": iid, "work_id": r["work_id"], "action": "accepted", "via": "side_chat", "topic": r["topic"],
                                                  "do": r["do"], "session_id": sid, **loads_obj(r["payload"], {})})
        self._set_run(iid, "running", self._t("在旁聊里办", "Being handled in a side chat"), refs={"side": {"kind": "side", "state": "running", "session_id": sid}})
        return True

    def side_dropped(self, sids: list[str]) -> list[str]:
        """挂着的旁聊被归档 / 删掉了、事还没办成：卡回到没处理的样子，还能点。返回放回去的 item_id。"""
        if not sids:
            return []
        rows = self.db.all(f"SELECT item_id FROM proactive_exits WHERE status='acted' AND run_state='running' AND side_session_id IN ({','.join('?' * len(sids))})",
                           tuple(sids))
        for r in rows:
            with self.db.write() as c:
                c.execute("UPDATE proactive_exits SET status='new', acted_at=NULL, side_session_id=NULL, run_state=NULL, run_note=NULL, run_refs=NULL WHERE item_id=?",
                          (r["item_id"],))
            self._publish_card_change(r["item_id"])
        return [r["item_id"] for r in rows]

    def _undo(self, r: dict) -> None:
        """撤销自建的跟进 / 目标：任务结束（不删，定时任务页能看到「已撤销」）、目标收起。"""
        from ..store.events import TASKS_UPDATED
        from ..tasking.tasks import DONE

        if r["job_id"] and loads_obj(r["payload"], {}).get("reopen"):  # 「没动静收掉了」那条的按钮是「接着跟」：任务恢复
            self.app.tasks.update(r["job_id"], enabled=True)
            return
        if r["job_id"]:
            t = now()
            self.app.tasks.set_state(r["job_id"], open_only=True, enabled=DONE, next_run_at=None, finished_reason="undone", finished_at=t)
            self.bus.emit(TASKS_UPDATED, {"job_id": r["job_id"], "change": "finished", "finished_reason": "undone"})
        if r["goal_id"] and r["exit"] == "notice":
            try:
                self.app.goals.update(r["goal_id"], status="active" if loads_obj(r["payload"], {}).get("reopen_goal") else "retired", celebrate=False)
            except (KeyError, ValueError):
                log.warning("撤销目标失败：%s", r["goal_id"], exc_info=True)

    # ---------- 这类事以后不用管（用户 11-13） ----------
    @staticmethod
    def _mutable(r: dict) -> bool:
        """卡上有没有「这类事以后不用管」：给判断那一步出的卡（办完的结果、差一步的、建议、问要不要再办）——以后这一类再来还是那一步判，清单它看得到。
        程序直接发的通知（模型连不上、建了跟进、目标收掉了）不给：没有哪一步会去看清单，点了也拦不住。接过来的目标交出的最后一步也不给。"""
        p = loads_obj(r["payload"], {})
        return bool(r["work_id"] or p.get("trigger_id") or p.get("ask")) and r["kind"] != "last_step"

    def _mute(self, r: dict) -> None:
        """他在卡上点了「这类事以后不用管」：记进「你说过不要的事」（哪一类、当时那张卡、什么时候，不到期，设置里能恢复）。哪一类 = 判断那一步出这张卡时
        写的那句（payload / 工作单说明里的 sort），没写就用卡的主题。以后属不属于这一类由模型对着清单定；这里不比字面、不设天数。这张卡按「不要」收起。"""
        p = loads_obj(r["payload"], {})
        if not p.get("test"):  # 测试注入的条目：点了也不记成他的
            sort = str(p.get("sort") or self._brief(r["work_id"]).get("sort") or r["topic"] or r["seen"]).strip()
            proactive_dont.add(self.db, "muted", r["item_id"], label=sort[:40], scope="kind",
                               extra={"seen": r["seen"][:200], "from": r["why"][:120], "kind": r["kind"], "origin": r["origin"]})
            self.bus.emit(ps.SETTINGS_UPDATED, ps.settings(self.app))
        if r["exit"] in ("one_step", "suggest"):  # 等着他点头的那件事到此为止（跟单、最后一步等订阅它）
            self.bus.emit(PROACTIVE_OFFER_ACTED, {"item_id": r["item_id"], "work_id": r["work_id"], "action": "declined", "via": "card", "topic": r["topic"],
                                                      "said": "", **{k: v for k, v in p.items() if k != "test"}})

    def card_mute(self, item_ids: list[str]) -> dict | None:
        """一条主动卡消息的「这类事以后不用管」入口（⋯ 菜单里）：这条上有哪一项能点（_mutable）就给；done = 能点的都已经点过。一项都没有返回 None。"""
        if not item_ids:
            return None
        rows = [r for r in (self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (i,)) for i in item_ids) if r and self._mutable(r)]
        if not rows:
            return None
        return {"label": self._t(*proactive_dont.MUTE_LABEL), "done": all(proactive_dont.find(self.db, "muted", r["item_id"]) is not None for r in rows)}

    async def mute_any(self, mid: str) -> dict:
        """⋯ 菜单里点「这类事以后不用管」：主动卡消息按卡上每一项记（还没处理的同时收起，处理过的只记这一类），其余 Familiar 自己发起的消息走 mute_message。返回这条消息现在的标签。"""
        from ..chat import msg_label

        m = self.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
        if not m:
            raise KeyError(mid)
        meta = loads_obj(m["meta"], {})
        if not (meta.get("source") == "proactive" and meta.get("category") == "proactive_card"):
            return self.mute_message(mid)
        ids = [i for i in (meta.get("item_ids") or []) if isinstance(i, str)]
        rows = [r for r in (self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (i,)) for i in ids) if r and self._mutable(r)]
        if not rows:
            raise ValueError("这条消息上没有这个选项")
        for r in rows:
            if proactive_dont.find(self.db, "muted", r["item_id"]) is not None:
                continue
            if r["status"] == "new":
                await self.act(r["item_id"], "mute")
            else:
                self._mute(r)
        return {"label": msg_label.for_meta(self.app, meta, mid)}

    def mute_message(self, mid: str) -> dict:
        """他在一条 Familiar 自己发起、不是卡的消息上点了「这类事以后不用管」（目标推进的话、主动消息、Familiar 自己建的跟进和内置任务的结果；
        哪些消息有这个选项见 msg_label.for_meta 的 mute）。这些话是各自那一轮的模型直接写的，没有「哪一类」那一句：记这条消息的标题和原文，
        属不属于这一类由以后各轮的模型对着清单定。返回这条消息现在的标签。"""
        from ..chat import msg_label
        from ..chat.presentations import strip_tokens

        m = self.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
        if not m:
            raise KeyError(mid)
        lab = msg_label.for_meta(self.app, loads_obj(m["meta"], {}), mid)
        if not lab or not lab.get("mute"):
            raise ValueError("这条消息上没有这个选项")
        if not lab["mute"]["done"]:
            text = " ".join(strip_tokens(m["content"] or "").split())
            proactive_dont.add(self.db, "muted", "msg:" + mid, label=(lab.get("title") or text)[:40], scope="kind",
                               extra={"seen": text[:200], "from": lab.get("from") or lab["cat"], "kind": lab["kind"]})
            self.bus.emit(ps.SETTINGS_UPDATED, ps.settings(self.app))
            lab = msg_label.for_meta(self.app, loads_obj(m["meta"], {}), mid)
        return {"label": lab}

    def _decline(self, r: dict, said: str, chat: bool = False, reason: str = "") -> None:
        """「先不用」：只收起这一张（用户 11-13），不代表以后都不提——不记进「你说过不要的事」，同一件事再来消息照常判、照常发
        （以后都不想听是卡上另一个选项，_mute）。chat：他没点按钮、在聊天里亲口回的不要（模型调 card_decline）——把原话记进记忆，作为事实给判断看，程序不拦；
        reason：模型对他那句话的一句理解（可空），跟在原话后面一起记。"""
        p = loads_obj(r["payload"], {})
        if r["exit"] not in ("one_step", "suggest"):
            return
        if r["kind"] == "last_step":  # 接过来的目标的最后一步：「不要」是这件事不做了、目标结束（last_step.taken）
            self.bus.emit(PROACTIVE_OFFER_ACTED, {"item_id": r["item_id"], "work_id": r["work_id"], "action": "declined", "via": "card", "topic": r["topic"], "said": said})
            return
        test = bool(p.pop("test", False))  # 测试注入的条目：说了不要也不记成他的话
        self.bus.emit(PROACTIVE_OFFER_ACTED, {"item_id": r["item_id"], "work_id": r["work_id"], "action": "declined", "via": "chat" if chat else "card", "topic": r["topic"],
                                                  "said": said, **p})
        mem = getattr(self.app, "memory", None)
        if mem is None or test or not chat or not said:
            return
        who = p.get("actor") or p.get("conversation") or ""
        text = self._t(f"{who + '说的' if who else ''}「{r['topic'] or r['seen'][:30]}」这件事，他回了「{said}」" + (f"（{reason}）" if reason else ""),
                       f"About {r['topic'] or r['seen'][:30]} he said \"{said}\"" + (f" ({reason})" if reason else ""))

        async def note() -> None:  # 记一笔后要在子进程里重建检索索引：登记进 jobs.bg，关停时和别的后台任务一起收（不留没人管的裸任务）
            try:
                await mem.note(text, kind="boundary", quote=said, explicit=True, source_message_id=r["message_id"])
            except Exception:
                log.warning("他回的「不要」没记进记忆", exc_info=True)

        bg.spawn(note(), name="proactive_exits.decline_note", quiet=True)

    def _refresh(self, iid: str) -> None:
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r or not r["presentation_id"]:
            return
        try:
            pres = self.app.presentations.get(r["presentation_id"])
        except KeyError:
            return
        items = [self._out(r) if x.get("item_id") == iid else x for x in pres["data"].get("items") or []]
        self._save(pres, {**pres["data"], "items": items})

    def _publish_card_change(self, iid: str) -> None:
        self._refresh(iid)
        self._emit(iid)

    def rewrite_notice(self, goal_id: str, kind: str, did: str, *, button: tuple[str, str] | None = None, dismiss: str = "", do: str = "",
                       extra: dict | None = None) -> list[str]:
        """这个目标的通知卡（如接手时那张「跟上你在做的事」）有了下文：原地改「做了」那一行，不挪位置、不另出一张。
        button=(字, 动作) 给了就把两个按钮和「去做什么」一起换成下文的（如最后一步的「去做 / 不要」；点了怎么办由 act 按 payload 里的记号转给下文那一方）。
        只改还没处理、他没亲手删掉的；和卡上现在的一样就不动（同一个下文再来一次不升版本、不发事件）。改了的升 card_revision、重建快照，
        那条消息里的卡跟着换（delta.presentation），再发 proactive.card.updated。返回改了哪几张。"""
        if button and button[1] not in ACTIONS:
            raise ValueError(f"button.action 取 {ACTIONS}")
        rows = self.db.all("SELECT * FROM proactive_exits WHERE goal_id=? AND kind=? AND exit='notice' AND status='new'", (goal_id, kind))
        rewritten_item_ids: list[str] = []
        for row in rows:
            if self.gone(row) == "deleted":  # 他删掉的那张不再改（删 = 不想看）
                continue
            # 新写上去的这一行同样过出口的那道检查（post 里的 card_guard）：带了工具名之类的就降级成不展示细节的话，按钮照换
            _, shown_did, guarded = card_guard.guard(self.app, kind=kind, origin=row["origin"] or "", seen="", did=did, en=self.cfg.language == "en")
            sets: dict = {"did": _lines(shown_did)[:600]}
            if button and button[0]:
                sets.update(button_label=button[0][:20], button_action=button[1], dismiss_label=dismiss[:20] or None, do=do[:800])
            payload = loads_obj(row["payload"], {})
            marked = {**payload, **(extra or {}), **({"guarded": guarded} if guarded else {})}
            if marked == payload and all(sets[k] == row[k] for k in sets):
                continue
            marked["updates"] = [*(payload.get("updates") or [])[-4:], {"at": int(now() * 1000), "did": row["did"]}]
            snapshot = dumps(self.build_snapshot({**row, **sets, "payload": dumps(marked)}))
            with self.db.write() as c:
                c.execute(f"UPDATE proactive_exits SET {', '.join(f'{k}=?' for k in sets)}, payload=?, updated_at=?, card_revision=card_revision+1,"
                          " action_snapshot=? WHERE item_id=?", (*sets.values(), dumps(marked), now(), snapshot, row["item_id"]))
            self._publish_card_change(row["item_id"])
            rewritten_item_ids.append(row["item_id"])
        return rewritten_item_ids

    def settle_notices(self, goal_id: str, kind: str, accepted: bool) -> int:
        """这个目标的下文已经定了（如最后一步做了 / 不要）：它还没处理的通知卡收起，按钮不再能点。卡上已经是下文那两个按钮的（rewrite_notice 换过）
        记成他定的那一样（做 → acted，不要 → declined）；还是原来的「撤销」的记 expired（撤销一个已结束的目标没有意义）。返回收了几张。"""
        rows = self.db.all("SELECT item_id, button_action FROM proactive_exits WHERE goal_id=? AND kind=? AND exit='notice' AND status='new'", (goal_id, kind))
        for row in rows:
            decided = "acted" if accepted else "declined"
            self._finish(row["item_id"], decided if row["button_action"] in EXECUTE_ACTIONS else "expired", "")
        return len(rows)

    def _emit_each(self, item_ids: list[str]) -> None:
        for item_id in item_ids:
            self._emit_one(item_id)

    def _emit(self, iid: str) -> None:
        self._emit_each([iid])

    def _emit_one(self, iid: str) -> None:
        r = self.db.one("SELECT exit, status FROM proactive_exits WHERE item_id=?", (iid,))
        if r:
            m = proactive_dont.find(self.db, "muted", iid) if r["status"] == "declined" else None  # 同 _out 的 muted、菜单 mute 项的 done：一个来源
            title = proactive_dont.muted_title(m) if m else ""
            self.bus.emit(UPDATED, {"item_id": iid, "exit": r["exit"], "status": r["status"], "muted": m is not None, **({"muted_kind": title} if title else {})})

    # ---------- 自建的跟进 / 目标（主动性设计 §5） ----------
    def tracking_notice(self, job_id: str, title: str, key: str, done_when: str, seen: str = "") -> dict | None:
        """tasks.track 新建了跟进：一句话 + 撤销。"""
        return self.post(exit="notice", seen=seen or self._t(f"「{key}」还没有结果", f"\"{key}\" isn't settled yet"),
                         did=self._t(f"建了跟进「{title}」：{done_when}就停，没变化不打扰", f"Following \"{title}\" until {done_when}; quiet unless it changes"),
                         button=self.program_button("undo"), topic=title, kind="tracking", job_id=job_id)

    def _self_goals(self) -> list[dict]:
        return [x for x in loads_obj(self.db.kv_get(SELF_GOALS), []) if isinstance(x, dict) and x.get("goal_id")]

    def self_goals_active(self) -> int:
        ids = [x["goal_id"] for x in self._self_goals()]
        if not ids:
            return 0
        return self.db.one(f"SELECT COUNT(*) AS n FROM goals WHERE status='active' AND goal_id IN ({','.join('?' * len(ids))})", tuple(ids))["n"]

    def self_goal(self, title: str, until: str, *, seen: str, topic: str, kind: str) -> dict | None:
        """他已经答应、有明确日期的事：建一个跟踪目标（结束条件 = 那天过去），一句话 + 撤销。同名的在跑就不建；自建的总数到上限也不建。"""
        from datetime import datetime, time

        try:
            end = datetime.combine(datetime.fromisoformat(until.strip()[:10]).date(), time(23, 59), tzinfo=ps.tz(self.app)).timestamp()
        except ValueError:
            return None
        if end <= now():
            return None
        title = title.strip()[:60]
        if self.db.one("SELECT 1 AS x FROM goals WHERE status='active' AND title=? LIMIT 1", (title,)):
            return None
        cap = int(design.policy("goals").get("tasks.background_active_max", 5))
        if self.app.tasks.assistant_active() >= cap:
            log.info("自建的跟进 / 目标已到上限，不建目标：%s", title)
            return None
        g = self.app.goals.create(title, self._t(f"{until[:10]} 过后自动收起", f"Closes after {until[:10]}"), source="assistant_tracking")
        self.db.kv_set(SELF_GOALS, json.dumps((self._self_goals() + [{"goal_id": g["goal_id"], "until": end, "at": now()}])[-50:]))
        return self.post(exit="notice", seen=seen, did=self._t(f"建了目标「{title}」，{until[:10]} 过后自动收起", f"Made a goal \"{title}\"; closes after {until[:10]}"),
                         button=self.program_button("undo"), topic=topic, kind="goal", goal_id=g["goal_id"], timely=False)

    def housekeep(self) -> dict:
        """每次判断之后的例行事：节制放开了就把存着的卡发出去；到期的自建目标、没动静的自建跟进收掉并说一声；模型出问题说一声。"""
        # 定时判断和手动运行在释放判断锁后分别进入写线程，同一批卡只处理一次。
        if not self._housekeep_lock.acquire(blocking=False):
            return {}
        try:
            return self._housekeep_once()
        finally:
            self._housekeep_lock.release()

    def _housekeep_once(self) -> dict:
        out = {"cards_flushed": self.flush(), "exits_retried": self._retry_exits()}
        goals = self._self_goals()
        closed = 0
        cutoff = now()
        kept_goals = []
        for x in goals:
            if float(x.get("until") or 0) > cutoff:
                kept_goals.append(x)
                continue
            g = self.db.one("SELECT goal_id, title, status FROM goals WHERE goal_id=?", (x["goal_id"],))
            if g and g["status"] == "active":
                self.app.goals.update(g["goal_id"], status="completed", celebrate=False)
                self.post(exit="notice", seen=self._t(f"「{g['title']}」的日子过了", f"\"{g['title']}\" is past"), did=self._t("目标收起了", "Closed the goal"),
                          button=self.program_button("undo"), topic=g["title"], kind="goal", goal_id=g["goal_id"], payload={"reopen_goal": True})
                closed += 1
        if len(kept_goals) != len(goals):
            self.db.kv_set(SELF_GOALS, json.dumps(kept_goals))
        # 不再按「几天没变化」替模型收掉跟进（F-04）：每次运行把跟了多久、最近几次看到什么给 worker，由它决定继续、放慢还是停掉
        out["closed"] = closed
        out["model_notice"] = bool(self.model_notice())
        return out

    def _settled(self, wid: str | None, failed: bool = False) -> None:
        pw = getattr(self.app, "proactive_work", None)
        if pw is not None:
            pw.exit_settled(wid, failed)

    def _retry_exits(self) -> int:
        """工作单做完了、出卡时出错的（G-C1-03）：再出一次。上次已记下条目、只是没发进聊天的，直接发那一条。返回补出了几张。"""
        pw = getattr(self.app, "proactive_work", None)
        if pw is None:
            return 0
        n = 0
        for wid, event, p in pw.exits_due():
            try:
                old = self.db.one("SELECT item_id, exit, timely, presentation_id, held_reason FROM proactive_exits WHERE work_id=? ORDER BY created_at DESC LIMIT 1", (wid,))
                if old and not old["presentation_id"] and not old["held_reason"]:
                    self._surface(old["item_id"])
                    self._emit(old["item_id"])
                elif not old:
                    (self._from_work if event == PROACTIVE_WORK_DONE else self._from_offer)(p)
            except Exception:  # 还是出不成：记一次，下次例行检查再试
                log.exception("proactive exit retry %s", wid)
                self._settled(wid, failed=True)
                continue
            self._settled(wid)
            n += 1
        return n

    def missed(self, wid: str, model_down: bool) -> dict | None:
        """一张主动工作单因为模型没响应（超时 / 所有来源都失败）没做成：在主聊天留一条「这条消息没处理成」带「重试」，不让用户不知道漏了一条。
        model_down 由调用方按异常类型 / 类别判断（proactive_work.model_unresponsive），这里不看报错文字。
        只管别人发来的消息、订单这类有时效的事（kind=event）；测试注入的不说；同一条还开着的卡不重复出。出不了卡只记日志，不影响队列。"""
        if not model_down:
            return None
        try:
            r = self.db.one("SELECT trigger FROM proactive_work WHERE work_id=?", (wid,))  # 工作单开工时记的触发（能重放）
            t = loads_obj(r["trigger"], {}) if r else {}
            if t.get("kind") != "event" or (t.get("payload") or {}).get("test"):
                return None
            title = re.sub(r"\s+", " ", str(t.get("title") or t.get("summary") or "")).strip()[:40] or self._t("一条消息", "A message")
            if self.db.one("SELECT 1 AS x FROM proactive_exits WHERE kind='work_failed' AND status='new' AND topic=? LIMIT 1", (title,)):
                return None
            return self.post(exit="notice", seen=self._t(f"有一条没处理成：{title}", f"Couldn't handle this one: {title}"),
                             did=self._t("模型一直没有回应，这条先放着了；模型恢复后跟我说一声，我再看一遍", "The model didn't respond, so I left it; tell me once it's back and I'll look again"),
                             button=self.program_button("retry"), topic=title, kind="work_failed", timely=False, payload={"retry_work": wid})
        except Exception:  # 留痕出错不挡主动链路
            log.warning("missed-work card failed: %s", wid, exc_info=True)
            return None

    def _retry_missed(self, r: dict) -> None:
        wid = loads_obj(r["payload"], {}).get("retry_work")
        tr = getattr(self.app, "proactive", None)
        if not wid or tr is None:
            raise ValueError("这一条没有可重试的事")
        try:
            src = tr.replay_source(work_id=str(wid))
        except KeyError as e:
            raise ValueError(str(e).strip("'")) from None

        async def go() -> None:
            try:
                await tr.replay(src)
            except Exception:  # 重试本身失败：再失败一次会再留一条
                log.warning("retry of missed work %s failed", wid, exc_info=True)

        bg.spawn(go(), name="proactive_exits.retry_missed")

    def _close_model_cards(self) -> int:
        """没有任何模型问题了：还开着的「模型」类卡收成已恢复。没有开着的就什么也不做。"""
        n = 0
        for r in self.db.all("SELECT item_id FROM proactive_exits WHERE kind='model' AND status='new'"):
            if self.close_done(r["item_id"], note=self._t("模型已经能用了", "The model works now")):
                n += 1
        return n

    def _model_view(self) -> dict | None:
        ms = getattr(self.app, "model_sources", None)
        if ms is None:
            return None
        try:
            return ms.view(refresh=False)
        except Exception:  # 模型配置读不了不挡主动链路
            log.warning("model_sources.view failed", exc_info=True)
            return None

    @staticmethod
    def _model_configured(v: dict) -> bool:
        """这核有没有真配过模型来源（1.3 的判据，只读 model_sources.view 的回包，不碰库）。
        算「配过」的三种：
          - kind == "user"：自己的 API Key；本机引擎（Strata / Ollama …）也是这一种行（model/engines.adopt 把
            http://127.0.0.1:18099/v1 登记成一条普通来源），所以本地引擎天然算在内；
          - kind == "share"：朋友的共享算力；
          - kind == "platform" 且真有 provider、探测没判死：发行方自带的那条（测试核 / 平台核），有它就不是「全新核」。
        一条都没有 = 全新 Core 从没配过模型：不弹「模型都连不上」的主动卡，交给 ModelGate 引导。"""
        for r in v.get("sources") or []:
            if r.get("kind") in ("user", "share"):
                return True
            if r.get("kind") == "platform" and (r.get("providers") or []) and r.get("reachable", True):
                return True
        return False

    def _model_problem(self, v: dict) -> tuple[str | None, str, str, dict | None]:
        """现在的模型有没有问题：(key, 卡上写什么, 怎么办, 正在用的来源)。key 为 None = 没问题。"""
        cur = next((r for r in v.get("sources") or [] if r.get("in_use")), None)
        key, seen, did = None, "", ""
        if not v.get("usable"):
            # 全新 Core、从没配过任何模型来源（sources 里一条用户 API、共享算力、本地引擎都没有）：这不是「模型坏了」，
            # 是「还没配」。这时候发一张「模型都连不上」会让刚装完的人以为机器有病，而真正该走的是 ModelGate 那道唯一的模型闸门。
            # 静默交给它（2026-12-15 / D4、6.1-④）。
            if not self._model_configured(v):
                return None, "", "", None
            key, seen, did = "unusable", self._t("模型都连不上", "No model is reachable"), self._t("后台的活先停着；去换一个能用的", "Background work is paused; pick one that works")
        elif cur and cur.get("state"):
            key = f"{cur['id']}:{cur['state']}"
            seen = self._t(f"「{cur.get('name')}」{cur.get('state_msg') or '用不了了'}", f"\"{cur.get('name')}\": {cur.get('state_msg') or 'unavailable'}")
            did = self._t("先换到别的来源，或者等它恢复", "Switch to another source, or wait for it to recover")
        elif cur and (bad := next((c for c in cur.get("checks") or [] if not c.get("ok") and c.get("required", True)), None)):
            key = f"{cur['id']}:check:{bad.get('name') or bad.get('id')}"
            seen = self._t(f"「{cur.get('name')}」自检没过：{(bad.get('error') or '')[:60]}", f"\"{cur.get('name')}\" failed a check: {(bad.get('error') or '')[:60]}")
            did = self._t("换个模型，或者照提示改一下设置", "Pick another model or fix the setting")
        return key, seen, did, cur

    def sync_model_cards(self) -> int:
        """模型来源一变（models.updated）就看一眼：问题没了，聊天里还开着的「模型」类卡当场收成已恢复，不等下一轮例行检查（那一轮最久隔一小时，
        11-15 sunny：配好模型后「模型都连不上」那张卡一直留着）。这里只收卡、不出新卡，出新卡仍在 model_notice（例行检查）里。"""
        if not self.db.one("SELECT 1 AS x FROM proactive_exits WHERE kind='model' AND status='new' LIMIT 1"):
            return 0
        v = self._model_view()
        if v is None or self._model_problem(v)[0] is not None:
            return 0
        self.db.kv_set(MODEL_NOTICE, "{}")
        return self._close_model_cards()

    def model_notice(self) -> dict | None:
        """模型管理只在出问题、要他决定时说话（主动性设计 §1-6）：一个模型都用不了、正在用的共享算力失效 / 到额度、正在用的自己的 API 自检没过。
        同一个问题只说一次，好了就清掉记录；按钮直接去「设置 › 模型」。"""
        v = self._model_view()
        if v is None:
            return None
        key, seen, did, cur = self._model_problem(v)
        said = loads_obj(self.db.kv_get(MODEL_NOTICE), {})
        if key is None:
            if said:
                self.db.kv_set(MODEL_NOTICE, "{}")
            self._close_model_cards()  # 模型好了：以前说「模型都连不上」的卡还留在聊天里，标成已恢复，不再让他去点（11-15 sunny：配好模型后那张卡还在）
            return None
        if key in said:
            return None
        self.db.kv_set(MODEL_NOTICE, json.dumps({key: now()}))
        # key 只用来记「这个问题说过了」；卡上的标题给他看，写来源名，不露内部状态词
        topic = (cur or {}).get("name") if key != "unusable" else None
        return self.post(exit="notice", seen=seen, did=did, button=self.program_button("fix"), topic=topic or self._t("模型", "Models"), kind="model", timely=True,
                         payload={"open": OPEN["model"]})

    # ---------- 查询 ----------
    def _out(self, r: dict) -> dict:
        file = None
        if r["artifact_id"]:
            try:
                file = self._file(r["artifact_id"])
            except Exception:  # noqa: BLE001 文件读不了也要出卡
                file = None
        button, dismiss = {"label": r["button_label"], "action": r["button_action"]}, r["dismiss_label"]
        if r["button_action"] == "wrong":  # 先前本发出的卡：主按钮是「不对」、没有肯定项。现在读出来换成没有文字的 ack（不显示）+ 次要的「不对」
            button, dismiss = {"label": "", "action": "ack"}, dismiss or r["button_label"]
        if not button["label"]:  # 没有肯定项（模型没写主按钮的字）：次要按钮也不单独出，只给文字
            dismiss = None
        topic, seen = _shown_topic(r), r["seen"]
        if r["kind"] == "handoff_goal":
            from ..mem.history_loop import goal_text

            topic, seen = goal_text(topic, self.cfg.language), goal_text(seen, self.cfg.language)
        return {"item_id": r["item_id"], "exit": r["exit"], "seen": seen, "did": r["did"],
                "card_revision": r["card_revision"], "active_attempt_id": r["active_attempt_id"], "button": button,
                # 这一版可见的执行快照：端上只在 card_revision ≥ 1 且有它时才给确认按钮；没有就是历史卡，先 proactive.card.review
                "action_snapshot": self._shown_snapshot(r),
                "dismiss": {"label": dismiss} if dismiss else None, "why": r["why"], "topic": topic, "kind": r["kind"],
                "timely": bool(r["timely"]), "status": r["status"], "file": file, "artifact_id": r["artifact_id"], "goal_id": r["goal_id"], "job_id": r["job_id"],
                "created_at": int(r["created_at"] * 1000), "acted_at": int(r["acted_at"] * 1000) if r["acted_at"] else None, "progress": self._progress(r),
                "updated_at": int(r["updated_at"] * 1000) if r.get("updated_at") else None, "side_session_id": r.get("side_session_id"),
                "said": r.get("said") if r["status"] in ("acted", "declined") else None,
                # 这类事以后不用管：mute = 卡上那个选项（null = 这张卡没有）；muted = 他点过、现在还生效（设置里恢复了就是 false）
                "mute": {"label": self._t(*proactive_dont.MUTE_LABEL)} if self._mutable(r) else None,
                "muted": r["status"] == "declined" and proactive_dont.find(self.db, "muted", r["item_id"]) is not None}

    def _progress(self, r: dict) -> dict | None:
        """卡上那一行：排队中 / 在做（手机上在办 / 等你回话…）/ 办成了 / 没办成：原因。label 是端上原样显示的整句。"""
        st = r.get("run_state")
        if st not in RUN_LABEL:
            return None
        note = r.get("run_note") or ""
        return {"state": st, "note": note, "label": self._t(*RUN_LABEL[st]) + (self._t(f"：{note}", f": {note}") if note else "")}

    def get(self, iid: str) -> dict:
        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))
        if not r:
            raise KeyError(f"没有这一条：{iid}")
        return self._out(r)

    def list(self, exit: str | None = None, limit: int = 50, *, discovery: bool = False, goal_id: str | None = None) -> list[dict]:
        self._prepare_list(exit)
        return self._list_items(exit, limit, discovery, goal_id)

    def _prepare_list(self, exit: str | None) -> None:
        if exit is not None and exit not in ("done", "one_step", "suggest"):
            raise ValueError("exit 取 done / one_step / suggest")
        card_state.reconcile(self.app)  # 列之前对一次账（限频）：在办的卡手机任务早已收尾的收成真实结果

    def _list_items(self, exit: str | None, limit: int, discovery: bool, goal_id: str | None) -> list[dict]:
        cap = max(1, min(200, int(limit)))
        q = "SELECT * FROM proactive_exits WHERE exit!='notice' AND status!='undone'" + (" AND exit=?" if exit else "") + (" AND goal_id=?" if goal_id else "")
        if discovery:  # 目标页只列没处理的主动卡；接过来的目标交出的最后一步也列进「差一步的」，三列里看得到下文（用户 11-27）。先过滤再占名额。
            q += " AND status='new'"
        q += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        # 列什么只看卡本身的状态：留在清空掉那段对话里的照列（清空主聊天不影响主动发现，用户 11-13）；
        # 他在主聊天里点「删除」删掉的卡（gone == "deleted"）照旧不列成没处理（删除的现有行为不变）
        args = ((exit,) if exit else ()) + ((goal_id,) if goal_id else ())
        out, offset = [], 0
        while True:
            rows = self.db.all(q + " OFFSET ?", args + (cap, offset))
            out.extend(self._out(r) for r in rows if not (r["status"] == "new" and self.gone(r) == "deleted"))
            if not discovery or len(out) >= cap or len(rows) < cap:
                return out[:cap]
            offset += len(rows)  # 删掉的记录不占窗口名额，继续找更早但仍待处理的卡。

    def with_menu(self, it: dict) -> dict:
        """给端上的一条加「⋯」菜单（chat/card_menu.py）。不进 _out：_out 会存进聊天卡的数据，菜单是现算的、不落库。"""
        from ..chat import msg_label

        r = self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (it["item_id"],))
        return {**msg_label.card_copy(self.app, it), "menu": self.menu_fn(it, bool(r) and self._mutable(r)) if self.menu_fn else []}

    def text_of(self, iid: str) -> str:
        """一条的三行原文（核对 / 回报用）：看到了 / 做了 / [按钮]。"""
        it = self.get(iid)
        head = self._t(*HEAD.get(it["exit"], HEAD["done"]))
        lines = [self._t(f"看到了：{it['seen']}", f"Saw: {it['seen']}") if it["seen"] else "",
                 f"{head}{self._t('：', ': ')}{it['did']}" if head else it["did"],  # 只换标签后的分隔符：正文 / 引文里的标点原样
                 "  ".join(f"[{x}]" for x in (it["button"]["label"], (it["dismiss"] or {}).get("label")) if x)]
        return "\n".join(x for x in lines if x)


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def exits() -> "ProactiveExits":
        """主动出口在路由登记之后才可能换实例（测试重建），每次调用时现取。"""
        return app.proactive_exits

    async def act(p, conn):
        need(p, "item_id")
        need(p, "action")
        log.info("proactive.card.act received item_id=%.80r action=%.24r", p["item_id"], p["action"])
        raw_card_revision = p.get("card_revision")
        raw_request_id = p.get("request_id")
        raw_retry_of = p.get("retry_of")
        card_revision: int | None = None
        if raw_card_revision is not None:
            try:
                if isinstance(raw_card_revision, bool) or (
                    isinstance(raw_card_revision, float) and not raw_card_revision.is_integer()
                ):
                    raise ValueError
                card_revision = int(raw_card_revision)
            except (TypeError, ValueError):
                raise RpcError("bad_request", "card_revision 必须是整数") from None
        request_id: str | None = None
        if raw_request_id is not None:
            request_id = str(raw_request_id)
            if not (1 <= len(request_id) <= 128):
                raise RpcError("bad_request", "request_id 长度须在 1–128 字符之间") from None
        retry_of: str | None = str(raw_retry_of) if raw_retry_of is not None else None
        try:
            ex = exits()
            res = await ex.act(
                str(p["item_id"]), str(p["action"]),
                card_revision=card_revision,
                request_id=request_id,
                retry_of=retry_of,
            )
            return {**res, "item": ex.with_menu(res["item"])} if res.get("item") else res
        except KeyError as e:
            raise RpcError("not_found", str(e).strip("'")) from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        except RuntimeError as e:
            raise RpcError("busy", str(e)) from None

    async def review(p, conn):
        """proactive.card.review：历史卡（card_revision=0）展开时建第 1 版并返回，端上按返回的这一版展示后才给确认。"""
        need(p, "item_id")
        try:
            ex = exits()
            res = ex.review(str(p["item_id"]))
            return {"item": ex.with_menu(res["item"]), "reviewed": res["reviewed"]}
        except KeyError as e:
            raise RpcError("not_found", str(e).strip("'")) from None

    async def lst(p, conn):
        p = p or {}
        try:
            ex = exits()
            exit, limit = p.get("exit") or None, int(p.get("limit") or 50)
            ex._prepare_list(exit)  # 对账会读取回合状态、更新卡片，留在事件循环。
            items = await bg.current().thread(ex._list_items, exit, limit, True, str(p.get("goal_id") or "") or None,
                                              kind="goal_read", name="proactive.discover.list")
            return {"items": [ex.with_menu(x) for x in items]}
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    async def mute(p, conn):
        need(p, "message_id")
        try:
            muted = await exits().mute_any(str(p["message_id"]))
            return {"label": muted["label"]}
        except KeyError as e:
            raise RpcError("not_found", str(e).strip("'")) from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    async def inject(p, conn):
        """proactive.card.inject：owner 设备直接发一张「做完了」的主动卡到主聊天（演示 / 运维用，不走判断链路）。
        走和真实出口同一条路（post → 存 proactive_exits → 主聊天 proactive_card 消息 → 广播），所以点「打开」时 proactive.card.act 找得到记录。"""
        from ..identity import trust

        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能直接发主动卡")
        p = p or {}
        need(p, "seen", "did")
        source = str(p.get("source") or "proactive")
        if source != "proactive":
            raise RpcError("bad_request", "source 目前只能是 proactive")
        aid, path = str(p.get("artifact_id") or "").strip(), str(p.get("artifact_path") or "").strip()
        if bool(aid) == bool(path):
            raise RpcError("bad_request", "artifact_id、artifact_path 要给且只给一个")
        try:
            if path:  # 工作区里已有的文件，登记成产物（同一路径只登记一次）
                aid = app.artifacts.register(path, session_id=None, title=str(p.get("title") or "").strip() or None)["artifact_id"]
            elif not app.db.one("SELECT 1 AS x FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,)):
                raise RpcError("not_found", f"没有这份产物：{aid}")
        except (FileNotFoundError, ValueError, OSError) as e:
            raise RpcError("bad_request", f"产物路径不可用：{e}") from None
        label = str(p.get("button") or "").strip()  # 调用方给什么字就是什么字，没给就没有按钮
        did, seen = str(p["did"]).strip(), str(p["seen"]).strip()
        topic = str(p.get("topic") or "").strip() or app.artifacts.shown_title(app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,)))[:40]  # 卡头显示的主题：默认是产物标题
        it = exits().post(exit="done", seen=seen, did=did, button=(label, "open"), topic=topic, kind=str(p.get("kind") or "media")[:40],
                       origin=f"inject:{aid}", artifact_id=aid, fresh=True, payload={"injected": True})
        if it is None:
            raise RpcError("busy", "主动消息模块没开，卡没发")
        row = app.db.one("SELECT presentation_id, message_id, held_reason FROM proactive_exits WHERE item_id=?", (it["item_id"],))
        return {"item_id": it["item_id"], "artifact_id": aid, "presentation_id": row["presentation_id"], "message_id": row["message_id"],
                "delivered": bool(row["message_id"]), "held_reason": row["held_reason"]}

    return [
        Route("proactive.card.act", act, owner="U19-proactive", kind="write"),
        Route("proactive.discover.list", lst, owner="U19-proactive", kind="read"),
        Route("proactive.card.review", review, owner="U19-proactive", kind="write"),
        Route("proactive.mute", mute, owner="U19-proactive", kind="write"),
        Route("proactive.card.inject", inject, owner="U19-proactive", kind="write", audience="internal", category="ops")]


def _scrub_request_acks(scope, d) -> int:
    """请求回执里写到这件事的：先去掉先前嵌入的整张卡（item），剩下的还命中、或根本不是 JSON，就只留 accepted。request_id / attempt_id 这些列不动，重放靠它们。"""
    rows = scope.hit_rows(d, "proactive_action_requests", ("ack",), extra=("request_id",))
    for row in rows:
        ack = loads_obj(row["ack"], {})
        if not isinstance(ack, dict) or not ack:
            ack = {"accepted": False}
        ack.pop("item", None)
        if scope.hit(dumps(ack)):
            ack = {"accepted": bool(ack.get("accepted"))}
        with d.write() as cursor:
            cursor.execute("UPDATE proactive_action_requests SET ack=? WHERE request_id=?", (dumps(ack), row["request_id"]))
    return len(rows)


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子：已出的卡写到这件事的，标过期（端上不再给按钮）、文字全清空；删会话时挂着这个旁聊的卡，还没办成的回到没处理（还能点），办好了的也不再指向它。"""
    d = scope.conn(app, cx)
    if not d.has("proactive_exits"):
        return {}
    have = d.cols("proactive_exits")
    n = 0
    if scope.matching:
        cols = ("seen", "did", "why", "topic", "do", "said", "payload", "button_label", "dismiss_label", "held_reason", "run_note", "run_refs", "action_snapshot")
        rows = scope.hit_rows(d, "proactive_exits", cols, extra=("item_id",))
        sets = {"status": "expired", **scope.blank_sets(d, "proactive_exits", cols, {"payload": "{}"})}
        sql, args = scope.sql_sets(sets)
        for part in scope.chunks([r["item_id"] for r in rows]):
            with d.write() as c:
                c.execute(f"UPDATE proactive_exits SET {sql} WHERE item_id IN ({','.join('?' * len(part))})", (*args, *part))
        n += len(rows)
        if d.has("proactive_action_requests"):
            n += _scrub_request_acks(scope, d)
    if scope.sessions and d.has("proactive_action_attempts"):
        for part in scope.chunks(scope.sessions):
            ids = f"SELECT attempt_id FROM proactive_action_attempts WHERE session_id IN ({','.join('?' * len(part))})"
            with d.write() as c:
                if "active_attempt_id" in have:
                    c.execute(f"UPDATE proactive_exits SET active_attempt_id=NULL WHERE active_attempt_id IN ({ids})", part)
                if d.has("proactive_action_requests"):
                    c.execute(f"DELETE FROM proactive_action_requests WHERE attempt_id IN ({ids})", part)
                c.execute(f"DELETE FROM proactive_action_attempts WHERE attempt_id IN ({ids})", part)
    if scope.sessions and "side_session_id" in have:
        ex = getattr(app, "proactive_exits", None)
        if ex is not None and not scope.archive:
            try:
                ex.side_dropped(list(scope.sessions))  # 还没办成的卡回到没处理
            except Exception:  # 卡写不上不挡删除
                log.exception("side chat cards")
        for part in scope.chunks(scope.sessions):
            with d.write() as c:
                c.execute(f"UPDATE proactive_exits SET side_session_id=NULL WHERE side_session_id IN ({','.join('?' * len(part))})", part)
    return {"proactive": n} if n else {}
