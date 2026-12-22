# soul 状态引擎（B:soul-engine；规格 pam-muse-ref/specs/agent-soul-engine.md，契约 proto/CONTRACT.md「soul.state」，说明 docs/design/soul.md）：
# 每个会话一个状态槽，把轮次生命周期（listening/thinking/working/idle）、回复末尾的情绪标签 [[soul:x]]、模型工具 avatar.set_state、
# 表情回应和困倦检查合成一个状态，发 soul.state 事件；不额外调模型。参数全部现取 pam.design.policy("soul")（policies/soul.toml）。
# 用法：app.soul = Soul(app)（自动观察事件总线）；网关每 0.2 s 调 soul.tick()；soul.snapshot() 给 hello_ok / soul.get；extract_tag / SoulTagFilter 给 agent。
# Portions adapted from OpenClaw src/channels/status-reactions.ts (MIT, Copyright (c) 2026 OpenClaw Foundation)：阶段划分、防抖 700 ms、
# 出错停留 2500 ms、工具名到 emoji 的对照思路。标签“流式剥掉、归一化、未知丢弃、强度钳位”的做法参考 Amica（MIT）和 AIRI（MIT），代码自写。
from __future__ import annotations

import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable

from ..base.tool_api import QUIET_TOOLS
from ..base import design, jsonx, locale as i18n
from ..store.events import APPROVAL_DECIDED, APPROVAL_REQUESTED, BOT_MESSAGE, DELTA_MESSAGE_START, DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED, DELTA_TURN_DONE, GOAL_UPDATED, MESSAGE_REACTION, SOUL_STATE
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger("pam.soul")
MAIN = "main"
SYSTEM_MOODS = ("idle", "listening", "thinking", "working", "sleepy")  # 只有引擎能设
BUSY = ("listening", "thinking", "working")
AFFECT = ["happy", "excited", "surprised", "concerned", "sad", "proud", "playful"]
ACTIONS = ["nod", "wave", "bounce", "tilt", "look_away", "sparkle", "type", "sleep"]
TICK_S = 0.2  # 网关驱动 tick 的间隔（机制常量，不是设计参数）

# ---------- 标签 ----------
TAG = "[[soul:"
# 宽松写法：[[ soul : x ]]、[[Soul:x]]、全角冒号 [[soul：x]]；流式过滤和落库前的 extract_tag 用同一套规则（G1：端上和记录里都不漏标签）。
# 写坏的也认：只出现 [[soul: 开头就算标签，吞到第一个 ]]（或单个 ]）、换行或文本末尾为止；内容超过 40 字的照样删，情绪当没写。
_HEAD = r"\[\[[ \t]{0,4}soul[ \t]{0,4}[:：]"
_TAG_RE = re.compile(_HEAD + r"([^\]\n]*)(?:\]\]?|(?=\n)|$)", re.I)
_TAG_HEAD = re.compile(_HEAD, re.I)  # 已经确定是 soul 标签的开头
_TAG_PART = re.compile(r"\[\[[ \t]{0,4}(s(o(u(l[ \t]{0,4})?)?)?)?$", re.I)  # 还可能长成 soul 标签开头的残片
_NAME_MAX = 40


def _pol() -> design.Policy:
    return design.policy("soul")


def allowed_moods() -> list[str]:
    v = _pol().get("affect.allowed", list(AFFECT))
    return [str(x).strip().lower() for x in v if str(x).strip()]


def tool_moods() -> list[str]:
    """avatar.set_state 能设的情绪：tool.allowed_moods ∩ affect.allowed（两处任一被覆盖都跟着变；工具 schema 和校验共用）。"""
    aff = set(allowed_moods())
    v = _pol().get("tool.allowed_moods", list(AFFECT))
    return [m for m in (str(x).strip().lower() for x in v) if m in aff and m in AFFECT]


def tool_max() -> int:
    return max(0, int(_pol().get("tool.max_per_turn", 1)))


def extract_tag(text: str) -> tuple[str, str | None]:
    """去掉正文里所有 [[soul:…]]，返回 (干净正文, 最后一个标签的情绪)。名字 trim + 小写；不在 affect.allowed 里的当没写（标签照样删）。"""
    if not text or "[[" not in text:
        return text, None
    found = _TAG_RE.findall(text)
    if not found:
        return text, None
    clean = _TAG_RE.sub("", text)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    name = found[-1].strip().lower()
    if len(name) > _NAME_MAX:
        return clean, None
    name = str((_pol().get("affect.aliases", {}) or {}).get(name, name))  # 别名：curious → surprised、中文情绪名 → 英文
    return clean, (name if name in allowed_moods() or name == "idle" else None)  # idle = 明确没情绪


