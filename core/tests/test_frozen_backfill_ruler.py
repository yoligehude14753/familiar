# 剩下两把「真钟 − 冻结钟」的尺：proactive_triggers._fresh()（SQL 条件 created_at−observed_at<=…）与
# proactive_settings.backfilled()（triggers.claim_fresh_minutes）。两处都是**回填检测**：新装 / 重装 / 换 Core / 设备重连时
# 把旧照片、旧 claim 当新事件（2026-11-15 线上那条「2024 年的截图被当成今天的新事」就是它）。
#
# 病灶（和 fresh_event / material_from_read 修过的是同一类）：created_at 是入库时刻（store.db.now，真实钟，冻不得——审计口径），
# observed_at 是那件事发生的时刻，评测核按**冻结的今天**写（golden/run_full 的 _iso_ms(fixture 时间)）。冻结时钟下两者的差
# 被「真实钟 − 冻结钟」整段污染：12-04 的用例跑在 12-13 的机器上，每条材料都差出 9 天 → 全判回填，材料族 / 新背景族零触发。
#
# 修法（只在冻结时钟生效时换尺，生产一字不动）：
#   没冻结：created_at − observed_at（= 采集落后多久；阈值 media_fresh_minutes / material_fresh_minutes / claim_fresh_minutes 不变）
#   冻结：  window_now() − observed_at（与 fresh_event / material_from_read 同一把尺；window_now 冻结时 = 冻结时间）
# 阈值不变是关键：冻结时间下「真的旧材料」（30 天前的相册、400 天前的邮件 / 截图）照样被判回填，不是一律放行。
#
# 跑：core/.venv/bin/python -m pytest tests/test_frozen_backfill_ruler.py -q
from __future__ import annotations

import time
from datetime import datetime

from pam.base import clock
from pam.initiative import proactive_settings as ps

DAY = 86400
# 和评测核一样冻在**过去**：12-04 的用例跑在 12-13 的机器上（差 9 天）。从当前钟往回推，用例不随日期腐烂。
FROZEN_TS = time.time() - 9 * DAY
FROZEN = datetime.fromtimestamp(FROZEN_TS).astimezone().isoformat(timespec="seconds")
BASE = "[triggers]\ndebounce_seconds = -1\n"
FRESH_SQL = "created_at-observed_at<=CASE WHEN source IN (?) THEN ? ELSE ? END"  # 改动前逐字（相册源也是参数）


def _freeze(monkeypatch) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", FROZEN)


def _thaw(monkeypatch) -> None:
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NOW", raising=False)


def _policy(app, body: str) -> None:
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body)


def _obs(app, oid: str, source: str, kind: str, text: str, observed_at: float, created_at: float) -> None:
    """直接插一行观察（同 test_proactive_triggers.obs）：时间戳自己给，不经端上上报。"""
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                  (oid, source, kind, observed_at, "[]", oid, created_at))
        c.execute("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", (oid, text))


def _claim(app, cid: str, text: str, observed_at: float | None, created_at: float) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,run_id,created_at,origin,observed_at,quote) VALUES(?,?,?,?,?,?,?,?,?)",
                  (cid, "event", text, "kept", "run_" + cid, created_at, "image:android.screenshots", observed_at, ""))
    app.proactive._cols.clear()


def _keys(app) -> set[str]:
    return {r["key"] for r in app.db.all("SELECT key FROM proactive_triggers")}


# ─────────── ① 生产（不冻结）：逐字不变 ───────────
def test_proactive_fresh_sql_and_args_are_untouched_without_frozen_clock(app, monkeypatch):
    """尺子还是 created_at−observed_at：SQL 文本和参数与改动前逐字相同（回填检测靠的就是「入库时刻 − 发生时刻」）。"""
    _thaw(monkeypatch)
    sql, args = app.proactive._fresh()
    assert sql == FRESH_SQL
    assert args == ("android.photos", 604800.0, 3600.0)  # media_fresh_minutes 10080′ / material_fresh_minutes 60′


def test_proactive_backfilled_measures_ingest_lag_without_frozen_clock(app, monkeypatch):
    """没冻结：看的是入库滞后，不是「这件事离现在多久」。400 天前发生、当时就入库的那条不算回填——
    这正是要保住的生产语义（cursors 只扫 created_at 之后的，历史本来不会被重扫）。"""
    _thaw(monkeypatch)
    old = time.time() - 400 * DAY
    assert ps.backfilled(old, old + 10) is False
    assert ps.backfilled(time.time() - 30 * DAY, time.time()) is True
    assert ps.backfilled(None, time.time()) is False and ps.backfilled(old, None) is False


