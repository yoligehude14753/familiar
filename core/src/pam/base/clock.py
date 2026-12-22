# 时钟注入（沙箱冻结）：评测核要把「今天」固定在某一天，否则用例里写死的日期每天自动腐烂
# （MM08 期望「12月9日」、MM09 写死 12-04；真实时钟 12-07 时模型答 12-16 / 12-07，被判错——不是产品答错，是尺子在动）。
#
# 三条规矩（产品侧最小侵入）：
#   1) 只有 PAM_TEST_MODE=1 **且** PAM_TEST_NOW 能解析时才冻结；两个条件缺一个都走系统时钟。
#      只设 PAM_TEST_NOW 不设 MODE 不生效：一个环境变量不该能改线上的钟。
#   2) PAM_TEST_NOW 认 ISO 8601：带偏移（2026-12-04T10:00:00+08:00）、带 Z、或裸本地时间（按调用方 tz 补）。
#   3) 判断只写在 frozen_now / now_local / window_now 三个函数里（别在调用点再抄一份 env 判断）。调用点按「模型看到的今天」挑：
#      接了：tools/date.now_local、guard/safety.now_text（本轮上下文的「现在」）、safety.time_tag（消息时间标签，
#      只进发给模型的消息、不入库）、safety.readable_time 的「今天」、initiative/quiet_hours.now_local（主动链路的
#      「今天」都从它出去：proactive_settings.now_local / ps.today / clock_text / day_start / push._quiet）。
#      检索窗口（「最近 N 小时 / N 天」往回推的基准）走 window_now：tools/context.fetch、tools/context.notifications、
#      ingest/agent_recent（context.agent_sessions）。窗口是「模型看到的现在」往回数，不是库里真实写入的钟。
#      刻意没接：store.db.now 与 mem.memory / mem.diary 的时间戳、safety.iso_local 写的入库时间、feeds / tasks 的
#      取数日键——那些是数据完整性与审计口径，冻了记忆的时态实验就一起失效。
from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime, tzinfo

MODE_ENV = "PAM_TEST_MODE"
NOW_ENV = "PAM_TEST_NOW"


def frozen_now(tz: tzinfo | None = None) -> datetime | None:
    """注入的冻结时间；没注入、模式没开、或 PAM_TEST_NOW 认不出 → None（调用方走系统时钟，不抛）。"""
    if (os.environ.get(MODE_ENV) or "").strip() != "1":
        return None
    raw = (os.environ.get(NOW_ENV) or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None  # 写了但拼错：按「没注入」处理——跑批不该因为一个错时间起不来
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz) if tz is not None else dt


def now_local(tz: tzinfo | None = None) -> datetime:
    """用户所在地时区的「现在」：注入生效时是冻结时间，否则就是 datetime.now(tz)（生产语义一字不差）。"""
    frozen = frozen_now(tz)
    return frozen if frozen is not None else datetime.now(tz)


def window_now(tz: tzinfo | None = None) -> float:
    """「检索窗口」（最近 N 小时 / N 天）往回推的基准时刻，epoch 秒——和库里 created_at / observed_at 同一把尺。

    为什么单独一个函数：窗口是「模型看到的现在往回数多久」，它必须跟着注入的时态走。评测核把「今天」冻在
    2026-12-09T09:00 时，真实系统钟可能已经是当天 19:35——用真实 now 算 `since_hours=2` 的窗口会是 17:35~19:35，
    刚注入到 08:41 的那条通知一条都查不到（v2 Reference 族整族塌）。窗口用冻结时间、入库用真实时间，两边各守一条口径。
    注入生效时返回 now_local(tz)（冻结时间）；没注入 / 没开 PAM_TEST_MODE 时等于 time.time()（生产语义一字不差）。

    不要拿它写库：store.db.now 的时间戳是数据完整性与审计口径（observations.observed_at / created_at、messages.created_at、
    diary、feeds 日键、tasks 排期），冻了记忆与主动链路的时态实验一起失效。窗口判断用它，入库 / 排序 / 审计仍用 now()。
    """
    return now_local(tz).timestamp()


def scheduler_now(fallback: Callable[[], float] | None = None) -> float:
    """**调度判断**用的「现在」（epoch 秒）：冻结生效时是冻结那一刻，否则 time.time()。

    为什么调度要单独一个入口：用户说的「明天 9:45」是相对**模型看到的今天**说的，调度器把它算成
    哪一刻、以及「这个点过没过」这两个判断必须用同一把尺。评测核把今天冻在 2026-12-09T09:00、而机器
    真实钟是 12-12 时，`store.db.now()` 会把 12-10 09:45 判成「一次性任务的时间已过期」——6J 两条线都
    报「这台机器的时钟现在是 12 月 12 日」就是这么来的（不是模型编的，也不是产品不会建提醒）。

    与 window_now 同一把尺（冻结优先），区别只在语义：window_now 给检索窗口往后数，这里给
    「下次触发 / 到点 / 一次性过期 / 错过点」判时间。**不要拿它写库**：created_at / updated_at /
    started_at / ready_at 仍是 store.db.now() 的真实时间，审计口径不动。

    没冻结时用 `fallback()`（给了的话）而不是 time.time()：调度侧的调用方（tasking/tasks、tasking/loops）
    已有自己的真实钟入口 `store.db.now`，测试里 `monkeypatch.setattr(tasks, "now", ...)` 是长期在用的口子，
    传进来就仍然生效；目录默认值仍是 time.time()，两者在生产上同一个钟。
    """
    frozen = frozen_now()
    if frozen is not None:
        return frozen.timestamp()
    return time.time() if fallback is None else float(fallback())
