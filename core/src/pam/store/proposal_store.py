# 「提议 + 用户确认」的共用存取：提议列表是一个 JSON 数组，只留最近 keep 条。
# 用法：STORE = ProposalStore(read, write, keep=30)；read(app) 返回原始文本，write(app, 文本) 存回——kv 键归属主模块
# （mem.agents_proposals、tasking.loop_proposals），它们在 read / write 里自己读写；这里不碰 kv。
# STORE.load(app) / save(app, items) / pending(app) / get(app, pid) / dismiss(app, pid)。
from __future__ import annotations

import json
from collections.abc import Callable

from .db import now


class ProposalStore:
    def __init__(self, read: Callable[..., str | None], write: Callable[..., None], keep: int = 30):
        self.read = read
        self.write = write
        self.keep = keep

    def load(self, app) -> list[dict]:
        try:
            value = json.loads(self.read(app) or "[]")
        except ValueError:
            return []
        return value if isinstance(value, list) else []

    def save(self, app, items: list[dict]) -> None:
        self.write(app, json.dumps(items[-self.keep:], ensure_ascii=False))

    def pending(self, app) -> list[dict]:
        return [item for item in self.load(app) if item.get("status") == "pending"]

    def get(self, app, proposal_id: str) -> dict | None:
        return next((item for item in self.load(app) if item.get("id") == proposal_id), None)

    def dismiss(self, app, proposal_id: str) -> bool:
        items = self.load(app)
        proposal = next((item for item in items if item.get("id") == proposal_id), None)
        if not proposal or proposal.get("status") != "pending":
            return False
        proposal.update(status="dismissed", decided_at=now())
        self.save(app, items)
        return True


class StoredProposals:
    """持有 ProposalStore 的提议类共用的三个读写口（self.app、self.store 由子类构造时设好）：pending / get / dismiss。"""

    app: object
    store: ProposalStore

    def pending(self) -> list[dict]:
        return self.store.pending(self.app)

    def get(self, proposal_id: str) -> dict | None:
        return self.store.get(self.app, proposal_id)

    def dismiss(self, proposal_id: str) -> bool:
        return self.store.dismiss(self.app, proposal_id)
