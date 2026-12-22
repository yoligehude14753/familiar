# 首次打开引导的状态（docs/design/onboarding.md / first-run-guide.md §3；2026-12-15 起是 v2 三步导览）：
# 严格三步——`设置 › 数据源`（data_sources）→ `目标`（goals）→ `主要聊天`（chat），一屏一个意思、某步已有答案就跳过、
# 答完立刻落状态、completed 之后永不再出、引导不阻塞主界面。v1 的五屏配置向导（naming / connect / model / permissions / try）
# 已经作废：配置全部归 ModelGate（装完 Core 进聊前的唯一模型闸门），进主界面后只做「这机器现在有什么」的 3 步 Spotlight。
#
# 存哪：跟本仓库既有的「跨端共用的小状态」一样进主机 kv（同 chat/naming.py 的 naming_asked、chat/nav_bar.py 的 nav.bar），
# 端上只做缓存，这里是唯一真相：
#   onboarding.answered      JSON 数组，只会加不会删：用户进过（= 看过）的那几步（只有 data_sources / goals）
#   onboarding.completed_at  引导收尾的时刻（ISO 8601）；它非空就是 completed=true，不另存一个布尔（两份会打架）
#   onboarding.reopened_at   「重新看一遍」的时刻；只用来压住「老用户有历史聊天 → 视为已完成」这条推断（见 completed）
#
# 答案写在哪：data_sources / goals 这两步没有别的子系统可落，进这一步就记进 onboarding.answered（§7-2 lead 裁决：
# 进入某一步即写，不是答完才写——导览是「看过就走」，没有「答」这个动作）。chat 是最后一步，**不写 answered**：
# 它的完成信号只有一个，就是 onboarding.complete。completed 也只由 onboarding.complete 写，别处一律不写。
#
# 用法：view(app) / answer(app, 步 id) / complete(app) / reopen(app) / step_list(state)
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Mapping

from ..store.db import DB

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.onboarding")

VERSION = 2  # 状态与三个方法（state / complete / reopen）的版本号：以后改语义就加一，端上按它拒掉对不上的
STEPS: tuple[str, ...] = ("data_sources", "goals", "chat")  # 严格三步，顺序 = 出步顺序；chat 恒在最后
ANSWERABLE: tuple[str, ...] = STEPS[:-1]  # 会写进 answered 的两步（chat 不写）
LAST_STEP = STEPS[-1]  # 第三步：只由 onboarding.complete 收尾

KV_ANSWERED = "onboarding.answered"
KV_COMPLETED_AT = "onboarding.completed_at"
KV_REOPENED_AT = "onboarding.reopened_at"
KV_FIRST_SCREEN_PENDING = "onboarding.first_screen_pending"
KV_FIRST_SCREEN_SEEN = "onboarding.first_screen_seen"
UPDATED = "onboarding.updated"  # 状态一变就发；payload = 整份 state + change（多端以最早的 completed_at 为准，另一端收到自己收起）


