# phone.use 的导航状态机（familiar_v2_arch_fix_spec_20261211 §3 CORE-ARCH-2）。
# 根治两端极端：M13 / PE10 / PE12 停在列表页不点详情；V2-A04（12 次）/ V2-M02（13 次）/ V2-M09（14 次）原地空转。
# 为什么单独一个模块：「卡住」是跨调用的事实（连续几步页面没变、同一个已访问控件被重复点），不能只活在某一次 _view 里；
# 而 phone_use 已经 4000 行，导航语义（页面角色 / 控件种类 / 访问历史 / 熔断）放进来会和调度、付款、审批缠在一起。
# 这里只做三件事，不改手机行为、不看用例关键词、不改判据：
#   1. 把每一屏归一成一条 Frame（screen_id + page_role + 控件的 label/kind），和上一条比出 state_changed；
#   2. 记 (screen_id, target_label) 的访问历史与「还能不能点」的判定（tap / visited / denied）；
#   3. 到阈值就出 loop_warning（STUCK_ON_SCREEN），把 12–14 次空转锁在 ≤2 次。
#   4. 收尾时这一屏还有没展开的入口（has_unvisited_detail）由 phone_use 消费：同一屏同一批入口第 3 次被原样交回 → stuck_hint
#      （CORE-EVIDENCE-NAV-SHALLOW-6F：这个信号以前只在返回体里躺着，没有任何一处读它做闸门）。
# 页面角色和控件种类只从**结构**推（有没有输入框、几个能往里点的、几个提交类），不认识任何具体 App / 用例文案：
# 换一个 App、换一件任务，规则不变。
# 用量：phone_use._screen_block 每次出视图时 observe 一次（同一屏同一内容的重复一看走缓存，不重复计数）；
#       手机端问「这一下能不能点」时（phone.task.approve）调 tap 拿准不准 + 熔断话术；
#       **Core 侧放行这一下点按之后**（phone_use._note_tap，执行真的会发生的那一处）调 tap_seen 记「点过」——
#       P0-4 之前这里零调用点，seen 永远空、visited 恒 False，`_did_work` / `_must_visit` / has_unvisited_detail
#       三条判断全都退化成「靠原文文本命中」猜（本模块的注释里写好了「任何要点的地方法调 tap」，但没有一处真调）。
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import sys
import time
import weakref
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

log = logging.getLogger("pam.phone.nav")

PAGE_ROLES = ("list", "detail", "form", "dialog", "blocked", "terminal")
"""这一屏在导航图里是什么：list 目录页 / detail 详情页 / form 填表页 / dialog 弹框 / blocked 卡住等用户 / terminal 走到头。"""

NAVIGATE = "navigate"
COMMIT = "commit"
READ = "read"
SCROLL = "scroll"
KINDS = (NAVIGATE, COMMIT, READ, SCROLL)
"""控件种类：navigate 跳转（点进去看详情）、commit 提交/发送/确认（会对外落地）、read 仅展开文本（不动状态）、
scroll 滚动看更多（这一屏折叠线以下还有正文，自己不换屏；CORE-EVIDENCE-NAV-SHALLOW-6F §3 #10 PE09）。"""

STUCK_ON_SCREEN = ("STUCK_ON_SCREEN: 上一步未引起页面变化，禁止重复点击同一控件；"
                   "请尝试其他未访问控件、返回上一级，或如实说明当前页面缺少该信息")
STALE_LIMIT = 2      # 连续两次 state_changed == false 就熔断（第一次只是如实标 False）
ATTEMPT_LIMIT = 2    # 同一屏同一个控件最多问 2 次：第 1 次准、第 2 次起一律拒（12–14 次空转压在 2 次以内）
INCOMPLETE_LIMIT = 3 # 同一屏同一批 must_visit 连着第 3 次被原样交回：加 stuck_hint（has_unvisited_detail 的消费方）
STUCK_HINT = ("STUCK_HINT: 这一屏同一批入口已经第 {n} 次被原样交回（must_visit 一字未变），结论还停在列表这一层："
              "下一次 phone.use reply 就照 must_visit 的 label 原文点开其中一个（先点第一个，不行换下一个），"
              "把详情 / 物流 / 记录页的正文读回来再交回；同一屏同一批入口不要再原样交回")
HISTORY = 32         # 每个 scope 留几屏
BREADCRUMB_MAX = 8   # breadcrumb 最多几条
TEXT_MAX = 120       # 一步的动作描述留多长（重复动作靠它认，不用来解析语义）
PENDING_TAP_MAX = 8  # 「点过但这一屏还没被观察过」的待入账条目最多压几条（一批点按都发生在观察之间）
TAP_LOG_MAX = 16     # 真点过的流水（带 epoch）留几条：只给「这一次 run 点没点过本屏入口」用

# ---------- 归一名匹配（只用于判断，不改任何交回给模型的原文） ----------
_ELLIPSES = ("……", "…", "⋯", "...", ". . .", "..")
"""手机改写 label 时的省略号写法（`查看物流…` / `查看物流...`）：归一名里一律去掉。"""
_ZERO_WIDTH = ("\u200b", "\u200c", "\u200d", "\ufeff")
"""零宽字符（截图引擎的文字里常夹着）：匹配时去掉，不参与比较。"""
_SPACES = re.compile(r"[\s\u00a0\u3000]+")
"""所有空白：换行、制表、全角空格、不换行空格。`点「查看物流\\n」` 与 `查看物流` 是同一个控件。"""
PREFIX_HIT = 6
"""整条对不上时退到「归一名前 6 个字」命中：label 被手机改写（`查看订单 · 全季酒店…`）或被
phone_use._short 截到 30 字时，原文子串永远匹配不上，而前几个字是稳定的。"""


def norm_label(v: Any) -> str:
    """label / 一步原文的**匹配形态**：去省略号、零宽字符、全部空白（含换行与全角空格）。

    只用在这两件事上：① 这一步的原文里出现的是哪个控件；② 放行这一下点时它是不是这一屏的控件。
    交回给模型的 label / next / action 一律原文，一个字都不改（归一不许漏进回包）。"""
    t = str(v if v is not None else "")
    for z in _ZERO_WIDTH:
        t = t.replace(z, "")
    for e in _ELLIPSES:
        t = t.replace(e, "")
    return _SPACES.sub("", t).strip()


def _label_of(row: Any) -> str:
    """一行控件的 label（Control 或 phone_use 归一后的 dict 都认）。"""
    if isinstance(row, dict):
        return str(row.get("label") or "")
    return str(getattr(row, "label", "") or "")