def test_proactive_no_freeze_window_now_is_wall_clock(monkeypatch):
    """_fresh() 换尺只看冻结是否生效：没冻结时 window_now() 就是真实钟，不会偷偷把生产改成「按年龄判」。"""
    _thaw(monkeypatch)
    assert abs(clock.window_now() - time.time()) < 2.0


# ─────────── ② 冻结时钟：新发生的材料 / 新背景照样进得来 ───────────
def test_frozen_clock_new_material_still_counts(app, monkeypatch):
    """冻在 9 天前跑：新发生（冻结时间下 5 分钟前）的材料是真材料，不能被 created_at 的真钟差判成回填。"""
    _policy(app, BASE)
    _freeze(monkeypatch)
    real = time.time()
    app.proactive._set_cursor(obs=real - 3600)
    _obs(app, "o_new", "mac.fs", "file.meta", "~/Documents/报销制度 2026 版.md", observed_at=FROZEN_TS - 300, created_at=real)
    row = app.db.one("SELECT created_at, observed_at FROM observations WHERE id='o_new'")
    assert row["created_at"] - row["observed_at"] > 60 * 60  # 老尺子会判成回填——这就是病灶本身
    assert app.proactive.collect() == 1


def test_frozen_clock_new_background_claims_still_count(app, monkeypatch):
    """同一个冻结口径也管新背景：5 分钟前的 claim 照常触发一次整理，400 天前的旧截图留在记忆里不当新背景。"""
    _policy(app, BASE)
    _freeze(monkeypatch)
    real = time.time()
    _claim(app, "clm_new", "他昨天说要换工作", FROZEN_TS - 300, real)
    app.proactive._set_cursor(claims=real - 3600)
    assert app.proactive._collect_claims() == 1
    assert _keys(app) == {"claims:run_clm_new"}


# ─────────── ③ 反例：冻结时钟下「旧事件当新事件」必须仍然被挡住 ───────────
def test_frozen_clock_old_material_is_still_not_new(app, monkeypatch):
    """反例（不许误触发）：冻在 9 天前，材料上那件事发生在更早——400 天前的邮件、30 天前的相册（超出相册 7 天窗口）。
    两个时间戳都齐、窗口也很宽，换的是尺不是阈值：它们仍然不是「新发生」。"""
    _policy(app, BASE)
    _freeze(monkeypatch)
    real = time.time()
    app.proactive._set_cursor(obs=real - 3600)
    _obs(app, "o_mail", "mac.mail", "mail.message", "2024 年那封旧邮件", observed_at=FROZEN_TS - 400 * DAY, created_at=real)
    _obs(app, "o_album", "android.photos", "photo", "相册新增：30 天前的旧照片", observed_at=FROZEN_TS - 30 * DAY, created_at=real)
    sql, args = app.proactive._fresh()
    assert app.db.one(f"SELECT COUNT(*) AS n FROM observations WHERE {sql}", args)["n"] == 0
    assert app.proactive.collect() == 0 and _keys(app) == set()


def test_frozen_clock_backfilled_claims_still_background(app, monkeypatch):
    """反例：冻结时钟下，400 天前的旧截图仍然是回填（只当背景），不会因为换了尺就变成「今天该知道的新背景」。"""
    _policy(app, BASE)
    _freeze(monkeypatch)
    real = time.time()
    _claim(app, "clm_old", "示例用户收到示例同事发的 pptx，要求明天下午交", FROZEN_TS - 400 * DAY, real)
    app.proactive._set_cursor(claims=real - 3600)
    assert app.proactive._collect_claims() == 0 and _keys(app) == set()
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_old'")["status"] == "kept"  # 记忆还在，只是不触发


def test_frozen_proactive_backfilled_switches_ruler_but_keeps_threshold(app, monkeypatch):
    """两处入口的纯函数面：冻结时比 window_now()−observed_at，阈值仍是 claim_fresh_minutes=10080′；缺时间照旧算新发生。"""
    _policy(app, BASE)
    _freeze(monkeypatch)
    real = time.time()
    assert ps.backfilled(FROZEN_TS - 8 * DAY, real) is True  # 8 天 > 7 天窗口：旧材料
    assert ps.backfilled(FROZEN_TS - 6 * DAY, real) is False  # 6 天 ≤ 7 天：相册 / 重连回填窗口内，照旧算新
    assert ps.backfilled(FROZEN_TS - 300, real) is False
    assert ps.backfilled(None, real) is False and ps.backfilled(FROZEN_TS - 300, None) is False
