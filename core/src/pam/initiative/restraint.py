# 主动消息软预算（用户决定 Q12，推翻 11-11~11-13 的「无上限」）：滚动 24 小时内非紧急的主动消息最多几条，少 / 正常 / 多三档（policies/proactive.toml [budget]）。
# 超出的不丢：先存着（held_reason），预算腾出来或安静时段结束后合成一条发（proactive_exits.flush）；紧急（timely / urgent / 结束态）放行；
# 安静时段内站内的非紧急卡先存着；用户连着没理会就降一档（沉默只降档，不静默、不整类关）。
# 不新造系统：计数读已有的 proactive_log（delivered、item_key msg:*），三条主动出口（事件卡 / 投递回合 / 目标 loop 与「等你定」）共用这一个准入。
# 设置页的类别开关（policies/proactive.toml [categories]）也在这里判：出口把自己的类别键（gate）交进来，关着就不发、也不占预算——
# 以前只有 coldstart / studying 各自判了一次，目标进展关掉了照发（0.6.1 修）。出口到类别的对应关系见 proactive_settings.OUTLET_CATEGORY。
# 用法：查完要等（模型回合、await）才发的出口用 restraint.reserve 先占位，发完 settle、没发 release（先查后写会超发，G07-F2）；
# 查完立刻同步发的只读判断用 restraint.hold(app, urgent=False) → (原因, 到什么时候再看) | None；restraint.status(app) → 设置页回显。
from __future__ import annotations

from typing import TYPE_CHECKING

from ..store.db import now
from . import push_log as ledger
from . import quiet_hours as ps

if TYPE_CHECKING:
    from ..app import App

LEVELS = ("few", "normal", "many")
LEVEL_LABELS = {"few": ("少", "Fewer"), "normal": ("正常", "Normal"), "many": ("多", "More")}
DEFAULT_LEVEL = "normal"
DEFAULT_TIERS = {"few": 3, "normal": 6, "many": 12}
# 目标 loop 里算「收尾 / 出事」的几种状态：放行（用户等的就是这一句）
PASS_STATES = ("done", "stuck", "failing", "deadline")
# 存着的原因（flush 靠它认出「该合并发」的那几张）
BUDGET_HELD = "已到主动消息预算，先存着"
QUIET_HELD = "安静时段，先存着"
# 这一类在设置里关着：不发、也不存着等——关掉就是不想收到（和预算 / 安静的「先存着」不是一回事，所以不进 RESTRAINT_HELD）
CATEGORY_HELD = "这一类在设置里关着"
RESTRAINT_HELD = (BUDGET_HELD, QUIET_HELD)


def level() -> str:
    v = str(ps.pol().get("budget.level", DEFAULT_LEVEL))
    return v if v in LEVELS else DEFAULT_LEVEL


def tier_limit(lv: str) -> int:
    try:
        n = int(ps.pol().get(f"budget.tiers.{lv}", DEFAULT_TIERS[lv]))
    except (TypeError, ValueError):
        n = DEFAULT_TIERS[lv]
    return max(n, 1)


def window_s() -> float:
    try:
        return max(float(ps.pol().get("budget.window_hours", 24)), 1.0) * 3600
    except (TypeError, ValueError):
        return 24 * 3600.0


def silence_streak(app: "App") -> int:
    """连着几条主动消息没被理会（👎 也算）；只是事实，下面据此降一档。"""
    return int(ledger.feedback_state(app).get("streak") or 0)


def effective_level(app: "App") -> str:
    """设置里选的档；连着没理会 ≥ budget.silence_streak 条就降一档（少已是最低就不动）。0 = 不按沉默降档。"""
    lv = level()
    try:
        k = int(ps.pol().get("budget.silence_streak", 4))
    except (TypeError, ValueError):
        k = 4
    if k > 0 and lv != LEVELS[0] and silence_streak(app) >= k:
        return LEVELS[LEVELS.index(lv) - 1]
    return lv