def hit_label(text: Any, labels: Iterable[Any]) -> str | None:
    """这句原文里出现的是哪个 label（返回**原文** label，没有就 None）。

    两轮，都按归一名比：① 整条在里面（最长优先——同时命中两条时认更具体的那条）；
    ② 退到「归一名前 PREFIX_HIT 个字」在里面（手机把屏幕上那行改成 `查看物流…`、
    或控件表里的 label 被 _short 截到 30 字，整条就永远对不上）。"""
    body = norm_label(text)
    if not body:
        return None
    cands: list[tuple[str, str]] = []
    for x in labels:
        n = norm_label(x)
        if n:
            cands.append((str(x), n))
    if not cands:
        return None
    cands.sort(key=lambda p: -len(p[1]))
    for raw, n in cands:
        if n in body:
            return raw
    for raw, n in cands:
        if len(n) > PREFIX_HIT and n[:PREFIX_HIT] in body:
            return raw
    return None


def hit_control(text: Any, rows: Iterable[Any]) -> Any | None:
    """同 hit_label，但返回那一行本身（Control 或控件 dict）：调用方要拿它的 label / kind。"""
    items = [x for x in rows if _label_of(x)]
    got = hit_label(text, [_label_of(x) for x in items])
    if got is None:
        return None
    for x in items:
        if _label_of(x) == got:
            return x
    return None


SESSION_SCOPE = "session"
"""导航历史的作用域：**会话级**，不是 run 级（CORE-EVIDENCE-A2-NAV §3-T3）。

`phone.use` 每调一次就是一个新 run（`Run.run_id` 每调一个新值），run_id 当作用域等于每一步都从零开始：
同一屏连停 14 次也攒不到 STALE_LIMIT，熔断永远不触发（6C 的 V2-M09 14 次、6B 的 A04 12 次就是这么漏的）。
所以这里按会话（`Run.session_id` = 对话 id，跨 run 稳定）累积；换会话 / 换评测用例由 reset() 清（`clear_world` 钩子）。
`_scope` 的默认键就是 `SessionNav.session_id` 本身（= SESSION_SCOPE 这一级）：漏传 scope 时是「更严」的会话级，
不是「更松」的每步清零；显式传别的字符串才另起一份子作用域。"""

_RUN_ID_PREFIX = "prun_"
"""`phone.use` 的 run_id 形态（`store/db.py: new_id("prun")` → `prun_<12 hex>`）。这种键不是作用域：
每次调用都是新值，按它分历史就是每步从零。`_scope_key` 见到它一律归会话级。"""

# 控件自报的语义优先（action / kind / type）：提交类先判——宁可把「确认」当 commit，不能当 navigate。
_SAY_COMMIT = frozenset({
    "commit", "send", "submit", "confirm", "pay", "purchase", "order", "buy", "checkout", "publish", "post",
    "share", "save", "delete", "remove", "agree", "accept", "apply", "book", "call", "transfer", "install",
})
_SAY_SCROLL = frozenset({"scroll", "scrollup", "scrolldown", "scroll_up", "scroll_down", "swipe", "fling", "drag"})
"""自报「滚动」的动作。滚动不是 read：read 是点一下把这一屏展开，滚动是这一屏下面还有正文没进眼——
并进 read 就等于把「下面还有内容」这个唯一信号吃掉（6F 的 PE09：`向上滑动看更多` 判成 read，hud=false）。"""
_SAY_READ = frozenset({"read", "expand", "collapse", "more", "toggle", "switch"})
_SAY_INPUT = frozenset({"type", "input", "edit", "edittext", "textfield", "settext", "fill"})

# 只有动作里一点线索都没有时才看标签上的动词（通用 UI 语义词，不是用例关键词：换一个 App 照样命中）。
_LABEL_COMMIT = ("提交", "发送", "发出", "确定", "确认", "支付", "付款", "结算", "下单", "购买", "买入", "抢购",
                 "删除", "移除", "同意", "授权", "允许", "发布", "评论", "转发", "分享", "保存", "存入",
                 "预约", "报名", "开通", "订阅", "退订", "还款", "转账", "充值", "领取", "兑换", "取消订单",
                 "send", "submit", "confirm", "pay", "buy", "order", "delete", "remove", "agree", "accept")
_LABEL_READ = ("展开", "收起", "更多", "查看全部", "换一换", "刷新", "加载更多", "more", "expand")
# 滚动类文案（通用 UI 语义：滑动 / 上拉 / 下拉 / 翻页看更多），换一个 App 照样命中，不认任何用例关键词。
_LABEL_SCROLL = ("滑动", "上滑", "下滑", "上拉", "下拉", "滚动", "scroll", "swipe")


def kind_of(label: Any, action: Any = None, next_screen: Any = None) -> str:
    """这个控件点下去是哪一类：navigate / commit / read / scroll。
    先信控件自报（kind / action / type），再信标签上的动词，都没有就按 navigate（点开某一条 / 进下一级）。
    输入框算 commit：填表就是在改这一屏要提交的内容，不另立第四种 kind（CORE-ARCH-4 的 Tier 表按 commit → Tier 2 读）。
    滚动（action=scroll / swipe）单独一类，先于 read 判：素材与手机常把「向上滑动看更多」标成 effect=read，
    照 read 读就等于说「这一屏没有折叠线以下的内容」（6F PE09 的 `向上滑动看更多` 就是这么被吃掉的）。"""
    a = str(action or "").strip().lower()
    text = str(label or "").strip().lower()
    if a in _SAY_SCROLL:
        return SCROLL
    if a in _SAY_COMMIT or a in _SAY_INPUT:
        return COMMIT
    if a in KINDS and a != READ:
        return a
    # 走到这里只剩「自报 read / 没自报」：标签上的滚动词比自报的 read 更具体（「向上滑动看更多」自带细节在折叠线以下）
    if any(w in text for w in _LABEL_SCROLL):
        return SCROLL
    if a in KINDS:
        return a
    if a in _SAY_READ:
        return READ
    if text:
        if any(w in text for w in _LABEL_COMMIT):
            return COMMIT
        if any(w in text for w in _LABEL_READ):
            return READ
    return NAVIGATE


# 返回键（回上一级 / 关掉弹层）：action 自报 back，或名字就是返回 / 上一级。
# 判定里要专门把它剔出来：返回键点下去是往上一层，既不说明「这一屏还有详情没展开」，
# 也不能和真正往下一级的跳转一起数（详情页「返回 + 查看物流」两个 navigate，旧规则数成 2 → 判成 list）。
_BACK_ACTIONS = frozenset({"back", "back_button", "go_back", "navigate_back", "pop"})
_BACK_LABELS = ("返回", "上一级", "上一页", "后退", "上一屏", "back")


