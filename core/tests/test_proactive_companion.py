# 陪伴层主动性（companion/design.md §4、§6 #5–#8）：默认 HEARTBEAT、目标停滞、承诺扫描 A/B/C、事件指纹去重、预算调度
# （不按条数、不等打开）、安静时段学习与 USER.md 时区、反馈退避与 👎 冷却、compose 两项皆空 drop、晨间合并、小分享门控。
# 现存用例：只剩安静时段学习（用户亲自设置优先、USER.md 时区）。其余项的测试已随对应实现改写或删除。
# 跑：cd core && uv run pytest tests/test_proactive_companion.py
from __future__ import annotations

import time
from datetime import datetime, timedelta

from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401  autouse 夹具，靠导入名生效

from pam.initiative import proactive_settings as ps
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


def msg(app, text: str, ts: float, role: str = "user", sid: str | None = None, meta: str = "{}") -> str:
    mid = f"m{int(ts * 1000)}{role[0]}"
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (mid, sid or app.session_store.main_session_id(), role, text, meta, ts))
    return mid


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def test_learned_quiet_window_and_user_timezone(app):
    tz = app.tasks.tz
    base = datetime.now(tz).replace(minute=10, second=0, microsecond=0)
    for d in range(1, 10):  # 每天 9 点到 次日 1 点都发消息，1–9 点没有
        for h in list(range(9, 24)) + [0]:
            msg(app, "x", (base - timedelta(days=d)).replace(hour=h).timestamp())
    assert ps.learn_quiet(app) == (60, 9 * 60) and ps.quiet_window() == (60, 9 * 60)
    assert "安静时段 01:00–09:00（按他平时的作息）" in ps.summary(app)
    ps.update(app, {"quiet_hours": {"start": "22:30", "end": "07:00"}})  # 用户亲自定的优先
    assert ps.quiet_window() == (22 * 60 + 30, 7 * 60)
    app.ws.write("USER.md", "# USER\n时区：America/New_York\n")
    assert str(ps.tz(app)) == "America/New_York"


# ---------- #8 反馈：沉默不算拒绝，只有 👎 冷却挡类别 ----------
def _ignored(app, n: int, start: int = 0) -> None:
    old = time.time() - 2 * 86400  # 早于 ignored_hours（24）：都算没回
    with app.db.write() as c:
        for i in range(start, start + n):
            c.execute("INSERT INTO proactive_log(run_id,item_key,outcome,created_at) VALUES('r',?,'delivered',?)", (f"msg:i{i}", old + i))