RESERVED = "reserved"  # 占了位、还在投递的那一条（reserve 写，settle / release 收）
RESERVE_TTL_S = 600  # 进程崩了留下的占位行：这么久之后不再算，不用另开清理任务
# 占预算的行：投递出去的，加上还在投递、没超时的占位
_COUNTED = (f"(l.outcome='delivered' OR (l.outcome='{RESERVED}' AND l.created_at>=?)) AND l.item_key LIKE 'msg:%' AND COALESCE(l.priority,'') NOT IN ('urgent','high')"
            " AND l.created_at>=? AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.message_id=l.message_id AND m.meta LIKE '%\"test\": true%')")


def _counted_args() -> tuple[float, float]:
    t = now()
    return t - RESERVE_TTL_S, t - window_s()


def used(app: "App") -> int:
    """滚动窗口里已占预算的主动消息条数：投递出去的（msg:*，合并的多件算 1）和正在投递的占位，不含紧急 / timely 的、测试注入的。"""
    return app.db.one(f"SELECT COUNT(*) AS n FROM proactive_log l WHERE {_COUNTED}", _counted_args())["n"]


def limit(app: "App") -> int:
    return tier_limit(effective_level(app))


def _oldest_expiry(app: "App") -> float | None:
    """最早占预算的那条什么时候滑出窗口（预算腾出一个位子的时间）。"""
    r = app.db.one(f"SELECT MIN(l.created_at) AS t FROM proactive_log l WHERE {_COUNTED}", _counted_args())
    return (float(r["t"]) + window_s()) if r and r["t"] else None


def _quiet(app: "App") -> tuple[str, float | None] | None:
    if bool(ps.pol().get("budget.hold_in_quiet", True)) and ps.in_quiet(ps.now_local(app)):
        return QUIET_HELD, ps.quiet_end_after(ps.now_local(app)).timestamp()
    return None


def category_gate(app: "App", gate: str | None) -> tuple[str, float | None] | None:
    """类别开关这一维：gate 是出口的类别键（proactive_settings.OUTLET_CATEGORY），空 / 没登记 = 不受它管。
    关着返回 (CATEGORY_HELD, None)——不是等时间，是等设置变；各出口共用这一个谓词，别再各写一份。"""
    if not gate:
        return None
    from . import proactive_settings as ps

    return None if ps.category_on(gate) else (CATEGORY_HELD, None)


def hold(app: "App", urgent: bool = False, gate: str | None = None) -> tuple[str, float | None] | None:
    """只读地看这一条（或这一批合成的一条）现在能不能进对话。类别关着不发（连 urgent 也不发）；urgent 放行预算与安静时段；
    安静时段先存着到时段结束；超过滚动预算先存着到最早一条滑出窗口。
    挡着返回 (原因, 到什么时候再看)。查完到发出之间要等（模型回合、await）的出口不能用它，用 reserve。"""
    if g := category_gate(app, gate):
        return g
    if urgent:
        return None
    if q := _quiet(app):
        return q
    if used(app) >= limit(app):
        return BUDGET_HELD, _oldest_expiry(app)
    return None


def reserve(app: "App", key: str, *, urgent: bool, priority: str | None,
            category: str | None, run_id: str | None, gate: str | None = None,
            fp: str | None = None, fp_text: str | None = None) -> tuple[int | None, tuple[str, float | None] | None]:
    """先占位再投递：数预算和写一行 reserved 在同一个写事务里，几个出口同时来也只有空位那么多条能占上。
    返回 (slot, None)；挡着返回 (None, (原因, 到什么时候再看))。占上之后必须 settle（投递有了结果）或 release（没发）。
    urgent 不看预算也不看安静时段，照样占一行（priority 是 urgent / high 时不计数），收尾走同一条路。
    run_id 仅关联主动投递的运行，其他出口显式传 None。
    gate：类别键（category 是记账用的章节字母，两者不是一回事）；类别关着直接挡回去，不写占位、不占预算。"""
    if g := category_gate(app, gate):
        return None, g
    if not urgent and (q := _quiet(app)):
        return None, q
    cap = limit(app)
    with app.db.write() as c:
        if not urgent and c.execute(f"SELECT COUNT(*) FROM proactive_log l WHERE {_COUNTED}", _counted_args()).fetchone()[0] >= cap:
            full = True
        else:
            full = False
            cur = c.execute("INSERT INTO proactive_log(item_key,outcome,priority,reason,created_at,category,run_id,fp,fp_text) VALUES(?,?,?,?,?,?,?,?,?)",
                            (f"msg:{key}", RESERVED, priority, "", now(), category or "G", run_id, fp, fp_text))
            slot = cur.lastrowid
    if full:
        return None, (BUDGET_HELD, _oldest_expiry(app))
    return slot, None