def is_back(action: Any = None, label: Any = None) -> bool:
    """这个控件是不是返回键。只用于导航计数，不改变它该不该点。"""
    if str(action or "").strip().lower() in _BACK_ACTIONS:
        return True
    text = str(label or "").strip().lower()
    return bool(text) and any(w in text for w in _BACK_LABELS)


@dataclass(frozen=True)
class Control:
    """这一屏的一个控件（导航视角）：只留 label / kind 和「点没点过」，id 与坐标由调用方自己带。"""
    label: str
    kind: str
    input: bool = False      # 输入框（role_of 判 form 用，不进给模型的那份）
    visited: bool = False    # 这一屏（内容没变的那一屏）上已经点过
    blocked: bool = False    # 这一轮已经被熔断拒过：不要再点
    back: bool = False       # 返回键（回上一级）：不进 role_of / has_unvisited_detail 的跳转计数

    def item(self) -> dict:
        """给模型的那三个字段（id / action / next 由调用方并进来，纯增量）。"""
        return {"kind": self.kind, "visited": self.visited, "blocked": self.blocked}


def classify(raw: Any) -> list[Control]:
    """把 phone_use 归一后的控件表 [{id,label,action,next,kind?}] 转成导航视角的 Control（顺序不变，一一对应）。
    没有 label 的对模型没用，跳过——和 phone_use.controls_of 同一条口径。
    kind 认定顺序：控件自报的「滚动」动作 > 自报的 kind（含 phone_use 从 details.effect 归出来的 commit / read）
    > 标签上的滚动词 > action / type > 标签动词。滚动单独一类，不并进 read（6F PE09）。"""
    out: list[Control] = []
    if not isinstance(raw, list):
        return out
    for it in raw:
        if not isinstance(it, dict):
            continue
        label = str(it.get("label") or "").strip()
        if not label:
            continue
        action = it.get("action") or it.get("type")
        hint = str(it.get("kind") or "").strip().lower()
        # 滚动自报（action=scroll / swipe）压过 kind 自报：素材与手机把「向上滑动看更多」标成 effect=read 是常态，
        # 照 kind=read 读就把滚动吃掉（6F PE09：hud=false，折叠线以下的正文在状态机里不存在）。
        said = str(action or "").strip().lower()
        kind = SCROLL if said in _SAY_SCROLL else kind_of(label, hint if hint in KINDS else (action or hint), it.get("next"))
        out.append(Control(label=label, kind=kind,
                           input=str(action or hint or "").strip().lower() in _SAY_INPUT,
                           back=is_back(action or hint, label)))
    return out


def role_of(controls: Iterable[Control], *, explicit: Any = None, blocked: bool = False, terminal: bool = False,
            run_finished: bool = False, has_text: bool = False) -> str | None:
    """这一屏是什么角色。**手机显式上报的 page_role 优先**；否则只看控件结构，**返回键先剔掉**（它只说明能往上一层）：
    blocked（在等用户批 / 在问用户，这一步走不动）> form（填表页）> list（目录页）> detail > terminal（兜底）。
    - form：≥2 个输入框，或 1 个输入框 + 1 个提交；
    - list：剔掉返回键后还有往下一级的跳转——素材上的列表页往往只声明 1 条可点（T5：订单列表只报「已签收 → 详情」），
      1 条也算列表，不能因为「控件少」就退成 detail；
    - detail：「返回 + 唯一的往下入口」这种形状已经是详情层（T6：详情页「返回 + 查看物流」），判 detail；
      一个可跳转的都没有（只剩提交 / 仅展开文本 / 滚动看更多 / 输入框）也判 detail —— 这一屏自己承载事实；
    - terminal 只做兜底：**这一屏没有任何控件、也没有正文，且这一次 run 已经收尾**（run_finished）或手机显式说走到头
      （terminal）时才是 terminal；有控件就按结构判，不看 run 有没有跑完。
    - 一个控件都没报、业务也没终结 → None：不猜（不编页名、不编角色）。
    角色评的是「这一屏是什么」，不是「还剩什么没点」：点过没点过由 has_unvisited_detail 单独回答。
    dialog 不从结构猜（详情页的两个按钮和弹框的两个按钮在结构上分不开），只认手机自报。

    为什么 terminal 必须排到最后（CORE-EVIDENCE-NAV-SHALLOW-6F §1）：`Run.terminal` 说的是「这一次 run 跑完了」，
    不是「这一屏走到头了」。6F 的 296 次 `phone.use` 返回体里 page_role 有 287 次 terminal、list 0 次 ——
    旧顺序 `if terminal: return "terminal"` 排在 `rows = list(controls)` 之前，控件结构一次都没被看过，
    「剔掉返回键后 navs>=1 → list」这条规则在真实返回体里一次都没执行过。"""
    if explicit in PAGE_ROLES:
        return str(explicit)
    if blocked:
        return "blocked"
    rows = list(controls)
    if rows:
        inputs = sum(1 for c in rows if c.input)
        commits = sum(1 for c in rows if c.kind == COMMIT and not c.input)
        navs = [c for c in rows if c.kind == NAVIGATE and not c.back]
        backs = sum(1 for c in rows if c.back)
        if inputs >= 2 or (inputs >= 1 and commits >= 1):
            return "form"
        if navs:
            return "detail" if (backs and len(navs) == 1) else "list"
        return "detail"
    # 一个控件都没有：只有「业务已终结 / 手机说走到头」且这一屏没有正文，才判 terminal（不猜别的）
    if (terminal or run_finished) and not has_text:
        return "terminal"
    return None


_SCROLL_WORDS = ("滚动", "滑动", "上滑", "下滑", "上拉", "下拉", "scroll", "swipe", "fling")


def scroll_of(act: Any, rows: list[Control]) -> str | None:
    """这一步是不是在这一屏上滚了一下、滚的是哪个滚动控件（label）；不是滚动就是 None。
    「动作后正文变长没有」要挂到具体一条控件上（must_visit 里才有得筛），而手机报的滚动常常不带标签
    （元素表引擎写「滚动 down」、截图引擎写「滑动」）：没写标签就算这一屏第一个滚动控件——一屏通常只有一条
    「向上滑动看更多」这种，8L 的 V2-M05 就是它被点了 4 次。只看这一屏自己的控件，不认任何用例关键词。"""
    scrolls = [c for c in rows if c.kind == SCROLL and not c.back and c.label]
    if not scrolls or not act:
        return None
    for c in sorted(scrolls, key=lambda c: -len(c.label)):
        if c.label in act:
            return c.label
    low = act.lower()
    return scrolls[0].label if any(w in low for w in _SCROLL_WORDS) else None


