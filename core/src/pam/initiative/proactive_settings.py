# 主动消息设置（policies/proactive.toml）：读、校验后写覆盖文件、时段判断、注入主聊天的一行摘要；RPC proactive.settings(.update) 与工具 proactive.settings。
# 用法：ps.settings(app)；ps.update(app, {"speak_up": "urgent"})；ps.in_quiet(app, dt)；ps.summary(app)；rpc 里 DOMAINS 调 routes(app) 登记
# 依赖：pam.design（读包内默认 + <data_dir>/design/policies/proactive.toml 覆盖）；写覆盖文件只用标准库（小 TOML writer）。说明见 docs/design/proactive.md。
from __future__ import annotations

import json
import logging
import re
import shutil
import tomllib
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import clock, design
from . import proactive_dont
from ..store.db import now
from ..tools import source_error
from ..base.rpc_base import Route
from . import quiet_hours as _qh
from .quiet_hours import (  # noqa: F401  安静时段与时钟搬到 quiet_hours，这里保留原名
    DOMAIN, LEARN_TTL_S, QUIET_LEARNED, _HHMM, _apps, _learned, _msg_zone, bind, learned_window, parse_hhmm, pol, set_learned, tz,
)


# 测试替换的是 quiet_hours 里的这几个；这里调用时再转过去，替换对 ps.xxx 的调用方同样生效。
def now_local(app: "App") -> datetime:
    return _qh.now_local(app)


def in_quiet(at: datetime) -> bool:
    return _qh.in_quiet(at)


def quiet_window() -> tuple[int, int] | None:
    return _qh.quiet_window()


def quiet_end_after(at: datetime) -> datetime:
    return _qh.quiet_end_after(at)


def learn_quiet(app: "App", persist: bool = True) -> tuple[int, int] | None:
    return _qh.learn_quiet(app, persist=persist)


if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.proactive")
SETTINGS_UPDATED = "proactive.settings.updated"
REL = f"policies/{DOMAIN}.toml"
HEADER = "# 本文件由设置页写入；手调的键会保留，注释不保留。说明：docs/design/proactive.md\n"
PROTECTED_FILES = ("PROACTIVE_PREFERENCES.md", "HEARTBEAT.md")  # 只有用户在聊天里亲口要求时才能改（R-F3）
# 类别标题（A3 PU-06 的中英文案）
CATEGORY_LABELS = {
    "goal": ("目标进展", "Goal progress"),
    "studying": ("目标简报", "Goal briefings"),
    "idea": ("新点子", "New ideas"),
    "feed": ("动态里的截止日期", "Deadlines in Feed"),
    "memory": ("你提过的事", "Things you mentioned"),
    "followup": ("没聊完的事", "Unfinished conversations"),
    "share": ("和你兴趣有关的小发现", "Small finds about your interests"),
    "heartbeat": ("你交代要留意的事", "Things you asked me to watch"),
    "task": ("定时任务出错", "Scheduled task problems"),
    "approval": ("等你确认的事", "Waiting for your OK"),
    "coldstart": ("每日两问", "Two questions a day"),
}
# 什么算值得说：urgent 只说要紧的 / worth 值得的才说（默认）/ interesting 有意思的也说。
# 三档只差给模型的一段说明（steps/proactive_bar.md，英文实例的偏好块用 proactive_bar_en.md；speak_up_note 读）：进主动判断（steps/proactive_judge 的 {{bar}}）
# 和 PROACTIVE_PREFERENCES.md 受管块（compose、投递回合、主聊天都读）。代码不按档位设分数线、过滤类别或数条数（用户 11-12）。
SPEAK_UP = ("urgent", "worth", "interesting")
SPEAK_UP_DEFAULT = "worth"
SPEAK_UP_LABELS = {"urgent": ("只说要紧的", "Only what matters"), "worth": ("值得的才说", "When it's worth it"),
                   "interesting": ("有意思的也说", "Interesting things too")}


def speak_up() -> str:
    v = str(pol().get("speak_up", SPEAK_UP_DEFAULT))
    return v if v in SPEAK_UP else SPEAK_UP_DEFAULT


def speak_up_note(bar: str | None = None, en: bool = False) -> str:
    """他选的那一档给模型的说明：steps/proactive_bar(.md / _en.md) 里「档位：说明」那一行；文件里没有这一档返回空串。"""
    bar = bar if bar in SPEAK_UP else speak_up()
    for ln in design.text(f"steps/proactive_bar{'_en' if en else ''}.md").splitlines():
        m = re.match(r"\s*(\w+)\s*[：:]\s*(.+)", ln)
        if m and m[1] == bar:
            return m[2].strip()
    return ""


def _L(app: "App | None", zh: str, en: str) -> str:
    """工具 / RPC 返回给模型或端上的文字按渠道语言写（en 渠道包不夹中文），不带内部键名。"""
    return en if app is not None and getattr(app.cfg, "language", "zh") == "en" else zh