class SoulTagFilter:
    """流式剥标签：遇到可能是 [[soul: 开头的片段先扣住；确认不是就原样放行（[[widget: 只多等几个字符）；
    确认是就吞到 ]]（写坏成单个 ] 也算结束）或换行为止，规则和 _TAG_RE 一样。"""

    def __init__(self) -> None:
        self.buf = ""

    def feed(self, t: str) -> str:
        s, out = self.buf + t, []
        self.buf = ""
        while s:
            i = s.find("[")
            if i < 0:
                out.append(s)
                break
            out.append(s[:i])
            s = s[i:]
            if len(s) < 2:
                self.buf = s  # 只有一个 "["，等下一块
                break
            if not s.startswith("[["):
                out.append(s[0])
                s = s[1:]
                continue
            m = _TAG_HEAD.match(s)
            if not m:
                if _TAG_PART.match(s):
                    self.buf = s  # 还可能是 [[soul: 的开头
                    break
                out.append(s[:2])
                s = s[2:]
                continue
            j = m.end()
            ends = [k for k in (s.find("]", j), s.find("\n", j)) if k >= 0]
            if not ends:
                self.buf = s  # 标签还没写完
                break
            k = min(ends)
            if s[k] == "\n":
                s = s[k:]  # 没闭合就换行：吞到行尾，换行保留
                continue
            if k + 1 == len(s):
                self.buf = s  # 停在一个 "]"：等下一块看是不是 "]]"
                break
            s = s[k + 2:] if s[k + 1] == "]" else s[k + 1:]
        return "".join(out)

    def flush(self) -> str:
        """流结束：已经是 [[soul: 开头的残片丢掉（和 extract_tag 吞到末尾一致），其余原样放行。"""
        s, self.buf = self.buf, ""
        return "" if _TAG_HEAD.match(s) else s


# ---------- 表情归一 ----------
_EMOJI_MODS = re.compile("[︎️\U0001F3FB-\U0001F3FF]")


def norm_emoji(e: str) -> str:
    """去掉 U+FE0F/FE0E 变体符和肤色修饰符（react-core 存储时最好也这样归一）。"""
    return _EMOJI_MODS.sub("", e or "").strip()


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


@dataclass
class Slot:
    sid: str
    life: str = "idle"  # 生命周期底色：idle / listening / thinking / working / sleepy
    life_emoji: str = ""
    life_action: str = ""  # 底色切换那一下要播的动作（审批 tilt、working type、sleep）
    life_source: str = "lifecycle"
    life_reason: str = ""
    driving: bool = False  # 当前回合是可见回合（lifecycle.visible_origins）
    tools: dict = field(default_factory=dict)  # 进行中的工具 tool_call_id -> name
    waiting: bool = False
    overlay: dict | None = None  # 情绪叠加：mood/emoji/action/intensity/ttl_ms/next/source/reason/until/hold_until/sent
    view: dict | None = None  # 客户端此刻看到的整体状态（最后一条非纯动作的 soul.state + 收到时间 at）
    pending_due: float | None = None  # 防抖 / 顺延 / 限流后要再看一次的时间
    last_action_at: float = -1e18
    pending_act: dict | None = None  # 间隔内合并、等发的请求（取 intensity 最高的）
    queued: dict | None = None  # 醒来后要发的情绪
    seen_mood: dict = field(default_factory=dict)  # mood -> 上次显示时间（affect.repeat_cooldown_ms）
    rot: dict = field(default_factory=dict)  # mood -> 动作轮换下标
    sent: deque = field(default_factory=deque)  # 最近 60 s 发出的时间（pacing.max_events_per_min）
    typing_at: float | None = None
    typing_stop_at: float | None = None
    turn_mood: str | None = None
    react_mood: str | None = None  # 回合中模型自己点的表情映射出的情绪：回合中只播动作，回合结束没标签时用它（S21）
    tool_calls: int = 0  # 本轮 avatar.set_state 次数
    origin: str = ""  # 本轮回合来源