@dataclass(frozen=True)
class Frame:
    """观察到的一屏（一次导航步）。"""
    screen_id: str
    page_role: str | None
    step: int | None
    action_text: str | None    # 这一步操作器自己说它做了什么（同一屏上重复同一句 = 同一个控件被重复点）
    signature: tuple           # (screen_id, page_role, ((label, kind), ...))：内容没变就是同一屏
    controls: tuple[Control, ...] = ()
    at: float = 0.0


@dataclass
class Nav:
    """一次观察的结论 = phone.use 返回体里的 Navigation State Envelope（控件表由调用方拼）。"""
    screen_id: str
    page_role: str | None
    breadcrumb: list[str]
    step_count: int
    state_changed: bool
    loop_warning: str | None
    has_unvisited_detail: bool
    observation_summary: str
    controls: list[Control] = field(default_factory=list)
    scroll_dead: frozenset[str] = frozenset()
    """这一屏上已经滚过、正文一个字都没多出来的滚动控件 label（8L V2-M05：同一句「向上滑动看更多」点了 4 次）。
    phone_use._must_visit 据此把它们从 must_visit 里剔掉：滚了没多出东西 = 这条入口走不动，不是「还有得点」。"""

    @property
    def stuck(self) -> bool:
        return self.loop_warning is not None

    def envelope(self) -> dict:
        """恒在的八个字段（没有值写 None / []）：纯增量，不取代 screen / actionable_controls。"""
        return {"screen_id": self.screen_id, "page_role": self.page_role, "breadcrumb": list(self.breadcrumb),
                "step_count": self.step_count, "state_changed": self.state_changed, "loop_warning": self.loop_warning,
                "has_unvisited_detail": self.has_unvisited_detail, "observation_summary": self.observation_summary}


class _Scope:
    """一个 scope（默认 = 一整个会话，`phone.use` 跨 run 累积）里的导航历史。
    只有换会话 / 换评测用例（reset / clear_world）才清零：同一 session 里另一件手机任务看的是同一段导航事实。"""
    __slots__ = ("frames", "seen", "attempts", "denied", "stale", "warning", "steps", "incomplete", "_cache",
                 "texts", "scroll_ok", "scroll_dead", "tapped", "taps")

    def __init__(self) -> None:
        self.frames: list[Frame] = []
        self.seen: dict[tuple[str, str], tuple] = {}       # (screen_id, label) -> 点它时这一屏的 signature
        self.tapped: list[tuple[str, str]] = []            # 真点过、但这一屏还没被观察过：等下一次 observe 按当时的签名入账
        self.taps: list[tuple[str, str, str]] = []         # (屏, 控件 label, epoch=run_id)：真点过的流水，判「这一次 run 动过手」
        self.attempts: dict[tuple[str, str], int] = {}     # (screen_id, label) -> 问过几次
        self.denied: set[tuple[str, str]] = set()          # 被熔断拒过的控件
        self.stale = 0
        self.warning: str | None = None
        self.steps = 0
        self.incomplete: tuple[tuple[str, tuple[str, ...]], int, str] | None = None  # ((屏, must_visit), 第几次, epoch)
        self._cache: tuple | None = None                   # (key, Frame, changed)：同一屏同一内容的重复一看（key 含 epoch）
        self.texts: dict[str, int] = {}                     # screen_id -> 上一次看到这一屏时正文有多长（判「滚了有没有多出东西」）
        self.scroll_ok: set[tuple[str, str]] = set()        # (屏, 滚动控件 label)：滚过、正文变长了
        self.scroll_dead: set[tuple[str, str]] = set()      # (屏, 滚动控件 label)：滚过、正文一个字都没多

    @property
    def last(self) -> Frame | None:
        return self.frames[-1] if self.frames else None

    def sig_of(self, screen_id: str) -> tuple | None:
        for f in reversed(self.frames):
            if f.screen_id == screen_id:
                return f.signature
        return None