def backfilled(observed_at, created_at) -> bool:
    """材料上那件事发生的时间（observed_at）比入库时间（created_at）早过 triggers.claim_fresh_minutes：新装、换机、重连时回填进来的旧材料。
    这样的 claim 只进记忆当背景，不触发主动消息、不排提醒 / 承诺；两个时间缺一个、窗口设成 0 都算新发生的。

    收尾的那一端只在冻结时钟（PAM_TEST_MODE=1 + PAM_TEST_NOW，base.clock）生效时换成 window_now()，阈值不变：
      created_at 是真实入库时刻（store.db.now，冻不得：那是审计口径）；评测核按冻结的今天写 observed_at，
      两者的差被「真实钟 − 冻结钟」整段污染（冻结 12-04、机器 12-13 → 每条新 claim 都差出 9 天，全被判成回填）。
      冻结时改比 window_now()−observed_at（和 fresh_event / material_from_read / _fresh 同一把尺）。
    没冻结时仍是 created_at−observed_at，一个字节不变；冻结时间下真的旧材料（7 天前的截图、2024 年的聊天记录）照样算回填，
    不是「一律放行」。反向验证：tests/test_frozen_backfill_ruler.py。"""
    win = float(pol().get("triggers.claim_fresh_minutes", 10080)) * 60
    end = created_at if clock.frozen_now() is None else clock.window_now()
    try:
        return win > 0 and bool(observed_at) and bool(created_at) and float(end) - float(observed_at) > win
    except (TypeError, ValueError):
        return False


def enabled() -> bool:
    """主动消息开着：proactive.toml enabled（设置页的开关）且后台功能总开关 features.proactive 开着（switches.py）。"""
    from ..conf import switches

    return bool(pol().get("enabled", True)) and switches.on("proactive")


def clock_text(app: "App", when: datetime | float | None = None) -> str:
    """主动链路所有阶段写进提示词的时间（「现在」「消息时间」）只用这一个函数：用户所在地时区（tz(app)，唯一时区），
    星期按实例语言（中文写「周一」、英文写 Mon，同时间标签的星期表），写成「2026-11-16 20:53 周一」。
    when：datetime、epoch 秒，或不给（现在：冻结时钟时是冻结那一刻，否则本模块的 datetime.now(zone)）；
    测试替换时钟时传 Proactive.now_local() 的结果。"""
    from ..guard.safety import weekday

    zone = tz(app)
    dt = (clock.frozen_now(zone) or datetime.now(zone)) if when is None else datetime.fromtimestamp(when, zone) if isinstance(when, (int, float)) else when.astimezone(zone) if when.tzinfo else when
    return f"{dt.strftime('%Y-%m-%d %H:%M')} {weekday(dt, 'en' if app.cfg.language == 'en' else 'zh')}"


def today(app: "App") -> str:
    """管线步骤的 {{today}}：主动链路各阶段「现在」的唯一写法（clock_text：用户所在地时区、星期按实例语言）；时钟取 now_local（测试可替换）。"""
    return clock_text(app, now_local(app))


def user_active(app: "App") -> bool:
    """用户 in_app_active_minutes 分钟内在 App 里发过消息（任意可见会话）= 正在用：直接进对话，不推送。测试可替换。"""
    from ..chat.session_store import VISIBLE_KINDS
    mins = int(pol().get("budget.in_app_active_minutes", 5))
    q = ",".join("?" * len(VISIBLE_KINDS))
    return bool(app.db.one(f"SELECT 1 AS x FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE m.role='user' AND m.created_at>?"
                           f" AND s.kind IN ({q}) AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%') LIMIT 1", (now() - mins * 60, *VISIBLE_KINDS)))


def ensure_learned(app: "App") -> None:
    """兼容旧调用：登记并解析一次。"""
    bind(app)
    learned_window()


def effective_quiet() -> tuple[str, str, bool]:
    """实际生效的安静时段起止（HH:MM）和是不是按作息学的；设置页显示、受管块、拦截都用它，三处一致。"""
    p = pol()
    lw = learned_window()
    if lw:
        return _hhmm(lw[0]), _hhmm(lw[1]), True
    return p.get("quiet_hours.start", "23:00"), p.get("quiet_hours.end", "08:00"), False


def parse_iso(s: Any, zone) -> datetime | None:
    s = str(s or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=zone)


def time_label(app: "App", iso: Any) -> str:
    """给模型看的时间：和两端设置页同一格式（中文「10月31日周五 00:00」、英文「Fri, Oct 31, 00:00」），按 Core 给的时间自己的钟点，不带 ISO 和时区偏移。"""
    dt = parse_iso(iso, tz(app))
    if not dt:
        return str(iso or "")
    if app.cfg.language == "en":
        return f"{('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')[dt.weekday()]}, {('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')[dt.month - 1]} {dt.day}, " + dt.strftime("%H:%M")
    return f"{dt.month}月{dt.day}日周{'一二三四五六日'[dt.weekday()]} " + dt.strftime("%H:%M")


def snoozed_until(app: "App") -> datetime | None:
    """暂停到的时刻；没暂停或已过期返回 None（过期自动失效，不用谁去清）。"""
    dt = parse_iso(pol().get("snooze_until", ""), tz(app))
    return dt if dt and dt > datetime.now(tz(app)) else None


def patrol_paused(app: "App") -> str | None:
    """手机上的 App 巡视（app_watch：订单、未读）这一轮开不开工：主动消息模块或总开关关着、后台总暂停时不巡，返回原因。
    「暂停主动消息」（snooze）只停打扰，巡视照常看、事件照常进来。"""
    if not app.modules.enabled("proactive"):
        return "主动消息模块关着"
    if not enabled():
        return "主动消息关着"
    if app.background.paused():
        return "后台暂停中"
    return None


def categories() -> dict[str, bool]:
    """类别开关，顺序 = policy 里的顺序。"""
    cats = pol().get("categories", {}) or {}
    return {k: bool(v) for k, v in cats.items() if isinstance(v, bool)}


def category_on(key: str) -> bool:
    """policy 里没有的来源（例如预留的 connector）不受类别开关管。小分享旧键 [share] enabled=false 也算关（兼容手写的覆盖文件）。"""
    if key == "share" and pol().get("share.enabled", True) is False:
        return False
    return categories().get(key, True)