class Soul:
    """每会话一个槽的状态引擎。clock：单调时钟（秒），wall：墙上时间（秒），测试里可注入。"""

    def __init__(self, app: "App", db: "DB", bus: "EventBus", clock: Callable[[], float] | None = None, wall: Callable[[], float] | None = None):
        self.app = app
        self.db = db
        self.bus = bus
        self.clock = clock or time.monotonic
        self.wall = wall or time.time
        self.slots: dict[str, Slot] = {}
        self.approvals: dict[str, tuple[str, str]] = {}  # approval_id -> (session_id, tool)
        self.last_activity = self.clock()
        self._rest_checked = -1e18
        self._own: set[int] = set()  # 本进程 emit 过的主聊天回合事件 seq（困倦检查据此认出别的进程跑的回合）
        self._foreign_seq = bus.last_seq()
        bus.observe(self.on_event)

    # ---------- 基础 ----------
    def slot(self, sid: str) -> Slot:
        s = self.slots.get(sid)
        if s is None:
            s = self.slots[sid] = Slot(sid)
        return s

    def _ms(self, key: str, default: int) -> float:
        return float(_pol().get(key, default)) / 1000

    def _view_now(self, s: Slot) -> tuple[str, str, float]:
        """客户端此刻显示的 (mood, emoji, 剩余 ttl 秒)：ttl 到了就是 next。"""
        v = s.view
        if not v:
            return "idle", "", 0.0
        if v["ttl_ms"] > 0:
            left = v["at"] + v["ttl_ms"] / 1000 - self.clock()
            if left <= 0:
                return v.get("next") or "idle", "", 0.0
            return v["mood"], v.get("emoji") or "", left
        return v["mood"], v.get("emoji") or "", 0.0

    def _room(self, s: Slot) -> float | None:
        """每会话每分钟最多 pacing.max_events_per_min 条；满了返回什么时候再发。"""
        t = self.clock()
        while s.sent and t - s.sent[0] >= 60:
            s.sent.popleft()
        cap = int(_pol().get("pacing.max_events_per_min", 30))
        return s.sent[0] + 60 if cap > 0 and len(s.sent) >= cap else None

    def _due(self, s: Slot, at: float) -> None:
        s.pending_due = at if s.pending_due is None else min(s.pending_due, at)

    def _emit(self, s: Slot, payload: dict, action_only: bool = False) -> dict:
        s.sent.append(self.clock())
        if not action_only:
            s.view = {**payload, "at": self.clock()}
        if payload.get("action") and payload["source"] not in ("lifecycle", "rest"):  # 间隔只管情绪 / 表情类动作，生命周期动作不占
            s.last_action_at = self.clock()
        return self.bus.emit(SOUL_STATE, payload)

    def _payload(self, s: Slot, mood: str, *, action: str = "", emoji: str = "", intensity: float, ttl_ms: int = 0, next_: str = "idle",
                 source: str, reason: str = "") -> dict:
        p: dict[str, Any] = {"session_id": s.sid, "mood": mood, "intensity": round(intensity, 3), "ttl_ms": int(max(0, ttl_ms)), "next": next_ or "idle",
                             "source": source}
        if action:
            p["action"] = action
        if emoji:
            p["emoji"] = emoji
        if reason:
            p["reason"] = reason[:200]
        return p

    def _rotate(self, s: Slot, mood: str) -> str:
        acts = [a for a in _pol().get(f"affect.mood.{mood}.actions", []) or [] if isinstance(a, str)]
        if not acts:
            return ""
        i = s.rot.get(mood, 0)
        s.rot[mood] = i + 1
        return acts[i % len(acts)]

    def _intensity(self, v: float | None, mood: str) -> float:
        p = _pol()
        if v is None:
            v = float(p.get(f"affect.mood.{mood}.intensity", 0.6))
        hi = float(p.get("intensity.max", 0.85))
        return _clamp(float(v), min(float(p.get("intensity.min", 0.2)), hi), hi)

    def working_style(self, tool: str) -> tuple[str, str]:
        """工具名前缀 → (emoji, action)，最长前缀优先，查不到用 working.default。"""
        p = _pol()
        table = p.get("working.by_prefix", {}) or {}
        best = max((k for k in table if isinstance(k, str) and tool.startswith(k)), key=len, default=None)
        row = table.get(best) if best else p.get("working.default", {"emoji": "🛠️", "action": ""})
        row = row if isinstance(row, dict) else {}
        return str(row.get("emoji") or ""), str(row.get("action") or "")

    def _set_life(self, s: Slot, mood: str, *, emoji: str = "", action: str = "", source: str = "lifecycle", reason: str = "") -> None:
        s.life, s.life_emoji, s.life_action, s.life_source, s.life_reason = mood, emoji, action, source, reason

    # ---------- 仲裁 ----------
    def _reconcile(self, s: Slot, *, debounce: bool = False) -> None:
        """让客户端看到的状态追上应有的状态：未发出的情绪先发；情绪还在最短显示期内就顺延；底色变了才发（防抖、限流、醒来）。"""
        t = self.clock()
        ov = s.overlay
        if ov and t >= ov["until"]:
            s.overlay = ov = None
        if ov is None and s.queued is not None:
            q, s.queued = s.queued, None
            if s.life not in BUSY:  # 醒来期间已经开始忙：排着的情绪作废，忙优先
                self._show(s, q)
                return
        if ov and ov.get("next") != s.life and s.life not in BUSY:
            ov["next"] = s.life  # 忙完了：情绪照常停满 ttl，回落目标改成新底色（§5.6 情绪叠加 > idle / 困倦）
            if ov.get("sent"):
                self._resend_next(s, ov)
                return
        if ov and not ov.get("sent"):
            wait = self._room(s)
            if wait is not None:
                self._due(s, wait)
                return
            ov["sent"] = True
            left_ms = round((ov["until"] - t) * 1000)
            self._emit(s, self._payload(s, ov["mood"], action=ov.get("action", ""), emoji=ov.get("emoji", ""), intensity=ov["intensity"],
                                        ttl_ms=left_ms, next_=ov.get("next") or "idle", source=ov["source"], reason=ov.get("reason", "")))
            if ov.get("next") != s.life:  # 底色已经和情绪回落的目标不同：最短显示期过后再看
                self._due(s, ov["hold_until"])
            return
        if ov:
            if ov.get("next") == s.life:
                s.pending_due, s.life_action = None, ""
                return  # 到期后客户端自己回落到同一个底色
            if t < ov["hold_until"]:
                self._due(s, ov["hold_until"])
                return
            s.overlay = ov = None
        cur, cur_emoji, _ = self._view_now(s)
        if cur == s.life and (cur_emoji == s.life_emoji or s.life != "working"):
            s.pending_due, s.life_action = None, ""
            return
        if cur == "sleepy" and s.life != "sleepy":  # 醒来：先 surprised + wave 停一会儿，next = 目标底色
            self._wake(s)
            return
        if debounce:
            self._due(s, t + self._ms("lifecycle.debounce_ms", 700))
            return
        wait = self._room(s)
        if wait is not None:
            self._due(s, wait)
            return
        s.pending_due = None
        act, s.life_action = s.life_action, ""
        self._emit(s, self._payload(s, s.life, action=act, emoji=s.life_emoji, intensity=float(_pol().get("intensity.lifecycle", 0.5)),
                                    source=s.life_source, reason=s.life_reason))

    def _resend_next(self, s: Slot, ov: dict) -> None:
        """叠加已发出、回落目标变了：同一情绪带剩余 ttl 和新 next 再发一次（不带动作，客户端不重播）。限流时到点再看。"""
        wait = self._room(s)
        if wait is not None:
            self._due(s, wait)
            return
        left_ms = round((ov["until"] - self.clock()) * 1000)
        if left_ms <= 0:
            return
        s.pending_due, s.life_action = None, ""
        self._emit(s, self._payload(s, ov["mood"], emoji=ov.get("emoji", ""), intensity=ov["intensity"], ttl_ms=left_ms, next_=ov["next"],
                                    source=ov["source"], reason=ov.get("reason", "")))

    def _wake(self, s: Slot) -> None:
        p = _pol()
        t = self.clock()
        mood = str(p.get("rest.wake_mood", "surprised"))
        ms = int(p.get("rest.wake_ms", 1600))
        s.overlay = {"mood": mood, "action": str(p.get("rest.wake_action", "wave")), "emoji": "", "intensity": self._intensity(None, mood),
                     "next": s.life, "source": "rest", "reason": "wake", "until": t + ms / 1000, "hold_until": t + ms / 1000, "sent": False}
        self._reconcile(s)

    def _sleeping(self, s: Slot) -> bool:
        return s.life == "sleepy" or (s.life == "idle" and not s.overlay and self._view_now(s)[0] == "sleepy")

    def _show(self, s: Slot, req: dict) -> None:
        """发一个情绪叠加。req：mood/action/emoji/intensity/ttl_ms/hold_ms/source/reason。困倦时先醒。"""
        t = self.clock()
        if self._sleeping(s):
            self._set_life(s, "idle")
            s.queued = req
            self._wake(s)  # 醒来结束后 tick 发 queued
            return
        ttl = max(0.0, req["ttl_ms"] / 1000)
        hold = max(self._ms("affect.min_show_ms", 1500), req.get("hold_ms", 0) / 1000)
        if ttl <= 0:
            ttl = hold
        s.overlay = {"mood": req["mood"], "action": req.get("action", ""), "emoji": req.get("emoji", ""), "intensity": req["intensity"],
                     "next": s.life, "source": req["source"], "reason": req.get("reason", ""), "until": t + ttl,
                     "hold_until": t + min(ttl, hold), "sent": False}
        s.seen_mood[req["mood"]] = t
        self._reconcile(s)

    def _action_only(self, s: Slot, req: dict) -> None:
        """只播动作：mood、剩余 ttl、next 沿用客户端当前看到的（回复中被点表情）。"""
        if not req.get("action") and not req.get("emoji"):
            return
        if self._room(s) is not None:
            return  # 超频：动作直接丢（不影响状态）
        mood, emoji, left = self._view_now(s)
        v = s.view or {}
        self._emit(s, self._payload(s, mood, action=req.get("action", ""), emoji=req.get("emoji") or emoji, intensity=req["intensity"],
                                    ttl_ms=int(left * 1000), next_=(v.get("next") if left > 0 else "idle") or "idle", source=req["source"],
                                    reason=req.get("reason", "")), action_only=True)

    def _request(self, s: Slot, req: dict) -> None:
        """动作类请求的统一入口：pacing.min_action_gap_ms 内连续来的合并成一次（取 intensity 最高的），间隔到了再发。"""
        t = self.clock()
        gap = self._ms("pacing.min_action_gap_ms", 1200)
        if t - s.last_action_at < gap or s.pending_act is not None:
            if s.pending_act is None or req["intensity"] >= s.pending_act["intensity"]:
                s.pending_act = req
            return
        self._apply(s, req)

    def _apply(self, s: Slot, req: dict) -> None:
        # “会话正在回复”只看可见回合（S21 / §5.4）；用户在输入框里（listening 但不在回合中）点表情照常换情绪（C1）。审批等待的 listening 在回合中，算忙。
        busy = s.driving and s.life in BUSY
        # 回复中被点表情（不管谁点的）只播动作（S21）；后台消息进来时正显示着情绪（比如主动推送的回复情绪），只挥手不盖掉
        showing = s.overlay is not None or self._view_now(s)[0] not in SYSTEM_MOODS
        if not req.get("mood") or (busy and req["source"] in ("reaction", "delivery")) or (req["source"] == "delivery" and showing):
            if self._sleeping(s):  # 先醒，再播动作
                self._set_life(s, "idle")
                self._wake(s)
            self._action_only(s, req)  # reaction.default（mood 空）也走这里：只 nod，不改 mood
            return
        self._show(s, req)

    # ---------- 定时 ----------
    def tick(self) -> None:
        t = self.clock()
        for s in list(self.slots.values()):
            if s.pending_act is not None and t - s.last_action_at >= self._ms("pacing.min_action_gap_ms", 1200):
                req, s.pending_act = s.pending_act, None
                self._apply(s, req)
            if s.overlay and t >= s.overlay["until"]:
                s.overlay = None
                if s.queued is not None or s.life != (s.view or {}).get("next", "idle"):
                    self._reconcile(s)
            if s.life == "listening" and not s.driving and s.typing_at is not None:
                stop = s.typing_stop_at is not None and t - s.typing_stop_at >= self._ms("typing.stop_grace_ms", 800)
                if stop or t - s.typing_at >= self._ms("typing.idle_timeout_ms", 6000):
                    s.typing_at = s.typing_stop_at = None
                    self._set_life(s, "idle")
                    self._reconcile(s)
            if s.pending_due is not None and t >= s.pending_due:
                s.pending_due = None
                self._reconcile(s)
        self._rest()

    def _night(self) -> bool:
        p = _pol()
        try:
            hm = datetime.fromtimestamp(self.wall(), tz=self.app.tasks.tz).strftime("%H:%M")
        except Exception:  # noqa: BLE001
            return False
        a, b = str(p.get("rest.night_start", "23:00")), str(p.get("rest.night_end", "07:00"))
        return (a <= hm < b) if a <= b else (hm >= a or hm < b)

    def _rest(self) -> None:
        """困倦：主聊天连续 rest.idle_to_sleepy_min 分钟没动静（夜里 rest.night_idle_min）→ sleepy + sleep。只改形象，不进 prompt。"""
        t = self.clock()
        p = _pol()
        if t - self._rest_checked < float(p.get("rest.check_interval_s", 60)):
            return
        self._rest_checked = t
        self._foreign_activity()
        self._gc()
        s = self.slot(MAIN)
        if s.driving or s.life != "idle" or s.overlay or s.queued or self.app.agent.busy(MAIN):
            return
        mins = float(p.get("rest.night_idle_min", 5)) if self._night() else float(p.get("rest.idle_to_sleepy_min", 30))
        if mins <= 0 or t - self.last_activity < mins * 60:
            return
        self._set_life(s, "sleepy", action=str(p.get("rest.sleep_action", "sleep")), source="rest", reason="idle")
        self._reconcile(s)

    _ACTIVITY = (DELTA_MESSAGE_START, DELTA_TOOL_STARTED, DELTA_TURN_DONE)

    def _foreign_activity(self) -> None:
        """别的进程（pam chat 等 CLI）在主聊天跑的回合，本进程的观察者看不到：按 seq 增量查一次事件表，有就算主聊天有动静。"""
        try:
            rows = self.db.all(
                f"SELECT seq FROM events WHERE seq>? AND type IN (?,?,?) AND {jsonx.sql_meta('payload', '$.session_id')}=? ORDER BY seq LIMIT 500",
                (self._foreign_seq, *self._ACTIVITY, MAIN))
        except Exception:  # noqa: BLE001
            return
        last = self.bus.last_seq()
        if any(r["seq"] not in self._own for r in rows):
            self.last_activity = self.clock()
        self._own = {q for q in self._own if q > last}
        self._foreign_seq = last

    def _gc(self) -> None:
        """回收旁聊槽：会话已删 / 已归档 / 不存在，或安静超过 lifecycle.slot_idle_gc_min 分钟的（主聊天的槽一直留着）。"""
        t = self.clock()
        idle_s = float(_pol().get("lifecycle.slot_idle_gc_min", 30)) * 60
        for sid, s in list(self.slots.items()):
            if sid == MAIN or s.driving or s.overlay or s.pending_act or s.queued or s.pending_due is not None or s.life != "idle":
                continue
            if self._view_now(s)[0] != "idle" or self.app.agent.busy(sid):
                continue
            last = max(s.sent[-1] if s.sent else -1e18, (s.view or {}).get("at", -1e18), s.typing_at or -1e18)
            if t - last >= idle_s or not self.session_ok(sid):
                del self.slots[sid]

    def session_ok(self, sid: str) -> bool:
        """会话存在且没归档（soul.typing 只认这些）。主聊天总是有效。"""
        if sid == MAIN:
            return True
        try:
            r = self.db.one("SELECT archived FROM sessions WHERE session_id=?", (sid,))
        except Exception:  # noqa: BLE001
            return True
        return bool(r) and not r["archived"]

    def touch(self, sid: str = MAIN) -> None:
        """困倦只看主聊天的动静（S24）：旁聊、线程里的输入和回合不算。"""
        if sid == MAIN:
            self.last_activity = self.clock()

    # ---------- 驱动源：生命周期 ----------
    def visible(self, origin: str) -> bool:
        return origin in (_pol().get("lifecycle.visible_origins", ["chat", "idea", "proactive", "todo"]) or [])

    def mood_only(self, origin: str) -> bool:
        """主动推送这类回合：只在真发出消息时出回复情绪，不亮 thinking / working，也不算用户动静（陪伴层 §2）。"""
        return origin in (_pol().get("lifecycle.mood_only_origins", []) or [])

    def turn_started(self, sid: str, origin: str) -> None:
        """agent.run_turn 开头（压缩、记忆检索之前）：可见回合立即 thinking，不防抖；mood_only 回合只记下来等回复情绪。"""
        if not self.visible(origin):
            return
        s = self.slot(sid)
        s.turn_mood, s.react_mood, s.tool_calls, s.origin = None, None, 0, origin
        if self.mood_only(origin):
            return
        s.driving, s.tools, s.waiting = True, {}, False
        s.typing_at = s.typing_stop_at = None
        self.touch(sid)
        self._set_life(s, "thinking")
        self._reconcile(s)

    def waiting(self, sid: str, on: bool) -> None:
        """在等子 agent 或后台 pam.exec：working。"""
        s = self.slots.get(sid)
        if not s or not s.driving or s.waiting == on:
            return
        s.waiting = on
        if on:
            e, a = self.working_style("subagent.")
            self._set_life(s, "working", emoji=e, action=a, reason="waiting")
        else:
            self._set_life(s, "thinking")
        self._reconcile(s, debounce=True)

    def reply_mood(self, sid: str, mood: str | None, user_text: str = "", message_id: str | None = None) -> None:
        """回复里解析出的情绪（agent 在 turn_done 之前调）。优先级：模型写的标签 > 模型本轮自己点的表情（react_mood）。
        模型没标就是没有情绪，程序不按他的话猜；标了 idle 也当没情绪。user_text / message_id 留着是为了调用方不用改，这里不用。"""
        s = self.slots.get(sid)
        if not s or not (s.driving or self.mood_only(s.origin)):
            return
        s.turn_mood = mood if mood in allowed_moods() else None

    def typing(self, sid: str, on: bool) -> None:
        """soul.typing：用户在输入 → listening；停敲 / 超时回 idle。会话正忙时一律不理。"""
        s = self.slot(sid)
        self.touch(sid)
        if s.driving or self.app.agent.busy(sid):
            return
        t = self.clock()
        if on:
            s.typing_at, s.typing_stop_at = t, None
            if s.life != "listening":
                self._set_life(s, "listening")
                self._reconcile(s)
        elif s.life == "listening":
            s.typing_stop_at = t

    def on_event(self, ev: dict) -> None:
        name = ev.get("event")
        if name == SOUL_STATE:
            return
        p = ev.get("payload") or {}
        if name in self._ACTIVITY and p.get("session_id") == MAIN and ev.get("seq"):
            self._own.add(ev["seq"])
        try:
            if name == DELTA_TOOL_STARTED:
                self._tool_started(p)
            elif name == DELTA_TOOL_COMPLETED:
                self._tool_completed(p)
            elif name == DELTA_TURN_DONE:
                self._turn_done(p)
            elif name == APPROVAL_REQUESTED:
                self._approval(p, True)
            elif name == APPROVAL_DECIDED:
                self._approval(p, False)
            elif name == BOT_MESSAGE:
                self._delivery(p)
            elif name == MESSAGE_REACTION:
                self._reaction(p)
            elif name == GOAL_UPDATED and p.get("completed"):
                self._milestone(p)
        except Exception:  # 形象出错不影响对话
            log.exception("soul on %s", name)

    def _tool_started(self, p: dict) -> None:
        s = self.slots.get(p.get("session_id") or "")
        name = str(p.get("name") or "")
        if not s or not s.driving or name.startswith(QUIET_TOOLS) or name in ("avatar", "nothing_to_do", "pam.nothing_to_do"):  # 新名 avatar{action} / nothing_to_do
            return
        s.tools[p.get("tool_call_id") or name] = name
        e, a = self.working_style(name)
        self._set_life(s, "working", emoji=e, action=a, reason=name)
        self._reconcile(s, debounce=True)

    def _tool_completed(self, p: dict) -> None:
        s = self.slots.get(p.get("session_id") or "")
        if not s or not s.driving:
            return
        if s.tools.pop(p.get("tool_call_id") or str(p.get("name") or ""), None) is None or s.tools or s.waiting:
            return
        if s.life == "working":
            self._set_life(s, "thinking")
            self._reconcile(s, debounce=True)

    def _approval(self, p: dict, requested: bool) -> None:
        aid = p.get("approval_id") or ""
        if requested:
            s = self.slots.get(p.get("session_id") or "")
            if not s or not s.driving:
                return
            tool = str(p.get("tool") or "")
            self.approvals[aid] = (s.sid, tool)
            pol = _pol()
            self._set_life(s, str(pol.get("approval.mood", "listening")), action=str(pol.get("approval.action", "tilt")), reason=tool)
            self._reconcile(s)
            return
        sid, tool = self.approvals.pop(aid, ("", ""))
        s = self.slots.get(sid)
        if s and s.driving:
            e, a = self.working_style(tool)
            self._set_life(s, "working", emoji=e, reason=tool)
            self._reconcile(s)

    def _turn_done(self, p: dict) -> None:
        # post_agent_message 的 source 只表示后台消息投递完毕。通知动作由 BOT_MESSAGE 驱动，
        # 不能用它清掉同一会话里尚未结束的回复、工具和审批状态。
        if "source" in p and "origin" not in p:
            return
        s = self.slots.get(p.get("session_id") or "")
        if not s:
            return
        if not s.driving and self.mood_only(s.origin):  # 主动推送：真发出消息才出情绪；没发（nothing_to_do）什么都不动
            mood, s.turn_mood, s.origin = s.turn_mood, None, ""
            mood = mood if p.get("status") == "done" else None
            if mood and mood != "idle":
                self._reply_overlay(s, mood)
            return
        if not s.driving:
            return
        status = p.get("status")
        mood, s.turn_mood, s.origin = s.turn_mood or s.react_mood, None, ""
        s.react_mood = None
        s.driving, s.tools, s.waiting = False, {}, False
        for aid in [k for k, (sid, _) in self.approvals.items() if sid == s.sid]:  # 回合结束（取消、过期、出错）没等到 decided：一起收尾
            del self.approvals[aid]
        self.touch(s.sid)
        self._set_life(s, "idle")
        pol = _pol()
        if status == "done" and mood:
            self._reply_overlay(s, mood)
        elif status in ("error", "max_steps"):
            self._show(s, {"mood": "concerned", "intensity": self._intensity(float(pol.get("lifecycle.error_intensity", 0.4)), "concerned"),
                           "ttl_ms": int(pol.get("lifecycle.error_ttl_ms", 2500)),
                           "source": "lifecycle", "reason": str(status)})
        else:  # done 没有情绪 / nothing_to_do / cancelled（用户自己按的停，不表现担心）
            self._reconcile(s)

    def _reply_overlay(self, s: Slot, mood: str | None) -> None:
        if not mood or mood == "idle":
            self._reconcile(s)
            return
        pol = _pol()
        t = self.clock()
        last = s.seen_mood.get(mood)
        repeat = last is not None and t - last < self._ms("affect.repeat_cooldown_ms", 60000)
        self._show(s, {"mood": mood, "action": "" if repeat else self._rotate(s, mood), "intensity": self._intensity(None, mood),
                       "ttl_ms": int(pol.get(f"affect.mood.{mood}.ttl_ms", 6000)), "source": "reply", "reason": "reply"})

    def _delivery(self, p: dict) -> None:
        """后台结果（定时任务 / 主动推送）进了会话：idle + wave 一下，表示有新消息。"""
        sid = p.get("session_id") or ""
        if not sid or p.get("origin") == "chat":  # 用户开口那轮的回复也发 bot_message（只为后台通知），不是后台送来的东西
            return
        s = self.slot(sid)
        pol = _pol()
        self._request(s, {"mood": str(pol.get("delivery.mood", "idle")) or "idle", "action": str(pol.get("delivery.action", "wave")),
                          "intensity": float(pol.get("intensity.lifecycle", 0.5)), "ttl_ms": int(pol.get("delivery.ttl_ms", 3000)),
                          "source": "delivery", "reason": "bot_message"})

    def _milestone(self, p: dict) -> None:
        """目标刚完成（goal.updated{completed:true}）：主聊天形象播一次庆祝（Muse delta.marker{kind:milestone} 的一次性动画，改写）。"""
        pol = _pol()
        if not pol.get("milestone.enabled", True):
            return
        mood = str(pol.get("milestone.mood", "excited"))
        if mood not in AFFECT:
            return
        act = str(pol.get("milestone.action", "sparkle"))
        self._request(self.slot(MAIN), {"mood": mood, "action": act if act in ACTIONS else "", "emoji": str(pol.get("milestone.emoji", "🎉"))[:8],
                                        "intensity": self._intensity(float(pol.get("milestone.intensity", 0.8)), mood),
                                        "ttl_ms": int(pol.get("milestone.ttl_ms", 6000)), "source": "milestone", "reason": "goal_completed"})

    def _reaction(self, p: dict) -> None:
        emoji = p.get("emoji")
        by = p.get("by")
        if not emoji or by not in ("user", "assistant"):
            return  # 撤销表情不发
        pol = _pol()
        if by == "assistant" and not pol.get("reaction.mirror_assistant", True):
            return
        role, sid = p.get("message_role") or p.get("role"), p.get("session_id")  # react-core 发的是 message_role
        if (role is None or not sid) and p.get("message_id"):
            r = self.db.one("SELECT role, session_id FROM messages WHERE message_id=?", (p["message_id"],))
            if r:
                role, sid = role or r["role"], sid or r["session_id"]
        want = "assistant" if by == "user" else "user"  # 用户点助手的消息；模型点用户的消息
        if role != want or not sid:
            return
        if by == "user":
            self.touch(sid)
        key = norm_emoji(str(emoji))
        table = {norm_emoji(k): v for k, v in (pol.get("reaction.map", {}) or {}).items() if isinstance(v, dict)}
        row = table.get(key) or pol.get("reaction.default", {"mood": "", "action": "nod", "intensity": 0.5, "ttl_ms": 0})
        row = row if isinstance(row, dict) else {}
        mood = str(row.get("mood") or "")
        if mood and mood not in AFFECT:
            mood = ""
        echo = str(emoji) if pol.get("reaction.emoji_echo", True) else ""
        it = self._intensity(float(row["intensity"]) if isinstance(row.get("intensity"), (int, float)) else None, mood or "happy")
        s = self.slot(sid)
        if by == "assistant" and s.driving and mood:
            # 模型回合中自己点的表情（S21）：现在就记下映射的情绪（不等合并间隔），回合中只播动作；回合结束没写标签时用它
            s.react_mood, mood = mood, ""
        self._request(s, {"mood": mood, "action": str(row.get("action") or "") if str(row.get("action") or "") in ACTIONS else "",
                                       "emoji": echo, "intensity": it, "ttl_ms": int(row.get("ttl_ms") or 0), "source": "reaction",
                                       "reason": f"reaction {emoji}"})

    # ---------- 驱动源：模型工具 ----------
    def tool_state(self, sid: str, a: dict) -> dict:
        """avatar.set_state：校验、钳位、每轮最多 tool.max_per_turn 次。只回 {"ok": true}。"""
        pol = _pol()
        mood = str(a.get("mood") or "").strip().lower()
        if mood in SYSTEM_MOODS:
            return {"error": "这个状态由系统管，不用设"}
        ok = tool_moods()
        if mood not in ok:
            return {"error": f"mood 只能是 {'、'.join(ok)}"}
        s = self.slot(sid)
        if s.tool_calls >= tool_max():
            return {"error": "这一轮已经设过足够多次了，不用再设"}
        s.tool_calls += 1
        action = str(a.get("action") or "").strip().lower()
        action = action if action in ACTIONS else ""
        ttl = a.get("ttl_ms")
        ttl = int(pol.get("tool.ttl_ms_default", 4000)) if not isinstance(ttl, (int, float)) else int(ttl)
        ttl = int(_clamp(ttl, int(pol.get("tool.ttl_ms_min", 1000)), int(pol.get("tool.ttl_ms_max", 15000))))
        inten = a.get("intensity")
        t = self.clock()
        last = s.seen_mood.get(mood)
        if not action and not (last is not None and t - last < self._ms("affect.repeat_cooldown_ms", 60000)):
            action = self._rotate(s, mood)
        self._request(s, {"mood": mood, "action": action, "emoji": str(a.get("emoji") or "")[:8],
                          "intensity": self._intensity(float(inten) if isinstance(inten, (int, float)) else None, mood),
                          "ttl_ms": ttl, "source": "tool", "reason": str(a.get("reason") or "")[:200]})
        return {"ok": True}

    # ---------- 快照 ----------
    def snapshot(self, sid: str | None = None) -> dict:
        """soul.get / hello_ok.soul：每个会话当前的状态（ttl_ms 是剩余时间，不带 action）。不带 sid：主聊天 + 所有不是 idle 的会话。"""
        seq = self.bus.last_seq()
        sids = [sid] if sid else [MAIN] + [k for k in self.slots if k != MAIN]
        out = []
        for k in sids:
            s = self.slots.get(k)
            mood, emoji, left = self._view_now(s) if s else ("idle", "", 0.0)
            if not sid and k != MAIN and mood == "idle":
                continue
            v = (s.view if s else None) or {}
            row = {"session_id": k, "mood": mood,
                   "intensity": v.get("intensity", 0.5) if left > 0 else float(_pol().get("intensity.lifecycle", 0.5)),
                   "ttl_ms": int(left * 1000), "next": (v.get("next") or "idle") if left > 0 else "idle",
                   "source": v.get("source", "lifecycle") if left > 0 or not v.get("ttl_ms") else "lifecycle"}
            if emoji:
                row["emoji"] = emoji
            out.append(row)
        return {"states": out, "seq": seq}

    def hello(self) -> dict:
        return {**self.snapshot(), "typing_ping_ms": int(_pol().get("typing.ping_interval_ms", 3000))}