class SessionNav:
    """按 session 记导航状态；history 按 scope 分开——默认就是这一整个会话（SESSION_SCOPE，跨 run 累积）。"""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._scopes: dict[str, _Scope] = {}
        self._persisted: tuple[str, str] | None = None
        """上一次落盘的是哪一屏（(屏号, 签名)）：同一屏的重复一看不重复写库，换屏 / 这一屏刷新了才写一行。"""

    # ---------- 观察 ----------
    def observe(self, screen_id: Any, *, controls: Any = (), page_role: Any = None, step: int | None = None,  # default-ok: 不传角色 = 从控件结构推（role_of(explicit=None)），不落到某个具体角色
                action_text: Any = None, terminal: bool = False, blocked: bool = False, scope: str = "",  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
                epoch: str = "", run_finished: bool = False, has_text: bool = False,
                text_len: int | None = None) -> Nav:  # default-ok: 不传正文长度 = 手机没报这一屏的正文，滚动只按「滚过没有」判（宁严不宽）
        """记下这一屏，返回这一屏的导航结论（含 state_changed / loop_warning / has_unvisited_detail）。
        同一 scope 里 (epoch, step, 这一屏, 这一步做了什么) 都没变 = 重复一看（模型反复 status）：走缓存，不重复计数、不改 state_changed。
        epoch 是「这一次观察属于哪一次 run / 哪一次尝试」：跨 run 的同一步**不算**重复一看——每次 phone.use 都是一次真点击，
        同一屏同一个动作再来一次就是空转，要按 stale / 控件历史计数（不区分 epoch 的话，会话级作用域里缓存会把熔断吃掉）。
        run_finished（这一次 run 已经收尾）与 terminal（手机显式说走到头）都只是 role_of 的**兜底**：
        这一屏有控件就按结构判，跑完一次 run 不等于这一屏走到头（6F 的 page_role 死值就是这个）。
        text_len（这一屏报上来的正文有多长）只用来判滚动有没有用：滚过之后正文变长 = 这条滚动入口真的能展开东西，
        一个字都没多 = 它走不动（8L V2-M05 在同一屏点了 4 次「向上滑动看更多」）。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        rows = classify(controls)
        role = role_of(rows, explicit=page_role, blocked=blocked, terminal=terminal,
                       run_finished=run_finished, has_text=has_text)
        sig = (sid, role, tuple((c.label, c.kind) for c in rows))
        act = (str(action_text or "").strip()[:TEXT_MAX] or None)
        key = (str(epoch or ""), step, sig, act)
        if st._cache is not None and st._cache[0] == key:
            return self._nav(st, st._cache[1], st._cache[2])  # 同一屏的重复一看：不新记一屏，但 visited / blocked / 熔断现算
        prev = st.last
        changed = prev is None or prev.signature != sig
        if changed:
            st.stale, st.warning = 0, None
            if prev is not None and prev.screen_id == sid:  # 这一屏的内容换了（刷新 / 新结果）：滚过的旧结论作废，给它一次新机会
                for k in [x for x in st.scroll_dead if x[0] == sid]:
                    st.scroll_dead.discard(k)
        else:
            st.stale += 1
            hit = self._hit(act, rows) if act is not None and prev is not None and prev.action_text == act else None
            if hit is not None:  # 同一屏、同一句描述，且这句点的正是这一屏上的某个控件 = 那个控件被重复点：当场熔断，不等第二步
                st.denied.add((sid, hit))
                st.warning = STUCK_ON_SCREEN
            if st.stale >= STALE_LIMIT:
                st.warning = STUCK_ON_SCREEN
        # 滚了有没有用：拿这一屏上一次看到的正文长度比（第一次看到这一屏没有基线，不下结论）
        roll = scroll_of(act, rows) if act is not None else None
        if text_len is not None:
            n = max(0, int(text_len))
            before = st.texts.get(sid)
            st.texts[sid] = n
            if roll is not None and before is not None:
                k = (sid, roll)
                if n > before:
                    st.scroll_ok.add(k)
                    st.scroll_dead.discard(k)
                else:
                    st.scroll_dead.add(k)
                    st.scroll_ok.discard(k)
        frame = Frame(screen_id=sid, page_role=role, step=step, action_text=act, signature=sig,
                      controls=tuple(rows), at=time.time())
        st.frames.append(frame)
        del st.frames[:-HISTORY]
        st.steps += 1
        st._cache = (key, frame, changed)
        if self._persisted != (sid, repr(sig)):  # 换屏 / 这一屏刷新了才落盘（同一屏的重复一看不写库）
            self._persisted = (sid, repr(sig))
            _save_screen(self.session_id, sid, repr(sig))
        return self._nav(st, frame, changed)

    def _nav(self, st: _Scope, frame: Frame, changed: bool) -> Nav:
        sid, sig = frame.screen_id, frame.signature
        self._settle_taps(st, frame)   # 先把「真点过、但当时还没有签名」的那几条按这一屏入账，再算 visited
        rows = [replace(c, visited=st.seen.get((sid, c.label)) == sig, blocked=(sid, c.label) in st.denied)
                for c in frame.controls]
        # 「还有详情没展开」按控件表自己判，不再要求 page_role == "list"（CORE-EVIDENCE-A2-NAV T5/T6）：
        # 详情页上的「查看物流」是往下还有一层，列表页上那一条「已签收 → 详情」也是；返回键不算。
        # 滚动（scroll）也算「还能展开出内容」：折叠线以下的正文只有滚一下才看得见，它不是 read（6F PE09）。
        open_detail = any(c.kind in (NAVIGATE, SCROLL) and not c.visited and not c.blocked and not c.back for c in rows)
        dead = frozenset(lab for s, lab in st.scroll_dead if s == sid)
        return Nav(screen_id=sid, page_role=frame.page_role, breadcrumb=self._breadcrumb(st), step_count=st.steps,
                   state_changed=changed, loop_warning=st.warning, has_unvisited_detail=bool(open_detail),
                   observation_summary=self._summary(frame, rows), controls=rows, scroll_dead=dead)

    # ---------- 点击判定 ----------
    def tap(self, screen_id: Any, label: Any, *, scope: str = "") -> tuple[bool, str | None]:  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
        """这次点这个控件准不准，准就记成已访问。第一条准（return (True, None)），同一屏内容没变时第 2 次起拒
        （return (False, STUCK_ON_SCREEN)）：这就是把 12–14 次空转锁在 2 次以内的地方。
        这一屏的内容变了（列表刷新、新结果）重新算没点过——换个时机再点同一行的按钮不算空转。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        lab = str(label or "").strip()
        if not lab:
            return True, None
        k = (sid, lab)
        st.attempts[k] = st.attempts.get(k, 0) + 1
        if st.seen.get(k) == st.sig_of(sid) and st.attempts[k] >= ATTEMPT_LIMIT:
            st.denied.add(k)
            st.warning = STUCK_ON_SCREEN
            return False, STUCK_ON_SCREEN
        st.seen[k] = st.sig_of(sid)
        st.denied.discard(k)
        return True, None

    def tap_seen(self, screen_id: Any, label: Any, *, epoch: str = "", scope: str = "") -> bool:  # default-ok: 不传 epoch = 不知道是哪一次 run（只积 visited，不认作「这一次 run 动过手」）；不传 scope = 这个会话那一份
        """记一次「手机上真的点了这一屏的这个控件」（Core 侧放行那一下之后调，见 phone_use._note_tap）。

        **只写 `seen` 这一维**，和 `tap` 分开两个入口：
          * 不记 attempts、不写 denied、不置 loop_warning —— 那三样是「再点就熔断」的闸，属手机端问准不准那一侧；
            接线如果顺手写进去，任何一次真点击都会把这一屏标成熔断（闸的方向被改反）。
          * 幂等：同一屏同一控件重复点只留一条，visited 判定不受点了几次影响。

        没有签名时（这一屏还没被 observe 过：`phone.use` 跑一次 run 期间 Core 不观察，观察发生在下一次返回体）
        先进 `tapped` 待入账，等下一次 observe 按**那一屏当时的签名**入账（`_settle_taps`）。
        直接记成空签名会让 visited 永远对不上，等于白记。

        epoch（run_id）另记一条流水：`_did_work` 问的是「**这一次 run** 真的点到过这一屏的入口没有」，
        会话级的 visited 回答不了这个问题（上一次 run 点过、这一次一下没点，也照样是 visited）——
        拿 visited 当 `_did_work` 的证据会让「零点击的 run」也熔断，正是 8L 修掉的那一类（V2-M07）。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        lab = str(label or "").strip()
        if not lab:
            return False
        k = (sid, lab)
        ev = (sid, lab, str(epoch or ""))
        if ev not in st.taps:                              # 同一次 run 里同一个控件点几次都只算一条
            st.taps = [*st.taps, ev][-TAP_LOG_MAX:]
        st.tapped = [x for x in st.tapped if x != k]   # 同一控件只有一条待入账
        sig = st.sig_of(sid)
        if sig is not None:
            if st.seen.get(k) == sig:                  # 幂等：这一屏没变、这个控件已经记过
                return True
            st.seen[k] = sig
            return True
        st.tapped = [*st.tapped, k][-PENDING_TAP_MAX:]
        return True

    def tapped_in(self, screen_id: Any, labels: Iterable[Any], *, epoch: str = "", scope: str = "") -> bool:  # default-ok: 不传 epoch = 不认任何一次 run 的流水（判不出来就是没有，宁严不宽）；不传 scope = 这个会话那一份
        """**这一次 run**（epoch = run_id）真的点过这一屏的这些控件里的哪一个没有。

        `_did_work` 要的就是这个：会话级的 visited 说的是「历史上点过」，回答不了「这一次 run 动手了没有」。
        epoch 空 / 没传 = 一律 False（判不出就当没动过手：宁可继续催它去点，也不许把没试过的入口列成「别再点」）。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        ep = str(epoch or "")
        if not ep or not st.taps:
            return False
        want = {(sid, str(lab or "").strip(), ep) for lab in labels if str(lab or "").strip()}
        return any(ev in want for ev in st.taps)

    def visited(self, screen_id: Any, label: Any, *, scope: str = "") -> bool:  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
        """这个控件在这一屏（内容没变）上点过没有。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        k = (sid, str(label or "").strip())
        return k in st.seen and st.seen[k] == st.sig_of(sid)

    def denied(self, screen_id: Any, label: Any, *, scope: str = "") -> bool:  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
        st = self._scope(scope)
        return (str(screen_id or "").strip() or "unknown_screen", str(label or "").strip()) in st.denied

    # ---------- 交回计数（has_unvisited_detail 的消费方） ----------
    def incomplete(self, screen_id: Any, must_visit: Any = (), *, epoch: str = "", scope: str = "") -> tuple[int, str | None]:  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
        """收尾时这一屏还有没展开的入口：给这一次交回计数，同一屏同一批 must_visit 第 INCOMPLETE_LIMIT 次起给 stuck_hint。

        计数和熔断的 stale / denied 放同一份 scope 里（**不新造一份状态**）：换屏、换一批入口就从 1 重新数，
        所以「第 3 次」的语义是「同一屏同一批入口被原样交回了 3 次」，不是「这个会话里累计出现过 3 次」。
        epoch 传 run_id：同一次 run 被反复 status 看（模型轮询、交回后又查一眼）不重复计数——
        否则一件任务多看两遍就把阈值吃掉，stuck_hint 会在只交回一次时冒出来（和 observe 的缓存同一条口径）。"""
        st = self._scope(scope)
        sid = str(screen_id or "").strip() or "unknown_screen"
        key = (sid, tuple(str(x) for x in (must_visit or ())))
        prev = st.incomplete
        if prev is not None and prev[0] == key and prev[2] == str(epoch or ""):
            n = prev[1]  # 同一次 run 的重复一看：不重复计数
        else:
            n = (prev[1] if prev is not None and prev[0] == key else 0) + 1
            st.incomplete = (key, n, str(epoch or ""))
        return n, (STUCK_HINT.format(n=n) if n >= INCOMPLETE_LIMIT else None)

    @property
    def warning(self) -> str | None:
        return next((s.warning for s in self._scopes.values() if s.warning), None)

    def signature_of(self, screen_id: Any, *, scope: str = "") -> str:  # default-ok: 不传 scope = 这个会话那一份（漏传只会更严，不另起更松的子作用域）
        """这一屏（这个会话里最后观察到的那份）的签名，序列化成字符串；没观察过是空串。

        只给「上一次在同一个屏上回了 infeasible」这条派单去重当键的一维（phone_use._ended_dup）：
        屏 id 一样、这一屏的内容（角色 + 控件表）也没变，再派一次同一个目标就是原地重来。
        只读：不建状态、不记一屏，看没看过都不改变导航历史。"""
        st = self._scopes.get(self._scope_key(scope))
        if st is None:
            return ""
        sig = st.sig_of(str(screen_id or "").strip() or "unknown_screen")
        return "" if sig is None else repr(sig)

    @property
    def last_screen(self) -> str:
        """整个会话最后看一眼的那一屏（按观察时刻，跨 scope / 跨 run）。没观察过是空串。
        只给重复查询抑制当键的一维用（query_cache）：查询本身不挪页面，页面换了 = 这不是同一次查。"""
        frames = [f for s in self._scopes.values() for f in s.frames]
        return max(frames, key=lambda f: f.at).screen_id if frames else ""

    # ---------- 内部 ----------
    def _scope(self, scope: str) -> _Scope:
        """取这个会话里的一段导航历史：空 / 不传 / run_id 形态的键都归到**这一整个会话**（跨 run 累积），
        传别的字符串才另起一份子作用域（例如只想按一件任务看的场合）。"""
        key = self._scope_key(scope)
        st = self._scopes.get(key)
        if st is None:
            st = self._scopes[key] = _Scope()
        return st

    def _scope_key(self, scope: str) -> str:
        """作用域键：会话标识（默认），**不是 run_id**。

        `Run.run_id`（`new_id("prun")` → `prun_<12 hex>`）每调一次 `phone.use` 就换一个新的，
        拿它当作用域等于每次从零开始，熔断永远攒不到 STALE_LIMIT —— 就是 CORE-EVIDENCE-A2-NAV §3-T3 那个 bug。
        所以 run_id 形态的键一律归到会话级：漏传 / 传错方向都是「更严」（同一会话接着数），不会退回「每步清零」。"""
        key = str(scope or "").strip()
        if not key or key.startswith(_RUN_ID_PREFIX):
            return self.session_id or SESSION_SCOPE
        return key

    def _breadcrumb(self, st: _Scope) -> list[str]:
        out: list[str] = []
        for f in st.frames:
            if not out or out[-1] != f.screen_id:
                out.append(f.screen_id)
        return out[-BREADCRUMB_MAX:]

    @staticmethod
    def _hit(act: str, rows: list[Control]) -> str | None:
        """这一步的描述里出现了这一屏的哪个控件名（最长匹配）：把它记成被重复点的那一个。只认这一屏自己的控件，不认关键词表。"""
        return hit_label(act, [c.label for c in rows if c.label])

    @staticmethod
    def _settle_taps(st: _Scope, frame: Frame) -> None:
        """把「真点过、但当时这一屏还没有签名」的那几条按**现在这一屏**的签名入账。

        为什么要等：一次 `phone.use` run 期间 Core 不 observe（观察发生在下一次返回体 `_view_body`），
        放行点按的那一刻这一屏多半还没有签名；直接记会记成空签名、visited 永远对不上。

        两道守卫（对应 P0-4 最容易改坏的两条）：
          * **点空不记**：label 不在这一屏的控件表里就不入账（手机在空白处 / 别的控件上点的那一下，
            不冒充这一屏的入口；否则「点空但没换屏」的入口会被当成点过、永久从 must_visit 里消失）；
          * **签名失效保护照旧**：入账之后，这一屏的内容一变（列表刷新 / 新结果）签名就不同，
            `visited` 自动回到 False，这个入口重新变成「还能点」——不会永久剔除。
        别的屏的待入账条目留在队列里，等那一屏被观察时再算。"""
        if not st.tapped:
            return
        labels = {c.label for c in frame.controls}
        left: list[tuple[str, str]] = []
        for k in st.tapped:
            if k[0] == frame.screen_id and k[1] in labels:
                st.seen[k] = frame.signature
            else:
                left.append(k)
        st.tapped = left[-PENDING_TAP_MAX:]

    @staticmethod
    def _summary(frame: Frame, rows: list[Control]) -> str:
        if not rows:
            return f"{frame.screen_id}：这一屏没有报上来能点的控件（空不代表没有下一步，要看详情得让操作器点进去）"
        stat = {"navigate": 0, "commit": 0, "read": 0, "scroll": 0}
        for c in rows:
            stat[c.kind] = stat.get(c.kind, 0) + 1
        left = sum(1 for c in rows if not c.visited and not c.blocked)
        role = frame.page_role or "页面类型未报"
        return (f"{frame.screen_id}（{role}）：可点 {len(rows)} 个，跳转 {stat[NAVIGATE]} 个、提交/发送 {stat[COMMIT]} 个、"
                f"仅展开文本 {stat[READ]} 个、滚动看更多 {stat[SCROLL]} 个；其中还没点过的 {left} 个")


_STATES: dict[str, SessionNav] = {}

_TARGETS: dict[str, tuple[str, ...]] = {}
"""这一例的**目标屏集合**（`target_screens`）：哪几屏是判分事实的承载屏（CORE-NAV-SHALLOW-8L）。