# 出口 → 类别键：11 个类别里真正还有出口的这几个（键见 policies/proactive.toml [categories]）。
# 主动消息的所有出口都经 restraint.hold / reserve 这一道闸，闸的类别维从这里取键：新增一条出口就要在这里登记，
# 否则它不受设置页的类别开关管。不登记的出口（下面 OUTLET_NO_CATEGORY）由别的东西决定发不发。
OUTLET_CATEGORY = {
    "goal_loop": "goal",        # 目标进展（tasking/loops._deliver、mem/last_step 的项目合并说）
    "proactive_plan": "goal",   # 目标旁聊里的过程汇报（proactive_deliver._post）
    "coldstart": "coldstart",   # 每日两问（datalife/coldstart → proactive_deliver.deliver）
    "studying": "studying",     # 目标简报（mem/studying → proactive_work.hand_off）
}
# 事件卡看「从哪些地方主动」的来源与触发种类（sources / triggers.kinds）；用户自己建的定时任务按设计不受主动设置约束。
OUTLET_NO_CATEGORY = frozenset({"proactive_card", "task", "system"})


def outlet_category(outlet: str) -> str | None:
    """这条出口（消息 meta.source 或触发来路）的类别键；没登记的出口返回 None = 不受类别开关管。"""
    return OUTLET_CATEGORY.get(outlet or "")


def urgent_sources() -> set[str]:
    """自己核实过的来源（巡检）：判成 urgent 时直接发，不再过核实和成文两步。哪条算 urgent 不看来源（补-4）。"""
    v = pol().get("urgent_sources", ["heartbeat", "connector"])
    return {str(x) for x in v} if isinstance(v, list) else {"heartbeat", "connector"}


def pipeline(key: str, default):
    return pol().get(f"pipeline.{key}", default)


# ---------- 读设置 ----------
PREFS = "PROACTIVE_PREFERENCES.md"
BLOCK_BEGIN, BLOCK_END = "<!-- familiar:settings:begin -->", "<!-- familiar:settings:end -->"
_BLOCK = re.compile(re.escape(BLOCK_BEGIN) + r".*?" + re.escape(BLOCK_END) + r"\n?", re.S)
# 反馈退避受管块（proactive_ledger 按用户对主动消息的反应写，companion design §4.5）
FEEDBACK_BEGIN, FEEDBACK_END = "<!-- familiar:feedback:begin -->", "<!-- familiar:feedback:end -->"
FEEDBACK_RE = re.compile(re.escape(FEEDBACK_BEGIN) + r".*?" + re.escape(FEEDBACK_END) + r"\n?", re.S)


def noted_preferences(app: "App") -> list[str]:
    """PROACTIVE_PREFERENCES.md 里用户的偏好行：以 "- " 开头的行，去掉受管块（设置页写的）、注释和标题。
    全部返回（最多 NOTED_MAX 行，防文件被写坏时撑爆）；客户端先显示 20 行，多了给「展开全部」（PU-07）。"""
    text = re.sub(r"<!--.*?-->", "", FEEDBACK_RE.sub("", _BLOCK.sub("", app.ws.read(PREFS))), flags=re.S)
    out = [ln.strip()[2:].strip() for ln in text.splitlines() if ln.strip().startswith("- ")]
    return [x for x in out if x][:NOTED_MAX]


NOTED_MAX = 200