def stats(app: "App", days: float = 7) -> dict:
    """标签命中率（pam soul stats）：最近 days 天 chat 回合，按回合算（同一 reply_to 的几段、几步算一条回复）：
    多少轮带了模型写的标签（meta.soul）、各情绪多少轮；shown 是用户实际看到的情绪分布（标了 idle 的不算）。
    只读 messages 表，给人判断模型写标签稳不稳。旧消息 meta 里的 soul_fallback（已删的兜底词表留下的）不读。"""
    since = time.time() - days * 86400
    rows = app.db.all("SELECT message_id, reply_to, content, meta FROM messages WHERE role='assistant' AND created_at>=? ORDER BY created_at", (since,))
    turns: dict[str, dict] = {}
    for r in rows:
        m = jsonx.loads_obj(r["meta"], {})  # 读坏的 meta 当「没写 meta」：下面 origin 判空跳过（原来在 json.loads 处 continue）
        if m.get("origin") != "chat":
            continue
        t = turns.setdefault(r["reply_to"] or r["message_id"], {"text": False, "soul": None})
        t["text"] = t["text"] or bool((r["content"] or "").strip())
        t["soul"] = m.get("soul") or t["soul"]
    total, tagged, by_mood, shown = 0, 0, {}, {}
    for t in turns.values():
        if not t["text"] and not t["soul"]:
            continue  # 只有工具调用、没写正文的回合（比如只点了表情）不算
        total += 1
        mood = t["soul"]
        if mood:
            tagged += 1
            by_mood[mood] = by_mood.get(mood, 0) + 1
        if mood and mood != "idle":
            shown[mood] = shown.get(mood, 0) + 1
    order = lambda d: dict(sorted(d.items(), key=lambda kv: -kv[1]))  # noqa: E731
    return {"days": days, "replies": total, "tagged": tagged, "tag_rate": round(tagged / total, 3) if total else None,
            "by_mood": order(by_mood), "shown": order(shown)}