def _iso_now() -> str:
    """UTC、秒级、带 Z 的 ISO 8601（端上直接 new Date(...) 解析，不带微秒和 +00:00 两种写法）。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _raw_answered(app: "App") -> list[str]:
    """存下来的 answered；坏数据当空（不让一条脏字符串把引导整块卡死）。"""
    try:
        v = json.loads(app.db.kv_get(KV_ANSWERED) or "[]")
    except (ValueError, TypeError):
        return []
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def answered(app: "App") -> list[str]:
    """已有答案的那几步，按出步顺序。v1 存在 kv 里的 naming / connect / model / permissions 不再算数（过滤掉），
    但那份记录不删：老版本回退时还读得懂自己的旧数据。"""
    got = set(_raw_answered(app))
    return [s for s in ANSWERABLE if s in got]


def completed_at(app: "App") -> str | None:
    return (app.db.kv_get(KV_COMPLETED_AT) or "").strip() or None


def reopened_at(app: "App") -> str | None:
    return (app.db.kv_get(KV_REOPENED_AT) or "").strip() or None


def has_history_tx(c) -> bool:
    """在调用方写事务里判断是否为老用户，和首条消息入库保持同一提交顺序。"""
    try:
        if c.execute("SELECT 1 AS x FROM messages WHERE session_id='main' AND role='assistant' LIMIT 1").fetchone():
            return True
        return bool(c.execute("SELECT 1 AS x FROM sessions WHERE session_id<>'main' LIMIT 1").fetchone())
    except sqlite3.OperationalError:
        log.warning("onboarding：读历史聊天记录失败，按「没有历史」算", exc_info=True)
        return False


def has_history(app: "App") -> bool:
    """老用户判据（CONTRACT-1plusn §7-3，口径写死在这里，别处不许另立一份）：
    主会话（session_id='main'）里已经有过 **assistant** 消息 → 这台机器真的跑起来过，是老用户；
    或者除主会话之外还有别的会话行（人自己开过第二个会话）→ 也是用过。
    为什么不用「库文件 / 目录存在」这类弱判据：数据库一建、会话表一初始化它们就成立，会把刚装完的新用户误判成老用户，
    后果正好相反——该看导览的人被跳过。
    为什么认 assistant 而不认 user：打字不等于跑起来（装完就问、模型还没连上、回复失败了，那些会话只留下 user 行），
    那些人恰恰是导览最该照顾的；模型真回过话，才说明这一步不用再讲了。
    读库出错（表还没建 / 迁移中）按「没有历史」算：引导状态不许把启动搞坏。"""
    try:
        if app.db.one("SELECT 1 AS x FROM messages WHERE session_id='main' AND role='assistant' LIMIT 1"):
            return True
        return bool(app.db.one("SELECT 1 AS x FROM sessions WHERE session_id<>'main' LIMIT 1"))
    except sqlite3.OperationalError:  # 库 / 表还没就绪：当成没有历史，下一次判断再说（不吞别的错）
        log.warning("onboarding：读历史聊天记录失败，按「没有历史」算", exc_info=True)
        return False


def completed(app: "App") -> bool:
    """引导算不算做完了。两条来源，任一成立就是完成：
    ① completed_at 非空（onboarding.complete 写的）；
    ② 老用户：v1 留下的 completed_at 就是同一个键（**必须继承**，升级后不许把老用户重新弹一遍），
       以及「已经有历史聊天记录」（has_history）——但被 onboarding.reopen 压住时不算（见 reopen）。
    「重新看一遍」之后 completed 必须真的回到 false，否则有历史的老用户永远看不到导览，reopen 就成了空动作。"""
    if completed_at(app) is not None:
        return True
    return reopened_at(app) is None and has_history(app)


def first_screen_pending(app: "App") -> bool:
    return app.db.kv_get(KV_FIRST_SCREEN_PENDING) == "1" and app.db.kv_get(KV_FIRST_SCREEN_SEEN) != "1"


@contextmanager
def _same_tx(c):
    yield c


class _TxKvOwner:
    """把已开的写事务连接交给 DB 的 kv_* 属主方法，不另开或提交事务。"""
    __slots__ = ("_c",)

    def __init__(self, c) -> None:
        self._c = c

    def write(self):
        return _same_tx(self._c)


def first_screen_consume_tx(c) -> bool:
    """随首条可见主聊输入消费资格。后续输入不重复写入。"""
    pending = DB.kv_del_if(_TxKvOwner(c), KV_FIRST_SCREEN_PENDING, "1")
    if c.execute("SELECT 1 AS x FROM kv WHERE key=?", (KV_FIRST_SCREEN_SEEN,)).fetchone() is None:
        DB.kv_set_tx(c, KV_FIRST_SCREEN_SEEN, "1")
    return pending


def suppress_prior_users_first_screen(app: "App") -> None:
    """新版首次启动时抑制老用户的首屏推荐，避免他们清空主聊后误收新用户引导。"""
    with app.db.write() as c:
        pending = app.db.kv_get(KV_FIRST_SCREEN_PENDING)
        seen = app.db.kv_get(KV_FIRST_SCREEN_SEEN)
        if pending == "1" or seen == "1":
            return
        completed = app.db.kv_get(KV_COMPLETED_AT)
        reopened = app.db.kv_get(KV_REOPENED_AT)
        if completed or reopened or has_history_tx(c):
            app.db.kv_set_tx(c, KV_FIRST_SCREEN_SEEN, "1")


def view(app: "App") -> dict:
    """onboarding.state 的返回体：字段固定这四个（version / answered / completed / completed_at），一个不多一个不少。"""
    return {"version": VERSION, "answered": answered(app), "completed": completed(app), "completed_at": completed_at(app)}


def _save_answered(app: "App", steps: list[str]) -> None:
    app.db.kv_set(KV_ANSWERED, json.dumps(list(dict.fromkeys(steps)), ensure_ascii=False))


def answer(app: "App", step: object) -> dict:
    """记一步「看过了」（幂等，重复记不重复加）。返回最新 state。
    data_sources / goals：写进 answered。chat：收下但不写（它的完成信号是 onboarding.complete）——
    端上就算把最后一步也报上来，这里也不报错、不多记一条。别的值：ValueError，什么都不写。
    **写回的是「存下来的全部 + 这一步」，不按 ANSWERABLE 过滤**：v1 留在 kv 里的 naming / connect / model / permissions
    必须原样留着（docs/design/onboarding.md 的口径是「忽略、不删」——老版本回退还要读得懂自己的旧数据）。
    过滤只发生在 answered()（读）那一层，别在写路径上顺手清库。"""
    if not isinstance(step, str) or step not in STEPS:
        raise ValueError("步 id 只能是 " + " / ".join(STEPS))
    out = view(app)
    raw = _raw_answered(app)
    if step == LAST_STEP or step in raw:
        return out
    _save_answered(app, [*raw, step])  # raw 顺序不变，新步追加在末尾；dict.fromkeys 只去重
    out = view(app)
    app.bus.emit(UPDATED, {**out, "change": "answered", "answer": step})
    return out


def complete(app: "App") -> dict:
    """收尾：completed_at 只在空着时写（多端同时收尾以最早的为准），answered 原样保留。幂等。"""
    changed = False
    with app.db.write() as c:
        existing = app.db.kv_get(KV_COMPLETED_AT)
        if not existing:
            reopened = app.db.kv_get(KV_REOPENED_AT)
            seen = app.db.kv_get(KV_FIRST_SCREEN_SEEN)
            is_new_user = not reopened and seen != "1" and not has_history_tx(c)
            app.db.kv_set_tx(c, KV_COMPLETED_AT, _iso_now())
            if is_new_user:
                app.db.kv_set_tx(c, KV_FIRST_SCREEN_PENDING, "1")
            else:
                app.db.kv_del(KV_FIRST_SCREEN_PENDING)
                app.db.kv_set_tx(c, KV_FIRST_SCREEN_SEEN, "1")
            changed = True
    out = view(app)
    if changed:
        app.bus.emit(UPDATED, {**out, "change": "completed"})
    return out


def reopen(app: "App") -> dict:
    """设置里「重新看一遍引导」：把 completed 置回 false、**answered 原样保留** —— 重看从第一步开始走
    （v2 不做中途续播：answered 留着只作记录，不拿来缩短屏数，见 step_list 的「恒为完整三步」）。
    两条都要清：completed_at 清掉；同时写下 reopened_at 压住「有历史聊天记录 = 已完成」这条推断，
    否则有聊天记录的老用户一 reopen 就又被判成已完成，点了等于没点。
    幂等：本来就 completed=false 时什么都不写、也不发事件。"""
    out = view(app)
    if not completed(app):
        return out
    app.db.kv_set(KV_COMPLETED_AT, None)
    app.db.kv_set(KV_REOPENED_AT, _iso_now())
    out = view(app)
    app.bus.emit(UPDATED, {**out, "change": "reopened"})
    return out


def step_list(state: Mapping[str, Any] | None) -> list[str]:
    """该端要出哪几步（Core 侧真相函数；Web 的 lib/onboarding.ts 与 Android 的 OnboardingApi 照同一份表算，单测逐条比对）。

    纯函数：只读入参，不碰 app、不落盘、不看时间。入参 = onboarding.state 的四个字段。
    规则只有两条：completed 为真 → 空表（一屏都不出）；否则**恒为完整三步** `("data_sources", "goals", "chat")`。
    **v2 不做中途续播**（2026-12-15 裁定，Web 与 Android 一致：没做完就从第 1 步重来），所以 `answered` 只当记录，
    不用来缩短屏数——它不能在这里把 `data_sources` 剪掉，否则 Core 说「只剩 chat」而端上从第 1 步开始，两边对不上。
    `answered` 的用处是让端上知道「这一步之前看过没有」（可以给个「再看一遍」的措辞）以及 `onboarding.reopen` 之后
    从哪一步接着讲；决定这次挂不挂导览的始终是 `completed`。
    v1 的端上事实（naming_asked / bound / has_models / unauthorized）不再参与判定：配置归 ModelGate。
    """
    st: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    return [] if st.get("completed") else list(STEPS)