def tz_name(zone) -> str:
    """给客户端算时区名的 id：有 IANA 名给 IANA 名；没有（本机只有固定偏移）给 "+08:00" 这种偏移，不给 "CST" 这类有歧义的缩写（PU-05）。"""
    key = getattr(zone, "key", None)
    if key:
        return str(key)
    off = datetime.now(zone).utcoffset() or timedelta(0)
    m = int(off.total_seconds() // 60)
    sign, m = ("-" if m < 0 else "+"), abs(m)
    return f"{sign}{m // 60:02d}:{m % 60:02d}"


def settings(app: "App") -> dict:
    from . import restraint

    p = pol()
    ensure_learned(app)
    qs, qe, learned = effective_quiet()
    snooze = snoozed_until(app)
    from . import proactive_ledger as ledger

    cds = ledger.cooldowns(app)
    t = now()
    dont = [r for r in proactive_dont.view(app.db, app.cfg.language == "en") if r.get("until") is None or r["until"] > t * 1000]

    def cat(k: str, v: bool) -> dict:
        cd = cds.get(k) or {}
        until = float(cd.get("until") or 0)
        out = {"key": k, "enabled": v}
        if v and until > t:  # 点了 👎 后这一类先停一阵（companion §4.5）：显示到什么时候，可以在设置页恢复
            out["paused_until"] = datetime.fromtimestamp(until, tz(app)).isoformat(timespec="minutes")
        return out
    return {
        "enabled": p.get("enabled", True),
        "snooze_until": snooze.isoformat(timespec="minutes") if snooze else "",
        "speak_up": speak_up(),
        "quiet_hours": {"enabled": p.get("quiet_hours.enabled", True), "start": qs, "end": qe, "learned": learned},
        "budget": restraint.status(app, with_recent=True),  # 软预算（Q12）：{level few|normal|many, effective 沉默降档后实际生效的档, limit, used, window_hours, tiers}
        "morning": {"enabled": p.get("morning.enabled", True)},
        "timezone": tz_name(tz(app)),
        "categories": [cat(k, v) for k, v in categories().items() if app.modules.proactive_ok(k)],  # 模块关着的类目（如 feed）不给端上显示
        "noted_preferences": noted_preferences(app),
        "delivered_today": ledger.delivered_today(app),
        "quiet_kinds": [],  # 以前「连着没理先静着的类」，规则删了（用户 11-13）：恒为空，留着给旧端读
        # 他亲手关掉的旧类别：[{key, label}]。设置页不再列十一个类别（换成 sources），关着的列进「暂时静音的类」，恢复 = categories [{key, enabled: true}]
        "off_categories": off_categories(app),
        # 从哪些地方主动（T-205）：[{key, enabled}]，key ∈ message / order / file / photo / calendar / outside；iPhone 不显示 message
        "sources": [{"key": k, "enabled": v} for k, v in proactive_dont.sources().items()],
        # 你说过不要的事：[{id, what, scope: kind|one, said, type, at, until}]（毫秒，until null = 不到期），新的在前；dont_withdraw 撤回
        "dont": dont,
    }


def off_categories(app: "App") -> list[dict]:
    """覆盖文件里写成 false 的类别（设置页、聊天里关的，或手改的）；默认就关的（feed / idea / approval 没人动过）不算，模块关着的不列"""
    try:
        p = override_path()
        cur = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (ValueError, OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    mine = cur.get("categories") if isinstance(cur.get("categories"), dict) else {}
    en = app.cfg.language == "en"
    return [{"key": k, "label": CATEGORY_LABELS[k][1 if en else 0]} for k, v in categories().items()
            if not v and mine.get(k) is False and k in CATEGORY_LABELS and app.modules.proactive_ok(k)]


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _hb_minutes(app: "App") -> int | None:
    m = re.fullmatch(r"interval@(\d+)([mh])", app.cfg.heartbeat_schedule or "")
    return (int(m[1]) * (60 if m[2] == "h" else 1)) if m else None


def _budget_line(s: dict, en: bool) -> str:
    """软预算一句话（给端上、受管块、主聊天的模型看）：档位、窗口里的上限，超出的存着不丢，紧急放行。"""
    from . import restraint

    b = s.get("budget") or {}
    lab = restraint.LEVEL_LABELS.get(b.get("level"), restraint.LEVEL_LABELS["normal"])[1 if en else 0]
    lim, w = b.get("limit"), b.get("window_hours", 24)
    down = b.get("effective") != b.get("level")
    if en:
        return (f"Volume: {lab.lower()} (about {lim} non-urgent messages per rolling {w}h; extras are held and sent together later, urgent ones always go through)"
                + ("; stepped down a notch because several went unanswered" if down else ""))
    return (f"主动消息量：{lab}（滚动 {w} 小时内非紧急的最多约 {lim} 条，超出的先存着、之后合成一条发，紧急的照发）"
            + ("；连着几条没回，已先降了一档" if down else ""))


def summary(app: "App") -> str:
    """注入主聊天 {{proactive_settings}} 的一行（R-A9），按 [locale] 出中文或英文。"""
    s, en = settings(app), app.cfg.language == "en"
    lab = (lambda k: CATEGORY_LABELS.get(k, (k, k))[1 if en else 0])
    off = [lab(c["key"]) for c in s["categories"] if not c["enabled"]]
    hb = _hb_minutes(app)
    quiet = quiet_window()
    paused = [(lab(c["key"]), time_label(app, c["paused_until"])) for c in s["categories"] if c.get("paused_until")]
    if en:
        parts = ["on" if s["enabled"] else "off (no proactive messages and no watch-list checks)"]
        if s["snooze_until"]:
            parts.append(f"paused until {time_label(app, s['snooze_until'])}")
        parts.append(f"what's worth telling: {SPEAK_UP_LABELS[s['speak_up']][1].lower()}")
        parts.append(_budget_line(s, True))
        if paused:
            parts.append("paused after a 👎: " + ", ".join(f"{n} until {u}" for n, u in paused))
        parts.append(f"quiet hours {_hhmm(quiet[0])}–{_hhmm(quiet[1])}" + (" (learned from when you usually message)" if learned_window() else "")
                     + " (non-urgent ones are held until it ends, then sent together; no notifications)" if quiet else "no quiet hours")
        if hb:
            parts.append(f"watch list checked about every {hb} minutes")
        parts.append("categories turned off: " + (", ".join(off) if off else "none"))
        return "; ".join(parts)
    parts = ["开着" if s["enabled"] else "关着（不主动发消息，也不巡检）"]
    if s["snooze_until"]:
        parts.append(f"暂停到 {time_label(app, s['snooze_until'])}")
    parts.append(f"什么算值得说：{SPEAK_UP_LABELS[s['speak_up']][0]}")
    parts.append(_budget_line(s, False))
    if paused:
        parts.append("点了 👎 先停的：" + "、".join(f"{n}（到 {u}）" for n, u in paused))
    parts.append(f"安静时段 {_hhmm(quiet[0])}–{_hhmm(quiet[1])}" + ("（按他平时的作息）" if learned_window() else "") + "（这段时间非紧急的先存着，时段结束合成一条发；不响通知）" if quiet else "没有安静时段")
    if hb:
        parts.append(f"巡检约每 {hb} 分钟一次")
    parts.append("关掉的类别：" + ("、".join(off) if off else "无"))
    return "；".join(parts)


# ---------- 写设置 ----------
def _validate(app: "App", patch: dict) -> dict:
    """校验 patch，返回要写进覆盖文件的键（嵌套 dict）。不对抛 ValueError（RPC 回 bad_request），整份不写。
    文字按渠道语言写、不带内部键名：模型可能照着转述给用户。"""
    L = lambda zh, en: _L(app, zh, en)  # noqa: E731
    if not isinstance(patch, dict):
        raise ValueError(L("设置的格式不对", "The settings are in the wrong format"))
    out: dict = {}
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            raise ValueError(L("开关只能是开或关", "The on/off switch can only be on or off"))
        out["enabled"] = patch["enabled"]
    # min_interval_minutes（两条之间的最小间隔）已经删掉：旧端、旧覆盖文件带着这个键时不报错、不写、不读
    if "speak_up" in patch:
        if patch["speak_up"] not in SPEAK_UP:
            raise ValueError(L("「什么算值得说」只能选 只说要紧的 / 值得的才说 / 有意思的也说",
                               "\"What's worth telling\" can only be: only what matters / when it's worth it / interesting things too"))
        out["speak_up"] = patch["speak_up"]
    if "budget" in patch:  # 主动消息多少：少 / 正常 / 多（"few" 或 {"level": "few"}）
        from . import restraint

        lv = patch["budget"].get("level") if isinstance(patch["budget"], dict) else patch["budget"]
        if lv not in restraint.LEVELS:
            raise ValueError(L("「主动消息多少」只能选 少 / 正常 / 多", "\"How many proactive messages\" can only be: fewer / normal / more"))
        out["budget"] = {"level": lv}
    if "snooze_until" in patch:
        v = patch["snooze_until"]
        if v in (None, ""):
            out["snooze_until"] = ""
        else:
            dt = parse_iso(v, tz(app))
            if dt is None:
                raise ValueError(L("暂停到的时间看不懂，要写成像 2026-10-31T00:00+08:00 这样的时间，或者留空取消暂停",
                                   "Couldn't read the pause-until time; use a time like 2026-10-31T00:00+08:00, or leave it empty to stop pausing"))
            out["snooze_until"] = dt.isoformat(timespec="minutes")
    if "quiet_hours" in patch:
        q = patch["quiet_hours"]
        if not isinstance(q, dict):
            raise ValueError(L("安静时段的格式不对", "Quiet hours are in the wrong format"))
        qo: dict = {}
        if "enabled" in q:
            if not isinstance(q["enabled"], bool):
                raise ValueError(L("安静时段只能是开或关", "Quiet hours can only be on or off"))
            qo["enabled"] = q["enabled"]
        for k in ("start", "end"):
            if k in q:
                if parse_hhmm(q[k]) is None:
                    raise ValueError(L("安静时段的开始和结束要写成 23:00 这样的时间", "Quiet hours start and end must be times like 23:00"))
                a = parse_hhmm(q[k])
                qo[k] = f"{a // 60:02d}:{a % 60:02d}"
        p = pol()
        on = qo.get("enabled", p.get("quiet_hours.enabled", True))
        if on:
            a, b = parse_hhmm(qo.get("start", p.get("quiet_hours.start", "23:00"))), parse_hhmm(qo.get("end", p.get("quiet_hours.end", "08:00")))
            if a is None or b is None or a == b:
                raise ValueError(L("安静时段的开始和结束不能是同一个时间", "Quiet hours can't start and end at the same time"))
        if "start" in qo or "end" in qo:
            qo["learn"] = False  # 用户亲自定了时段：不再按作息学
        out["quiet_hours"] = qo
    if "morning" in patch:
        m = patch["morning"]
        if not isinstance(m, dict):
            raise ValueError(L("晨间汇总的格式不对", "Morning summary is in the wrong format"))
        if "enabled" in m:
            if not isinstance(m["enabled"], bool):
                raise ValueError(L("晨间汇总只能是开或关", "Morning summary can only be on or off"))
            out["morning"] = {"enabled": m["enabled"]}
    if "categories" in patch:
        cats = patch["categories"]
        known = categories()
        if not isinstance(cats, list):
            raise ValueError(L("类别的格式不对", "The categories are in the wrong format"))
        co: dict = {}
        for c in cats:
            if not isinstance(c, dict) or c.get("key") not in known or not isinstance(c.get("enabled"), bool):
                raise ValueError(L("没有这个类别，或者开关不是开或关", "That category doesn't exist, or the switch isn't on or off"))
            co[c["key"]] = c["enabled"]
        out["categories"] = co
    if "sources" in patch:
        src = patch["sources"]
        if not isinstance(src, list) or not all(isinstance(c, dict) and c.get("key") in proactive_dont.SOURCES and isinstance(c.get("enabled"), bool) for c in src):
            raise ValueError(L("没有这个来源，或者开关不是开或关", "That source doesn't exist, or the switch isn't on or off"))
        out["sources"] = {c["key"]: c["enabled"] for c in src}
    for k in ("dont_withdraw", "dont_undo"):
        if k in patch and (not isinstance(patch[k], list) or not all(isinstance(x, str) for x in patch[k])):
            raise ValueError(L("要撤回的那一行写得不对", "The row to withdraw is in the wrong format"))
    if "dont" in patch:
        d = patch["dont"]
        if not isinstance(d, dict) or not str(d.get("what") or "").strip() or d.get("source", "") not in ("", *proactive_dont.SOURCES):
            raise ValueError(L("「不要的事」要写清是什么事；按来源说的，来源只能是 " + " / ".join(proactive_dont.SOURCES),
                               "Say what he doesn't want; a source can only be " + " / ".join(proactive_dont.SOURCES)))
    if "restore_kinds" in patch and (not isinstance(patch["restore_kinds"], list) or not all(isinstance(k, str) for k in patch["restore_kinds"])):
        raise ValueError(L("要恢复的类写得不对", "The kinds to restore are in the wrong format"))
    return out


def override_path() -> Path:
    dd = design.design_dir()
    if dd is None:
        raise ValueError("没有配置 design 目录，设置写不进去 / no design directory configured")
    return dd / REL


def update(app: "App", patch: dict) -> dict:
    """校验 → 备份覆盖文件成 .bak（只留一份）→ 读出 → 改这几个键 → 写临时文件再 rename；手调的其他键保留。发 proactive.settings.updated。"""
    changes = _validate(app, patch)
    p = override_path()
    cur: dict = {}
    if p.exists():
        shutil.copyfile(p, p.with_name(p.name + ".bak"))
        try:
            cur = tomllib.loads(p.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            log.warning("覆盖文件读不了，按空文件改写（原文件在 .bak）：%s（%s）", p, e)
    from . import proactive_ledger as ledger

    for c in patch.get("categories") or []:  # 在设置里打开（或"恢复"）一个类别 = 不再因为 👎 停着
        if c.get("enabled") is True:
            ledger.clear_cooldown(app, c["key"])
    # restore_kinds（以前「恢复静着的类」）：规则删了，旧端发来照收、不做事
    _dont(app, patch)
    if changes:
        design.write_override(REL, design.dump_toml(design.merge(cur, changes), HEADER))  # 写完当场让缓存失效：下面的 settings() 读到的是新值
    out = settings(app)
    try:
        write_block(app, out)
    except OSError as e:  # 偏好文件写不了不影响设置本身（代码按 policy 拦截）
        log.warning("PROACTIVE_PREFERENCES.md 受管块没写上：%r", e)
    app.bus.emit(SETTINGS_UPDATED, out)
    return out


def block_text(app: "App", s: dict) -> str:
    """受管块（A3 PU-16）：设置页选了什么，写给主聊天和投递回合的模型看；按 [locale] 出中文或英文。"""
    en = app.cfg.language == "en"
    off = [CATEGORY_LABELS.get(c["key"], (c["key"], c["key"]))[1 if en else 0] for c in s["categories"] if not c["enabled"]]
    qh = s["quiet_hours"]
    quiet = quiet_window()
    # 他点过「这类事以后不用管」的（和聊天里说过某件事别管了的）：聊天、目标推进、定时任务、主动消息各轮的模型都从这里看到
    mutes = [r["label"] for r in proactive_dont.muted(app.db)]  # 全列，不按条数截
    if en:
        lines = ["## Chosen in Settings", f"- Proactive messages: {'on' if s['enabled'] else 'off'}"]
        if s.get("snooze_until"):
            lines.append(f"- Paused until {time_label(app, s['snooze_until'])}")
        bar = s.get("speak_up", SPEAK_UP_DEFAULT)
        lines.append(f"- What's worth telling: {SPEAK_UP_LABELS[bar][1].lower()}" + (f". {note}" if (note := speak_up_note(bar, True)) else ""))
        cap = "- " + _budget_line(s, True)
        lines += [cap, f"- Quiet hours {qh['start']}–{qh['end']}" + (" (based on when you usually message)" if qh.get("learned") else "")
                  + ": non-urgent messages are held until it ends and sent together, no notifications; urgent ones go through" if quiet else "- No quiet hours"]
        lines.append(f"- Morning summary: {'on' if s['morning']['enabled'] else 'off'}")
        if off:
            lines.append("- Not wanted: " + ", ".join(off))
        if mutes:
            lines.append("- Told you to stop handling these kinds of things (don't work on them or bring them up on your own): " + "; ".join(f'"{x}"' for x in mutes))
    else:
        lines = ["## 在设置里选的", f"- 主动消息：{'开' if s['enabled'] else '关'}"]
        if s.get("snooze_until"):
            lines.append(f"- 暂停到 {time_label(app, s['snooze_until'])}")
        bar = s.get("speak_up", SPEAK_UP_DEFAULT)
        lines.append(f"- 什么算值得说：{SPEAK_UP_LABELS[bar][0]}" + (f"。{note}" if (note := speak_up_note(bar)) else ""))
        cap = "- " + _budget_line(s, False)
        lines += [cap, f"- 安静时段 {qh['start']}–{qh['end']}" + ("（按你平时的作息）" if qh.get("learned") else "")
                  + "：这段时间非紧急的先存着，时段结束合成一条发，不响通知；紧急的照发" if quiet else "- 没有安静时段"]
        lines.append(f"- 晨间汇总：{'开' if s['morning']['enabled'] else '关'}")
        if off:
            lines.append("- 不想收到：" + "、".join(off))
        if mutes:
            lines.append("- 说过以后不用管的这几类事（不主动去做，也不主动来说）：" + "；".join(f"「{x}」" for x in mutes))
    return "\n".join([BLOCK_BEGIN, *lines, BLOCK_END]) + "\n"


def refresh_block(app: "App") -> None:
    """受管块只是给模型看的副本，policy 才是准的：每次主动推送 / 巡检开跑前、聊天里改过这个文件之后按 policy 重写一次；
    没有块（从没在设置里改过、或被整份覆盖删掉）就补上。暂停到期、手改覆盖文件、学到的时段变了都能对上。"""
    try:
        write_block(app, settings(app))
    except OSError as e:
        log.warning("PROACTIVE_PREFERENCES.md 受管块没写上：%r", e)


def prefs_for_model(app: "App") -> str:
    """注入模型的 PROACTIVE_PREFERENCES.md：受管块换成按当前 policy 现算的（不写盘），文件里还没有块就补在末尾。
    这样即使文件里的块过时、被删或改坏，模型读到的设置也总是对的。"""
    cur = app.ws.read(PREFS)
    try:
        blk = block_text(app, settings(app))
    except Exception as e:  # noqa: BLE001 现算失败就原样给
        log.warning("受管块现算失败：%r", e)
        return cur.strip()
    if _BLOCK.search(cur):
        return _BLOCK.sub(lambda _m: blk, cur, count=1).strip()
    return ((cur.rstrip("\n") + "\n\n" if cur.strip() else "") + blk).strip()


def write_block(app: "App", s: dict) -> None:
    """只改两行标记之间的内容，标记外的文字一个字不动；没有块就追加到文末。内容没变不写、不提交。"""
    cur = app.ws.read(PREFS)
    blk = block_text(app, s)
    if _BLOCK.search(cur):
        new = _BLOCK.sub(lambda _m: blk, cur, count=1)
    else:
        new = (cur.rstrip("\n") + "\n\n" if cur.strip() else "") + blk
    if new != cur:
        app.ws.write(PREFS, new, commit_msg="proactive: settings")


# ---------- RPC（proto/CONTRACT.md「主动消息设置」）----------
def _dont(app: "App", patch: dict) -> None:
    """你说过不要的事：撤回（已经到期或不在了的照常跳过）、撤销撤回（过了 10 分钟 → ValueError）、聊天里说的记一条"""
    old = False
    for rid in patch.get("dont_withdraw") or []:
        try:
            old |= proactive_dont.withdraw(app.db, rid)["key"].startswith("cat:")
        except KeyError:
            continue
    for rid in patch.get("dont_undo") or []:
        try:
            old |= proactive_dont.undo(app.db, rid)["key"].startswith("cat:")
        except KeyError:
            raise ValueError(_L(app, "已经过了能撤销的时间", "It's too late to undo that")) from None
    if old:  # 类别冷却变了：给模型看的反馈块跟着改
        from . import proactive_ledger as ledger

        ledger.write_feedback_block(app)
    if d := patch.get("dont"):
        what, said, src = str(d["what"]).strip()[:40], str(d.get("said") or "").strip()[:80], d.get("source") or ""
        if src:
            proactive_dont.add(app.db, "said", proactive_dont.SOURCES[src], label=what, scope="kind", said=said)
        else:  # 只这一件：和点过的「这类事以后不用管」在同一份清单里交给模型，不到期，设置里能撤回
            proactive_dont.add(app.db, "said", what, label=what, scope="one", said=said)


def routes(app) -> "list[Route]":
    async def get(p, conn):
        return settings(app)

    async def upd(p, conn):
        p = p or {}
        # 按常量元组逐个取键：契约导出（contract_export）静态看得见这些键，方法不必进 params_unseen 白名单
        return update(app, {k: p[k] for k in ("budget", "enabled", "snooze_until", "speak_up", "quiet_hours", "morning", "categories",
                                              "restore_kinds", "sources", "dont_withdraw", "dont_undo") if k in p})

    async def watch_gate(p, conn):
        return {"paused": patrol_paused(app)}

    from .proactive_triggers import routes as work_routes  # C1' 工作单：proactive.work.list / get / feedback / reopen

    return [
        Route("proactive.settings", get, owner="U19-proactive", kind="write"),
        Route("proactive.settings.update", upd, owner="U19-proactive", kind="write"),
        Route("app_watch.gate", watch_gate, owner="U19-proactive", kind="read"),
        *work_routes(app),
    ]


# ---------- 工具 proactive.settings（只给主聊天，且只认用户亲口发的可见消息）----------


def tightens_only(app: "App", patch: dict) -> bool:
    """这次改动是不是只会让主动消息变少（按结构化字段判，不看文字）：关总开关、设暂停、挑高值得说的门槛、开安静时段、关晨间汇总、关类别 / 来源、记「别再提」。
    只会收紧的来源校验走 loose 档，有任何一项可能放宽就走 strict 档。"""
    cur = settings(app).get("speak_up", SPEAK_UP_DEFAULT)
    for k, v in patch.items():
        if k == "enabled":
            ok = v is False
        elif k == "snooze_until":  # 只有把暂停延后才算收紧：提前结束、改成过去的时间、清空都是放宽（外来内容里的话不能借这条解除暂停）
            dt = parse_iso(v, tz(app)) if v else None
            cur_sn = snoozed_until(app)
            ok = dt is not None and dt > datetime.now(tz(app)) and (cur_sn is None or dt >= cur_sn)
        elif k == "speak_up":
            ok = v in SPEAK_UP and cur in SPEAK_UP and SPEAK_UP.index(v) <= SPEAK_UP.index(cur)
        elif k == "budget":  # 只往少调才算收紧；调多要走 strict 校验（模型不能自己调高主动消息的量）
            from . import restraint

            lv = v.get("level") if isinstance(v, dict) else v
            ok = restraint.tightens(restraint.level(), lv)
        elif k == "quiet_hours":
            ok = isinstance(v, dict) and set(v) <= {"enabled"} and v.get("enabled") is True
        elif k == "morning":
            ok = isinstance(v, dict) and v.get("enabled") is False
        elif k in ("categories", "sources"):
            ok = isinstance(v, list) and all(isinstance(x, dict) and x.get("enabled") is False for x in v)
        elif k == "dont":
            ok = True
        else:
            ok = False
        if not ok:
            return False
    return True


async def _tool(app, ctx, a):
    a = dict(a or {})
    days = a.pop("snooze_days", None)
    if days is not None:  # 自定：模型说"今天别找我"传 1 天，代码按本地时间算到第 N 天 00:00，免得模型算错时区
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 30:
            return {"error": _L(app, "暂停天数要是 1 到 30 之间的整数", "The number of days to pause must be a whole number from 1 to 30")}
        base = datetime.now(tz(app)).replace(hour=0, minute=0, second=0, microsecond=0)
        a["snooze_until"] = (base + timedelta(days=days)).isoformat(timespec="minutes")
    patch = {k: v for k, v in a.items() if k in ("enabled", "snooze_until", "speak_up", "budget", "quiet_hours", "morning", "categories", "sources", "dont")}
    if not patch:
        return settings(app)
    if err := source_error(app, ctx, "proactivity.settings" if tightens_only(app, patch) else "proactivity.settings.widen", "改主动消息设置"):
        return {"error": err}
    try:
        return {**update(app, patch), "note": _L(app, "你自己建的定时任务和我答应过的提醒不受这些设置影响",
                                                 "Scheduled tasks you set up and reminders I promised aren't affected by these settings")}
    except ValueError as e:
        return {"error": str(e)}


def user_task(app: "App", ctx) -> bool:
    """用户自己建的定时任务的运行回合（R-D10：不受总开关、暂停、安静时段约束）。巡检和系统任务不算。"""
    if ctx.origin != "schedule" or not getattr(ctx, "job_id", None):
        return False
    r = app.db.one("SELECT is_heartbeat FROM tasks WHERE job_id=?", (ctx.job_id,))
    return bool(r) and not r["is_heartbeat"]


def guard_write(ctx, rel: str, app: "App | None" = None) -> None:
    """R-F3：PROACTIVE_PREFERENCES.md、HEARTBEAT.md 只在用户本人驱动的回合可改；投递回合、worker、子 agent、隐藏的后台交回一律拒绝。"""
    if rel in PROTECTED_FILES and (ctx.audience in ("delivery", "worker", "subagent") or (app is None or source_error(app, ctx, "proactivity.preferences_file", "改主动消息偏好文件"))):
        raise PermissionError(_L(app, f"{rel}：只有用户在聊天里亲口要求时才能改", f"{rel}: can only be changed when the user asks for it in the chat"))


def tool_params() -> dict:
    """proactivity.settings 的参数（misc_tools 合进 proactivity 工具的 schema）。"""
    STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
    return {
        "enabled": BOOL, "snooze_until": {**STR, "description": "暂停到这个时间（ISO，带时区）；空串 = 取消暂停"},
        "snooze_days": {**INT, "description": "暂停到本地第 N 天 00:00（1 = 今天剩下的时间）"},
        "speak_up": {**STR, "enum": list(SPEAK_UP), "description": "什么算值得说：urgent 只说要紧的 / worth 值得的才说 / interesting 有意思的也说"},
        "budget": {**STR, "enum": ["few", "normal", "many"], "description": "主动消息多少（滚动 24 小时的条数上限）：few 少 / normal 正常 / many 多；他说「少发点」用 few；只能调少，调多要他本人在设置里改"},
        "quiet_hours": {"type": "object", "properties": {"enabled": BOOL, "start": {**STR, "description": "HH:MM"}, "end": {**STR, "description": "HH:MM"}}},
        "morning": {"type": "object", "description": "晨间汇总开关；关闭后不再合并晨间消息", "properties": {"enabled": BOOL}},
        "categories": {"type": "array", "description": "[{key, enabled}]，key：" + " / ".join(CATEGORY_LABELS),
                       "items": {"type": "object", "properties": {"key": STR, "enabled": BOOL}}},
        "sources": {"type": "array", "description": "从哪些地方主动 [{key, enabled}]，key：" + " / ".join(f"{k} {v[0]}" for k, v in proactive_dont.SOURCE_LABELS.items()),
                    "items": {"type": "object", "properties": {"key": STR, "enabled": BOOL}}},
        "dont": {"type": "object", "description": "他在聊天里说某件事别再提（「快递的事别管了」「周末菜单不用了」）：记进设置页「你说过不要的事」，他能在那里撤回。"
                 "what 用他能认出的几个字；他说的是一整类来源就带 source（以后这类都不主动），只说这一件就不带（30 天后自动消失）",
                 "properties": {"what": STR, "said": {**STR, "description": "他的原话，十几个字以内"},
                                "source": {**STR, "enum": ["", *proactive_dont.SOURCES]}}}}


TOOL_DESC = ("读或改主动消息设置：总开关、暂停、什么算值得说（他说「只说要紧的」用 urgent，「有意思的也告诉我」用 interesting）、主动消息多少 budget（他说「少发点」用 few，只能往少调）、安静时段、晨间汇总、类别。不带设置项是读；带了只改提到的项，返回改后的全部设置，"
             "改完用一句话跟他确认。他一提就改，没提到的项不动。他说某件事别再主动提（「快递的事别管了」）用 dont 记一条，设置页「你说过不要的事」里能撤回；更细的话题偏好（喜欢怎么说、什么时候说）写 PROACTIVE_PREFERENCES.md。"
             "\"今天别找我\"用 snooze_days=1（这几天别打扰：按他说的天数，没说就 3），不要关总开关。他自己建的定时任务、你答应过的提醒不受这些设置影响。")


def _paused(app: "App") -> bool:
    return (not enabled()) or bool(snoozed_until(app))


# 任务模块问「主动是不是关着 / 静音中」：高层把函数登记给低层（模块级、加载即登记，重复登记覆盖），任务模块不再反向 import 这里。
from ..jobs import card as _jobs_card  # noqa: E402

_jobs_card.set_paused_probe(_paused)
