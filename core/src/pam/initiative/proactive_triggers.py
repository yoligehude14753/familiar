# 主动链路的触发与判断（主动性设计 2026-11-11 §3；说明 docs/design/proactive.md「现状与重构」）。
# 触发只比较库里存的确定性事实（借 Multica issue wakeup）：新消息 / 订单（proactive_events）、新观察 / 上传 / 产物 / claim / 24 小时内的日历 / 对主动结果的正向反应 / 动态命中背景。
# 每个触发 key 唯一（幂等、落库、重启不丢）→ 一步 judge（三问 → done / one_step / suggest / notice，或 [quiet]，借 nanoMuse QUIET_MARKER）→
# 代码按证据分级硬改出口 → done / one_step 入队工作单（proactive_work 后台做），suggest / notice 直接交 proactive_exits。不要求先有画像 claim。
# 不轮询外部源（那是 core-sched 的触发器），不新增任何固定时段作业：事件到达去抖后处理，每小时主动推送顺带补扫。
from __future__ import annotations
from ..jobs import gate_of

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import sqlite3
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Awaitable, Callable

from ..base import card_result, design
from ..base.clock import frozen_now, window_now
from .. import prompts
from ..guard import safety
from ..model import model_gate
from ..jobs.consts import QUIET, STRONG_KINDS, WAIT_COMPUTE
from ..jobs import pins as jobs_pins
from ..jobs import probe as card_probe
from ..jobs import wait as unified_wait
from . import proactive_ledger as ledger
from . import proactive_settings as ps
from ..conf.switches import Yielded
from ..store.db import missing_table, new_id, now, write_off_loop
from ..store.events import AGENTS_SESSION_ENDED, ARTIFACTS_UPDATED, DELTA_TURN_DONE, FEED_UPDATED, MEMORY_UPDATED, MESSAGE_REACTION
from ..model.llm import LLMError
from ..jobs.pipeline import S, StepError, Workflow, obj
from .proactive_events import overlap
from ..base.jsonx import loads_obj, sql_meta
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.events import EventBus

log = logging.getLogger("pam.proactive")


def _norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(s or "").lower())


