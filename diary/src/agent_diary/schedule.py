# 每日定时：本地时间 at（默认 22:00，Today 的 generatedAt 都是 14:00Z=北京 22:00）写当天日记；
# 启动时补写最近 catchup_days 天里漏掉的。用法：task = asyncio.create_task(run_daily(gen, "owner"))
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from .generator import DiaryGenerator

log = logging.getLogger("agent_diary")


async def catch_up(gen: DiaryGenerator, owner: str, days: int) -> None:
    now = datetime.now(gen.tz)
    for i in range(days, 0, -1):
        day = (now - timedelta(days=i)).date().isoformat()
        try:
            await gen.generate(owner, day)
        except Exception as e:  # 上游偶发 5xx，不影响后续天
            log.warning("diary catch-up %s failed: %s", day, e)


async def write_scheduled(gen: DiaryGenerator, owner: str, day: str, overwrite: bool = False):
    """到点写当天日记。默认不覆盖：当天已有的那篇（包括他手动生成、手动改过的）原样留着（用户决定 D-PRO-31：取消到点 force=True 覆盖）；overwrite=True 才按全天对话重写。"""
    return await gen.generate(owner, day, force=overwrite)


async def run_daily(gen: DiaryGenerator, owner: str, at: str = "22:00", catchup_days: int = 7, overwrite: bool = False) -> None:
    await catch_up(gen, owner, catchup_days)
    hh, mm = map(int, at.split(":"))
    while True:
        now = datetime.now(gen.tz)
        nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        day = nxt.date().isoformat()
        try:
            d = await write_scheduled(gen, owner, day, overwrite)
            log.info("diary %s: %s", day, "written" if d else "no conversation")
        except Exception as e:
            log.warning("diary %s failed: %s", day, e)