def settle(app: "App", slot: int, outcome: str, message_id: str | None, *, priority: str | None,
           reason: str = "", key: str | None = None) -> None:
    """占位那一行写上投递结果（delivered / nothing_to_do / failed …）；只有 delivered 继续占预算。key：发出后才知道的完整记账键（带消息 id）。"""
    with app.db.write() as c:
        c.execute("UPDATE proactive_log SET outcome=?, message_id=?, reason=?, priority=COALESCE(?, priority), item_key=COALESCE(?, item_key) WHERE id=? AND outcome=?",
                  (outcome, message_id, reason[:500], priority, f"msg:{key}" if key else None, slot, RESERVED))


def release(app: "App", slot: int) -> None:
    """占了位却没发（被用户开口抢先、出错）：删掉这一行，把位子还回去。"""
    with app.db.write() as c:
        c.execute("DELETE FROM proactive_log WHERE id=? AND outcome=?", (slot, RESERVED))


def recent(app: "App", days: int = 7) -> list[dict]:
    """频率基线（S-25）：最近 days 个本地日，每天发出的主动消息（delivered, 不含测试注入）、其中紧急的、先存着的次数、被忽略的（24 小时没理，👎 也算）。新的在前。
    改任何档位数值前先看 7 天基线（克制 C1）；只读，不写任何东西。"""
    from datetime import timedelta

    start = ps.now_local(app).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    rows = app.db.all("SELECT l.id, l.outcome, l.priority, l.message_id, l.feedback, l.created_at FROM proactive_log l WHERE l.created_at>=? AND (l.outcome='held' OR (l.outcome='delivered' AND l.item_key LIKE 'msg:%'))"
                      " AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.message_id=l.message_id AND m.meta LIKE '%\"test\": true%') ORDER BY l.id DESC LIMIT 2000", (start.timestamp(),))
    out: dict[str, dict] = {}
    for r in rows:
        d = ps.now_local(app).fromtimestamp(r["created_at"], ps.tz(app)).strftime("%Y-%m-%d")
        x = out.setdefault(d, {"day": d, "delivered": 0, "urgent": 0, "held": 0, "ignored": 0})
        if r["outcome"] == "held":
            x["held"] += 1
            continue
        x["delivered"] += 1
        x["urgent"] += 1 if (r["priority"] or "") in ("urgent", "high") else 0
        x["ignored"] += 1 if ledger.signal(app, r) in ("ignored", "neg") else 0
    return sorted(out.values(), key=lambda x: x["day"], reverse=True)


def status(app: "App", with_recent: bool = False) -> dict:
    """设置页回显：档位、实际生效的档（沉默降档后可能比选的低）、窗口里已用 / 上限；with_recent：再带最近 7 天的逐日基线（recent）。"""
    eff = effective_level(app)
    out = {"level": level(), "effective": eff, "limit": tier_limit(eff), "used": used(app), "window_hours": int(window_s() // 3600),
           "tiers": {k: tier_limit(k) for k in LEVELS}, "quiet_hold": bool(ps.pol().get("budget.hold_in_quiet", True))}
    if with_recent:
        out["recent"] = recent(app)
    return out


def tightens(cur: str, new: str) -> bool:
    """档位只往少调（不高于现在）才算收紧：模型借聊天调高档位要走 strict 校验（proactive_settings.tightens_only）。"""
    return new in LEVELS and cur in LEVELS and LEVELS.index(new) <= LEVELS.index(cur)