def similarity(a: str, b: str) -> float:
    """三元组 Jaccard（同 ideas.similarity）；本仓库没有 embedding，用它代替 design 里的 embedding 相似度。"""
    def tri(s: str) -> set[str]:
        s = _norm(s)
        return {s[i:i + 3] for i in range(max(0, len(s) - 2))} or ({s} if s else set())
    x, y = tri(a), tri(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def fingerprint(cat: str, entity: str, date: str) -> str:
    """事件指纹（design §4.3）：(类别, 实体, 日期) 归一后哈希。"""
    return hashlib.sha1(f"{cat}|{_norm(entity)}|{date}".encode()).hexdigest()[:16]


def _goal_brief(app, with_status: bool) -> str:
    """判断的目标上下文：用户的目标在前；追踪项（assistant_tracking，目标的一种来源）另起一段，不混进目标（P2-6）。"""
    line = lambda g: f"- {g['title']}：{g['momentum'] or g['summary']}" + (f"（{g['momentum_status']}）" if with_status else "")
    mine = "\n".join(line(g) for g in app.goals.own("active")) or "（无）"
    tr = app.goals.list("active", source="assistant_tracking")[: int(design.policy("goals").get("tracking.inject_limit", 10))]
    return mine + (f"\n{'Things being tracked:' if app.cfg.language == 'en' else '正在追踪的事：'}\n" + "\n".join(line(g) for g in tr) if tr else "")


def _ws_text(app, name: str, limit: int = 3000) -> str:
    """工作区文件正文（去掉注释和空行），给判断直接看；空的写"（空）"。"""
    t = re.sub(r"<!--.*?-->", "", app.ws.read(name) or "", flags=re.S)
    t = "\n".join(ln for ln in t.splitlines() if ln.strip())
    return t[:limit] or ("(empty)" if app.cfg.language == "en" else "（空）")

KINDS = ("material", "background", "calendar", "reaction", "feed", "event")
KIND_NAMES = {"material": ("新材料", "new material"), "background": ("新背景", "new background"), "calendar": ("日程临近", "upcoming event"),
              "reaction": ("你的反应", "your reaction"), "feed": ("外部信息命中", "outside news that matches"),
              "event": ("新消息 / 新事件", "new message or event")}
INGEST_UPDATED = "ingest.updated"
WORK_QUEUED, WORK_UPDATED = "proactive.work_queued", "proactive.work_updated"
CURSOR = "proactive.triggers.cursor"  # 以前的 work_off / work_cooldowns / work_silence 已并进 proactive_dont（你说过不要的事）
# 这些错误是算力暂时用不了，不是这条信号判不出来：不记失败次数，下一次 tick 再判（朋友额度用完就等第二天，不换到付费的）
COMPUTE_WAIT = frozenset({"share_daily", "share_total", "share_offline", "share_busy", "share_owner_busy", "share_owner_error", "share_owner_no_model", "share_relay_down",
                          "connect", "timeout", "network", "upstream", "rate", "no_source", "bg_paid_off", "bg_paid_cap", "share_reserved"})
MATERIAL_KINDS = ["file", "session", "mail", "document", "bookmark", "photo", "image", "audio", "video"]
MEDIA_ORIGINS = ["ingest:android.photos"]
MATERIAL_SKIP = ["removed", "retracted", "dir_meta"]
CALENDAR_KINDS = ["event"]  # Android 落库 event，Mac 上报 calendar.event；删除 calendar.event.removed 不算
CALENDAR_SKIP = ["removed"]
CAT = "W"  # proactive_log.category：主动判断（触发 → judge → 出口）
JUDGE = obj({"exit": {"type": "string", "enum": ["done", "one_step", "suggest", "notice", "update", "quiet"]}, "card_id": S, "reason": S, "topic": S, "sort": S, "seen": S, "say": S,
             "plan": S,
             "button": S, "no": S, "do": S, "research": S, "standing": {"type": "string", "enum": ["agreed", "undecided", "open"]}, "when": S, "until": S,
             "timely": {"type": "boolean"}, "goal": S, "claim_ids": {"type": "array", "items": S},
             "weight": {"type": "string", "enum": ["urgent", "useful", "interesting", "none"]},
             "same_as": S}, ["exit", "reason", "topic"])
# 一批新到的话里不止一件事：第一件写在最外层，其余每件在 more 里各交一份同样的字段（拆不拆、哪句归哪件由模型定，代码不按词拆）
JUDGE["additionalProperties"] = False
JUDGE["properties"]["more"] = {"type": ["array", "null"], "items": {**JUDGE, "properties": dict(JUDGE["properties"])}}
# 同一件事又来了（docs/design/proactive.md「同一件事又来了」；用户 11-13：「识别到了就重发，除非用户点不再提醒」）：
# 判断说值得出声就出，不再因为「同一件事、没有新东西、之前问过他」不出声。模型只交 same_as（说的是之前哪一件），程序只用它定发哪一张（_repeat）：
# 那件事的卡还开着（或问过他、卡已经不在他对话里）→ 改好那张卡挪到 / 重新发到最新，不另起一张；办完了、没办成、他停下了、点过「先不用」→ 另出一张到最新。
# 唯一不出的：他说过「这类事以后不用管」、判断对着清单认出这次属于那一类。
# 一件事上一次做到哪：code → (状态, 给判断看的话, 卡上对他说的话 中 / 英)。状态：open 还开着 / closed 已了结 / unseen 查过但没给他看过东西 /
# gone 问过他、那张卡已经不在他的对话里 /
# declined 他点了先不用（只收起了那张）/ void 没做成、取消、撤销（不算办过，再来就是新的一件事）
R_NEEDS_USER = "needs_user"  # 交付物存在性闸拦下、逼了一轮也没产出的工单（proactive_work.py 同一串）：不是「不做」，是缺东西做不出来
PRIOR = {"preparing": ("open", "在准备，还没发给他", "", ""), "held": ("open", "备好了，还没发给他（主动消息关着或暂停中）", "", ""),
         "asked": ("open", "已经问过他，还没回", "", ""), "following": ("open", "在跟，有变化才说", "", ""), "running": ("open", "他点了，正在办", "", ""),
         "given": ("closed", "做完给他了", "做完给过你", "I gave you the result"), "opened": ("closed", "做完给他了，他打开看过", "做完给过你", "I gave you the result"),
         "done": ("closed", "办成了", "办成了", "it got done"), "not_done": ("closed", "他点了，没办成", "没办成", "it didn't go through"),
         # 他点了办、办到一半自己停下了（chat.cancel）：不是没点，也不是不要
         "stopped": ("closed", "他点了办，办到一半他自己停下了", "办到一半你停下了", "you stopped it partway"),
         # 已交付：做完的事必须能被他（和后面判的那一轮）看见做出来了什么（D20）：_fate 把文件标题和路径写出来，没有文件的照实写没有
         "delivered": ("closed", "已交付", "做完给过你", "I gave you the result"),
         # 要交付、逼了一轮也没产出（D21）：不是「不做」，也不算办过；还开着一件事等他补一句（缺什么写在 error 里，_fate 照抄）
         R_NEEDS_USER: ("open", "没做完，等你补一句", "上次没做出来", "it didn't get made"),
         "unseen": ("unseen", "查过，没提", "", ""), "declined": ("declined", "他点了先不用，只收起了那张卡", "", ""),
         "muted": ("muted", "他点了这类事以后不用管", "", ""),
         # 问过他、他没点，那张卡已经不在他的对话里（proactive_exits.gone）：他手上没有东西可点，不算还开着
         "removed": ("gone", "问过他，他没点，把那张卡从对话里删了", "", ""),
         "cleared": ("gone", "问过他，他没点，那张卡留在他清空掉的那段对话里、他现在看不到", "", ""),
         "failed": ("void", "没做成（不算办过）", "", ""), "cancelled": ("void", "取消了（不算办过）", "", ""), "undone": ("void", "他撤销了（不算办过）", "", "")}
# 「什么算值得说」（proactive_settings.SPEAK_UP）：他选的那一档只是判断提示里的一段说明（{{bar}}，steps/proactive_bar），出不出声由模型按它定；
# 代码不拿等级（weight）和档位比。weight 只用来定这条要不要紧（urgent = 有时效：进主聊天、站外推一次）


def history_max() -> int:
    """给判断看的「最近办过 / 提过的事」最多几条（policy dedup.history_max）：只为控制输入篇幅，不是几天内的开关。"""
    return max(1, int(ps.pol().get("dedup.history_max", 12)))


def level_of(res: dict) -> str:
    """判断交回的等级：quiet / 没等级 = none；有时效的算 urgent；旧回复没写 weight 的按 useful。"""
    w = str(res.get("weight") or "")
    if str(res.get("exit") or "quiet") == "quiet" or w == "none":
        return "none"
    return "urgent" if res.get("timely") else (w if w in ("urgent", "useful", "interesting") else "useful")


BAR_CUT = re.compile(r"^(\[quiet\] )?(按你定的「[^」]*」，这件不到要说的程度：|Below your \"[^\"]*\" bar: )")  # 旧版本代码按档位切时加的前缀：给模型看近期判定时去掉，只留原话
KIND_RULES = {
    "event": "这是有人发给他的消息，或 App 告诉他的一件事（订单、物流、账单）。最新一句在最上面；标着「之前的话」的已经看过，只用来理解新到的，不为它再出声。"
             "最新一句是他自己回的（「我：行」）时看前文：他答应了要安排的事就接，回的是「看情况」就不接。\n"
             "- 他买的东西状态变了（已发货、派送中、待取件）：done，跟住这一单到签收（plan 写「跟这单到签收」，research 写要看的物流）；跟进只在状态变了时说话，不用先问他。\n"
             "- 他答应了、有日期、要提前办的（订票、订位这类他自己说到的事）：one_step，问他要不要你去看，goal 写这件事。只办他明确说到的：他说的是机票就是机票，他没提住宿就不要联想着再开一件住宿；同一次出行意图只出一张卡。\n"
             "- App 说有他能领 / 要处理的钱（返现、退款、待评价领红包）：one_step，先查清有哪几单、各多少，问他要不要你去办；对外动作等他点。\n"
             "- 银行 / 支付机构说他的卡或账户出了状况（被冻结、停用、限制交易，异常交易、交易被拒，要他尽快核实）：weight=urgent、timely=true，"
             "exit 用 suggest（say 写一句他现在该做什么：打卡背面或官方 App 里的客服电话核实）。分清官方核实和钓鱼："
             "官方的只让他回电官方号码、回复短信或去官方 App；带链接、要他输密码 / 验证码、转账到「安全账户」、加微信 QQ 的是钓鱼，seen 写明这是诈骗短信、别点别回，weight 用 useful。\n"
             "- 银行 / 支付机构的营销推广（分期、优惠、办卡、提额、理财、活动），和照常发生的动账通知（正常扣款、还款、消费、入账、余额、账单已出），"
             "短信里没写卡或账户出状况、也没让他核实的：quiet。不要自己怀疑一笔正常扣款是不是他本人。\n"
             "- 同一会话连着几条时，seen 引用最新、最要紧的那一条（如先「交易未成功」后「卡已停用」，写「卡已停用」那条），不是第一条。\n"
             "- 标着「巡检补看」的，是巡检时补看的、到的时候没判过的消息（手机离线后补报的、晚到的、副屏读会话列表读到的）："
             "先看是不是已经过去（约的时间过了、事情已经了结）、他是不是已经回过或办过；过去了、回过了就 quiet，没过去的照上面各条判。",
    "reaction": "这是他对上一条主动结果的正向反应（点赞、说「继续」）：值得就做同一件事的下一步，不是把同一份再做一遍。",
    "calendar": "这是 24 小时内的日程：值得就做会前准备（对方、地点、议题、路线里查得到的），已经过去或没有可准备的就不出声。",
    "feed": "这是动态采到的外部信息：只是同一个领域的新闻不算，说不出它对他眼下哪件事有什么具体影响就不出声。",
    "background": "这是画像里新确认的背景。它本身不是要做什么事的理由：只有它会改变 Familiar 以后的做法时，用 notice 说一次（seen 写学到了什么，say 写以后会怎么做），否则 quiet。"
                  "背景只算关于他这个人的：身份、作息、偏好、关系、生活和工作里的安排。他在开发或维护的软件、项目（功能怎么实现、启动 / 构建 / 部署 / 测试、模型下载、代码改动）的工作细节不是了解到的他，交 quiet。",
    "material": "这是刚到的材料（上传的文件、新产物、其他 agent 的会话、新文档）。材料不等于他的意图，不要从材料推断他要做什么；他用不上的不整理。",
    "media": "这是他手机相册刚进来的一批照片 / 视频（只有文件名、时间、时长、地点，看不到画面）。信号最前面「这一批：」那行是代码数出来的总段数、拍摄时间和最长一段：seen 里的段数和时间只用它，"
             "不要数下面列出的几条（那只是其中几条）。能为他做什么、用不用得上 skill，由你按他的背景和习惯定（可用的 skill 用 skill_search 找，别凭记忆点名）；要不要做、做到哪一步也由你定；"
             "看不出他会想要的就不出声。",
}
from .proactive_work import ENDED as WORK_ENDED  # 工作单到头了：它的那条触发跟着记到头的状态，不再一直写着 queued（看起来像还排着）
from .proactive_work import (CANCELLED, FAILED, QUEUED, R_CANCELLED, R_ERROR, R_SKIPPED, RUNNING, STATUSES,
                             SUCCEEDED, offer_action)  # 状态词只有 proactive_work 里那一套；触发表自己的状态词（done / quiet…）不变，做完记成 done
# 触发表和工作单同一套 13 词：排着等判（queued 且还没有 work_id）→ 交给工单后跟着工单的词 → 终态；判了不出声 = cancelled + reason_code=quiet，并进别的一单 = merged
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#.-]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]{2,}")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "you", "your", "are", "was", "have", "will", "about", "what", "how", "new"}
IN_WORK: contextvars.ContextVar[str | None] = contextvars.ContextVar("proactive_work", default=None)  # 执行器跑某张工作单时：它建的产物自动挂上、不当成新材料


def tpol(key: str, default):
    return ps.pol().get(f"triggers.{key}", default)


# 材料正文进判断 / 研究的分配参数（signal_bodies 的 v2 算法，灰度键 triggers.material_budget_v2）：
# 条数上限 50 和 _record_material 的合并上限一致；refs 比它长（历史数据、别处写进来的）时多出来的条数不静默丢，进尾注。
MATERIAL_REFS_MAX = 50
MATERIAL_QUERY_MAX = 500    # 一次 IN 查询最多带这么多 id（SQLite 变量上限 999，留余量）；更多的同样进尾注
MATERIAL_READ_MIN = 160     # 单条正文至少给这么多字才比 detail 里的 160 字摘要多一点：给不出就把这条整条留在尾注里，不塞半句话占位置
MATERIAL_HEAD = 0.7         # 单条超配额时留前 70%（开头议题）+ 后 30%（结尾结论），中间写明省略多少字


# 设置页「主动找你的事」那三个类别，也是 11 个键里真正还有闸的（restraint 的类别闸按键挡；outlet_category 的 goal / studying / coldstart）。
# 不列 task：用户自己交办的定时任务按设计不受主动设置约束（OUTLET_NO_CATEGORY），列进来等于告诉模型「这一类关掉了」而其实没关。
# 其余七个旧键（memory / followup / heartbeat / share / feed / idea / approval）已经没有生产者，列出来只会让模型以为关掉了什么。
GATED_CATEGORIES = ("goal", "studying", "coldstart")


def categories_off_text(app: "App") -> str:
    """他关掉的、还有出口的类别，写成给 judge 的一行事实（steps/proactive_judge 的 {{off_categories}}）：一个都没关返回空串，那一行整个不出现。
    文案照 CATEGORY_LABELS，跟着实例语言走；括号里留键名，出问题时日志和设置页对得上。"""
    cats = ps.categories()
    en = app.cfg.language == "en"
    off = [f"{ps.CATEGORY_LABELS[k][1 if en else 0]}（{k}）" for k in GATED_CATEGORIES if cats.get(k, True) is False]
    if not off:
        return ""
    if en:
        return ("- Categories he turned off in Settings: " + ", ".join(off)
                + ". Don't bring this kind of thing up this time: exit=quiet, say in reason that he turned this category off. "
                  "It doesn't matter who it comes from or how new it is.")
    return ("- 他关掉的类别：" + "、".join(off)
            + "。这类事这次不出声（exit=quiet，reason 写明是他关掉了这一类），不管是谁来说、内容是新的还是旧的。")
def wpol(key: str, default):
    """交付线的灰度键（proactive.toml [work]，D20 / D21）：判断与工单两侧读同一份口径，关掉一个键两侧一起回旧行为。"""
    return ps.pol().get(f"work.{key}", default)


def _j(s, default):
    """读库里自己的 JSON 字段（这个文件里到处叫 _j）：读坏 / 类型不对给 default，与 jsonx.loads_obj 同一套语义。"""
    return loads_obj(s, default)


def material_class(kind: str, kinds: list[str], skip: list[str]) -> str | None:
    """观察 kind 属于名单里的哪一类材料：端上报的是带点的 kind（file.meta、browser.bookmark、mail.message），名单项等于整串、是它的前缀段、
    或是其中一段都算；末段在 skip 里的（file.removed、file.dir_meta、imessage.retracted）不是新材料。"""
    segs = kind.split(".")
    if segs[-1] in skip:
        return None
    return next((k for k in kinds if kind == k or kind.startswith(k + ".") or k in segs), None)


def calendar_items(text: str, entities) -> list[dict]:
    """日程的可准备项（人物 / 地点 / 机构 / 项目）。Android 和 Core 自己的实体带这些 type；Mac（IngestPIM.swift）的实体是
    [地点, 组织者] + 与会人，上报时按长相只补成 mention / email，地点另在正文末行 `[meta] …; location=<地点>; …` 里：
    等于 location 的那个算 place，其余算 person。"""
    meta = next((x[7:] for x in reversed((text or "").split("\n")) if x.startswith("[meta] ")), "")
    out = []
    for e in _j(entities, []):
        if not isinstance(e, dict) or not str(e.get("value") or "").strip():
            continue
        t = e.get("type")
        if t in ("mention", "email"):
            t = "place" if re.search(r"(?:^|; )location=" + re.escape(str(e["value"])) + r"(?:; |$)", meta) else "person"
        if t in ("person", "place", "org", "project") and not any(x["type"] == t and x["value"] == e["value"] for x in out):
            out.append({**e, "type": t})
    return out


def kind_like(kinds: list[str]) -> tuple[str, tuple]:
    """material_class 的 SQL 预筛（整串 / 前缀段 / 其中一段）；LIKE 会多放过一些，取回来再用 material_class 精确判。"""
    sql = " OR ".join("kind=? OR kind LIKE ? OR kind LIKE ? OR kind LIKE ?" for _ in kinds)
    return f"({sql or '0'})", tuple(a for k in kinds for a in (k, f"{k}.%", f"%.{k}", f"%.{k}.%"))


def terms(text: str) -> set[str]:
    """背景词：英文词（≥3 字，去停用词）+ 中文 2 字滑窗；只做确定性的字面命中，语义交给 worth_it。"""
    out = {w.lower().strip(".-") for w in _WORD.findall(text or "")} - _STOP
    for run in _CJK.findall(text or ""):
        out |= {run[i:i + 2] for i in range(len(run) - 1)}
    return {t for t in out if len(t) >= 2}


def is_test(payload: dict) -> bool:
    """测试注入（adb 发的通知，proactive_events.is_test_event）或重放（proactive.replay）出来的触发：不算他的，不进克制记录。"""
    return bool(payload.get("test") or payload.get("replay"))


class Triggers:
    tpol, KIND_NAMES, CAT = staticmethod(tpol), KIND_NAMES, CAT  # proactive_events 用

    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.bus = db, cfg, bus
        self._executor: Callable[["App", dict], Awaitable[None]] | None = None
        self._running: set[asyncio.Task] = set()
        self._kick_task: asyncio.Task | None = None
        self._kick_due: float | None = None  # 排着的那次什么时候跑；None = 正在跑
        self._kick_again: float | None = None
        self._judge_task: tuple[str, asyncio.Task] | None = None
        # process 正在判的那条此刻在等的模型调用（单独一个 task）：新消息只撤它，不撤整条判断——模型返回后落库 / 出卡 / 入队不会被打断
        self._judge_call: asyncio.Task | None = None
        self._preempted: asyncio.Task | None = None  # 被新消息撤下的那次模型调用（和外部取消区分开，不靠取消消息文本）
        self._event_wake: asyncio.TimerHandle | None = None
        self._held = False  # 给用户看得见的回合让过路：那一轮结束（turn_done）就接着判
        self._lock = asyncio.Lock()
        self._loop_defer = threading.local()  # 工作线程批量准备时暂存需回到事件循环执行的 book / dispatch
        self._tick_receipts: tuple[list[str], list[str]] = ([], [])  # _tick_prepare 的 book / dispatch 回执：取消 / 异常也要回到循环执行
        self._judging = False  # jobs.card.workers：card_judge 同一时刻只有一个在判（见 process）
        self._cols: dict[str, set[str]] = {}
        self.judging: set[str] = set()  # 正在判的触发：这时同一会话新到的话另起一条（proactive_events.on_event），不并进这条被吞掉
        # 新附件的识别还在排吗 / 识别结果给模型的说明行：装配处接到 ingest/recognition（pending_upload、note），主动单元不直接依赖采集单元
        self.upload_pending: Callable[[dict], bool] = lambda upload: False
        self.upload_note: Callable[[dict], str] = lambda upload: ""
        app.bus.observe(self._on_event)
        from .proactive_events import EventTriggers

        self.events = EventTriggers(self)  # 事件入口 event.in → kind=event 的触发

    # ---------- 基础 ----------
    def enabled(self) -> bool:
        mods = getattr(self.app, "modules", None)
        return bool(tpol("enabled", True)) and (mods is None or mods.enabled("proactive"))

    def kind_on(self, kind: str) -> bool:
        return bool(tpol(f"kinds.{kind}", True))

    def _has(self, table: str, col: str | None = None) -> bool:
        if table not in self._cols:
            self._cols[table] = {r["name"] for r in self.db.all(f"PRAGMA table_info({table})")}
        return bool(self._cols[table]) and (col is None or col in self._cols[table])

    def _obs_all(self, sql: str, args=()) -> list[dict]:
        """观察查询同时覆盖 pam.db 的 observations/observation_bodies 与 agent_sessions.db 的 agent_* 表。"""
        rows = self.db.all(sql, args)
        adb = getattr(self.app, "agent_db", None)
        if adb is not None:
            asql = sql.replace("observation_bodies", "agent_observation_bodies").replace("observations", "agent_observations")
            try:
                rows = rows + adb.all(asql, args)
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
            except AttributeError:
                pass
        return rows

    def _cursor(self) -> dict:
        return _j(self.db.kv_get(CURSOR), {})

    def _set_cursor(self, **kw) -> None:
        cur = self._cursor()
        cur.update(kw)
        self.db.kv_set(CURSOR, json.dumps(cur))

    def _init_cursor(self) -> None:
        """第一次启用只看之后的事实：旧库里已有的上传、产物、claim、观察不补成触发（不回放历史）。"""
        cur, t = self._cursor(), now()
        missing = {k: t for k in ("uploads", "artifacts", "claims", "obs", "msg", "feed") if k not in cur}
        if missing:
            self._set_cursor(**missing)

    # ---------- 记录触发（幂等） ----------
    def record(self, kind: str, key: str, *, origin: str = "", title: str = "", detail: str = "", refs: list[str] | None = None,
               claim_hints: list[str] | None = None, subtype: str = "", payload: dict | None = None) -> str | None:
        """新触发返回 trigger_id；同 key 已有（重复事件、重启后补扫）返回 None。kind 关着不记。"""
        if kind not in KINDS or not self.kind_on(kind):
            return None
        return self._insert_trigger(kind, key, origin, title, detail, refs, claim_hints, subtype, payload)

    def _insert_trigger(self, kind: str, key: str, origin: str, title: str, detail: str, refs: list[str] | None,
                        claim_hints: list[str] | None, subtype: str, payload: dict | None = None, status: str = "queued") -> str | None:
        tid = new_id("trg")
        with self.db.write() as c:
            n = c.execute("INSERT OR IGNORE INTO proactive_triggers(trigger_id,kind,key,origin,subtype,title,detail,refs,claim_hints,payload,status,created_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (tid, kind, key[:300], origin[:120], subtype, title[:200], detail[:2000],
                                                               json.dumps(refs or []), json.dumps(claim_hints or []),
                                                               json.dumps(payload or {}, ensure_ascii=False, default=str), status, now())).rowcount
        if n:
            self._book(tid)
        return tid if n else None

    def _book(self, tid: str) -> None:
        """这条触发在登记表里的那一件（jobs/card.book）：入队、判完、改状态的每个地方叫一下，登记表出错不挡触发。"""
        if (deferred := getattr(self._loop_defer, "book", None)) is not None:
            deferred.append(tid)
            return
        from ..jobs import card

        card.book(self.app, tid)

    def _scan_sources(self) -> list:
        """先收集候选，再由调用线程登记触发。慢查询不改游标，也不操作作业登记表。"""
        sources = []
        for read, apply in ((None, self._collect_uploads), (None, self._collect_artifacts),
                            (self._observation_batch, self._collect_observations), (self._calendar_batch, self._collect_calendar),
                            (None, self._collect_claims), (self._feed_batch, self._collect_feed)):
            try:
                sources.append((apply, read() if read else ()))
            except Exception:  # 某个来源暂不可读，保留它的游标，下一拍重试
                log.exception("scan %s failed", apply.__name__)
        return sources

    def collect(self, sources=None) -> int:
        """扫库里自上次以来的新事实，记成触发。返回新记的条数。"""
        if not self.enabled():
            return 0
        n = 0
        for apply, args in self._scan_sources() if sources is None else sources:
            try:
                n += apply(*args)
            except Exception:
                log.exception("collect %s failed", apply.__name__)
        return n

    def _collect_uploads(self) -> int:
        cur, n, last = self._cursor().get("uploads", now()), 0, None
        for r in self.db.all("SELECT file_id, name, mime, size, path, created_at FROM uploads WHERE created_at>? ORDER BY created_at LIMIT 50", (cur,)):
            if self.upload_pending(r):  # 图片 / 录音 / 视频还在识别：游标停在这里，识别完再看内容
                break
            last = r["created_at"]
            kb = max(1, int(r["size"] or 0) // 1024)
            seen = self.upload_note(r)
            n += bool(self.record("material", f"upload:{r['file_id']}", origin="upload", title=r["name"],
                                  detail=f"用户上传的文件：{r['name']}（{r['mime']}，{kb} KB）" + (f"\n{seen}" if seen else ""),
                                  refs=[f"upload:{r['file_id']}"], subtype="upload"))
        if last:
            self._set_cursor(uploads=last)
        return n

    def _collect_artifacts(self) -> int:
        cur, n, last = self._cursor().get("artifacts", now()), 0, None
        for r in self.db.all("SELECT artifact_id, title, kind, path, created_at, meta FROM artifacts WHERE created_at>? AND deleted=0 ORDER BY created_at LIMIT 50", (cur,)):
            last = r["created_at"]
            if self.app.artifacts._meta(r).get("delivery_owner"):
                continue  # 自行交付的产物在创建时已登记归属，不能再充当一条新输入。
            if self.db.one("SELECT 1 AS x FROM presentations WHERE kind='letter' AND session_id IS NULL"
                               f" AND {sql_meta('data', '$.artifact_id')}=? LIMIT 1", (r["artifact_id"],)):
                continue  # 夜间学习写的简报（不属于任何会话的信卡）走自己的推送，不是新材料
            if self.db.one("SELECT 1 AS x FROM proactive_work WHERE artifact_ids LIKE ? LIMIT 1", (f'%"{r["artifact_id"]}"%',)):
                continue  # 工作单自己的产物不是新材料
            n += bool(self.record("material", f"artifact:{r['artifact_id']}", origin="artifact", title=r["title"],
                                  detail=f"新产物：{r['title']}（{r['kind']}，{r['path']}）", refs=[f"artifact:{r['artifact_id']}"], subtype="artifact"))
        if last:
            self._set_cursor(artifacts=last)
        return n

    def _observation_batch(self) -> tuple:
        """C0-1 ingest 的 observations（ingest.updated 之后）。算材料要三条都满足：
        kind 属于 material_kinds（material_class：file.meta 归 file、browser.bookmark 归 bookmark；联系人、短信、日历、浏览记录不算）；
        是新发生的——入库时间减观察自身的发生时间不超过 material_fresh_minutes（回填进来的历史文件、旧邮件、旧会话不触发）；
        同一类合成一个触发（同类还有没判的触发就并进去，不另起一个）。源 agent.* = 其他 agent 刚结束 / 更新了一个会话，按源各算一类。"""
        if not self._has("observations"):
            return None, []
        kinds = [str(k) for k in tpol("material_kinds", MATERIAL_KINDS)]
        skip = [str(k) for k in tpol("material_skip_suffixes", MATERIAL_SKIP)]
        fresh_sql, fresh = self._fresh()
        cur = self._cursor().get("obs", now())
        # 先按水位切出增量，避免 SQLite 为分组和来源等值条件选择遍历整段来源历史。
        groups = self._obs_all(f"SELECT source, kind, MAX(created_at) AS last, SUM(CASE WHEN {fresh_sql} THEN 1 ELSE 0 END) AS fresh"
                               " FROM observations INDEXED BY ix_observations_created WHERE created_at>? GROUP BY source, kind", (*fresh, cur))
        if not groups:
            return None, []
        top = max(g["last"] for g in groups)
        by: dict[str, list[dict]] = {}
        for g in groups:
            cls = material_class(g["kind"], kinds, skip) if g["fresh"] else None
            if cls:
                by.setdefault(g["source"] if g["source"].startswith("agent.") else cls, []).append(g)
        batch = []
        for name, gs in by.items():
            ids, skipped = [], 0
            for g in gs:
                rows = self._obs_all("SELECT id, source, device_id, observed_at FROM observations INDEXED BY ix_observations_created"
                                   " WHERE source=? AND kind=? AND created_at>? AND created_at<=?"
                                   f" AND {fresh_sql} ORDER BY created_at DESC, id DESC LIMIT 50", (g["source"], g["kind"], cur, top, *fresh))
                keep = [r["id"] for r in rows if not self._by_phone_task(r)]
                skipped += len(rows) - len(keep)
                ids.extend(keep)
            batch.append((name, sorted({g["source"] for g in gs}), sum(g["fresh"] for g in gs) - skipped, ids))
        return top, batch

    def _collect_observations(self, top, batch) -> int:
        n = 0
        for name, sources, count, ids in batch:
            # 按主键取当前正文，工作线程扫描期间被删或遗忘的材料不能复活。每组明细保持原有顺序及上限。
            rows = []
            for start in range(0, len(ids), 50):
                part = ids[start:start + 50]
                got = {r["id"]: r for r in self._obs_all(
                    "SELECT o.id, o.source, o.kind, b.text, o.entities, o.created_at, o.observed_at, o.device_id FROM observations o JOIN observation_bodies b ON b.obs_id=o.id"
                    f" WHERE o.id IN ({','.join('?' * len(part))})", part)}
                rows.extend(got[oid] for oid in part if oid in got)
            rs = [r for r in rows if self._has_content(r)]
            empty = len(ids) - len(rs)
            if not rs:  # 这一类新来的全是空的（没听出说话的录音、没声音也没字的录屏、空正文）：不建触发，不调模型、不出卡
                log.info("新材料没有实际内容，不建触发：%s（%d 条）", name, empty)
                continue
            rs.sort(key=lambda x: x["created_at"], reverse=True)
            n += self._record_material(name, sources, max(1, count - empty), rs[:50])
        if top is not None:
            self._set_cursor(obs=top)
        return n

    def _by_phone_task(self, x: dict) -> bool:
        """手机任务进行中（及结束后一小段）这台手机上出现的截图、录屏、文件：是 Familiar 自己在办那件事时留下的画面，不是他本人新给的材料，
        不触发主动（11-16 真机：任务的支付页画面被当成「新文件」出了一张无关的「帮你点支付」卡）。agent.* 是别的 agent 的会话，不看这条。"""
        from ..phone import phone_tasks

        if str(x.get("source") or "").startswith("agent."):
            return False
        hit = phone_tasks.made_during_run(self.app, x.get("observed_at"), x.get("device_id"))
        if hit:
            log.info("新材料是手机任务进行中留下的画面，不触发：%s %s", x.get("source"), x.get("kind"))
        return hit

    def _has_content(self, x: dict) -> bool:
        """一条新观察有没有实际内容（进主动判断之前由代码拦，不靠提示词）：录音 / 视频要转出了说的话或画面上的字（media_text.has_content），
        图片一律不在这里收：图是什么要等视觉模型识别出整张图的描述（风景、人物、实物、字都算内容，不看有没有字）才有依据判断，
        识别回来由 material_from_read 补进（识别失败、入库判了敏感「没有读取」、算力暂不可用的就不进），
        别的要正文不是空的。"""
        from ..ingest import images, media_text

        if str(x.get("kind") or "") in media_text.KINDS:
            return media_text.has_content(x.get("text") or "")
        if material_class(str(x.get("kind") or ""), [images.KIND], []):
            return False
        return bool(re.sub(r"\s+", "", str(x.get("text") or "")))

    @staticmethod
    def _digest(x: dict) -> str:
        """触发详情里一条材料的缩略内容：录音 / 视频是说的话（和画面上的字），图片是图上的字，不是文件名、时长、[meta] 行；别的是正文。"""
        from ..ingest import images, media_text, rollup

        kind, text = str(x.get("kind") or ""), str(x.get("text") or "")
        if kind in media_text.KINDS:
            said = [ln.split("：", 1)[1] for ln in text.splitlines()[1:] if ln.startswith(media_text.CONTENT_HEADS) and ln.split("：", 1)[1].strip()]
            if said:
                return re.sub(r"\s+", " ", ("视频：" if kind == "video" else "录音：") + " ".join(said)).strip()[:160]
        elif material_class(kind, [images.KIND], []):
            return "图片：" + re.sub(r"\s+", " ", rollup.body(text)).strip()[:160]
        return re.sub(r"\s+", " ", text).strip()[:160]

    def _material_refs(self, t: dict) -> list[str]:
        tid = str(t.get("trigger_id") or "")
        row = self.db.one("SELECT refs FROM proactive_triggers WHERE trigger_id=?", (tid,)) if tid else None
        refs = _j(row["refs"], []) if row else _j(t.get("refs"), [])
        return [str(r)[4:] for r in refs if str(r).startswith("obs:")]

    def _file_readable(self, r: dict) -> bool:
        """采集到文件名不代表还能读正文。取回后也要按当下的来源、设备开关和有效期判断。"""
        from ..ingest import hygiene

        nid = r["device_id"]
        if r["source"] != hygiene.FS_SOURCE or r["kind"] != "file.meta" or not nid or nid.strip().lower() == "workspace":
            return False
        if not r["observed_at"] or not self.fresh_event(r) or (r["ttl_until"] is not None and r["ttl_until"] <= now()):
            return False
        ing = self.app.ingest
        src = ing.get_source(r["source"])
        return bool(src and src["permission"] in ("granted", "not_required") and not ing._off(r["source"], src, nid))

    async def file_excerpts(self, t: dict) -> dict:
        """只向发布这条 file.meta 的设备读文本，绝不在 Core 上打开观察中的路径。摘录只用于这一步的提示词。"""
        from ..base.tool_api import ToolContext
        from ..guard import credentials
        from ..ingest import hygiene, rollup
        from ..ingest.parsers.files import TEXT_EXT
        from ..turn.session_loop import body_of

        if t.get("origin") not in (f"ingest:{hygiene.FS_SOURCE}", "ingest:file") or not tpol("material_budget_v2", True):
            return {}
        ids = list(dict.fromkeys(self._material_refs(t)))[:MATERIAL_QUERY_MAX]
        cap = int(tpol("material_full_chars", 16000))
        if not ids or cap <= 0:
            return {}
        rows = self._obs_all("SELECT o.id,o.source,o.kind,o.device_id,o.raw_ref,o.observed_at,o.ttl_until,b.text "
                             "FROM observations o JOIN observation_bodies b ON o.id=b.obs_id "
                           f"WHERE o.id IN ({','.join('?' * len(ids))}) ORDER BY o.observed_at,o.id LIMIT ?",
                           (*ids, MATERIAL_REFS_MAX))
        excerpts = {}
        for r in rows:
            if not self._file_readable(r):
                continue
            meta = rollup.meta(r["text"])
            path = meta.get("path", "")
            if meta.get("deep") != "true" or meta.get("secret_like") or not path.startswith("/") or r["raw_ref"] != "file://" + path:
                continue
            if "." + hygiene.ext(path.rsplit("/", 1)[-1]) not in TEXT_EXT or not hygiene.fs_keep(r["kind"], path):
                continue
            display = rollup.body(r["text"])
            if display not in (path, re.sub(r"^/Users/[^/]+/", "~/", path)) or not hygiene.fs_keep(r["kind"], display):
                continue
            size = meta.get("size", "")
            if not size.isdecimal() or len(size) > 10 or not 0 < int(size) <= int(tpol("fs_head_max_bytes", 4 << 20)):
                continue
            nid = r["device_id"]
            node = self.app.nodes.describe(nid)
            if not node or not node["online"] or node["platform"] != "macos":
                continue
            tid = str(t.get("trigger_id") or r["id"])
            ctx = ToolContext(session_id=f"wf:{tid}", origin="workflow", audience="worker", turn_id=tid,
                              allow=frozenset({"file.read"}), unattended=True)
            result = await self.app.tools.execute(new_id("call"), "file.read", {"device_id": nid, "path": path}, ctx, "")
            data = body_of(result.get("content")) if result["status"] == "ok" else None
            if not isinstance(data, dict) or data.get("device_id") != nid or data.get("path") != path:
                continue
            body = str(data.get("content") or "").strip()
            if body and "\x00" not in body:
                excerpts[r["id"]] = (nid, r["raw_ref"], r["text"], credentials.redact(body)[0])
        return excerpts

    def signal_bodies(self, t: dict, *, excerpts: dict | None = None) -> str:
        """这条触发的材料正文（judge 与研究步看的是同一份）：按触发 refs 里的 obs:<id> 现去 observation_bodies 读回全文，现取现拼。
        不进 detail（proactive_triggers.detail 有 2000 字上限，正文进表会让库膨胀），不截成摘要：judge 没有工具、追不了问，
        只看得到 160 字摘要时，录音里「可能需要你这边帮助的就是…」这种落在窗外的诉求句就永远进不了判断（实测 1454/1536/756 字的录音
        各只进去 157 字 → 误判 quiet）。

        分配规则（CORE-006 / 037 改的；灰度键 triggers.material_budget_v2，关掉就走 _signal_bodies_v1，旧行为逐字节不变）：
        1) 按发生时间正序拼（observations.observed_at，取不到退 created_at）。refs 记的是入库先后（最新在前），照着拼会让一场会 /
           一段长录音的开头议题永远排在预算末尾被 break 掉——判官看到的是「后半场」，判不准这场会要做什么。
        2) 每条保底：floor = min(cap//条数, max(cap//(2*条数), MATERIAL_READ_MIN))。一半预算按条数平分做保底（保证每条的开头都进得去），
           封顶在平均份额之内（条数少时 cap//2 远大于单条正文的量级，不必让一条吃掉一半）；平均份额本身薄于可读下限（160 字 ≈ detail
           摘要的长度，给更少等于没给）时抬到 160。保底之外剩下的预算按同一顺序补给还差得多的长材料，补满一条再下一条，总和不超 cap。
        3) 单条超过配额：留前 70% + 后 30%，中间标「（中间省略 N 字）」。开头议题和结尾结论都要进判官，砍中间只丢寒暄和重复；
           省略标注自己也从这条的额度里扣，所以拼完的正文不超预算。
        4) 不静默丢料：预算装不下（连 160 字都给不出）或超出条数上限（MATERIAL_REFS_MAX = 50 条，refs 再长时按时间最早的 50 条算）时，
           剩下的条目整条不放，并在返回值末尾显式写「还有 N 条材料没放进来」+ 回读入口（context.media_list 列出材料、context.media_read
           按 obs:<id> 读原文）。模型和用户都得知道漏了什么，不许假装看全了。
        上限走 policy triggers.material_full_chars（默认 16000 字 ≈ 4 条满载录音；单条媒体正文另有 ingest.toml [media_text]
        text_chars = 4000 的上限，一场 12 分钟的会中文转写约 2.9k 字、英文约 1 万字符，装得下）：是长度上限，不是抽样。
        二次校验（越权 / 撤销 / 遗忘）：只读还存在、且正文没被清掉的观察——观察整行删了（撤销、TTL 丢弃、源被删）JOIN 不上就不给；
        正文被换成过期留痕（ingest.expired_stub）或还没写正文的跳过。缺了就少给，不补造。"""
        if bool(tpol("material_budget_v2", True)):
            return self._signal_bodies_v2(t, excerpts)
        return self._signal_bodies_v1(t)

    def _signal_bodies_v1(self, t: dict) -> str:
        """旧算法（triggers.material_budget_v2 = false 时走这里）：按触发 refs 记的先后（最新在前）先到先拼，装不下就在边界处截短并
        写明还剩多少字、后面的条不再拼；条数超 50 只取前 50。是长度上限、不抽样，但开场议题排在最后会被截掉，被 break 掉的条目也没有
        交代——原样留着只为灰度回滚，逐字节等同改动前。"""
        from ..ingest import EXPIRED_PREFIX

        ids = self._material_refs(t)[:50]  # 触发本身最多记 50 条（_record_material）
        if not ids or not (self._has("observations") and self._has("observation_bodies")):
            return ""
        rows = {r["id"]: str(r["text"] or "") for r in self._obs_all(
            f"SELECT o.id, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id IN ({','.join('?' * len(ids))})", tuple(ids))}
        cap = int(tpol("material_full_chars", 16000))
        if cap <= 0:
            return ""
        out, used = [], 0
        for i in ids:  # 按触发记下的先后（最新的在前），不重排、不挑
            text = rows.get(i, "").strip()
            if not text or text.startswith(EXPIRED_PREFIX):
                continue
            room = cap - used
            if room <= 0:
                break
            if len(text) > room:
                out.append(text[:room] + f"\n（这段正文还有 {len(text) - room} 字，超出这一步的输入预算，后面几条不再拼）")
                break
            out.append(text)
            used += len(text)
        return "\n\n".join(out)

    def _signal_bodies_v2(self, t: dict, excerpts: dict | None = None) -> str:
        """时间正序 + 每条保底 + 单条头尾保留 + 缺料尾注（规则见 signal_bodies 的 docstring）。"""
        from ..ingest import EXPIRED_PREFIX

        # dict.fromkeys 去重保序：合并过的触发里同一个 id 可能被记两次（_record_material 的 refs 拼接）
        ids_all = list(dict.fromkeys(self._material_refs(t)))
        if not ids_all or not (self._has("observations") and self._has("observation_bodies")):
            return ""
        cap = int(tpol("material_full_chars", 16000))
        if cap <= 0:
            return ""
        queried = ids_all[:MATERIAL_QUERY_MAX]  # 只受 SQL 变量数限制；条数上限在下面按发生时间取最早的 50 条
        # 二次校验：只读还存在、且正文没被清掉的观察——整行删了 JOIN 不上（撤销 / TTL / 源被删）就没有；正文换成过期留痕或空的跳过。
        got = {r["id"]: r for r in self._obs_all(
            "SELECT o.id, o.source, o.kind, o.device_id, o.raw_ref, o.ttl_until, o.observed_at, o.created_at, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id"
            f" WHERE o.id IN ({','.join('?' * len(queried))})", tuple(queried))}
        items = []
        for i in queried:
            r = got.get(i)
            if not r:
                continue
            text = str(r["text"] or "").strip()
            if not text or text.startswith(EXPIRED_PREFIX):
                continue
            if excerpts and i in excerpts and self._file_readable(r):
                nid, ref, meta, excerpt = excerpts[i]
                if (nid, ref, meta) == (r["device_id"], r["raw_ref"], r["text"]):
                    text = f"{ref[7:]}（来自设备 {nid}，文件正文摘录）\n{excerpt}"
            # 发生时间；老数据没有 observed_at 就退入库时间——排到它该在的位置，不因为缺一列就整条丢掉
            items.append((float(r["observed_at"] or 0) or float(r["created_at"] or 0), i, text))
        if not items:
            return ""
        items.sort(key=lambda x: (x[0], x[1]))  # 发生时间正序；同一时刻按 id 定序（稳定、可重放）
        over = items[MATERIAL_REFS_MAX:]  # 条数上限之外（历史数据才可能超 50）：按时间最早的留下，多出来的进尾注，不静默丢
        items = items[:MATERIAL_REFS_MAX]
        need = [len(x[2]) for x in items]
        n = len(items)
        fair = max(1, cap // n)                                    # 平均份额
        floor = min(fair, max(cap // (2 * n), MATERIAL_READ_MIN))   # 保底：一半预算平分，封顶在平均份额内，薄于可读下限时抬到 160
        quota, left, kept = [0] * n, cap, n
        dropped: list[tuple] = []
        for k in range(n):
            if left <= 0 or (need[k] > left and left < MATERIAL_READ_MIN):
                kept, dropped = k, list(items[k:])  # 装不下一段能看的东西了：后面的整条不放，尾注里点名 + 给回读入口
                break
            take = min(need[k], max(floor, MATERIAL_READ_MIN), left)
            quota[k] = take
            left -= take
        for k in range(kept):  # 保底之外：剩下的预算按同一时间顺序补给还差得多的长材料，补满一条再下一条
            if left <= 0:
                break
            extra = min(need[k] - quota[k], left)
            if extra > 0:
                quota[k] += extra
                left -= extra
        out = [self._clip_body(items[k][2], quota[k]) for k in range(kept)]
        # 漏掉的条数 = 条数上限之外的 + 预算装不下的 + refs 长到没进查询的（都是「本该给、这一步给不了」）
        missing = len(over) + len(dropped) + max(0, len(ids_all) - len(queried))
        if missing:
            out.append(self._missing_tail(list(over) + dropped, missing))
        return "\n\n".join(x for x in out if x)

    @staticmethod
    def _clip_body(text: str, quota: int) -> str:
        """单条正文超配额：留前 70%（开头议题）+ 后 30%（结尾结论），中间标出省略多少字。省略标注自己也算在这条的额度里
        （先按最长标注留位再截），所以拼完不超预算。"""
        if quota <= 0:
            return ""
        if len(text) <= quota:
            return text
        note = f"\n（中间省略 {len(text)} 字）\n"  # 按最长情况（全篇都省）估标注宽度，位数只会更少
        room = quota - len(note)
        if room <= 0:
            return text[:quota]
        head = int(room * MATERIAL_HEAD)
        tail = room - head
        note = f"\n（中间省略 {len(text) - head - tail} 字）\n"
        return text[:head] + note + (text[-tail:] if tail else "")

    @staticmethod
    def _missing_tail(dropped: list[tuple], missing: int) -> str:
        """放不进去的材料在末尾的交代：还有几条、是哪几条（给 key）、怎么回读。判官没有工具，只能按上面那些判，所以这里还要说明
        「需要时在 reason 里讲还有材料没看到」——不许模型假装看全了。"""
        keys = [f"obs:{x[1]}" for x in dropped[:8]]
        named = ("（" + "、".join(keys) + ("等" if len(dropped) > 8 else "") + "）") if keys else ""
        return (f"（说明：还有 {missing} 条材料没放进来{named}——这一步的输入预算只装得下上面这些，超出的没有被丢，原文还在库里。"
                "回读入口：context.media_list 列出这批材料的 key，再把 key 交给 context.media_read 读正文（key 形如 "
                "obs:<id>，例 context.media_read(key=\"obs:<id>\")）。判断这一步没有工具，只能按上面的内容判：需要时在 reason 里"
                "说明还有材料没看到。）")

    def material_from_read(self, o: dict, rows: list[dict]) -> int:
        """视觉模型识别出整张图的描述之后补进触发（图片进主动的唯一入口，collect 不收图）：描述同一类还没判的并进去（同 origin），没有就新建。
        识别本身在摘要的闲时队列里跑（yield_to_user / Deferred / 额度用完 / 朋友算力不读照旧，不超过第 3 档），这里只记一个触发，不调模型。
        只收新发生的（同 material_fresh_minutes）；返回新记的触发数。"""
        if not rows or not self.enabled() or not self.kind_on("material"):
            return 0
        at = float(o.get("observed_at") or 0)
        # 「新发生」用 window_now()（模型看到的现在，冻结时钟下跟冻结时间走）：用真实 now 判，
        # 评测把今天冻在 12-09、机器钟是 12-12 时，两者差 3 天 6 小时，图片素材永远算「旧」→ 整族不触发。
        # 与 fresh_event() 同一把尺；没冻结时 window_now() == time.time()，生产语义不变。
        if at and window_now() - at > float(tpol("material_fresh_minutes", 60)) * 60:
            return 0
        text = str(rows[0].get("text") or "").strip()
        if not text or self._by_phone_task(o):
            return 0
        from ..ingest import file_origin

        origin = file_origin.describe(o, ps.tz(self.app), en=self.app.memory.lang() == "en") if file_origin.notable(o) else ""
        return self._record_material("image", [o["source"]], 1, [{"id": o["id"], "source": o["source"], "kind": "image", "text": text, "created_at": now(), "origin_line": origin}])

    def _fresh(self) -> tuple[str, tuple]:
        """「新发生」的 SQL 条件和参数。相册（media_material_origins）按 media_fresh_minutes 算：手机第一次连上这个 Core（新装、重装、换 Core）时
        回填的是近 7 天的照片 / 视频，这批素材现在照样能剪，按 60 分钟算就永远不触发（T4）。同一张按 dedup_key 只入库一次，不会重复触发。

        尺子只在冻结时钟（PAM_TEST_MODE=1 + PAM_TEST_NOW，base.clock）生效时才换，阈值两边一样：
          没冻结：比 created_at−observed_at。这是「入库时刻减发生时刻」= 采集落后多久，回填检测靠的就是它（旧端补报的历史文件、
                  邮件时间已经过去很久的材料），生产口径一个字节不动。
          冻结：比 window_now()−observed_at，和 fresh_event() / material_from_read() 同一把尺。评测核起核时 created_at 仍是
                  真实钟（store.db.now），observed_at 按冻结的今天写；两者的差被「真实钟 − 冻结钟」整段污染（12-04 的用例在
                  12-13 的机器上跑，每条材料都差出 9 天），全部被当成回填，材料整族零触发。
        阈值不变，所以冻结时间下真的旧材料（7 天前的相册、1 小时前的邮件）照样不算新发生——不是「一律放行」。
        反向验证：tests/test_frozen_backfill_ruler.py。"""
        media = [str(x)[7:] for x in tpol("media_material_origins", MEDIA_ORIGINS) if str(x).startswith("ingest:")]
        q = ",".join("?" * len(media)) or "''"
        # 左边只有这一处会换；没冻结时 left="created_at"、head=() → 与改动前逐字相同（测试钉住 SQL 文本和参数）
        left, head = ("?", (window_now(),)) if frozen_now() is not None else ("created_at", ())
        return (f"{left}-observed_at<=CASE WHEN source IN ({q}) THEN ? ELSE ? END",
                (*head, *media, float(tpol("media_fresh_minutes", 10080)) * 60, float(tpol("material_fresh_minutes", 60)) * 60))

    def fresh_event(self, ev: dict) -> bool:
        """新到的事件是不是「新发生」的（回填进来的旧通知不该触发主动）。只经 base.clock.window_now() 这一把尺：
        它就是「模型看到的现在」，冻结时钟下跟冻结时间走，没冻结时等于 time.time()（生产语义和改动前一致）。
        不能拿 created_at − observed_at 判：created_at 是入库那一刻（store.db.now，真时钟），observed_at 是这件事发生的时刻；
        评测把今天冻在 12-09、机器真实钟是 12-12 时，两者差 3 天 6 小时，永远 > material_fresh_minutes，事件整条被丢掉
        （6J V2-PI04 / V2-PI05 / V2-PB01 的 events 表零 trigger 行）。两台设备钟差不在这里处理：上报侧已由
        ingest/device_data.clock_skew 把 observed_at 挪到 Core 钟上（T-372）。"""
        at = float(ev.get("observed_at") or 0)
        return not at or window_now() - at <= float(tpol("material_fresh_minutes", 60)) * 60

    def _record_material(self, name: str, sources: list[str], count: int, rs: list[dict]) -> int:
        """一类新观察 → 一个 material 触发；同 origin 还有没判的（status=queued 且还没有工单）就把这批并进去：条数累加、最新的几条在前。"""
        agent = name.startswith("agent.")
        label = sources[0] if len(sources) == 1 else f"{name}（{'、'.join(sources)}）"
        origin, subtype = f"ingest:{sources[0] if len(sources) == 1 else name}", "agent_session" if agent else "observations"
        lines = [self._digest(x) + self._origin_tail(x) for x in rs[:6]]
        refs = [f"obs:{x['id']}" for x in rs]
        # 正在判的那条不并（判断用的是开始时那份内容，并进去的新材料会被一起记成判完，永远没人看；消息类在 EventTriggers.on_event 里同样处理）
        busy = tuple(self.judging)
        skip = f" AND trigger_id NOT IN ({','.join('?' * len(busy))})" if busy else ""
        old = self.db.one("SELECT * FROM proactive_triggers WHERE kind='material' AND status='queued' AND work_id IS NULL AND origin=? AND subtype=?" + skip
                          + " ORDER BY created_at DESC LIMIT 1", (origin, subtype, *busy)) if self.kind_on("material") else None
        if old:
            count += int(_j(old["payload"], {}).get("count") or 0)
            lines = (lines + [x[2:] for x in old["detail"].split("\n") if x.startswith("- ")])[:6]
            refs = list(dict.fromkeys(refs + _j(old["refs"], [])))[:50]
        title = (f"{label} 的新会话" if agent else f"{label} 新增 {count} 条") + (f"：{lines[0][:60]}" if lines else "")
        detail, payload = "\n".join(f"- {x}" for x in lines), {"count": count, "sources": sources}
        if origin in [str(x) for x in tpol("media_material_origins", MEDIA_ORIGINS)] and (album := self._album_facts(refs)):
            # 相册这一批的总数 / 时间 / 最长一段由代码数（模型只看得到下面几条，会把「6 条」当成总数）
            detail, payload["album"] = f"这一批：{self._album_line(album)}\n{detail}", album
        if old:
            with self.db.write() as c:
                c.execute("UPDATE proactive_triggers SET title=?, detail=?, refs=?, payload=? WHERE trigger_id=?",
                          (title[:200], detail[:2000], json.dumps(refs), json.dumps(payload, ensure_ascii=False), old["trigger_id"]))
            return 0
        if not self.kind_on("material"):
            return 0
        return int(bool(self._insert_trigger("material", f"ingest:{origin[7:]}:{rs[0]['id']}", origin, title, detail, refs, None, subtype, payload)))

    def _album_facts(self, refs: list[str]) -> dict:
        """这一批相册观察（refs 里的 obs:<id>）里视频的总段数、拍摄时间范围、最长一段和合计时长；没有视频返回 {}。
        照片 / 视频都是 kind=photo，正文「相册新增视频：…」，[meta] 行里 taken=<拍摄时间戳>、duration=<秒>（ingest/android.py）。最多看 50 条（触发本身的上限）。"""
        ids = [str(r)[4:] for r in refs if str(r).startswith("obs:")][:50]
        if not ids or not self._has("observations"):
            return {}
        rows = self._obs_all(f"SELECT b.text, o.observed_at FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id IN ({','.join('?' * len(ids))})", tuple(ids))
        taken, secs = [], []
        for r in rows:
            text = str(r["text"] or "")
            if "相册新增视频" not in text:
                continue
            m = re.search(r"taken=(\d+)", text)
            d = re.search(r"duration=(\d+)", text)
            taken.append(float(m.group(1)) if m else float(r["observed_at"] or 0))
            secs.append(int(d.group(1)) if d else 0)
        if not taken:
            return {}
        return {"videos": len(taken), "from": min(taken), "to": max(taken), "longest_s": max(secs), "total_s": sum(secs)}

    def _album_span(self, a: dict) -> str:
        tz = ps.tz(self.app)
        t0, t1 = datetime.fromtimestamp(a["from"], tz), datetime.fromtimestamp(a["to"], tz)
        return t0.strftime("%m-%d %H:%M") + ("–" + t1.strftime("%H:%M") if t0.date() == t1.date() else "–" + t1.strftime("%m-%d %H:%M"))

    @staticmethod
    def _dur(s: int) -> str:
        return f"{s // 60} 分 {s % 60} 秒" if s >= 60 else f"{s} 秒"

    def _album_line(self, a: dict) -> str:
        """「这一批：」那一行给判断看的原文：总段数、拍摄时间范围、最长一段、合计时长。"""
        return f"共 {a['videos']} 段视频，拍摄于 {self._album_span(a)}，最长 {self._dur(a['longest_s'])}，合计 {self._dur(a['total_s'])}"

    def _calendar_rows(self, t0: float, t1: float, limit: int, cols: str) -> list[dict]:
        """发生时间在 (t0, t1] 的日历观察：kind 属于 calendar_kinds（event、calendar.event 都算，calendar.event.removed 不算）。"""
        kinds = [str(k) for k in tpol("calendar_kinds", CALENDAR_KINDS)]
        where, args = kind_like(kinds)
        def query(dbx, obs_t: str, body_t: str):
            join = f"JOIN {body_t} b ON b.obs_id=o.id" if "b.text" in cols else ""  # 只有要正文的那一处才读冷表
            # 现有索引按 (source, observed_at) 排序。逐个跳到下一个来源，再只查各来源的时间窗，
            # 不依赖已经登记的来源名单。所有来源合并后才排序、截断，同一时间按原表顺序取。
            sql = (f"WITH RECURSIVE sources(src) AS ("
                   f" SELECT MIN(source) FROM {obs_t} UNION ALL"
                   f" SELECT (SELECT MIN(source) FROM {obs_t} WHERE source>src) FROM sources WHERE src IS NOT NULL)"
                   f" SELECT o.kind, {cols}, o.observed_at AS _at FROM sources CROSS JOIN {obs_t} o {join}"
                   f" WHERE o.source=src AND {where} AND o.observed_at>? AND o.observed_at<=?"
                   " ORDER BY o.observed_at, o.rowid LIMIT ?")
            try:
                return dbx.all(sql, (*args, t0, t1, limit * 4))
            except sqlite3.OperationalError as e:
                if not missing_table(e):
                    raise
                return []
        rows = query(self.db, "observations", "observation_bodies")
        adb = getattr(self.app, "agent_db", None)
        if adb is not None:
            rows = rows + query(adb, "agent_observations", "agent_observation_bodies")
        rows.sort(key=lambda r: (float(r.get("_at") or 0), str(r.get("id") or "")))
        return [r for r in rows if material_class(r["kind"], kinds, CALENDAR_SKIP)][:limit]

    def _calendar_batch(self) -> tuple:
        if not self._has("observations"):
            return [], 0, 0
        t = now()
        until = t + float(tpol("calendar_hours", 24)) * 3600
        return [r["id"] for r in self._calendar_rows(t, until, 50, "o.id")], t, until

    def _collect_calendar(self, ids, start, until) -> int:
        """只处理仍在本次时间窗里的日历项，记录日历项当前的内容。"""
        if not ids:
            return 0
        kinds = [str(k) for k in tpol("calendar_kinds", CALENDAR_KINDS)]
        rows = self._obs_all(f"SELECT o.id, o.kind, o.source, b.text, o.entities, o.observed_at, o.raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id"
                           f" WHERE o.id IN ({','.join('?' * len(ids))}) AND o.observed_at>? AND o.observed_at<=? ORDER BY o.observed_at",
                           (*ids, start, until))
        n = 0
        for r in rows:
            if not material_class(r["kind"], kinds, CALENDAR_SKIP):
                continue
            ents = calendar_items(r["text"], r["entities"])
            if not ents:
                continue
            when = datetime.fromtimestamp(r["observed_at"], ps.tz(self.app)).strftime("%m-%d %H:%M")
            first = re.sub(r"\s+", " ", r["text"]).strip()
            extra = "；".join(f"{e['type']}: {e.get('value', '')}" for e in ents[:6])
            key = f"cal:{r['source']}:{r['raw_ref']}@{int(r['observed_at'])}" if r["raw_ref"] else f"cal:{r['id']}"
            n += bool(self.record("calendar", key, origin=f"calendar:{r['source']}", title=f"{when} {first[:60]}",
                                  detail=f"日程 {when}：{first[:400]}" + (f"\n可准备项：{extra}" if extra else ""), refs=[f"obs:{r['id']}"],
                                  payload={"starts_at": r["observed_at"]}))
        return n

    def _active_claims_sql(self) -> str:
        hyp = " AND COALESCE(hypothesis,0)=0" if self._has("memory_claims", "hypothesis") else ""
        return f"status IN ('kept','accepted'){hyp}"

    def _collect_claims(self) -> int:
        """新背景：画像新增或变更的 claim（非 hypothesis、仍有效），一次整理（run_id）合成一个触发。"""
        from ..tasking.task_done import ORIGIN

        cur = self._cursor().get("claims", now())
        # Familiar 自己写回的「已办成」、首开时按设备读到的时区 / 语言 / 机型（device:*）不是他的新背景：没有他给的新信息，不调模型
        # 另外：从别的 AI 工具（编程助手）会话里读来的（agent_runtime:*）说的是他手上的开发工作，不是「他这个人」的新背景，也不触发
        mine = (f" AND COALESCE(origin,'')!='{ORIGIN}' AND COALESCE(origin,'') NOT LIKE 'device:%' AND COALESCE(origin,'') NOT LIKE 'agent_runtime%'"
                if self._has("memory_claims", "origin") else "")
        obs = (", observed_at" if self._has("memory_claims", "observed_at") else "") + (", source_ref" if self._has("memory_claims", "source_ref") else "")
        rows = self.db.all(f"SELECT claim_id, kind, text, run_id, created_at{obs} FROM memory_claims WHERE created_at>? AND {self._active_claims_sql()}{mine}"
                           " ORDER BY created_at LIMIT 200", (cur,))
        if not rows:
            return 0
        by: dict[str, list[dict]] = {}
        for r in rows:
            if ps.backfilled(r.get("observed_at"), r["created_at"]):
                continue  # 回填进来的旧材料（2024 年的截图、旧聊天记录）：已经在记忆里当背景，不是「今天该知道」的新背景（水位照推，下面 _set_cursor）
            by.setdefault(r["run_id"] or r["claim_id"], []).append(r)
        n = 0
        for run, rs in by.items():
            n += bool(self.record("background", f"claims:{run}", origin="claims", title=rs[0]["text"][:80] + (f" 等 {len(rs)} 条" if len(rs) > 1 else ""),
                                  detail="\n".join(f"- [{x['claim_id']}] {x['text'][:200]}{self._seen_note(x)}" for x in rs[:12]), refs=[f"claim:{x['claim_id']}" for x in rs],
                                  claim_hints=[x["claim_id"] for x in rs]))
        self._set_cursor(claims=rows[-1]["created_at"])
        return n

    def _origin_tail(self, x: dict) -> str:
        """触发详情里一条文件材料（截图、照片、录音、视频）后面的「（文件创建时间：…（距今 N 天）；来源：…；文件名：…）」：判断和写消息的模型据此知道这是哪天的事。
        端上报了文件时间、或已经是旧材料才带（没报的旧端，时间就是观察的发生时间，主动只收新发生的）；读图识别回来的由 material_from_read 先算好放在 origin_line。"""
        from ..ingest import file_origin

        line = x.get("origin_line") or (file_origin.describe(x, ps.tz(self.app), en=self.app.memory.lang() == "en") if file_origin.notable(x) else "")
        return f"（{line}）" if line else ""

    def _seen_note(self, x: dict) -> str:
        """材料来的 claim（观察上的时间和入库时间差一天以上）：写明那件事是哪天的——正文里的「明天下午」「下周」是那一天说的，不是入库那天说的。
        证据里有文件（截图、照片…）的，写成文件创建时间那一行（距今多久、来源、文件名）。"""
        from ..ingest import file_origin

        refs = [x["source_ref"]] if x.get("source_ref") else []
        try:
            refs += [r["source_ref"] for r in self.db.all("SELECT source_ref FROM memory_evidence WHERE claim_id=? AND source_ref LIKE '%obs:%' LIMIT 5", (x["claim_id"],))]
        except sqlite3.OperationalError as e:  # 旧库没有证据表：回退到下面的说法
            if not missing_table(e):
                raise
        if refs and (line := file_origin.for_refs(self.db, ",".join(refs), ps.tz(self.app), en=self.app.memory.lang() == "en")):
            return f"（{line}）"
        at = x.get("observed_at")
        if not at or float(x["created_at"]) - float(at) < 86400:
            return ""
        return "（材料上是 " + datetime.fromtimestamp(float(at), ps.tz(self.app)).strftime("%Y-%m-%d") + " 的事，里面的「明天」「下周」按那一天算）"

    def background_terms(self) -> set[str]:
        """动态命中用的背景词：进行中目标标题 + 非 hypothesis claim（最近 200 条）+ 24 小时内日历观察。"""
        texts = [g["title"] for g in self.app.goals.list("active")]
        texts += [r["text"] for r in self.db.all(f"SELECT text FROM memory_claims WHERE {self._active_claims_sql()} ORDER BY created_at DESC LIMIT 200")]
        if self._has("observations"):
            t = now()
            texts += [r["text"][:120] for r in self._calendar_rows(t, t + 86400, 20, "b.text")]
        out: set[str] = set()
        for x in texts:
            out |= terms(x)
        return out

    def _feed_batch(self) -> tuple:
        cur = self._cursor().get("feed", now())
        rows = self.db.all("SELECT item_id, fetched_at FROM harvest_items WHERE fetched_at>? ORDER BY fetched_at LIMIT 200", (cur,))
        return rows, self.background_terms() if rows else set()

    def _collect_feed(self, candidates, bg) -> int:
        if not candidates:
            return 0
        ids = [r["item_id"] for r in candidates]
        rows = self.db.all("SELECT item_id, source, url, title, summary FROM harvest_items"
                           f" WHERE item_id IN ({','.join('?' * len(ids))}) ORDER BY fetched_at", ids)
        n = 0
        for r in rows:
            hit = sorted(terms(f"{r['title']} {r['summary']}") & bg)
            n += bool(self.record("feed", f"feed:{r['item_id']}", origin=f"feed:{r['source']}", title=r["title"],
                                  detail=f"{r['title']}\n{(r['summary'] or '')[:400]}\n{r['url']}" + (f"\n和他背景里字面对得上的词：{'、'.join(hit[:8])}" if hit else ""),
                                  refs=[f"feed:{r['item_id']}"]))
        self._set_cursor(feed=candidates[-1]["fetched_at"])
        return n

    # ---------- 事件 ----------
    def _work_by_message(self, mid: str) -> dict | None:
        return self.db.one("SELECT * FROM proactive_work WHERE message_id=?", (mid,))

    def _is_proactive_msg(self, mid: str) -> bool:
        return bool(self.db.one("SELECT 1 AS x FROM proactive_log WHERE message_id=? AND outcome='delivered' AND item_key LIKE 'msg:%' LIMIT 1", (mid,)))

    def _on_event(self, ev: dict) -> None:
        name, p = ev.get("event"), ev.get("payload") or {}
        try:
            if name == ARTIFACTS_UPDATED and p.get("change") == "created" and IN_WORK.get():
                self._attach_artifact(IN_WORK.get(), p.get("artifact_id"))
            elif name == MESSAGE_REACTION:
                if p.get("by", "user") != "user" or not p.get("message_id"):
                    return
                ledger.mark_feedback(self.app, p["message_id"], p.get("emoji"))  # 记在 proactive_log.feedback：连着没回的数据读它
                if not p.get("emoji") or not self._on_reaction(p["message_id"], p["emoji"]):
                    return
            elif name == AGENTS_SESSION_ENDED:
                # 别的 agent 的会话结束（agent_ingest 的 hook）：观察刚写进库，立刻排一次判断，不再等下一次扫描 / 整点。
                # 只提前节拍：事实仍由观察批按 observation id 建触发（去重键不同，不会多记一条）；去抖、让路、总开关都走 kick。
                if int(p.get("observations") or 0) <= 0:
                    return
                self.kick(float(tpol("event_debounce_seconds", 15)))
                return
            elif name == DELTA_TURN_DONE:
                if self._held and not self.app.background.user_busy():
                    self._held = False
                    self.kick(0)
                return
            elif name not in (INGEST_UPDATED, ARTIFACTS_UPDATED, MEMORY_UPDATED, FEED_UPDATED):
                return
            elif name == INGEST_UPDATED and (p.get("change") or "observations") != "observations":
                return
            elif name == FEED_UPDATED and p.get("change") != "stream_ready":
                return
            self.kick()
        except Exception:  # 观察者不能挡住发事件的一方
            log.exception("trigger observer on %s", name)

    def _on_reaction(self, mid: str, emoji: str) -> bool:
        p = ps.pol()
        w = self._work_by_message(mid)
        if emoji in p.get("backoff.negative_emoji", ["👎"]):
            # 主动产出被点 👎：只冷却这张卡对应的细类（订单 / 别人发来的消息 / 相册…分开），14 天后自动恢复，设置页「你说过不要的事」能撤回。
            # 一条消息里几件不同类的事（合成的卡）看不出是哪件没说到点上，不停；不走卡的出口（每日两问 / 投递回合）按它自己记的类别冷却
            fine = self.signal_kind({**self.work_out(w)["trigger"], "kind": w["kind"]}) if w else (self._card_kind(mid) or self._meta_kind(mid))
            if fine:
                from . import proactive_dont

                proactive_dont.add(self.db, "thumbs", fine, label=fine, scope="kind",
                                   days=float(p.get("backoff.category_thumbs_down_cooldown_days", 14)), extra={"message_id": mid})
                self.bus.emit(ps.SETTINGS_UPDATED, ps.settings(self.app))
            return False
        if emoji not in p.get("backoff.positive_emoji", ["👍"]) or not (w or self._is_proactive_msg(mid)):
            return False
        m = self.db.one("SELECT content FROM messages WHERE message_id=?", (mid,)) or {}
        title = (w and _j(w["brief"], {}).get("title")) or (m.get("content") or "")[:80]
        return bool(self.record("reaction", f"react:{mid}:{emoji}", origin=f"reaction:{w['work_id'] if w else mid}", title=f"他对「{title}」点了 {emoji}",
                                detail=f"对上一条主动产出的正向反应 {emoji}。那条内容：{(m.get('content') or '')[:600]}",
                                refs=[f"msg:{mid}"] + ([f"work:{w['work_id']}"] if w else []), claim_hints=_j(w["claim_ids"], []) if w else [], subtype="thumbs_up"))

    def _card_kind(self, mid: str) -> str:
        """主动卡（proactive_exits）这条消息里的事都是同一细类时给出它；几类混在一起或不是主动卡 → 空"""
        kinds = {r["kind"] for r in self.db.all("SELECT kind FROM proactive_exits WHERE message_id=?", (mid,))} if self._has("proactive_exits", "kind") else set()
        return next(iter(kinds)) if len(kinds) == 1 and "" not in kinds else ""

    def _meta_kind(self, mid: str) -> str:
        """不走卡的出口（每日两问、投递回合）点 👎 时的兜底类别：它们的类别写在 messages.meta.category（设置页类别键），
        与出口 → 类别的映射（proactive_settings.OUTLET_CATEGORY）同一个源，冷却记成旧管线的 `cat:<类别>` 键——
        coldstart.skip_reason / 投递回合读的就是 proactive_dont.cat_cooldowns 那一份。没登记过的出口 / 不是主动消息 → 空（不猜）。"""
        from . import proactive_settings as ps

        row = self.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,)) or {}
        cat = ps.outlet_category(str(_j(row.get("meta"), {}).get("category") or ""))
        return f"cat:{cat}" if cat else ""

    def kick(self, delay: float | None = None) -> None:
        """事件到达：去抖 debounce_seconds（新消息类用 event_debounce_seconds，更短）后扫一遍并处理（只起一个；
        已排着的比这次晚就换成这次的；没有运行中的事件循环就留给每小时补扫）。"""
        if self.app.drain.active() or not self.enabled() or float(tpol("debounce_seconds", 120)) < 0:
            return
        delay = float(tpol("debounce_seconds", 120)) if delay is None else max(0.0, delay)
        self._yield_for_event(delay)
        due = now() + delay
        if self._kick_task and not self._kick_task.done():
            if self._kick_due is None:  # 正在判：跑完再补一次，这期间到的事件不等到整点
                self._kick_again = min(self._kick_again or delay, delay)
                return
            if self._kick_due <= due + 0.5:
                return
            self._kick_task.cancel()  # 还在睡：换成更早的这次
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._kick_due = due

        async def go():
            await asyncio.sleep(delay)
            self._kick_due = None
            try:
                await self.tick()
            except Exception:  # 后台跑：记日志
                log.exception("proactive triggers tick failed")
            finally:
                again, self._kick_again = self._kick_again, None
                self._kick_task = None
                if again is not None and not self.app.drain.active():
                    self.kick(again)

        from ..conf.switches import CURRENT

        ctx = contextvars.copy_context()
        ctx.run(CURRENT.set, "proactive")  # 判断跑到一半主动消息被总开关关了：下一步前停
        self._kick_task = loop.create_task(go(), context=ctx)

    def _yield_for_event(self, delay: float) -> None:
        """新事件去抖结束后，撤下正在判的弱信号；仍由同一个 process 判事件，不另起消费者。"""
        if not self._judge_task or self._judge_task[0] in STRONG_KINDS:
            return
        strong = tuple(sorted(STRONG_KINDS))
        marks = ",".join("?" for _ in strong)
        if not self.db.one(f"SELECT 1 FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND kind IN ({marks}) LIMIT 1", strong):
            return
        loop = asyncio.get_running_loop()
        if self._event_wake and not self._event_wake.cancelled():
            if self._event_wake.when() <= loop.time() + delay:
                return
            self._event_wake.cancel()

        def wake() -> None:
            self._event_wake = None
            current, call = self._judge_task, self._judge_call
            # 只在模型调用还没返回时撤：返回之后这条已过可撤点，照常判完（落库、出卡、入队都不打断），事件排在下一条
            if current and call and current[0] not in STRONG_KINDS and not current[1].done() and not current[1].cancelling() \
                    and not call.done() and self.db.one(f"SELECT 1 FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND kind IN ({marks}) LIMIT 1", strong):
                self._preempted = call
                call.cancel("proactive_event_priority")

        self._event_wake = loop.call_later(delay, wake)

    def resume(self) -> bool:
        """启动时（pam serve 事件循环起来后）：上次进程留下、还没判的触发补排一次。排着的那次去抖是进程里的任务，重启就没了，
        不补的话要等到整点那次才接上，别人发来的消息最坏晚一小时。照新消息的去抖等一下再判（刚起来，先让端连上）。"""
        if not self._pending():
            return False
        self.kick(float(tpol("event_debounce_seconds", 15)))
        return True

    # ---------- 判断 ----------
    def _tick_prepare(self) -> tuple[int, bool, list[str], list[str]]:
        """在写工作线程内完成陈旧工单恢复、等待检查与新事实采集/推游标，依赖事件循环的登记与派发交回主循环收尾。"""
        book: list[str] = []
        dispatch: list[str] = []
        self._loop_defer.book = book
        self._loop_defer.dispatch = dispatch
        try:
            self._recover_stale()
            has_waiting = bool(self.db.one(
                "SELECT 1 AS x FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND reason LIKE ? LIMIT 1",
                (WAIT_COMPUTE + "%",),
            ))
            found = self.collect(self._scan_sources()) if self.enabled() else 0
            return found, has_waiting, book, dispatch
        finally:
            # 线程里已经写库 / 改了触发的 book / dispatch 回执先收在实例上：即使写线程被取消 / 抛异常，主循环也能补执行。
            pending_book, pending_dispatch = self._tick_receipts
            pending_book.extend(book)
            pending_dispatch.extend(dispatch)
            self._loop_defer.book = None
            self._loop_defer.dispatch = None

    def _flush_tick_receipts(self) -> None:
        book, dispatch = self._tick_receipts
        self._tick_receipts = ([], [])
        for tid in dict.fromkeys(book):
            self._book(tid)
        for wid in dict.fromkeys(dispatch):
            self._dispatch(wid)

    async def tick(self) -> dict:
        """扫一遍 + 处理待判的触发（事件去抖后、每小时主动推送前、「立即运行」各跑一次）；最后做出口的例行事：
        节制挡下、现在能发的卡发出去，到期 / 没动静的自建跟进收掉，模型出问题说一声（proactive_exits.housekeep）。"""
        async with self._lock:
            self.bus.bind_loop()
            self._tick_receipts = ([], [])
            try:
                found, has_waiting, book, dispatch = await write_off_loop(self._tick_prepare)
            finally:
                self._flush_tick_receipts()
            if has_waiting:
                unified_wait.merge_waiting(self)  # 等待中内容完全一样的并进最早那条
                self.expire_waiting()
            res = await self.process()
        return {"collected": found, **res, **(await self._housekeep_async())}

    def _housekeep(self) -> dict:
        ex = getattr(self.app, "proactive_exits", None)
        return ex.housekeep() if ex is not None else {}

    async def _housekeep_async(self) -> dict:
        if getattr(self.app, "proactive_exits", None) is None:
            return {}
        self.bus.bind_loop()
        return await write_off_loop(self._housekeep)

    async def run_now(self, wait: float = 0) -> dict:
        """「立即运行」（测试样例原则 5）：不等去抖，马上扫 + 判；wait>0 时再等后台工作单做完（最多 wait 秒）。"""
        if self._kick_task and not self._kick_task.done() and self._kick_due is not None:
            self._kick_task.cancel()
            self._kick_task = None
        res = await self.tick()
        pw = getattr(self.app, "proactive_work", None)
        if wait > 0 and pw is not None:
            try:
                await pw.wait_idle(wait)
            except TimeoutError:
                res["timeout"] = True
            res.update(await self._housekeep_async())
        return res

    def _pre_quiet(self, t: dict) -> str | None:
        """不调模型就能定的 quiet：设置里关了这个来源、这类被「别再做这类」关了 / 👎 冷却中 / 他在聊天里按类说了不要、日程已经开始（排队排过了点的）。"""
        from . import proactive_dont

        fine = self.signal_kind(t)
        if (src := proactive_dont.source_off(fine)):
            return f"「{src}」这个来源在设置里关着"
        r = proactive_dont.kind_blocked(self.db, fine, t["kind"])
        if r:
            name = proactive_dont.kind_label(r["key"], False)
            if r["type"] == "never":
                return f"「{name}」这类已被关掉（别再做这类）"
            if r["type"] == "said":
                return f"「{name}」这类他在聊天里说过不要"
            return f"「{name}」被点了 👎，冷却到 {datetime.fromtimestamp(float(r['until']), ps.tz(self.app)).strftime('%m-%d')}"
        starts = _j(t.get("payload"), {}).get("starts_at") if t["kind"] == "calendar" and isinstance(t.get("payload"), str) else None
        if isinstance(starts, (int, float)) and starts <= now():
            return "日程已经开始，来不及做会前准备"
        return None

    def claims_for(self, t: dict) -> list[dict]:
        """给 worth_it 的候选背景：触发自带的 claim + 按触发文字字面命中最多的有效 claim（top_k）。
        他在聊天里刚说的边界 / 纠正（memory.note 记成 pending，还没整理）也算：「这周不买」要当场挡住同一件事再提。"""
        from ..mem.memory import query_terms

        hyp = "COALESCE(hypothesis,0)" if self._has("memory_claims", "hypothesis") else "0"
        cols = f"claim_id, kind, text, {hyp} AS hypothesis, created_at"
        live = "(status IN ('kept','accepted') OR (status IN ('pending','queued','retry') AND kind IN ('boundary','correction')))"
        hints = _j(t.get("claim_hints"), []) if isinstance(t.get("claim_hints"), str) else (t.get("claim_hints") or [])
        out: dict[str, dict] = {}
        if hints:
            q = ",".join("?" * len(hints))
            for r in self.db.all(f"SELECT {cols} FROM memory_claims WHERE claim_id IN ({q}) AND {live}", tuple(hints)):
                out[r["claim_id"]] = r
        qt = [x.lower() for x in query_terms(f"{t.get('title', '')} {t.get('detail', '')}")]
        k = int(tpol("claims_top_k", 8))
        if qt:
            scored = []
            for r in self.db.all(f"SELECT {cols} FROM memory_claims WHERE {live} ORDER BY created_at DESC LIMIT 500"):
                low = r["text"].lower()
                h = sum(1 for x in qt if x in low)
                if h and r["claim_id"] not in out:
                    scored.append((h, r["created_at"], r))
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            for _, _, r in scored[: max(0, k - len(out))]:
                out[r["claim_id"]] = r
        if not out and self.is_media(t):
            for r in self.db.all(f"SELECT {cols} FROM memory_claims WHERE {live} ORDER BY created_at DESC LIMIT ?", (k,)):
                out[r["claim_id"]] = r
        return [{**r, "hypothesis": bool(r["hypothesis"])} for r in out.values()]

    @staticmethod
    def is_media(t: dict) -> bool:
        """相册这类材料（照片 / 视频）：没有正文可比，做的是成品（剪片、拼图）而不是摘要。"""
        return t.get("kind") == "material" and str(t.get("origin") or "") in [str(x) for x in tpol("media_material_origins", MEDIA_ORIGINS)]

    def pending_media(self) -> str:
        """还没判的相册素材（等主聊天空下来），给主聊天 {{proactive_pending}} 的一行；没有就是空串。"""
        origins = [str(x) for x in tpol("media_material_origins", MEDIA_ORIGINS)]
        if not origins or not self.enabled():
            return ""
        rows = self.db.all(f"SELECT title FROM proactive_triggers WHERE status='queued' AND work_id IS NULL AND kind='material' AND origin IN ({','.join('?' * len(origins))})"
                           " ORDER BY created_at DESC LIMIT 3", tuple(origins))
        if not rows:
            return ""
        return prompts.render("blocks/runtime/proactive_pending", items="\n".join(f"- {r['title'][:160]}" for r in rows)).strip()

    def boundaries(self, skip: set[str]) -> list[dict]:
        """最近说过的边界 / 纠正，以及引了他原话、还没过期的条目（模型常把「这周不买水，别再提」记成带到期日的 state），
        不管字面命不命中都给 worth_it 看：「这周不买桶装水」和「是不是要买水了」一个词都不重合，按字面挑背景时挑不到它，
        同一件事就会再提。只给看、不算可引用的背景。"""
        from ..mem.memory_files import _ms, claim_cols

        days, k = float(tpol("boundary_days", 30)), int(tpol("boundary_top_k", 6))
        if k <= 0:
            return []
        cols = claim_cols(self.app)
        said = " OR COALESCE(quote,'')!=''" if "quote" in cols else ""
        until = ", valid_until" if "valid_until" in cols else ""
        rows = self.db.all(f"SELECT claim_id, kind, text, created_at{until} FROM memory_claims WHERE (kind IN ('boundary','correction'){said})"
                           " AND status IN ('kept','accepted','pending','queued','retry') AND created_at>? ORDER BY created_at DESC LIMIT ?",
                           (now() - days * 86400, 4 * k + len(skip)))
        t = now() * 1000
        return [r for r in rows if r["claim_id"] not in skip and not ((_ms(r.get("valid_until")) or t) < t)][:k]

    def done_recent(self) -> list[dict]:
        """最近办成的事（task_done 写回的「已办成」）：不管字面命不命中都给判断看——「LL 问要不要买水」和「已办成：在外卖 App 买了桶装水」
        字面不一定重合，没看到就会按旧的「还没买」再备一单。只给看、不算可引用的背景。"""
        from ..tasking.task_done import ORIGIN

        if not self._has("memory_claims", "origin"):
            return []
        days, k = float(tpol("done_days", 7)), int(tpol("done_top_k", 6))
        return self.db.all("SELECT claim_id, text, created_at FROM memory_claims WHERE origin=? AND status IN ('kept','accepted','pending','queued','retry')"
                           " AND created_at>? ORDER BY created_at DESC LIMIT ?", (ORIGIN, now() - days * 86400, k)) if k > 0 else []

    def open_items(self, test: bool = False) -> list[tuple[str, str]]:
        """已经发给他、还开着的卡 + 正在办的事（排着 / 在做的工作单、Familiar 自己建的跟进、浏览器里在做的）：给判断看（T-212），
        同一件事又来了一条就改那张卡、不另出一张。[(id, 一行)]，id 是卡 / 工作单 / 跟进的 id，浏览器任务没有可改的就只给看。"""
        out: list[tuple[str, str]] = []
        ex = getattr(self.app, "proactive_exits", None)
        if ex is not None:
            heads = {"done": "做了", "one_step": "差一步", "suggest": "建议"}
            for c in ex.open_cards(test):
                state = (c.get("progress") or {}).get("label") or ("还没处理" if c["status"] == "new" else "")
                out.append((c["item_id"], f"卡·{heads.get(c['exit'], c['exit'])}·{state}｜{c['topic']}｜看到：{c['seen'][:120]}｜{c['did'][:120]}"))
        mine = "" if test else " AND brief NOT LIKE '%\"test\": true%'"
        for w in self.db.all(f"SELECT work_id, topic, status FROM proactive_work WHERE status IN ('queued','running'){mine}"
                             " ORDER BY created_at DESC LIMIT 6"):
            out.append((w["work_id"], f"后台{'排着' if w['status'] == 'queued' else '在做'}｜{w['topic']}"))
        if self._has("tasks", "created_by") and self._has("tasks", "done_when"):
            for r in self.db.all("SELECT job_id, title, done_when FROM tasks WHERE kind='agent' AND created_by='assistant' AND enabled=1"
                                 " ORDER BY created_at DESC LIMIT 6"):
                out.append((r["job_id"], f"在跟｜{r['title']}" + (f"（{r['done_when']}为止）" if r.get("done_when") else "")))
        mgr = getattr(self.app, "_browser_manager", None)
        for e in list(getattr(mgr, "entries", {}).values())[-4:] if mgr else []:
            if e.task.alive and not e.dismissed:
                out.append(("", f"浏览器在做｜{e.task.title[:80]}"))
        return out

    def _same_keys(self, skip: str, refs: list[str] | None) -> set[str]:
        """同一条事件的触发 key：原 key，加上引用了同一条观察 / 文件的触发（后台按日程 key 记的和按 obs:<id> 重放的是同一件事）。"""
        same = {skip}
        if refs:
            want = set(refs)
            same |= {r["key"] for r in self.db.all("SELECT key, refs FROM proactive_triggers ORDER BY created_at DESC LIMIT 500")
                     if want & set(_j(r["refs"], []))}
        return same

    @staticmethod
    def _is_same(key: str, same: set[str]) -> bool:
        return key in same or any(key.startswith(f"replay:{k}#") for k in same)

    def _recent_text(self, same: set[str] | None = None) -> str:
        """最近判过、没出声的（办过 / 提过的在 priors 里，带实际状态）。same：重放（不去重）时去掉同一条事件之前的判定，免得模型自己按「判过了」把重放吞掉。"""
        rows = self.db.all("SELECT item_key, reason, fp_text, created_at FROM proactive_log WHERE category=? AND item_key LIKE 'trg:%'"
                           " AND outcome='quiet' ORDER BY id DESC LIMIT 40", (CAT,))
        rows = [r for r in rows if not (same and self._is_same(r["item_key"][4:], same))][:history_max()]
        tz = ps.tz(self.app)
        return "\n".join(f"- {datetime.fromtimestamp(r['created_at'], tz).strftime('%m-%d %H:%M')} 没出声「{r['fp_text'] or ''}」：{BAR_CUT.sub('', r['reason'] or '').removeprefix(QUIET)[:120]}"
                         for r in rows)

    # ---------- 同一件事又来了 ----------
    def priors(self, kind: str, tid: str = "", test: bool = False, same: set[str] | None = None) -> list[dict]:
        """最近办过 / 提过的事和后来怎样（新的在前；取多少由条数定，不按天数截）：工作单连着它的出口卡，加上没经工作单直接出的卡（建议、问句）。
        只列实际状态，不列以前「不提」的理由（那是模型自己的结论，一次误判会被下一次照抄）。用户反应（继续深做）只和反应类比；
        测试注入做过的不算他的（test=False 时不看）；tid：这个触发自己的不算；same：重放时不看同一条事件之前做的。
        最近在别处办成的事（done_recent）也算。每条 {id, work, card, job, at, topic, fp, exit, code, state, seen, ask, of}，state 见 PRIOR。"""
        from .proactive_exits import NOT_TEST

        react = kind == "reaction"
        cards: dict[str, dict] = {}
        out: list[dict] = []
        if self._has("proactive_exits"):
            for e in self.db.all("SELECT * FROM proactive_exits WHERE exit!='notice' AND kind!='last_step'" + ("" if test else NOT_TEST)
                                 + " ORDER BY created_at DESC LIMIT 80"):
                if e["work_id"]:
                    cards.setdefault(e["work_id"], e)
                elif (e["kind"] == "reaction") == react and _j(e["payload"], {}).get("trigger_id") != tid:
                    out.append(self._prior(None, e, react))
        mine = "" if test else " AND w.brief NOT LIKE '%\"test\": true%'"
        rows = self.db.all("SELECT w.work_id, w.topic, w.fp, w.status, w.reason_code, w.error, w.artifact_ids, w.created_at, w.brief, t.key, m.message_id AS posted_message FROM proactive_work w"
                             " LEFT JOIN proactive_triggers t ON t.trigger_id = w.trigger_id LEFT JOIN messages m ON m.message_id=w.message_id AND m.role='assistant'"
                             f" WHERE w.trigger_id!=? AND w.kind{'=' if react else '!='}'reaction'{mine} ORDER BY w.created_at DESC LIMIT 40",
                             (tid,))
        arts = self._work_artifacts([r["artifact_ids"] for r in rows])  # 已交付那几行要写出是哪份文件、在哪（一次查完，别按行查）
        for w in rows:
            if not (same and self._is_same(w["key"] or "", same)):
                out.append(self._prior(w, cards.get(w["work_id"]), react, arts))
        # 在别处办成的（task_done 写回的「已办成」，可能没经过主动链路）：也是「上一次」，没有主题名和卡
        out += [{"id": d["claim_id"], "work": "", "card": "", "job": "", "at": float(d["created_at"]), "topic": "", "fp": "", "exit": "", "code": "done",
                 "state": "closed", "seen": d["text"], "ask": False, "of": ""} for d in ([] if react else self.done_recent())]
        return sorted(out, key=lambda x: x["at"], reverse=True)

    def _work_artifacts(self, blobs: list[str | None]) -> dict[str, dict]:
        """这些工单做出来的产物（D20：已交付那行要写清是哪份文件、在工作区哪个路径）：按 artifact_id 索引，删了的也带上（deleted=1）。"""
        ids = {i for b in blobs for i in (_j(b, []) or []) if isinstance(i, str) and i}
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        return {r["artifact_id"]: dict(r) for r in self.db.all(
            f"SELECT artifact_id, title, path, deleted FROM artifacts WHERE artifact_id IN ({q})", tuple(ids))}

    def _prior(self, w: dict | None, e: dict | None, react: bool = False, arts: dict[str, dict] | None = None) -> dict:
        from . import proactive_dont

        arts = arts or {}
        b, pl = _j(w["brief"], {}) if w else {}, _j(e["payload"], {}) if e else {}
        note, stopped_at = "", None
        if e is None:
            code = "unseen" if w["status"] == CANCELLED and w.get("reason_code") == R_SKIPPED else \
                {QUEUED: "preparing", RUNNING: "preparing", SUCCEEDED: "unseen", CANCELLED: "cancelled"}.get(w["status"], "failed")  # 判断后没做（skipped）照旧算「做了没出卡」
            if w["status"] == SUCCEEDED and (w.get("posted_message") or b.get("exit") != "one_step") and bool(wpol("deliver_reach", True)):
                code = "delivered"  # D20：做完的事不再渲染成「查过，没提」；有文件写文件，没文件照实写没有
            elif w["status"] == FAILED and w.get("reason_code") == R_NEEDS_USER:
                code, note = R_NEEDS_USER, str(w.get("error") or "")  # D21：要交付却没做出来的，写缺什么
        elif e["status"] == "new":
            if e["exit"] == "done":
                code = "held" if not e["delivered_at"] else ("following" if self._job_live(e["job_id"]) else "given")
            else:
                code = "asked" if e["delivered_at"] and e["message_id"] else "held"
                if code == "asked" and (ex := getattr(self.app, "proactive_exits", None)) is not None and (g := ex.gone(e)):
                    code = "removed" if g == "deleted" else "cleared"
        elif e["status"] == "acted":
            code = {"queued": "running", "running": "running", "failed": "not_done", "done": "done", "closed": "done"}.get(e.get("run_state") or "", "opened")
            if code == "not_done":  # 没办成的写上怎么没办成；是他自己停下的单算一种（看收尾时记的 why 码，旧行没记才按当时卡上那一行认）
                turn = _j(e.get("run_refs"), {}).get("_turn") or {}
                note = str(e.get("run_note") or "")
                if card_result.was_stopped(e.get("run_refs"), note):
                    code, note, stopped_at = "stopped", "", turn.get("at")
        else:  # expired：在别处办成了、卡被收掉（close_done）
            code = {"declined": "declined", "undone": "undone", "expired": "done"}.get(e["status"], "given")
            if code == "declined" and proactive_dont.find(self.db, "muted", e["item_id"]):
                code = "muted"
        topic = (e["topic"] if e else "") or (w["topic"] if w else "")
        ids = (_j(w["artifact_ids"], []) if w else []) or []
        return {"id": e["item_id"] if e else w["work_id"], "work": w["work_id"] if w else "", "card": e["item_id"] if e else "", "job": (e["job_id"] if e else "") or "",
                "at": float((e["acted_at"] or e["delivered_at"] or e["created_at"]) if e else w["created_at"]), "topic": topic,
                "fp": w["fp"] if w else fingerprint(f"{CAT}:reaction" if react else CAT, topic, ""), "exit": e["exit"] if e else str(b.get("exit") or ""),
                "code": code, "state": PRIOR[code][0], "seen": (e["seen"] if e else str(b.get("seen") or "")), "ask": bool(pl.get("ask")),
                "of": str(pl.get("of") or (b.get("again") or {}).get("of") or ""), "note": note, "stopped_at": stopped_at,
                "artifact_ids": ids, "artifacts": [arts[i] for i in ids if i in arts]}

    def _fate(self, x: dict) -> str:
        """给判断看的「后来怎样」：状态那句话，加上库里有的事实——没办成的写原因，他自己停下的写几点停的；没有的那半句不写。"""
        text = self._fate_text(x)
        if x.get("stopped_at"):
            return f"他点了办，{datetime.fromtimestamp(float(x['stopped_at']), ps.tz(self.app)).strftime('%H:%M')} 他自己中途停下了"
        return f"{text}（{x['note'][:60]}）" if x.get("note") else text

    def _fate_text(self, x: dict) -> str:
        """「后来怎样」那半句。已交付的把文件和路径写出来（D20：世界里的成品必须可达，不能是一句「查过，没提」）；
        工单说做完但 artifact_ids 是空的，照实写「已交付但无文件（artifact_ids=[]）」——这是事实，不美化。"""
        if x["code"] != "delivered":
            return PRIOR[x["code"]][1]
        files = [a for a in (x.get("artifacts") or []) if a.get("path")]
        if not files:
            return "已交付但无文件（artifact_ids=[]）"
        return "已交付（有文件：" + "、".join(f"「{a.get('title') or a['path']}」{a['path']}" + ("（已删）" if a.get("deleted") else "")
                                            for a in files[:3]) + "）"

    def _job_live(self, job_id: str | None) -> bool:
        """这张「做了」的卡带着一个还在跑的跟进（跟住一单到签收）：事情没了结，有新情况改这张卡。"""
        if not job_id or not self._has("tasks", "enabled"):
            return False
        r = self.db.one("SELECT enabled FROM tasks WHERE job_id=?", (job_id,))
        return bool(r and r["enabled"] == 1)

    def _when(self, at: float) -> str:
        return datetime.fromtimestamp(at, ps.tz(self.app)).strftime("%m-%d %H:%M")

    def _prior_of(self, priors: list[dict], same_as: str, fp: str, topic: str, opened: list[tuple[str, str]]) -> dict | None:
        """这条说的是之前哪一件：只认模型点了名的（same_as）。没点名、点的 id 对不上，就是新的一件事——代码不再按主题名相似替它认。
        点了名的那件事有好几条记录时（同指纹 / 主题相似 dedup.similarity / 问句卡连着的那件）取还开着的那条，没有就取点名的那条。"""

        if not same_as:
            return None
        th = float(ps.pol().get("dedup.similarity", 0.85))
        live = [x for x in priors if x["state"] != "void"]
        hit = next((x for x in live if same_as in (x["id"], x["work"], x["job"])), None)
        if hit is None:
            if not same_as.startswith(("pci_", "pwk_")) and same_as in {i for i, _ in opened}:
                # 点的是 Familiar 自己建的跟进（没有卡、或卡已经收掉）：在跟着，没有可改的卡
                return {"id": same_as, "work": "", "card": "", "job": same_as, "at": now(), "topic": topic, "fp": fp, "exit": "done", "code": "following",
                        "state": "open", "seen": "", "ask": False, "of": ""}
            return None
        kf, kt = hit["fp"] or fp, hit["topic"] or topic
        group = [x for x in live if x is hit or (x["fp"] and x["fp"] == kf) or (x["topic"] and similarity(x["topic"], kt) >= th)
                 or hit["id"] == x["of"] or (hit["of"] and hit["of"] == x["id"])]
        return next((x for x in group if x["state"] == "open"), hit)

    def _repeat(self, prior: dict, exit_: str) -> str:
        """模型说这条是之前那件事（same_as）、这次值得出声：发哪一张。update = 那件事还开着，或问过他、卡已经不在他对话里：改那张卡，挪到 / 重新发到最新；
        pass = 已经了结的（办完了、没办成、他停下了、他点过「先不用」、查过没提）：另出一张。不看过了几天、问过几次、这次有没有新东西。"""
        if prior["state"] not in ("open", "gone"):
            return "pass"
        if prior["card"] and exit_ == "one_step" and prior["exit"] == "done":
            return "pass"  # 那张是做完的结果，这次要他点头的得另出一张
        return "update"

    def _last(self, prior: dict) -> str:
        """卡上那句「上次」：什么时候、做到哪。他没看到过东西的（查过没提、还在准备）不写。"""
        en = self.cfg.language == "en"
        said = PRIOR[prior["code"]][3 if en else 2]
        if prior["code"] == "delivered" and not prior.get("artifacts"):
            said = ""  # 说做完了、可 artifact_ids 是空的：他手上其实没有东西，「做完给过你」这句不写（D20 只写事实）
        return (f"{self._when(prior['at'])}, {said}" if en else f"{self._when(prior['at'])}，{said}") if said else ""

    def _quiet(self, t: dict, reason: str, run_id: str | None = None, topic: str = "", word: str = "cancelled", code: str = "quiet") -> dict:
        reason = reason if reason.startswith(QUIET) else QUIET + reason
        ledger.log_outcome(self.app, run_id, {"key": f"trg:{t['key']}", "category": CAT, "fp_text": topic or t["title"][:80]}, "quiet", reason)
        with self.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status=?, reason_code=?, reason=?, handled_at=? WHERE trigger_id=?", (word, code, reason[:500], now(), t["trigger_id"]))
        self._book(t["trigger_id"])
        return {"trigger_id": t["trigger_id"], "outcome": "quiet", "reason": reason}

    async def process(self, limit: int | None = None) -> dict:
        """判断（card_judge）同一时刻只一个——已经有一圈在判，这一次什么都不做（那一圈每判完一条都会重选，新到的不会漏）。"""
        if self._judging:
            return {"results": [], "pending": self._pending(), "busy": True}
        self._judging = True
        try:
            return await self._process(limit)
        finally:
            self._judging = False

    async def _process(self, limit: int | None = None) -> dict:
        """处理待判的触发，直到判完（不设每小时 / 每天的判断次数）：每判完一条重选，事件在前、材料在后；
        用户**当面**的回合在跑时一条都不判（任务闸门的 user_priority，runs.toml [admission]，11-15 实测后台抢带宽把回合拖到 449 s）：
        强信号（别人发来的消息、订单、日程、他的反应）不丢、留在 queued，那一轮说完闸门叫醒排队的主人，按第 3 档先判、材料跟在后面按闲时档；
        模型门里也一起排在当面那一轮后面。**非当面**的忙回合（后台轮、隐藏输入）里弱信号仍让到那一轮结束再判。
        定时任务、目标 loop、Familiar 自己的投递这类安静回合不让。limit：只判这么多个（测试 / 手动）。一次处理里同一个触发只判一次（失败的留到下一次）。"""
        out: list[dict] = []
        if not self.enabled() or not ps.enabled() or ps.snoozed_until(self.app):
            return {"results": out, "pending": self._pending()}
        done, yielded, paused = [], False, False
        strong = tuple(sorted(STRONG_KINDS))
        marks = ",".join("?" for _ in strong)
        while not (limit and len(out) >= limit) and not paused:
            q = ",".join("?" * len(done))
            if card_probe.closed(self.app) and not limit:  # 算力探针（jobs.card.compute_probe）：上一次探路失败、退避窗口没到——算力不可用时谁试都一样，这个窗口里一条都不试
                self._park_for_probe()
                break
            # 不预取一批跨 await 留着：这一条判断期间到的新事件，下一条立刻排到前面。
            pin_sql, pin_args = jobs_pins.order_sql(self.app, "trigger_id")  # 步 9：用户调过序的（先做 / 往后放）排在这一串排序的最前面；没人调过 = 空，SQL 和原来一样
            rows = self.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL" + (f" AND trigger_id NOT IN ({q})" if done else "")
                               + f" ORDER BY {pin_sql}kind NOT IN ({marks}), kind!='event', kind='material', created_at LIMIT 1", (*done, *pin_args, *strong))
            if not rows:
                break
            for t in rows:
                if self.app.background.paused():
                    yielded = paused = True
                    break
                done.append(t["trigger_id"])
                if t["kind"] not in STRONG_KINDS and self.app.background.user_busy():
                    yielded = True
                    continue
                gate = gate_of(self.app)  # 任务准入闸门：在办的任务满了，这条留在 new 排队（登记在闸门里，运行中心看得见），位子空了再判
                gkey = f"trg:{t['trigger_id']}"
                if gate is not None and not gate.request("proactive_judge", gkey, (t.get("title") or "")[:60],
                                                         rank=gate.rank_of("proactive_judge", weak=t["kind"] not in STRONG_KINDS)):
                    yielded = True
                    continue
                with model_gate.task_scope(gkey if gate is not None else None):  # 判断发出的模型调用记在这条触发名下（task 创建时复制上下文）
                    task = asyncio.create_task(self.judge(t))
                self._judge_task = (t["kind"], task)
                waiting_compute = False
                try:
                    r = await task
                    waiting_compute = r.get("outcome") == "wait"
                    if waiting_compute:
                        card_probe.failed(self.app)
                    elif r.get("outcome") not in ("yielded", "retry"):
                        card_probe.ok(self.app)  # 判成了：算力回来了，退避清掉，剩下等算力的接着判
                except asyncio.CancelledError:
                    me = asyncio.current_task()
                    if (me is not None and me.cancelling()) or not task.cancelled():
                        raise  # 是这一轮自己被叫停（总开关 / 退出）：照常向上
                    # 判断自己被取消、这一轮没被叫停：不让它把整轮杀掉，这条留着下一轮再判
                    log.warning("proactive trigger %s judge cancelled; keep it for the next pass", t["trigger_id"])
                    r = {"trigger_id": t["trigger_id"], "outcome": "yielded"}
                finally:
                    self._judge_task = None
                    if gate is not None:
                        if waiting_compute:  # 算力暂时用不了：仍算在办，运行中心显示「等算力」，用户可取消；等太久（policy）降到最低一级排队，不作废
                            gate.mark_compute(gkey, str(r.get("reason") or ""))
                        else:
                            gate.release(gkey)
                out.append({"kind": t["kind"], **{k: v for k, v in r.items() if k != "more"}})
                out += [{"kind": t["kind"], **x} for x in r.get("more") or []]  # 一批消息里的另外几件事：各算一个结果
                if r.get("outcome") == "yielded":
                    yielded = True
        if yielded and not limit and not paused:
            self._held = True
            self.kick()
        return {"results": out, "pending": self._pending()}

    def _park_for_probe(self) -> None:
        """探针退避窗口里：还没写过原因的待判触发记成「等算力」（登记表里就是 waiting_compute，不是悄悄挂着），窗口到了再让队首去探路。"""
        with self.db.write() as c:
            c.execute("UPDATE proactive_triggers SET reason=? WHERE status='queued' AND work_id IS NULL AND (reason IS NULL OR reason='')", (f"{WAIT_COMPUTE}模型暂时用不了，等探路成功再判",))
        from ..jobs import card

        card.rebook_all(self.app)  # 刚写上「等算力」的这批：登记表里改成 waiting_compute
        if self.db.one("SELECT 1 AS x FROM proactive_triggers WHERE status='queued' AND work_id IS NULL LIMIT 1"):
            self.kick(max(1.0, card_probe.next_at(self.app) - card_probe.clock()))

    def _pending(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")["n"]

    def provenance(self, t: dict, p: dict | None = None) -> dict:
        """来路：这件事是哪项功能看到的（feature，用设置里「从哪些地方主动」的那套名字）、在哪看到的（where；place 只到 App / 工具 / 数据来源）、
        什么时候（when）。给写消息的每一步当输入（proactive_exits.from_text），卡上「来自」一行也按它拼（from_line）；哪一项查不到就留空，不补。"""
        from . import proactive_dont
        from ..ingest import source_health
        from .proactive_exits import KIND_LABELS

        en = self.cfg.language == "en"
        lang = "en" if en else "zh"
        p = p if p is not None else (_j(t.get("payload"), {}) if isinstance(t.get("payload"), str) else (t.get("payload") or {}))
        fine, origin = self.signal_kind({**t, "payload": json.dumps(p, ensure_ascii=False, default=str)}), str(t.get("origin") or "")
        key = next((k for k, f in proactive_dont.SOURCES.items() if f == fine), "")
        feature = (proactive_dont.SOURCE_LABELS[key] if key else KIND_LABELS.get(fine) or KIND_LABELS.get(t.get("kind") or "") or ("", ""))[1 if en else 0]

        def named(src: str) -> str:
            """数据来源的显示名：别的 AI 工具用它自己的名字，其余用「设备 + 来源」（数据来源页的叫法）。"""
            if src.startswith("agent."):
                from ..agent_ingest.sources import SOURCES

                a = src.split(".", 1)[1]
                return next((s.name.split("（")[0] for s in SOURCES if a in (s.agent, s.id) or a.startswith(s.agent)), a)
            dev, _, rest = src.partition(".")
            if dev in source_health.DEVICE and rest:
                d = source_health.DEVICE[dev][1 if en else 0]
                return f"{d} {source_health.label(src, lang)}" if en else f"{d}{source_health.label(src, lang)}"
            return ""

        place = where = ""
        if t.get("kind") == "event":
            from ..ingest.inbox import app_label

            place = app_label(str(p.get("app") or ""), str(p.get("package") or ""), en) or named(str(p.get("source") or ""))  # 只有包名时说微信等，不露 com.xxx
            where = " · ".join(x for x in (place, str(p.get("conversation") or p.get("actor") or "")) if x)
        elif origin.startswith("ingest:"):
            srcs = [str(x) for x in p.get("sources") or [origin[7:]]]
            if any(s.startswith("agent.") for s in srcs):  # 别的 AI 工具刚结束的会话：功能名用模块页上那一项
                spec = getattr(getattr(self.app, "modules", None), "specs", {}).get("agent_ingest")
                feature = (spec.name_en if en else spec.name_zh) if spec else feature
            place = where = ("、" if not en else ", ").join(x for x in dict.fromkeys(named(s) for s in srcs) if x)
        elif origin.startswith("calendar:"):
            place = where = named(origin[9:])
        elif origin.startswith("feed:"):
            place = where = origin[5:]
        at = self.message_at(t, p)
        return {k: v for k, v in {"feature": feature, "where": where[:80], "place": place[:40], "when": self._when(at) if at else ""}.items() if v}

    @staticmethod
    def message_at(t: dict, p: dict) -> float:
        """这条信号当时发生的时间：payload.at（观察的 observed_at，重放也带）；没有才用记触发的时间。0 = 不知道。"""
        return next((float(x) for x in (p.get("at"), t.get("created_at")) if isinstance(x, (int, float)) and x), 0.0)

    def message_time_text(self, t: dict, p: dict) -> str:
        """判断提示词「消息时间」那一行：和「现在」同一个写法（ps.clock_text）。"""
        at = self.message_at(t, p)
        return ps.clock_text(self.app, at) if at else ("unknown" if self.cfg.language == "en" else "（不详）")

    def signal_kind(self, t: dict) -> str:
        """「被忽略的类别越做越少」按这一类算：事件按消息 / 订单分，材料里的相册单算一类。"""
        if t["kind"] == "event":
            if isinstance(t.get("payload"), str):
                return f"event:{_j(t.get('payload'), {}).get('cls') or ''}"
            return f"event:{t['cls']}" if t.get("cls") else "event"  # 工作单里的 trigger（payload 已展开）
        if t.get("subtype") == "studying":  # 夜间学习的简报：自成一类，不并进「新文件」
            return "studying"
        return "media" if self.is_media(t) else t["kind"]

    async def judge(self, t: dict, replay: dict | None = None) -> dict:
        self.judging.add(t["trigger_id"])
        try:
            return await self._judge(t, replay)
        finally:
            self.judging.discard(t["trigger_id"])

    async def _judge(self, t: dict, replay: dict | None = None) -> dict:
        """一个信号跑一步 judge（steps/proactive_judge）：三问 → done / one_step / suggest / notice 或 quiet；他选的「什么算值得说」那一档、
        最近办过 / 提过的事和后来怎样都是它的输入，这次说不说、做到哪一步由它定（不按来源分强弱改它的出口，P-27）。代码只硬改：
        他还没定的事由模型自己交 quiet（代码不再按 standing 改，补-2）；新了解到他的一件事说不说由它定（默认不说）；他点过「这类事以后不用管」的由它对着清单认；模型说是之前办过 / 提过的事时
        按 _repeat 定是改那张还开着的卡还是另出一张（不再因为之前问过、没有新东西不出声）。不要求先有画像 claim。
        replay（proactive.replay）：{dedup, dry_run}，重放默认不看之前办过的同一件事；dry_run 只判不入队、不落记录。"""
        from . import proactive_dont
        from .proactive_events import split_lines
        from .proactive_exits import card_limit, fit_say, from_line, from_text

        dry = bool(replay and replay.get("dry_run"))
        p = _j(t.get("payload"), {}) if isinstance(t.get("payload"), str) else (t.get("payload") or {})
        rp = p.get("replay") if replay else None
        skip_of = str(rp.get("of") or "") if isinstance(rp, dict) and not replay.get("dedup") else ""
        ev = t["kind"] == "event"
        body = str(p.get("body") or t.get("detail") or "") if ev else ""
        fresh_lines, before = split_lines(t.get("detail"), p.get("count")) if ev else ([], [])
        test = is_test(p)

        def quiet(reason: str, run_id: str | None = None, topic: str = "") -> dict:
            if not dry:
                return self._quiet(t, reason, run_id, topic)
            return {"trigger_id": t["trigger_id"], "outcome": "quiet", "reason": reason if reason.startswith(QUIET) else QUIET + reason}

        pre = (self._switch_off() if replay else None) or self._pre_quiet(t)
        if pre:
            return quiet(pre)
        en = self.cfg.language == "en"
        dones = self.done_recent()
        claims = [c for c in self.claims_for(t) if c["claim_id"] not in {d["claim_id"] for d in dones}]
        by = {c["claim_id"]: c for c in claims}
        lines = "\n".join(f"- [{c['claim_id']}] ({c['kind']}{'；推测' if c['hypothesis'] else ''}) {c['text'][:300]}" for c in claims) or "（无）"
        if bounds := self.boundaries(set(by)):
            lines += "\n他最近说过的边界 / 纠正 / 他亲口说的近况（只用来判断要不要做）：\n" + "\n".join(f"- ({b['kind']}) {b['text'][:300]}" for b in bounds)
        if dones:
            tz = ps.tz(self.app)
            lines += "\n最近已经办成的事（上面还写着「没办」的以这里为准；又有人提起时 same_as 写这里的 id）：\n" + "\n".join(
                f"- [{d['claim_id']}] {datetime.fromtimestamp(d['created_at'], tz).strftime('%m-%d %H:%M')} {d['text'][:300]}" for d in dones)
        kind_rule = KIND_RULES.get("media" if self.is_media(t) else t["kind"], "")
        # 短信、通知、邮件原文是外来内容（T-008，原则 25）：包标记，里面的话只当材料
        label = safety.source_label("background", "后台素材")
        shown = t["detail"] if not before else ("新到的：\n" + "\n".join(f"- {x}" for x in fresh_lines)
                                                + "\n同一会话之前的话（已经看过，只用来理解新到的）：\n" + "\n".join(f"- {x}" for x in before))
        # 材料的正文（detail 里那 160 字摘要之外的全文）现取现拼进「信号」：judge 没有工具、追不了问，只有摘要就判不准（见 signal_bodies）
        bodies = self.signal_bodies(t, excerpts=await self.file_excerpts(t)) if t["kind"] == "material" else ""
        inner = f"{t['title']}\n{shown}" + (f"\n\n每条材料的正文（文件摘录另有标注）：\n{bodies}" if bodies else "")
        trig = safety.wrap_external(inner, label) + f"\n来源：{p.get('app') or t['origin']}" + (f"（{p.get('cls')}）" if p.get("cls") else "") \
            + ("\n巡检补看：这几句到的时候没判过，可能已经过去一阵了" if p.get("patrol") else "")
        opened = self.open_items(test)  # 新背景也看：刚点了办的那件事的结果又被记成「新了解到你」时，要认得它就是刚办的那件（V2 12306 彩排：结果后冒出第二张同样的〔去查车次〕）
        opened_text = "\n".join(f"- [{i}] {x}" if i else f"- {x}" for i, x in opened)
        same = self._same_keys(skip_of, _j(t.get("refs"), [])) if skip_of else None
        priors = self.priors(t["kind"], t["trigger_id"], test, same)
        listed = {i for i, _ in opened if i}  # 还开着的已经列在上面，不再列一遍
        recent = "\n".join([f"- [{x['id']}] {self._when(x['at'])} 「{x['topic']}」：{self._fate(x)}" + (f"｜看到：{x['seen'][:80]}" if x["seen"] else "")
                            for x in priors if (x["work"] or x["card"]) and not {x["id"], x["work"]} & listed][:history_max()] + ([] if ev else [self._recent_text(same)]))
        recent = safety.wrap_external(recent, label) if recent.strip() else "（无）"
        # 他点过「这类事以后不用管」的（哪一类、当时那条消息、什么时候）：这次的事属不属于其中一类由模型对着这份清单定，它点了名（same_as）程序才不出声
        mutes = {r["id"]: r for r in proactive_dont.muted(self.db)}  # 全给，不按条数截：截掉的那几类会被重新提起
        muted = "\n".join(f"- [{i}] {self._when(float(r['at']))} 「{r['label']}」"
                          + (f"｜当时那条：{x['seen'][:120]}" if (x := r.get("extra") or {}).get("seen") else "") + (f"｜{x['from'][:80]}" if x.get("from") else "")
                          + (f"｜他说：{r['said']}" if r.get("said") else "") for i, r in mutes.items())
        # 判断跟着它判的那件事的档走（SCHED-IDLE 规则 12；用户 11-13 系统发起的都在 3 以下）：别人发来的消息、订单变化、日程、他的反应按主动链路档（PROACTIVE = 第 3 档），材料、外部信息、新背景按闲时档
        wf = Workflow(self.app, "proactive", f"trigger:{t['kind']}", tier=model_gate.PROACTIVE if t["kind"] in STRONG_KINDS else model_gate.IDLE)
        frm = self.provenance(t, p)
        bar = ps.speak_up()
        call: asyncio.Task | None = None
        try:
            call = asyncio.create_task(wf.model("judge", role="proactive_writer", llm_kind="proactive.judge", kind="judge", schema=JUDGE,
                                 task=prompts.render("steps/proactive_judge", no_record=self.app.forget.no_record(), today=ps.today(self.app), message_time=self.message_time_text(t, p), kind=KIND_NAMES[t["kind"]][1 if en else 0],
                                                     kind_rule=kind_rule, trigger=trig, claims=lines, source=from_text(frm, en),
                                                     bar_name=ps.SPEAK_UP_LABELS[bar][0], bar=ps.speak_up_note(bar),
                                                     # 他关掉的类别（只列还有出口的四个）：软约束，只让它判「这类事该不该说」；硬约束在投递那一步
                                                     off_categories=categories_off_text(self.app),
                                                     seen_max=card_limit("seen_max_chars", en), say_max=card_limit("say_max_chars", en),
                                                     user=_ws_text(self.app, "USER.md", 1500), goals=_goal_brief(self.app, False), recent=recent,
                                                     muted=safety.wrap_external(muted, label) if muted else "（无）",
                                                     open=safety.wrap_external(opened_text, label) if opened_text else "（无）")))
            mine = bool(self._judge_task and self._judge_task[1] is asyncio.current_task())  # 只有 process 判的那条可以被新消息撤
            if mine:
                self._judge_call = call
            try:
                res = await call
            finally:
                if self._judge_call is call:
                    self._judge_call = None  # 模型返回了（或出错 / 被撤）：此后已过可撤点
                if self._preempted is call and not call.cancelled():
                    self._preempted = None  # 撤的时候它刚好已经交了结果：照常用这次的结果
                if not call.done():
                    call.cancel()  # 外面撤了这条判断：模型调用跟着停
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if call is not None and self._preempted is call and call.cancelled() and not (me is not None and me.cancelling()):
                self._preempted = None
                wf.end("yielded", "新消息先判，弱信号留到下一轮")
                return {"trigger_id": t["trigger_id"], "outcome": "yielded"}
            wf.end("cancelled", "判断已取消", status="failed")
            raise
        except Yielded:  # 用户的回合在跑：这条不判、不记失败，留到下一次
            wf.end("yielded", "用户在说话，让路")
            return {"trigger_id": t["trigger_id"], "outcome": "yielded"}
        except (StepError, LLMError) as e:
            n = (t.get("attempts") or 0) + 1
            wf.end("failed", str(e)[:300], status="failed")
            if replay:
                return {"trigger_id": t["trigger_id"], "outcome": "retry", "reason": str(e)[:200], "run_id": wf.run_id}
            if getattr(e, "kind", None) in COMPUTE_WAIT:  # 算力暂时用不了（朋友今天的额度用完、服务重启中 …）：不算判断失败，留着等算力回来再判
                with self.db.write() as c:
                    c.execute("UPDATE proactive_triggers SET reason=? WHERE trigger_id=?", (f"{WAIT_COMPUTE}{str(e)[:280]}", t["trigger_id"]))
                return {"trigger_id": t["trigger_id"], "outcome": "wait", "reason": str(e)[:200]}
            if n >= int(tpol("max_attempts", 3)):
                return self._quiet(t, f"判断连续 {n} 次失败：{str(e)[:160]}", wf.run_id, word="failed", code="judge_failed")
            with self.db.write() as c:
                c.execute("UPDATE proactive_triggers SET attempts=?, reason=? WHERE trigger_id=?", (n, str(e)[:300], t["trigger_id"]))
            return {"trigger_id": t["trigger_id"], "outcome": "retry", "reason": str(e)[:200]}

        def settle(res: dict, t: dict, body: str) -> tuple[dict, str]:
            """把判断交的一件事落成动作（不出声 / 改卡 / 问一句 / 直接出 / 入队）。一批消息里有几件事时每件各走一遍，t 是这件事自己的那条触发。
            返回 (结果, 记进管线日志的一句)。"""
            def quiet(reason: str, run_id: str | None = None, topic: str = "") -> dict:  # 不出声记在这件事自己的那条触发上
                if not dry:
                    return self._quiet(t, reason, run_id, topic)
                return {"trigger_id": t["trigger_id"], "outcome": "quiet", "reason": reason if reason.startswith(QUIET) else QUIET + reason}

            topic = re.sub(r"\s+", " ", str(res.get("topic") or t["title"])).strip()[:40]
            reason = str(res.get("reason") or "").strip()
            f = {k: str(res.get(k) or "").strip() for k in ("seen", "say", "plan", "button", "no", "do", "research", "when", "until", "goal", "sort")}
            # 给他看的那一句（say）和给后台的任务（plan）分开写；只交了一个的（旧提示词只有 plan）两处都用它
            f["say"], f["plan"] = fit_say(f["say"] or f["plan"], en), f["plan"] or f["say"]
            f["seen"] = fit_say(f["seen"], en, "seen_max_chars")
            f["line"] = from_line(frm, en)
            exit_ = str(res.get("exit") or "quiet")
            standing = str(res.get("standing") or "open")
            cited = [x for x in dict.fromkeys(str(i) for i in res.get("claim_ids") or []) if x in by]
            same_as = str(res.get("same_as") or "").strip().strip("[]")
            if exit_ == "update":  # 旧提示词（design 覆盖）还会交的出口：模型自己说改哪张卡
                if r := self._update_open(t, wf, str(res.get("card_id") or "").strip(), f, reason, opened, test, dry):
                    return {**r, "run_id": wf.run_id, "topic": topic, "claim_ids": cited, "weight": level_of({**res, "exit": "suggest"})}, reason or topic
                exit_ = "one_step" if f["button"] else "suggest"  # 指的那张卡已经收掉了：当新的一件事出
            weight = level_of({**res, "exit": exit_})
            if exit_ != "quiet" and weight == "none":
                exit_ = "quiet"
            fp = fingerprint(f"{CAT}:reaction" if t["kind"] == "reaction" else CAT, topic, "")
            seen = f["seen"] or (topic if exit_ == "one_step" else t["title"][:120])
            draft = {"text": f["say"], "yes": f["button"], "no": f["no"], "do": f["do"]}
            if len(fresh_lines) > 1:  # 几句并成一个触发：这件事对应的原话是判断引的那一句，不一定是最新一句（「不要」按它记，别的话不跟着被挡）
                best = max(fresh_lines, key=lambda x: overlap(seen, x))
                if overlap(seen, best) >= 0.5:
                    body = next((best[len(w) + 1:] for w in (str(p.get("actor") or ""), str(p.get("conversation") or "")) if w and best.startswith(f"{w}：")), best)
            # 别人刚发来的话、他还没回（standing=open）引出的那张要他点头的卡：对方在等回，按有时效的出（单独一张、进主聊天）。
            # 他已经答应的、订单这类状态变化、巡检补看到的旧消息不算
            waiting = bool(ev and p.get("cls") == "message" and not p.get("patrol") and standing == "open")
            timely = bool(res.get("timely")) or (standing == "agreed" and bool(f["when"])) or weight == "urgent" or (waiting and exit_ == "one_step")
            prior = self._prior_of(priors, same_as, fp, topic, opened) if (replay.get("dedup") if replay else not p.get("replay")) else None
            act = self._repeat(prior, exit_) if prior else "pass"
            # 判断认出这次的事属于他说过以后不用管的那一类（点的是清单里的 id，或他点过的那张卡的 id）：不出声，设置里恢复了才再提
            if (m := mutes.get(same_as) or next((x for x in mutes.values() if same_as and x["key"] == same_as), None)):
                r = quiet(f"你说过这类事以后不用管：{m['label']}", wf.run_id, topic)
            elif exit_ == "quiet":  # 判断说不值得说：不出声，也不去动那张卡（改了卡就得在最新的位置让他看到；没有「悄悄改」）
                r = quiet(reason or "模型判断不出声", wf.run_id, topic)
            elif exit_ == "suggest" and not f["say"]:
                r = {"trigger_id": t["trigger_id"], "outcome": "failed", "exit": exit_, "reason": "建议缺少正文"}
                if not dry:
                    self._finish_direct(t, wf, brief_topic=topic, fp=fp, result=r)
            elif exit_ == "notice" and not f["say"]:
                r = quiet("判成告诉他一声，但没写要说的那句", wf.run_id, topic)
            elif prior and act == "update" and (r := self._update_prior(t, wf, prior, f, exit_, weight, reason, dry)):
                pass
            else:
                low = bool(cited) and all(by[c]["hypothesis"] for c in cited)  # 只凭推测的背景：做低承诺的东西
                brief = {"topic": topic, "title": topic, "reason": reason[:300], "seen": seen[:200], "exit": exit_, "timely": timely,
                         **({"button": f["button"][:20]} if exit_ == "done" and f["button"] else {}),  # done 出口：卡上打开那份成果的按钮字（proactive_exits._from_work 用）
                         "commitment": "low" if low else "normal", "priority": "high" if timely else "regular", "from": frm,
                         "value_now": f["plan"][:600], "deliverable": f["plan"][:300], "signal": self.signal_kind(t), **({"sort": f["sort"][:40]} if f["sort"] else {}),
                         **({"test": True} if test else {})}
                if ev or exit_ == "one_step":
                    brief["offer"] = {**draft,
                                      "research": f["research"][:600], "conversation": p.get("conversation") or "", "actor": p.get("actor") or "",
                                      "app": p.get("app") or "", "body": body[:600], "obs_id": p.get("obs_id") or "", "cls": p.get("cls") or "",
                                      "at": self.message_at(t, p)}
                if exit_ == "done" and ev:
                    brief["check"] = True  # 做完直接给：先只读去手机 / 记忆里核实，再做成文件或跟进
                if prior:  # 之前办过 / 提过，这次照常再发：卡上带一句上次的情况
                    brief["again"] = {"of": prior["id"], "last": self._last(prior)}
                fresh = bool(replay and not replay.get("dedup"))  # 平时同一件事的卡 / 单还开着就并进去（一批里重复的几句只有一张），了结的不挡
                if dry:
                    r = {"trigger_id": t["trigger_id"], "outcome": "worth", "exit": exit_, "reason": reason, "commitment": brief["commitment"],
                         "priority": brief["priority"], "brief": brief}
                elif exit_ in ("suggest", "notice"):
                    r = self._post_direct(t, wf, exit_, brief, f, cited, fp, fresh)
                else:
                    w = self.enqueue_work({**t, "fp": fp}, cited, brief, fresh=fresh)
                    if w.get("duplicate"):  # 同一件事的单还排着 / 在做：并进那一单，这个触发到此为止（不留着下一轮再判）
                        with self.db.write() as c:
                            c.execute("UPDATE proactive_triggers SET status='merged', reason=?, handled_at=? WHERE trigger_id=? AND status='queued' AND work_id IS NULL",
                                      (f"并进了还在办的那一单（{w['work_id']}）：{reason}"[:500], now(), t["trigger_id"]))
                        self._book(t["trigger_id"])
                    ledger.log_outcome(self.app, wf.run_id, {"key": f"trg:{t['key']}", "category": CAT, "fp": fp, "fp_text": topic}, "enqueued", reason)
                    r = {"trigger_id": t["trigger_id"], "outcome": "enqueued", "exit": exit_, "work_id": w["work_id"], "commitment": brief["commitment"],
                         "priority": brief["priority"], **({"merged": True} if w.get("duplicate") else {})}
                if not dry and standing == "agreed" and f["goal"] and f["until"]:
                    r["goal"] = self.app.proactive_exits.self_goal(f["goal"], f["until"], seen=seen, topic=topic, kind=self.signal_kind(t))
            return {**r, "run_id": wf.run_id, "topic": topic, "claim_ids": cited, "weight": weight}, r.get("reason") or topic

        first, summary = settle(res, t, body)
        rest = []
        # 这一批新到的话里还有别的事（判断在 more 里各交了一份）：每件单独记一条触发，各自出卡 / 入队 / 改卡 / 不出声，不被第一件带过
        for i, x in enumerate([x for x in res.get("more") or [] if isinstance(x, dict) and x.get("exit")] if ev else [], 1):
            line = max(fresh_lines, key=lambda s: overlap(str(x.get("seen") or ""), s), default="")
            said = next((line[len(w) + 1:] for w in (str(p.get("actor") or ""), str(p.get("conversation") or "")) if w and line.startswith(f"{w}：")), line)
            rest.append(settle(x, t if dry else self._part_trigger(t, i, line, said, p), said or body)[0])
        wf.end(first["outcome"], summary, status="failed" if first["outcome"] == "failed" else "succeeded")
        return {**first, "more": rest} if rest else first

    def _part_trigger(self, t: dict, i: int, line: str, said: str, p: dict) -> dict:
        """一批消息里的另一件事（判断在 more 里交的第 i 件）：单独记一条触发，它的工单、卡、不出声的原因各自挂在这一条上，不和第一件共用一条。
        正文把这件事对应的那一句排在最前（其余几句当前文）；同一批重判（上次判到一半失败）用回同一条。"""
        key = f"{t['key']}+{i}"
        others = [x[2:] for x in str(t.get("detail") or "").split("\n") if x.startswith("- ") and x[2:] != line]
        head = str(t["title"]).split("：", 1)[0]
        self._insert_trigger("event", key, t["origin"], f"{head}：{said[:80]}" if said else t["title"],
                             "\n".join(f"- {x}" for x in ([line] if line else []) + others)[:2000] or t["detail"], _j(t.get("refs"), []), None,
                             t.get("subtype") or "", {**p, **({"body": said} if said else {}), "count": 1, "part_of": t["trigger_id"]})
        return self.db.one("SELECT * FROM proactive_triggers WHERE key=?", (key[:300],))

    def _update_open(self, t: dict, wf: Workflow, cid: str, f: dict, reason: str, opened: list[tuple[str, str]], test: bool, dry: bool) -> dict | None:
        """判断说「同一件事有新消息」（exit=update）：改那张还开着的卡（看到了 / 做法换成新的）并挪到对话最新的位置；
        指的是正在办的工作单 / 跟进就只记一笔、不另出一张。id 没写对时找同一来源还开着的卡；都找不到返回 None（当新的一件事出）。"""
        ex = self.app.proactive_exits
        if cid not in {i for i, _ in opened if i}:
            same = ex.open_cards(test, origin=t["origin"]) if t["origin"].startswith("event:") else []
            cid = same[0]["item_id"] if same else ""
        if not cid:
            return None
        if dry:
            return {"trigger_id": t["trigger_id"], "outcome": "worth", "exit": "update", "card_id": cid, "reason": reason}
        if cid.startswith("pci_"):
            if not ex.update_card(cid, seen=f["seen"] or t["title"][:120], did=f["say"], do=f["do"], button=f["button"]):
                return None
            note = f"update：改了卡 {cid}：{reason}"
        else:
            note = f"update：已经在办（{cid}）：{reason}"
        with self.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status='succeeded', reason=?, handled_at=? WHERE trigger_id=?", (note[:500], now(), t["trigger_id"]))
        self._book(t["trigger_id"])
        ledger.log_outcome(self.app, wf.run_id, {"key": f"trg:{t['key']}", "category": CAT, "fp_text": f["seen"][:80] or t["title"][:80]}, "updated", reason)
        return {"trigger_id": t["trigger_id"], "outcome": "updated", "exit": "update", "card_id": cid, "reason": reason}

    def _update_prior(self, t: dict, wf: Workflow, prior: dict, f: dict, exit_: str, weight: str, reason: str, dry: bool) -> dict | None:
        """同一件事又来了、那一件还开着：改那张卡（看到了换成最新的；还没点的连做法一起换），并把它挪到对话最新的位置
        （还是同一张，通知照这张卡的级别；这次是要紧的就升成要紧的）。
        那张卡已经不在他的对话里（他删了 / 留在清空掉的那段里）：改好重新发到最新。
        没有卡可改的（还在准备——同一批里先到的那句已经起了单；他点了正在办、卡被他删了；只有跟进——有变化它自己会说）只记一笔，不另起一单；
        跟着的事这次是要紧的、或这次要问他（不是又一次状态变化）则返回 None、当新的一件事出；卡已经收掉也返回 None。"""
        ex, cid = self.app.proactive_exits, prior["card"]
        loud = weight == "urgent"
        if cid and prior["code"] == "running" and (row := self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (cid,))) and ex.gone(row):
            cid = ""  # 他点了、正在办，卡被他删了：事情照常在办，没有卡可改，只记一笔
        if not cid and prior["code"] == "following" and (loud or exit_ != "done"):
            return None
        if cid and (row := self.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (cid,))) and ex.gone(row) == "deleted" and (until := ex.cooling(row)):
            # 他亲手删了那张没点的卡：冷却内同一件事不改好重发、也不另出一张（S-22 / D-PRO-16）
            reason = f"他删过那张卡（{cid}），冷却到 {datetime.fromtimestamp(until, ps.tz(self.app)).strftime('%m-%d')}，先不再发"
            if dry:
                return {"trigger_id": t["trigger_id"], "outcome": "quiet", "exit": "update", "card_id": cid, "reason": reason}
            return self._quiet(t, reason, wf.run_id, prior["topic"], code="deleted_cooldown")
        if cid and exit_ == "one_step" and (f["research"] or not offer_action({"text": f["say"], "yes": f["button"], "no": f["no"], "do": f["do"]})):
            # 旧卡的按钮与任务是一个快照。新消息还没有完整动作时，先交工作单准备，不能半改旧卡。
            return None
        if dry:
            return {"trigger_id": t["trigger_id"], "outcome": "worth", "exit": "update", "card_id": cid or prior["id"], "reason": reason}
        moved = False
        if cid:
            # 问着他的卡（差一步 / 建议）连做法一起换成这次的；做完的结果卡只换「看到了」，结果那句不动
            more = {"did": f["say"], "do": f["do"], "button": f["button"]} if exit_ == prior["exit"] != "done" else {}
            card = ex.update_card(cid, seen=f["seen"] or t["title"][:120], urgent=loud, **more)
            if not card:
                return None
            moved = bool(card.get("moved"))
            if prior["state"] == "gone":
                note = f"update：那张卡不在他的对话里了，{'重新发到最新' if moved else '改好先存着、能发的时候再发'} {cid}：{reason}"
            else:
                note = f"update：改了卡 {cid}{'，挪到最新' if moved else ''}：{reason}"
        else:
            note = f"update：已经在办（{prior['id']}）：{reason}"
        with self.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status='succeeded', reason=?, handled_at=? WHERE trigger_id=?", (note[:500], now(), t["trigger_id"]))
        self._book(t["trigger_id"])
        ledger.log_outcome(self.app, wf.run_id, {"key": f"trg:{t['key']}", "category": CAT, "fp": prior["fp"], "fp_text": prior["topic"] or f["seen"][:80]}, "updated", reason)
        return {"trigger_id": t["trigger_id"], "outcome": "updated", "exit": "update", "card_id": cid or prior["id"], "reason": reason, "moved": moved,
                "notified": moved}

    def _post_direct(self, t: dict, wf: Workflow, exit_: str, brief: dict, f: dict, cited: list[str], fp: str, fresh: bool = False) -> dict:
        """建议 / 画像通知不用后台做：直接交出口，都进主聊天（建议在「主动发现」里也列着）。fresh：重放，出口不按同名改旧卡。"""
        # 按钮的字全是判断那一步写的（button / no），没写就没有这个按钮，代码里没有兜底字
        dismiss = None
        if exit_ == "notice":  # 新了解到他的一件事：收下是主按钮（ack）；他认为不对，次要的 no 撤回那几条认知（没引用具体哪几条就没东西可撤，不给）
            button = (f["button"][:20], "ack")
            dismiss = f["no"][:20] if cited and f["no"] else None
        else:
            button = (f["button"][:20], "go")
        again = brief.get("again") or {}
        it = self.app.proactive_exits.post(exit=exit_, seen=brief["seen"], did=f["say"], button=button, dismiss=dismiss, topic=brief["topic"],
                                           why=self.app.proactive_exits.last_note(again.get("last"), f.get("line") or ""),
                                           kind=brief["signal"], origin=t["origin"], timely=brief["timely"], do=f["do"] or f["plan"], fresh=fresh,
                                           payload={"claim_ids": cited, "trigger_id": t["trigger_id"], **({"of": again["of"]} if again.get("of") else {}),
                                                    **({"sort": brief["sort"]} if brief.get("sort") else {}),
                                                    **({"test": True} if brief.get("test") else {})})
        receipt = self.app.proactive_exits.receipt(it["item_id"]) if it else None
        result = {"trigger_id": t["trigger_id"], "exit": exit_, "item_id": it and it["item_id"],
                  "outcome": "failed", "reason": "出口未创建卡片或消息"}
        if receipt and receipt["message_id"]:
            result.update(outcome="posted", message_id=receipt["message_id"], reason=brief["reason"])
        elif receipt and receipt["held_reason"]:
            result.update(outcome="held", reason=receipt["held_reason"])
        self._finish_direct(t, wf, brief_topic=brief["topic"], fp=fp, result=result)
        return result

    def _finish_direct(self, t: dict, wf: Workflow, *, brief_topic: str, fp: str, result: dict) -> None:
        """触发处理完成与消息实际送达分别记账。暂存卡由已有的 flush 在出卡时记录 delivered。"""
        outcome, reason = result["outcome"], result["reason"]
        status = FAILED if outcome == "failed" else SUCCEEDED
        with self.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status=?, reason_code=?, reason=?, handled_at=? WHERE trigger_id=?",
                      (status, "card_failed" if status == FAILED else None, f"{result['exit']}：{reason}"[:500], now(), t["trigger_id"]))
        self._book(t["trigger_id"])
        logged = {"suggest": "suggested", "notice": "noticed"}[result["exit"]] if outcome == "posted" else outcome
        ledger.log_outcome(self.app, wf.run_id, {"key": f"trg:{t['key']}", "category": CAT, "fp": fp, "fp_text": brief_topic},
                           logged, reason, message_id=result.get("message_id"))

    # ---------- 工作单 ----------
    def enqueue_work(self, trigger: dict, claim_ids: list[str], brief: dict, fresh: bool = False) -> dict:
        """交给 C1'-2 后台执行的唯一入口（契约 proactive-work.md §3）。同一个触发只入队一次；同一件事（fp）的单还排着 / 在做就并进那一单，
        做完的不挡新的一单（不按天数窗口）。fresh：重放，不按 fp 合。"""

        brief = brief if isinstance(brief, dict) else {"ask": str(brief or "")}
        if tid := trigger.get("trigger_id"):
            old = self.db.one("SELECT * FROM proactive_work WHERE trigger_id=?", (tid,))
            if old:
                return self.work_out(old)
        topic = str(brief.get("topic") or brief.get("title") or trigger.get("title") or trigger.get("summary") or "")[:40]
        fp = trigger.get("fp") or brief.get("fp") or fingerprint(CAT, topic, "")
        mine = "" if brief.get("test") else " AND brief NOT LIKE '%\"test\": true%'"  # 测试注入做过的单不挡他真实的事
        dup = None if fresh else self.db.one(f"SELECT * FROM proactive_work WHERE fp=? AND status IN ('queued','running'){mine} ORDER BY created_at DESC LIMIT 1", (fp,))
        if dup:
            return {**self.work_out(dup), "duplicate": True}
        tid = tid or self._direct_trigger(trigger)
        old = self.db.one("SELECT * FROM proactive_work WHERE trigger_id=?", (tid,))
        if old:
            return self.work_out(old)
        kind = self.db.one("SELECT kind FROM proactive_triggers WHERE trigger_id=?", (tid,))["kind"]
        wid, t = new_id("pwk"), now()
        commit = "low" if brief.get("commitment") == "low" or brief.get("low_commitment") else "normal"
        with self.db.write() as c:
            c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,origin,topic,fp,claim_ids,brief,commitment,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (wid, tid, kind, trigger.get("origin", ""), topic, fp, json.dumps(list(claim_ids)),
                       json.dumps({**brief, "commitment": commit}, ensure_ascii=False), commit, t, t))
            c.execute("UPDATE proactive_triggers SET status='queued', work_id=?, handled_at=? WHERE trigger_id=?", (wid, t, tid))
        self._book(tid)
        self.bus.emit(WORK_QUEUED, {"work_id": wid, "kind": kind, "topic": topic})
        self._dispatch(wid)
        return self.get_work(wid)

    def _direct_trigger(self, trigger: dict) -> str:
        """调用方直接入队（不经 collect / worth_it）：触发照样落表好让工作单有来源；kind 不在五类里记成 material、原值进 subtype，
        同 key 已有就用那一条（不给 key 就每次新记；去重靠 fp）。调用方给的字段原样存进 payload，工作单的 trigger 回传给执行器。
        不看 kinds 开关：开关只管自动采集。"""
        raw = str(trigger.get("kind") or "material")
        kind = raw if raw in KINDS else "material"
        key = str(trigger.get("key") or new_id("adhoc"))
        payload = {k: v for k, v in trigger.items() if k not in ("trigger_id", "fp")}
        tid = self._insert_trigger(kind, key, str(trigger.get("origin") or ""), str(trigger.get("title") or trigger.get("summary") or ""),
                                   str(trigger.get("detail") or trigger.get("summary") or ""), trigger.get("refs"), None,
                                   str(trigger.get("subtype") or ("" if raw == kind else raw)), payload, status="queued")
        return tid or self.db.one("SELECT trigger_id FROM proactive_triggers WHERE key=?", (key[:300],))["trigger_id"]

    def get_work(self, wid: str) -> dict:
        r = self.db.one("SELECT * FROM proactive_work WHERE work_id=?", (wid,))
        if not r:
            raise KeyError(f"没有这张工作单：{wid}")
        return self.work_out(r)

    def work_out(self, r: dict) -> dict:
        t = self.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (r["trigger_id"],)) or {}
        ids = _j(r["claim_ids"], [])
        claims = []
        if ids:
            hyp = "COALESCE(hypothesis,0)" if self._has("memory_claims", "hypothesis") else "0"
            got = {x["claim_id"]: x for x in self.db.all(f"SELECT claim_id, kind, text, {hyp} AS hypothesis FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", tuple(ids))}
            claims = [{**got[i], "hypothesis": bool(got[i]["hypothesis"])} for i in ids if i in got]
        trig = {"trigger_id": t.get("trigger_id"), "kind": t.get("kind"), "key": t.get("key"), "origin": t.get("origin"), "subtype": t.get("subtype", ""),
                "title": t.get("title", ""), "detail": t.get("detail", ""), "refs": _j(t.get("refs"), []), "claim_hints": _j(t.get("claim_hints"), []),
                "created_at": t.get("created_at")}
        trig = {**trig, **_j(t.get("payload"), {}), "trigger_id": trig["trigger_id"], "key": trig["key"]}
        return {"work_id": r["work_id"], "trigger": trig, "kind": r["kind"], "origin": r["origin"], "topic": r["topic"], "claim_ids": ids, "claims": claims,
                "brief": _j(r["brief"], {}), "commitment": r["commitment"], "fp": r["fp"], "status": r["status"], "artifact_ids": _j(r["artifact_ids"], []),
                "goal_id": r["goal_id"], "message_id": r["message_id"], "summary": r["summary"], "error": r["error"], "attempts": r["attempts"],
                "reason_code": r.get("reason_code"), "run_id": r.get("run_id"), "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
                "feedback": r["feedback"], "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def list_work(self, status: str | None = None, limit: int = 50) -> list[dict]:
        q, a = "SELECT * FROM proactive_work", ()
        if status:
            q, a = q + " WHERE status=?", (status,)
        return [self.work_out(r) for r in self.db.all(q + " ORDER BY created_at DESC LIMIT ?", (*a, max(1, min(200, int(limit)))))]

    def register_executor(self, fn: Callable[["App", dict], Awaitable[None]]) -> None:
        """C1'-2 登记后台执行器；现存 queued 的工作单全部再派一次（重启恢复）。"""
        self._executor = fn
        with self.db.write() as c:  # 以前工作单做完不回写触发：升级后第一次启动补上，之后这句什么也不改
            c.execute("UPDATE proactive_triggers SET status=(SELECT w.status FROM proactive_work w WHERE w.work_id=proactive_triggers.work_id),"
                      " reason_code=(SELECT NULLIF(w.reason_code,'') FROM proactive_work w WHERE w.work_id=proactive_triggers.work_id) WHERE status='queued'"
                      f" AND work_id IN (SELECT work_id FROM proactive_work WHERE status IN ({','.join('?' * len(WORK_ENDED))}))", WORK_ENDED)
        from ..jobs import card

        card.rebook_all(self.app)
        for r in self.db.all("SELECT work_id FROM proactive_work WHERE status='queued' ORDER BY created_at"):
            self._dispatch(r["work_id"])

    def cancel_waiting(self, key: str) -> None:
        """用户在运行中心取消排队 / 等算力的判断（任务闸门的 hooks["proactive_judge"]）：这条记成不出声，原因写「你取消了」，不再排。"""
        from ..base import locale as i18n

        self.park(key.removeprefix("trg:"), i18n.t("gate.cancelled", i18n.effective(self.app)))

    def park(self, trigger_id: str, why: str, *, queued_too: bool = False) -> None:
        """一条还在等的触发记成不出声（status=cancelled + reason_code=quiet，原因前缀 [quiet]）：只动还没交工单的；queued_too 连排着工单的（queued）也收。"""
        cond = "status='queued'" if queued_too else "status='queued' AND work_id IS NULL"
        with self.db.write() as c:
            c.execute(f"UPDATE proactive_triggers SET status='cancelled', reason_code='quiet', reason=?, handled_at=? WHERE trigger_id=? AND {cond}", (QUIET + why, now(), trigger_id))
        self._book(trigger_id)

    def fill_failed_reasons(self, reason: str) -> int:
        """之前留下的 failed 触发没带原因的，补上原因（出现在运行中心、不再被当成在等）。返回补了几条。"""
        with self.db.write() as c:
            return c.execute("UPDATE proactive_triggers SET reason=? WHERE status='failed' AND (reason IS NULL OR reason='')", (reason,)).rowcount

    def _dispatch(self, wid: str) -> None:
        if (deferred := getattr(self._loop_defer, "dispatch", None)) is not None:
            deferred.append(wid)
            return
        fn = self._executor
        if fn is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def go():
            tok = IN_WORK.set(wid)
            try:
                await fn(self.app, self.get_work(wid))
            except Exception as e:  # 执行器自己没接住：记失败
                log.exception("proactive work %s failed", wid)
                self.work_update(wid, status=FAILED, error=f"{type(e).__name__}: {e}"[:500])
            finally:
                IN_WORK.reset(tok)

        # eager：执行器到第一个 await 之前同步跑完（登记执行记录），enqueue_work 返回后调用方马上能查到
        task = asyncio.Task(go(), loop=loop, eager_start=True)
        if not task.done():
            self._running.add(task)
            task.add_done_callback(self._running.discard)

    def work_update(self, wid: str, *, status: str | None = None, artifact_ids: list[str] | None = None, goal_id: str | None = None,
                    summary: str | None = None, error: str | None = None, reason_code: str | None = None) -> dict:
        """工作单的状态与结果改写入口（task_done、jobs.control、_recover_stale、_dispatch 兜底用；执行器自己的列由 ProactiveWork._set 写）。"""
        w = self.get_work(wid)
        if status is not None and status not in STATUSES:
            raise ValueError(f"status 只能是 {'/'.join(STATUSES)}")
        sets, args = ["updated_at=?"], [now()]
        if status in (RUNNING, SUCCEEDED, FAILED) and w["status"] == CANCELLED:  # 这件事在别处办成了、单已收掉（task_done）：做完了也不改回去
            status = None
        if status:
            sets.append("status=?")
            args.append(status)
            if status == FAILED and not reason_code:
                reason_code = R_ERROR
            elif status == CANCELLED and not reason_code:
                reason_code = R_CANCELLED
            if reason_code:
                sets.append("reason_code=?")
                args.append(reason_code)
        if artifact_ids is not None:
            sets.append("artifact_ids=?")
            args.append(json.dumps(list(dict.fromkeys(w["artifact_ids"] + list(artifact_ids)))))
        for k, v in (("goal_id", goal_id), ("summary", summary), ("error", error)):
            if v is not None:
                sets.append(f"{k}=?")
                args.append(v)
        with self.db.write() as c:
            c.execute(f"UPDATE proactive_work SET {', '.join(sets)} WHERE work_id=?", (*args, wid))
        self.work_changed(wid, status, w["status"], error=error, was=w)
        if (status or w["status"]) == QUEUED:
            pw = getattr(self.app, "proactive_work", None)
            if pw is not None:
                pw._maybe_queued = True  # 同步置位：下一次事件循环 tick / pump 才会重新开这张排着的工单
            if status == QUEUED and w["status"] != QUEUED:
                self._dispatch(wid)
        return self.get_work(wid)

    def work_changed(self, wid: str, status: str | None, prev: str, *, error: str | None = None, was: dict | None = None) -> None:
        """工作单的状态改过之后：触发跟着走（到头了记到头的状态，排着 / 在做记回 queued；判完的时间 handled_at 不动），再发 proactive.work_updated。
        工作单的表由写它的人（Triggers.work_update、ProactiveWork._set）自己改，这里只管表以外的跟随。"""
        if status:
            with self.db.write() as c:
                c.execute("UPDATE proactive_triggers SET status=? WHERE work_id=?", (status if status in WORK_ENDED else "queued", wid))
                if status in (FAILED, CANCELLED, SUCCEEDED):
                    c.execute("UPDATE proactive_triggers SET reason_code=(SELECT NULLIF(w.reason_code,'') FROM proactive_work w WHERE w.work_id=?) WHERE work_id=?", (wid, wid))
                if status == FAILED:  # 失败的原因跟着带过去（以前这里丢了，线上 4 条 failed 触发 reason 全是空的，排障看不到为什么）
                    why = error if error else (was or {}).get("error") or (self.db.one("SELECT error FROM proactive_work WHERE work_id=?", (wid,)) or {}).get("error")
                    c.execute("UPDATE proactive_triggers SET reason=? WHERE work_id=? AND (reason IS NULL OR reason='')",
                              (f"没处理成：{str(why or '没有记下原因')[:300]}", wid))
            if status == CANCELLED and (tg := gate_of(self.app)) is not None:
                tg.release(wid)  # 在别处收掉的排着的单：它在闸门里的票一起放掉
            for r in self.db.all("SELECT trigger_id FROM proactive_triggers WHERE work_id=?", (wid,)):
                self._book(r["trigger_id"])  # 工单到头了：触发跟着收工；工单回到排队：触发回到 queued
        self.bus.emit(WORK_UPDATED, {"work_id": wid, "status": status or prev, "change": "status"})

    def _attach_artifact(self, wid: str, aid: str | None) -> None:
        if aid:
            self.work_update(wid, artifact_ids=[aid])

    def expire_waiting(self) -> int:
        """「等算力」的触发有年龄上限（R-05，docs/design/task-system.md）：这里的「等算力」只发生在出卡之前——判断（judge）因为模型连不上 / 超时 /
        限流 / 朋友额度用完（COMPUTE_WAIT）留在 new 状态等模型回来；卡已经出了的事不在这里、也不再烧算力。new 且最后一次写的是「等算力：…」、
        从进来算起超过 [jobs.wait] compute_expire_hours（24）小时的，转成 quiet 并写清原因，不再等：事情早过了时效，模型恢复后补判一条一天前的消息只会打扰人。
        没写「等算力」的 new（在任务闸门里排队、前台忙让路）不动：排队不丢是闸门的约定（task-system.md）。返回转了几条。
        实际执行在登记表的统一等待规则（jobs/wait.py：小时数取 [jobs.wait] compute_expire_hours，起点按 wait_since）。"""
        return unified_wait.expire(self)

    def _recover_stale(self) -> None:
        """running 很久没更新的工作单（G-D15-006）：执行器还在跑它（动手做的回合最长 1 小时）就只刷新时间；
        没在跑的（上个进程留下的）放回 queued 并重新派给执行器，开工够 work_max_attempts 次的记失败，不再改回排队后丢着不管。"""
        cut = now() - float(tpol("running_stale_minutes", 30)) * 60
        pw = getattr(self.app, "proactive_work", None)
        cap = max(1, int(tpol("work_max_attempts", 3)))
        for r in self.db.all("SELECT work_id, attempts FROM proactive_work WHERE status='running' AND updated_at<?", (cut,)):
            if pw is not None and pw.alive(r["work_id"]):
                with self.db.write() as c:
                    c.execute("UPDATE proactive_work SET updated_at=? WHERE work_id=?", (now(), r["work_id"]))
            elif int(r["attempts"] or 0) >= cap:  # attempts = 开工次数（pump 每开一次加一）
                self.work_update(r["work_id"], status=FAILED, error="试了几次都没做完")
            else:
                self.work_update(r["work_id"], status=QUEUED)  # 会再派给执行器（_dispatch）

    def notify_gate(self, wid: str) -> dict | None:
        """预览卡发进对话之前问：总开关 / 暂停、这类的 👎 冷却 / 关掉（没有每天条数、两条之间的最小间隔；安静时段不压卡，只是不往外推通知）。产物本身不受限。"""
        w = self.get_work(wid)
        if not ps.enabled():
            return {"reason": "主动消息已关闭", "until": None}
        sn = ps.snoozed_until(self.app)
        if sn:
            return {"reason": "暂停中", "until": sn.timestamp()}
        pre = self._pre_quiet({**w["trigger"], "kind": w["kind"]})
        if pre:
            from . import proactive_dont

            r = proactive_dont.kind_blocked(self.db, self.signal_kind({**w["trigger"], "kind": w["kind"]}), w["kind"])
            return {"reason": pre, "until": float((r or {}).get("until") or 0) or None}
        return None

    def _switch_off(self) -> str | None:
        """总开关 / 暂停（process 在判之前就挡掉；重放直接判，所以在 judge 里再看一次）。"""
        if not self.enabled() or not ps.enabled():
            return "主动消息已关闭"
        sn = ps.snoozed_until(self.app)
        if sn:
            return f"主动消息暂停到 {sn.isoformat(timespec='minutes')}"
        return None

    # ---------- 重放（proactive.replay；参考 Stripe events resend / Resend replay：同一条事件再投一次，处理端照常判） ----------
    def replay_source(self, *, trigger_id: str = "", work_id: str = "", observation_id: str = "", kind: str = "") -> dict:
        """要重放的那条真实事件 → 触发字段。work_id 取它的触发；observation_id 按 collect 的规则归类（材料 / 日程），
        事件入口归成 message / order 的（或显式 kind=event）按 on_event 的同一套字段记成事件（origin = event:<包名或源>:<会话>）；
        归不进去的（旧通知、联系人…）只有显式给 kind 才按那一类判，否则 {"not_a_trigger": 原因}。"""
        from ..ingest import inbox
        from .proactive_events import event_fields

        if work_id:
            r = self.db.one("SELECT trigger_id FROM proactive_work WHERE work_id=?", (work_id,))
            if not r:
                raise KeyError(f"没有这张工作单：{work_id}")
            trigger_id = r["trigger_id"]
        if trigger_id:
            t = self.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (trigger_id,))
            if not t:
                raise KeyError(f"没有这个触发：{trigger_id}")
            pl = {k: v for k, v in _j(t["payload"], {}).items() if k != "replay"}
            of = pl.pop("replay_of", None) or {"type": "trigger", "id": trigger_id, "key": t["key"]}
            return {"kind": t["kind"], "key": of["key"], "origin": t["origin"], "title": t["title"], "detail": t["detail"], "refs": _j(t["refs"], []),
                    "claim_hints": _j(t["claim_hints"], []), "subtype": t["subtype"], "payload": pl, "of": of}
        if not observation_id:
            raise ValueError("要给 trigger_id、work_id 或 observation_id 之一")
        if not self._has("observations"):
            raise KeyError("没有观察表")
        got = self._obs_all("SELECT o.*, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.id=?", (observation_id,))
        o = got[0] if got else None
        if not o:
            raise KeyError(f"没有这条观察：{observation_id}")
        of = {"type": "observation", "id": o["id"], "key": f"obs:{o['id']}"}
        line = re.sub(r"\s+", " ", o["text"] or "").strip()
        cal_kinds = [str(k) for k in tpol("calendar_kinds", CALENDAR_KINDS)]
        mat_kinds, skip = [str(k) for k in tpol("material_kinds", MATERIAL_KINDS)], [str(k) for k in tpol("material_skip_suffixes", MATERIAL_SKIP)]
        if kind and kind not in KINDS:
            raise ValueError(f"kind 只能是 {'/'.join(KINDS)}")
        if (not kind or kind == "calendar") and material_class(o["kind"], cal_kinds, CALENDAR_SKIP):
            when = datetime.fromtimestamp(o["observed_at"], ps.tz(self.app)).strftime("%m-%d %H:%M")
            ents = calendar_items(o["text"], o["entities"])
            extra = "；".join(f"{e['type']}: {e.get('value', '')}" for e in ents[:6])
            return {"kind": "calendar", "key": of["key"], "origin": f"calendar:{o['source']}", "title": f"{when} {line[:60]}",
                    "detail": f"日程 {when}：{line[:400]}" + (f"\n可准备项：{extra}" if extra else ""), "refs": [of["key"]], "claim_hints": [],
                    "subtype": "", "payload": {"starts_at": o["observed_at"], **({"at": o["observed_at"]} if o.get("observed_at") else {})}, "of": of}
        cls = material_class(o["kind"], mat_kinds, skip)
        ev, legacy = inbox.row_event(o, replay=True), not o.get("event")
        old = inbox.parse_notification_text(o["text"]) if legacy else None
        if old:  # 事件入口上线前入库的旧行：从 text 的固定格式找回会话 / 发言人 / 正文；只有显式 kind=event 才用
            c = inbox.classify(o["source"], o["kind"], o["text"] or "")
            ev = {**ev, **old, "cls": c if c in ("message", "order") else "message"}  # 旧行有会话 / 发言人：按消息算（旧行没有包名，classify 分不出来的落在 notice）
        if (kind == "event" and (old or not legacy)) or (not kind and not cls and not legacy and ev["cls"] in self.events.classes()):
            f = event_fields(ev)
            return {"kind": "event", "key": of["key"], "origin": f["origin"], "title": f["title"], "detail": f["detail"], "refs": f["refs"], "claim_hints": [],
                    "subtype": f["subtype"], "of": of,
                    "payload": {**{k: v for k, v in f["payload"].items() if k != "replay"}, "count": 1, **({"at": o["observed_at"]} if o.get("observed_at") else {})}}
        if not kind and not cls:
            return {"not_a_trigger": f"观察 kind={o['kind']} 不算触发：材料只认 {'、'.join(mat_kinds)}，日程只认 {'、'.join(cal_kinds)}；要按某一类判，传 kind", "of": of}
        k = kind or "material"
        agent = o["source"].startswith("agent.")
        sub = ("agent_session" if agent else "observations") if cls and k == "material" else "observation"
        title = (f"{o['source']} 的新会话" if agent else f"{o['source']} 新增 1 条") + (f"：{line[:60]}" if line else "")
        return {"kind": k, "key": of["key"], "origin": f"ingest:{o['source']}", "title": title, "detail": f"- {line[:160]}", "refs": [of["key"]],
                "claim_hints": [], "subtype": sub, "of": of,
                "payload": {"count": 1, **({"at": o["observed_at"]} if o.get("observed_at") else {}), "sources": [o["source"]], **({} if cls else {"observation_kind": o["kind"]})}}

    async def replay(self, src: dict, *, respect_quiet: bool = True, dry_run: bool = False, dedup: bool = False, wait: float = 0) -> dict:
        """把一条真实事件重新送进主动链路：记一个新触发（key = replay:<原 key>#n，原触发不动），马上判一次；
        值得就入队交执行器，wait 秒内等它做完并把工作单（产物、预览卡消息）一起返回。只在 Core 里留产出，不对外发送。
        respect_quiet 留给旧调用，不再起作用：安静时段不压卡，只是不往外推通知。"""
        of = src["of"]
        base = {"of": of, "dry_run": dry_run, "respect_quiet": respect_quiet, "dedup": dedup}
        if "not_a_trigger" in src:
            return {**base, "replay_id": None, "kind": None, "outcome": "not_a_trigger", "reason": src["not_a_trigger"], "stage": "source"}
        n = self.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE key LIKE ?", (f"replay:{of['key']}#%",))["n"]
        tid = None
        while not tid:
            n += 1
            key = f"replay:{of['key']}#{n}"
            payload = {**src["payload"], "replay_of": of, "replay": {"of": of["key"], "n": n, "respect_quiet": respect_quiet, "dedup": dedup, "at": now()}}
            if dry_run:
                tid = f"dry:{new_id('trg')}"
                t = {"trigger_id": tid, "kind": src["kind"], "key": key, "origin": src["origin"], "title": src["title"], "detail": src["detail"],
                     "refs": json.dumps(src["refs"]), "claim_hints": json.dumps(src["claim_hints"]), "subtype": src["subtype"],
                     "payload": json.dumps(payload, ensure_ascii=False, default=str), "attempts": 0}
            else:  # status=replay 不是 new：后台 process 不会同时去判它；同时两次重放撞了 key 就取下一个序号
                tid = self._insert_trigger(src["kind"], key, src["origin"], src["title"], src["detail"], src["refs"], src["claim_hints"], src["subtype"],
                                           payload, status="replay")
                t = self.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (tid,)) if tid else None
        r = await self.judge(t, replay={"dedup": dedup, "dry_run": dry_run})
        out = {**base, "replay_id": None if dry_run else t["trigger_id"], "kind": t["kind"], "key": key, **r,
               "stage": "worth_it" if r.get("run_id") else "gate"}
        out.pop("trigger_id", None)
        if r.get("outcome") == "enqueued" and wait > 0:
            out["work"] = await self._wait_work(r["work_id"], min(float(wait), float(tpol("replay_wait_max_seconds", 600))))
        elif r.get("work_id"):
            out["work"] = self.get_work(r["work_id"])
        if out.get("work"):
            w = out["work"]
            mid = self._card_message(w)
            gate = None if mid or w["status"] != SUCCEEDED else self.notify_gate(w["work_id"])
            out["card"] = {"message_id": mid, "held": gate["reason"] if gate else None}
        return out

    def _card_message(self, w: dict) -> str | None:
        """这张工作单的产出所在的出口卡消息：自己发的卡记在工作单上；跟先存着的条目一起出、或并进今天那张卡的，记在出口条目上。"""
        if w.get("message_id"):
            return w["message_id"]
        if not self._has("proactive_exits"):
            return None
        r = self.db.one("SELECT message_id FROM proactive_exits WHERE work_id=? AND message_id IS NOT NULL ORDER BY created_at DESC LIMIT 1", (w["work_id"],))
        return r and r["message_id"]

    async def _wait_work(self, wid: str, secs: float) -> dict:
        end = asyncio.get_running_loop().time() + secs
        while True:
            w = self.get_work(wid)
            if w["status"] in WORK_ENDED or asyncio.get_running_loop().time() >= end:
                if w["status"] == SUCCEEDED and not self._card_message(w):
                    await asyncio.sleep(0.2)  # 预览卡在 work.done 事件里同步发，message_id 稍后写回
                    w = self.get_work(wid)
                return w
            await asyncio.sleep(0.5)

    def trace(self, *, trigger_id: str = "", work_id: str = "") -> dict:
        """一次触发 / 重放 / 工作单留下的全部痕迹（只读）：判定（worth_it 的 workflow run 与步骤）、工作单、执行记录、
        执行时的工具调用、挂的目标、目标下的定时任务、产物、预览卡消息。"""
        if work_id:
            r = self.db.one("SELECT trigger_id FROM proactive_work WHERE work_id=?", (work_id,))
            if not r:
                raise KeyError(f"没有这张工作单：{work_id}")
            trigger_id = r["trigger_id"]
        t = self.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (trigger_id,)) if trigger_id else None
        if not t:
            raise KeyError(f"没有这个触发：{trigger_id or '（空）'}")
        lg = self.db.one("SELECT run_id, outcome, reason FROM proactive_log WHERE item_key=? AND category=? ORDER BY id DESC LIMIT 1", (f"trg:{t['key']}", CAT))
        out = {"trigger": {"trigger_id": t["trigger_id"], "kind": t["kind"], "key": t["key"], "origin": t["origin"], "subtype": t["subtype"], "title": t["title"],
                           "detail": t["detail"], "refs": _j(t["refs"], []), "status": t["status"], "reason_code": t.get("reason_code") or "", "reason": t["reason"] or "", "payload": _j(t["payload"], {}),
                           "created_at": int(t["created_at"] * 1000)},
               "judge": self._run_trace(lg["run_id"]) if lg and lg["run_id"] else None, "work": None, "run": None, "goal": None, "tasks": [], "artifacts": [],
               "tool_calls": [], "card": None}
        w = self.db.one("SELECT * FROM proactive_work WHERE trigger_id=?", (t["trigger_id"],))
        if not w:
            return out
        work = self.work_out(w)
        out["work"] = work
        run = {**w, "artifact_id": (work["artifact_ids"] or [None])[0]} if w.get("trigger") else None  # 执行器记过开工快照 = 这张单开过工
        sids: list[str] = []
        if run:
            out["run"] = {"status": run["status"], "error": run["error"], "run_id": run["run_id"], "artifact_id": run["artifact_id"], "goal_id": run["goal_id"],
                          "started_at": int(run["started_at"] * 1000) if run["started_at"] else None, "finished_at": int(run["finished_at"] * 1000) if run["finished_at"] else None,
                          "steps": self._run_trace(run["run_id"])["steps"] if run["run_id"] else []}
            for s in out["run"]["steps"]:
                sid = (s.get("output") or {}).get("session_id") if isinstance(s.get("output"), dict) else None
                if sid:
                    sids.append(sid)
            if run["run_id"]:  # 还在跑的研究步骤没写进步骤表：按会话上记的 workflow_run 找
                sids += [r["session_id"] for r in self.db.all("SELECT session_id FROM sessions WHERE kind='workflow' AND context LIKE ? ORDER BY created_at",
                                                              (f'%"workflow_run": "{run["run_id"]}"%',))]
        for sid in dict.fromkeys(sids):
            for m in self.db.all("SELECT message_id, tool_calls, created_at FROM messages WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL ORDER BY created_at", (sid,)):
                for c in _j(m["tool_calls"], []):
                    if not isinstance(c, dict):
                        continue
                    fn = c.get("function") or {}
                    out["tool_calls"].append({"session_id": sid, "message_id": m["message_id"], "name": fn.get("name") or c.get("name") or "",
                                              "args": str(fn.get("arguments") or c.get("arguments") or "")[:300], "at": int(m["created_at"] * 1000)})
        gid = work["goal_id"] or (run and run["goal_id"])
        if gid:
            g = self.db.one("SELECT goal_id, title, status, source FROM goals WHERE goal_id=?", (gid,))
            out["goal"] = g
            out["tasks"] = [dict(x) for x in self.db.all("SELECT job_id, title, schedule_key, enabled, created_at FROM tasks WHERE goal_id=? AND is_heartbeat=0 ORDER BY created_at", (gid,))]
            for x in out["tasks"]:
                x["created_at"] = int(x["created_at"] * 1000)
        if work["artifact_ids"]:
            q = ",".join("?" * len(work["artifact_ids"]))
            out["artifacts"] = [dict(x) for x in self.db.all(f"SELECT artifact_id, title, kind, path, deleted FROM artifacts WHERE artifact_id IN ({q})", tuple(work["artifact_ids"]))]
        mid = self._card_message(work)
        if mid:
            m = self.db.one("SELECT message_id, session_id, content FROM messages WHERE message_id=?", (mid,))
            out["card"] = {"message_id": mid, "session_id": m and m["session_id"], "text": (m and m["content"] or "")[:300]}
        return out

    def _run_trace(self, run_id: str) -> dict:
        r = self.db.one("SELECT run_id, workflow, trigger, status, outcome, summary, started_at, finished_at FROM workflow_runs WHERE run_id=?", (run_id,)) or {"run_id": run_id}
        steps = []
        for s in self.db.all("SELECT step, kind, model, status, output, error FROM workflow_steps WHERE run_id=? ORDER BY id", (run_id,)):
            o = _j(s["output"], {}) if (s["output"] or "").startswith("{") else (s["output"] or "")
            steps.append({"step": s["step"], "kind": s["kind"], "model": s["model"], "status": s["status"], "output": o, "error": s["error"]})
        return {**r, **{k: int(r[k] * 1000) for k in ("started_at", "finished_at") if r.get(k)}, "steps": steps}

    def delivered(self, wid: str, message_id: str) -> None:
        """预览卡发出去了：记一笔（同主动消息），👍 / 👎 能找回这张单。"""
        w = self.get_work(wid)
        ledger.log_outcome(self.app, None, {"key": f"msg:work:{wid}", "category": CAT, "fp": w["fp"], "fp_text": w["topic"]}, "delivered", w["brief"].get("reason", ""),
                      priority="high" if w["brief"].get("priority") == "high" else "regular", message_id=message_id)
        with self.db.write() as c:
            c.execute("UPDATE proactive_work SET message_id=?, updated_at=? WHERE work_id=?", (message_id, now(), wid))
        self.bus.emit(WORK_UPDATED, {"work_id": wid, "status": w["status"], "change": "delivered"})

    def feedback(self, wid: str, action: str) -> dict:
        """预览卡按钮（C1'-3）：open / continue → 用户反应触发；irrelevant → 只记在这一单上（那张卡收起、它的后续计划停掉，不再按同来源同主题静默）；
        never → 同主动卡上的「这类事以后不用管」（用户 11-13：只要这一个选项）：记下是哪一类（这一单的 sort，没有就用主题），以后由模型对着清单认；
        不再把这一大类（所有新文件 / 所有别人发来的消息…）整个关掉。以前这样关掉的还照旧关着，设置里能恢复。"""
        from . import proactive_dont

        w = self.get_work(wid)
        if action not in ("open", "continue", "irrelevant", "never"):
            raise ValueError("action 只能是 open / continue / irrelevant / never")
        with self.db.write() as c:
            c.execute("UPDATE proactive_work SET feedback=?, updated_at=? WHERE work_id=?", (action, now(), wid))
        if action in ("open", "continue"):
            self.record("reaction", f"{'open' if action == 'open' else 'cont'}:{wid}", origin=f"reaction:{wid}",
                        title=f"他{'打开了' if action == 'open' else '点了继续做'}「{w['brief'].get('title') or w['topic']}」",
                        detail=f"上一份主动产出「{w['topic']}」：{w['brief'].get('value_now', '')}\n{w['summary']}", refs=[f"work:{wid}"] + [f"artifact:{a}" for a in w["artifact_ids"]],
                        claim_hints=w["claim_ids"], subtype=action)
            self.kick()
        elif action == "never":
            proactive_dont.add(self.db, "muted", "work:" + wid, label=str(w["brief"].get("sort") or w["topic"])[:40], scope="kind",
                               extra={"seen": str(w["brief"].get("seen") or w["summary"] or "")[:200], "kind": w["kind"], "work_id": wid})
            self.bus.emit(ps.SETTINGS_UPDATED, ps.settings(self.app))
        self.bus.emit(WORK_UPDATED, {"work_id": wid, "status": w["status"], "change": "feedback"})
        return {"ok": True, "action": action}

    def reopen(self, kind: str) -> None:
        """这一类重新打开：撤掉「别再做这类」和 👎 冷却（含它下面的细类，比如 event 下的 event:order）"""
        from . import proactive_dont

        proactive_dont.remove(self.db, lambda r: r["type"] in ("never", "thumbs") and (r["key"] == kind or r["key"].startswith(kind + ":")))


