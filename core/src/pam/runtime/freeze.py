# 恢复 / 重置进行中冻结（docs/design/account-data.md「恢复与重置」）：从开始做备份到换完库、重建完，整个过程里
#   - 不起新回合：用户新发的消息先留在内存里排着（不入库：库马上要被整份换掉），换完按原顺序照常送进聊天；其他来源的回合在 run_turn 门口等；
#   - 定时任务、目标 loop 不认领（调度器这一拍跳过）；后台作业（摘要、读图、整理、复核、主动产出、手机交回）经 app.background 的闸停下；
#   - 换库前已在半路的后台活：放开后发现数据已换（epoch 变了）就在下一步让路收工，不把旧数据算出来的东西写进新库。
#   - 排着的消息另记一份在数据目录 QUEUE（不在库里、不进备份）：换到一半 Core 被杀，下次启动网关起来后由 resume 接着送（G-D30-28 / N-D30-08）。
# 用法：async with app.freeze.hold("import"): ...；app.freeze.on()；await app.freeze.wait()；app.freeze.epoch；启动时 await app.freeze.resume(rpc)
from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.freeze")
FREEZE_UPDATED = "data.freeze"
QUEUE = "data-op-queue.jsonl"


class Freeze:
    def __init__(self, app: "App", db, cfg, bus):
        self.app, self.db, self.cfg, self.bus = app, db, cfg, bus
        self.reason: str | None = None
        self.epoch = 0  # 每换一次库 +1：半路停下的后台活据此判断手里的数据是不是旧的
        self._clear = asyncio.Event()
        self._clear.set()
        self.held: list[tuple[dict, object, object]] = []  # (chat.stream 的 params, conn, rpc)

    def on(self) -> bool:
        return self.reason is not None

    async def wait(self) -> None:
        while self.reason is not None:
            await self._clear.wait()

    def hold(self, reason: str) -> "_Hold":
        return _Hold(self, reason)

    def _start(self, reason: str) -> None:
        self.reason = reason
        self._clear.clear()
        self.bus.emit(FREEZE_UPDATED, {"frozen": True, "reason": reason})

    async def _end(self, swapped: bool) -> None:
        if swapped:
            self.epoch += 1
        self.reason = None
        self._clear.set()
        self.bus.emit(FREEZE_UPDATED, {"frozen": False})
        held, self.held = self.held, []
        for p, conn, rpc in held:  # 排着的消息按原顺序送进聊天：会话已不在（重置 / 换成了别的数据）的改进主聊天
            await self._send(p, conn, rpc)
        self._queue_file().unlink(missing_ok=True)

    def _queue_file(self):
        return self.cfg.data_dir / QUEUE

    async def _send(self, p: dict, conn, rpc) -> None:
        try:
            if self.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (p["client_message_id"],)):
                return  # 上次送到一半被杀：已经进了聊天的不再送
            sid = p.get("session_id")
            if sid:
                try:
                    self.app.session_store.session(sid)
                except KeyError:
                    p = {**p, "session_id": None}
            await rpc.route("chat.stream").fn(p, conn)
        except Exception:  # 一条没送进去不挡后面的
            log.exception("恢复 / 重置后送排着的消息失败")

    async def resume(self, rpc) -> int:
        """Core 启动、网关起来后：上次冻结时排着、没来得及送的消息照原顺序送进聊天（发的那台已断开，回复照常在聊天里）。回送了几条。"""
        f = self._queue_file()
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            return 0
        f.unlink(missing_ok=True)
        n = 0
        for line in lines:
            try:
                p = json.loads(line)
            except ValueError:
                continue
            if isinstance(p, dict) and p.get("client_message_id"):
                await self._send(p, None, rpc)
                n += 1
        if n:
            log.warning("接着送上次恢复 / 重置中断时排着的 %d 条消息", n)
        return n

    def queue_chat(self, p: dict, conn, rpc) -> dict:
        """chat.stream 在冻结中：留在内存里，回执照常（端上按 client_message_id 认气泡）。"""
        from ..store.db import new_id

        p = {**p, "client_message_id": p.get("client_message_id") or new_id("msg")}
        self.held.append((p, conn, rpc))
        try:
            with open(self._queue_file(), "a", encoding="utf-8") as f:
                f.write(json.dumps(p, ensure_ascii=False) + "\n")
        except OSError:
            log.warning("排着的消息没能另记到 %s：Core 中途被杀就接不上", QUEUE)
        return {"message_id": p["client_message_id"], "session_id": p.get("session_id"), "queued": True}


class _Hold:
    def __init__(self, fz: Freeze, reason: str):
        self.fz, self.reason = fz, reason
        self.swapped = False  # 调用方换过库就置 True：放开时 epoch +1

    async def __aenter__(self) -> "_Hold":
        self.fz._start(self.reason)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.fz._end(self.swapped)


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("freeze.resume", "U12-data-lifecycle", "listen", lambda app, ctx: app.freeze.resume(ctx.gw.rpc), after=("gateway.runner", "hybrid.start"), needs_gateway=True)]