为什么要有它：`must_visit[].next` 是**多值**——点错分支也算「点开了一个」，所以任何「目标屏未到」的判定
在只有 must_visit 的情况下都会把「点错分支」误判成「没点」。用例侧本来就知道目标屏是哪几张
（`required_evidence_screens` / `entry_screen` 的承载屏），由评测侧随 run 参数注进来（`PAM_TEST_MODE=1`
才认，见 phone_use.set_targets_of_report），Familiar 只消费、不推断。

存的是**会话级**（和导航历史同一层，理由一样）：`phone.use` 每调一次一个新 run，按 run 存等于每一步从零开始；
换会话 / 换用例由 `reset()` 一起清（`clear_world` 钩子）。空元组 = 这一例没有目标屏（不注入 / 注入空）——
与现在逐字一致的那条路。"""


# ---------- 落盘：这个会话最后停在哪一屏（Core 重启后仍认得） ----------
# 为什么这一层要落盘：导航历史（_STATES）是纯内存的，Core 一重启就没了；而「上一次派单收成 infeasible、这一屏一个字没变
# 就别再派」这条去重（query_cache 的已收尾记录 / phone_use._ended_dup）比的正是屏号 + 屏签名。重启后导航状态是空串，
# 于是同一个 goal 会被重新派一轮（真机上 Core 重启很常见，9M 只把这条闸做在了内存里）。
# 这里只存**一屏的一行**：这个会话最后观察到的那一屏的哈希，不存帧、不存控件、不改 observe 的任何判定。
SCREEN_TABLE = "phone_nav_screen"
"""这个会话最后观察到的一屏（每个会话一行，后写的覆盖前面的）。"""

SCREEN_DDL = (f"CREATE TABLE IF NOT EXISTS {SCREEN_TABLE} ("
              "session_id TEXT PRIMARY KEY, screen_h TEXT NOT NULL, sig_h TEXT NOT NULL, at REAL NOT NULL)",)
"""建表走 DB.ensure（db.py 的口径：属主模块带着自己的建表语句调它），新表不升库版本——旧 Familiar 打开这份库只是不认它。"""

STORE_ERRORS = (sqlite3.Error, OSError, AttributeError, TypeError, KeyError, ValueError)
"""落盘出错的全部形状。这里一律当「没有库」：去重是省一趟派单，坏了一下最多多派一次，不该把手机工具带崩。"""

_BOUND: Any = None
"""bind_store() 显式指定的库（测试、将来的显式装配）；None = 自动发现（见 store()）。"""

_ENSURED: "weakref.WeakSet[Any]" = weakref.WeakSet()
"""已经给哪几个 DB 建过表：每个库一份，按对象记（App 换一个库 / 测试换一个 tmp 库都要重新建）。"""


def bind_store(db: Any) -> None:
    """显式指定落盘用哪个库（传 None = 回到自动发现）。

    生产路径不用调它：本模块与 query_cache 的调用方（phone_use）只给 session_id，拿不到 app；
    phone_use 把 app 挂在自己的模块级 `_APP` 上（boot / _use_action 两处赋值），store() 就按那条线去找——
    不为一个去重去猜数据目录、自己开第二份写连接（store.db 只有 DB 那一个写连接，见 store/db.py 的口径）。"""
    global _BOUND
    _BOUND = db


def store() -> Any:
    """这个进程落盘用的 store.db；拿不到就是 None（所有调用方都按「没有库」处理，只影响重启后的那一条去重）。"""
    db = _BOUND
    if db is None:
        mod = sys.modules.get("pam.phone.phone_use")
        app = getattr(mod, "_APP", None) if mod is not None else None
        db = getattr(app, "db", None) if app is not None else None
    if db is None or getattr(db, "_closed", False):
        return None
    if db not in _ENSURED:
        try:
            db.ensure(SCREEN_DDL)
        except STORE_ERRORS:
            log.warning("手机导航落盘建表失败：这一份库不记最后一屏", exc_info=True)
            return None
        _ENSURED.add(db)
    return db


def digest(v: Any) -> str:
    """落盘前的摘要：屏号 / 屏签名只以 sha1 落盘。

    屏签名里带着这一屏的**控件名**（`(屏, 角色, ((label, kind), …))`），控件名就是屏幕上的原文——
    联系人名、聊天预览、商品标题都可能是它。库里只留哈希：判「同不同」够用，原文一个字都不进库。"""
    return hashlib.sha1(str(v or "").encode("utf-8")).hexdigest()


def _save_screen(session_id: str, screen_id: str, signature: str) -> None:
    """记下这个会话最后观察到的这一屏（屏号 / 签名都只存哈希）。"""
    db = store()
    if db is None or not session_id:
        return
    try:
        with db.write() as c:
            c.execute(f"INSERT INTO {SCREEN_TABLE}(session_id,screen_h,sig_h,at) VALUES(?,?,?,?) "
                      "ON CONFLICT(session_id) DO UPDATE SET screen_h=excluded.screen_h, sig_h=excluded.sig_h, at=excluded.at",
                      (str(session_id), digest(screen_id), digest(signature), time.time()))
    except STORE_ERRORS:
        log.warning("手机导航最后一屏落盘失败（不影响这一轮导航）", exc_info=True)


def base_of(session_id: str) -> tuple[str, str] | None:  # default-ok: 不传会话 = 没有会话就没有「上一次停在哪一屏」，不是漏填
    """上一个进程落盘的「这个会话最后看到的那一屏」：（屏号哈希, 屏签名哈希）；没记过 / 读不到就是 None。

    只给「已收尾（infeasible）的那一件要不要重派」这条去重当**兜底**用（query_cache.ended）：Core 重启后导航状态是空的，
    这一眼还没有屏事实，就只能拿上一次落盘的这一条来比。判不出来就回 None，调用方按「不拦」处理（宁多派一次）。"""
    db = store()
    if db is None or not session_id:
        return None
    try:
        row = db.one(f"SELECT screen_h, sig_h FROM {SCREEN_TABLE} WHERE session_id=?", (str(session_id),))
    except STORE_ERRORS:
        return None
    return (str(row["screen_h"]), str(row["sig_h"])) if row else None


def _forget_screen(session_id: str | None) -> None:  # default-ok: 不传 = 全部清（和 reset() 同一个口径）
    """清掉落盘的最后一屏（reset 时跟着导航状态一起清）。"""
    db = store()
    if db is None:
        return
    try:
        with db.write() as c:
            if session_id is None:
                c.execute(f"DELETE FROM {SCREEN_TABLE}")
            else:
                c.execute(f"DELETE FROM {SCREEN_TABLE} WHERE session_id=?", (str(session_id),))
    except STORE_ERRORS:
        log.warning("手机导航最后一屏清理失败（不影响导航）", exc_info=True)


def for_session(session_id: str) -> SessionNav:
    """这个对话（session = 跨 run 稳定的那个 id）的导航状态（没有就建一个）。
    用 session 而不是 run：`phone.use` 每调一次一个新 run，按 run 记等于每步从零开始，熔断攒不到阈值。"""
    key = str(session_id or "")
    nav = _STATES.get(key)
    if nav is None:
        nav = _STATES[key] = SessionNav(key)
    return nav


def observe(session_id: str, screen_id: Any, **kw) -> Nav:
    return for_session(session_id).observe(screen_id, **kw)


def tap(session_id: str, screen_id: Any, label: Any, **kw) -> tuple[bool, str | None]:
    return for_session(session_id).tap(screen_id, label, **kw)


def tap_seen(session_id: str, screen_id: Any, label: Any, **kw) -> bool:
    """手机真的点了这一屏的这个控件（Core 侧放行后调）：只记「点过」，幂等，不碰熔断那一维。
    调用点只有一处：`phone_use._note_tap`（phone.task.approve 放行之后，手机这才去执行）。"""
    return for_session(session_id).tap_seen(screen_id, label, **kw)


def tapped_in(session_id: str, screen_id: Any, labels: Iterable[Any], **kw) -> bool:
    """这一次 run（epoch=run_id）真的点过这一屏的这些控件里的哪一个没有（`_did_work` 的唯一状态证据）。"""
    return for_session(session_id).tapped_in(screen_id, labels, **kw)


def visited(session_id: str, screen_id: Any, label: Any, **kw) -> bool:
    """这个控件在这一屏（内容没变）上点过没有（跨 run、按会话记）。"""
    return for_session(session_id).visited(screen_id, label, **kw)


def incomplete(session_id: str, screen_id: Any, must_visit: Any = (), **kw) -> tuple[int, str | None]:
    """这一次交回是第几次「同一屏同一批入口还没展开」（第 3 次起给 stuck_hint）。"""
    return for_session(session_id).incomplete(screen_id, must_visit, **kw)


def reset(session_id: str | None = None) -> None:  # default-ok: 不传 = 全部清（conftest / clear_world 就这么调），不是漏填会话
    """清掉（clear_world / 删会话时）：换一例、换个会话后不能带着上一例的「点过」「卡住」「目标屏」。
    不传参数 = 全部清（评测每例开头 `test.reset_case` 的钩子就是这么调的）；给 id 只清这一个会话。
    落盘的「最后看到的那一屏」跟着一起清（它是导航状态的一部分，换一例 / 删会话不该认得上一例的屏）；
    Core 重启**不走这里**，所以重启后那条去重仍然认得上一次停在哪一屏。"""
    if session_id is None:
        _STATES.clear()
        _TARGETS.clear()
    else:
        _STATES.pop(str(session_id), None)
        _TARGETS.pop(str(session_id), None)
    _forget_screen(session_id)


def set_targets(session_id: str, screens: Any = None) -> tuple[str, ...]:
    """记下这一例的目标屏集合（哪几屏承载判分事实）。返回这一次真正生效的那一份。

    口径（最小接口，只给评测侧的注入器用）：
      * `screens` 不是可迭代的非字符串 → 不动，返回现有的那份（不因为一次报错把上一份清掉）；
      * 空列表 / 全是空串 → **也不动**（「这一例没有目标屏」= 评测侧压根不传这个键，不靠传空来清）；
        要清只有 `reset()` 一条路（换用例时由 clear_world 钩子调）；
      * 去重保序、每项 strip（`screen_id` 是手机上报的那一串原文）。
    不在这里判 PAM_TEST_MODE：那道闸在 phone_use.set_targets_of_report（判断只写在一处）。"""
    key = str(session_id or "")
    if isinstance(screens, str) or screens is None:
        return _TARGETS.get(key, ())
    try:
        items = [str(x).strip() for x in screens]
    except TypeError:
        return _TARGETS.get(key, ())
    got = tuple(x for i, x in enumerate(items) if x and x not in items[:i])
    if got:
        _TARGETS[key] = got
    return _TARGETS.get(key, ())


def targets(session_id: str) -> tuple[str, ...]:
    """这一例的目标屏集合（没注入 / 已 reset 就是空元组：空 = 走老路，一个字都不改）。"""
    return _TARGETS.get(str(session_id or ""), ())


def current_screen(session_id: str) -> str:
    """这个会话最后观察到的那一屏（没观察过 / 没这个会话就是空串）。
    只读，不建状态：重复查询抑制（query_cache）把屏幕当键的一维，查一次不该顺手给会话开一份导航历史。"""
    nav = _STATES.get(str(session_id or ""))
    return nav.last_screen if nav is not None else ""


def signature(session_id: str, screen_id: Any = "") -> str:  # default-ok: 不传屏号 = 拿这个会话最后那一屏的签名，不是按某个默认屏判
    """这一屏在这个会话里的签名（屏 id + 页面角色 + 控件表，序列化成字符串）；没观察过是空串。
    「上一次在同一个屏上回了 infeasible」这条派单去重比的就是它：签名没变 = 这一屏一个字都没动，重派等于原地重来。"""
    nav = _STATES.get(str(session_id or ""))
    if nav is None:
        return ""
    return nav.signature_of(screen_id or nav.last_screen)