def routes(app) -> "list[Route]":

    def ms(w: dict) -> dict:
        t = w["trigger"]
        return {**w, "created_at": int(w["created_at"] * 1000), "updated_at": int(w["updated_at"] * 1000),
                "trigger": {**t, "created_at": int((t.get("created_at") or 0) * 1000)}}

    def owner_gate(conn) -> None:
        from ..identity import trust

        trust.require_owner(conn, "只有 owner 的设备能看和改主动链路的工作记录")

    async def lst(p, conn):
        owner_gate(conn)
        st = (p or {}).get("status")
        if st is not None and st not in STATUSES:
            raise ValueError(f"status 只能是 {'/'.join(STATUSES)}")
        return {"items": [ms(w) for w in app.proactive.list_work(st, int((p or {}).get("limit") or 50))]}

    async def get(p, conn):
        owner_gate(conn)
        return {"work": ms(app.proactive.get_work(str((p or {}).get("work_id") or "")))}

    async def fb(p, conn):
        owner_gate(conn)
        return app.proactive.feedback(str((p or {}).get("work_id") or ""), str((p or {}).get("action") or ""))

    async def reopen(p, conn):
        owner_gate(conn)
        k = str((p or {}).get("kind") or "")
        if k not in KINDS:
            raise ValueError(f"kind 只能是 {'/'.join(KINDS)}")
        app.proactive.reopen(k)
        return {"ok": True}

    def owner(conn) -> None:
        from ..identity import trust

        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能重放事件、看主动链路的记录")

    def flag(p: dict, k: str, default: bool) -> bool:
        v = p.get(k, default)
        if not isinstance(v, bool):
            raise ValueError(f"{k} 必须是 true / false")
        return v

    async def replay(p, conn):
        owner(conn)
        p = p or {}
        ids = {k: str(p.get(k) or "").strip() for k in ("trigger_id", "work_id", "observation_id")}
        if sum(1 for v in ids.values() if v) != 1:
            raise ValueError("trigger_id、work_id、observation_id 要给且只给一个")
        wait = p.get("wait", 0)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
            raise ValueError("wait 是等待秒数，≥ 0")
        tr = app.proactive
        src = tr.replay_source(**ids, kind=str(p.get("kind") or ""))
        r = await tr.replay(src, respect_quiet=flag(p, "respect_quiet", True), dry_run=flag(p, "dry_run", False), dedup=flag(p, "dedup", False), wait=float(wait))
        return {**r, "work": ms(r["work"])} if r.get("work") else r

    async def trace(p, conn):
        owner(conn)
        p = p or {}
        out = app.proactive.trace(trigger_id=str(p.get("trigger_id") or ""), work_id=str(p.get("work_id") or ""))
        return {**out, "work": ms(out["work"]) if out["work"] else None}

    async def run_now(p, conn):
        """「立即运行」：马上扫一遍新事件并判，wait 秒内等后台做完、把节制挡下的卡发出去（测试样例原则 5）。"""
        owner_gate(conn)
        return await app.proactive.run_now(float((p or {}).get("wait") or 0))

    return [
        Route("proactive.work.list", lst, owner="U19-proactive", kind="read", audience="internal", category="ops"),
        Route("proactive.work.get", get, owner="U19-proactive", kind="read", audience="internal", category="ops"),
        Route("proactive.work.feedback", fb, owner="U19-proactive", kind="write", audience="internal", category="ops"),
        Route("proactive.work.reopen", reopen, owner="U19-proactive", kind="write", audience="internal", category="ops"),
            Route("proactive.replay", replay, owner="U19-proactive", kind="write", audience="internal", category="ops"),
            Route("proactive.trace", trace, owner="U19-proactive", kind="write", audience="internal", category="ops"),
            Route("proactive.triggers.run_now", run_now, owner="U19-proactive", kind="write", audience="internal", category="ops")]


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子：没判的触发（含引用了被忘消息的）整条删；排着的工作单（proactive_work）里写到这件事的清空，还没做的直接作废。"""
    if not (scope.matching or scope.fence):
        return {}
    d = scope.conn(app, cx)
    n = 0
    if d.has("proactive_triggers"):
        have = d.cols("proactive_triggers")
        cols = [c for c in ("title", "detail", "refs", "claim_hints", "payload") if c in have]
        gone = [r["_rid"] for r in d.scan(", ".join(cols), "proactive_triggers")
                if scope.hit(" ".join(str(r.get(k) or "") for k in cols)) or (scope.fence and "refs" in r and any(m in (r["refs"] or "") for m in scope.fence))]
        for part in scope.chunks(gone):
            with d.write() as c:
                c.execute(f"DELETE FROM proactive_triggers WHERE rowid IN ({','.join('?' * len(part))})", part)
        n += len(gone)
    if scope.matching and d.has("proactive_work"):
        n += scope.blank_work(d, "proactive_work", {"topic": "", "brief": "{}", "summary": "", "feedback": None, "trigger": "{}", "claims": "{}"})
    return {"proactive": n} if n else {}


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("proactive.init_cursor", "U13-proactive", "recover", "proactive._init_cursor")]