def add_cli(sub) -> None:
    x = sub.add_parser("soul", help="形象状态引擎：只读统计")
    xs = x.add_subparsers(dest="op", required=True)
    xs.add_parser("stats", help="最近几天回复里情绪标签的命中率和分布").add_argument("--days", type=float, default=7)


async def cmd_soul(app: "App", a) -> None:
    import json as _json

    print(_json.dumps(stats(app, a.days), ensure_ascii=False, indent=2), flush=True)


# ---------- 工具与 RPC ----------
async def _set_state(app: "App", ctx, a: dict):
    return app.soul.tool_state(ctx.session_id, a)


def _tool_desc() -> str:
    n = tool_max()
    return ("在多步工作中途遇到值得让用户看见的时刻（找到关键结果、发现问题），给你的形象设一个情绪。和这一步的其他工具一起调，"
            f"每轮最多 {n} 次，超出的返回错误。listening/thinking/working/idle/sleepy 由系统管，不能设。只回 ok。")


def _tool_params() -> dict:
    """schema 里的 mood 枚举现取 policy（tool_moods），覆盖了 ~/.pam/design 下一轮就跟着变（F31 H2）。"""
    return {"type": "object", "properties": {
        "mood": {"type": "string", "enum": tool_moods()},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "emoji": {"type": "string"},
        "intensity": {"type": "number"},
        "ttl_ms": {"type": "integer"},
        "reason": {"type": "string"}}, "required": ["mood"]}


def routes(app) -> "list[Route]":

    async def soul_get(p: dict, conn) -> dict:
        sid = p.get("session_id")
        if sid is not None and not isinstance(sid, str):
            raise ValueError("session_id 必须是字符串")
        return app.soul.snapshot(sid or None)

    async def soul_typing(p: dict, conn) -> dict:
        if not isinstance(p.get("typing"), bool):
            raise ValueError("typing 必须是 true / false")
        sid = p.get("session_id") or MAIN
        if not isinstance(sid, str):
            raise ValueError("session_id 必须是字符串")
        if app.soul.session_ok(sid):  # 不存在 / 已归档的会话（比如草稿页的 "new"）不建槽，也不报错
            app.soul.typing(sid, p["typing"])
        return {}

    return [
        Route("soul.get", soul_get, owner="U14-session-persona", kind="read"),
        Route("soul.typing", soul_typing, owner="U14-session-persona", kind="write")]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("soul.loop", "U14-session-persona", "background", lambda app, ctx: ctx.jm.loop("soul_loop", app.soul.tick, every_s=TICK_S, stop=ctx.stop), kind="loop", needs_gateway=True)]
