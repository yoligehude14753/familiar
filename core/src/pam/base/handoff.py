# 交回来源登记表（X34）：子任务（含浏览器任务）/ 后台命令 / 手机任务跑完后把结果交回发起它的那段对话，三家各有一套存储和「未交回」的判断，
# 这里只统一对外的口：每家写一个很薄的适配（Source）在装配时登记，回合代码只调 pending / mark_all / undo，不再逐家询问。
# 再加一种来源 = 多登记一家，回合代码不改。
from __future__ import annotations

import weakref
from typing import Any, Iterable

FIRST = ("subagent", "proc", "phone")  # 固定顺序：子任务 → 后台命令 → 手机（交回文字和账都按这个顺序）
_REGISTRY: "weakref.WeakKeyDictionary[Any, list[Source]]" = weakref.WeakKeyDictionary()  # 每个 App 一份；不挂在 app 属性上（不增加 app.<属性> 的访问）


class Source:
    """一个交回来源。kind 是来源名（也是交回账里的键）；item 是这一家自己的结果条目，原样往返、不转换。"""

    kind = ""

    def undelivered(self, sid: str) -> list:
        raise NotImplementedError

    def text(self, item: Any) -> str:
        raise NotImplementedError

    def item_id(self, item: Any) -> str:
        raise NotImplementedError

    def finished_at(self, item: Any) -> float | None:
        """结果是什么时候出来的；没记就 None（交回时不标「这条是几点的」）。"""
        return None

    def mark(self, item_id: str, delivered: bool = True) -> None:
        raise NotImplementedError

    def tier(self, item: Any) -> int | None:
        """这件结果派出时那一轮的档；没记就 None（交回按交办，不降档）。"""
        return None

    def owned(self, app: Any, sid: str, session: dict) -> bool:
        """可选钩子：这个会话的这一来源的结果有别人自己接（例如定时任务 / 目标循环派出的手机任务由 tasks / loops 接着做），
        返回 True 时 handoff_ready 不把它塞成隐藏消息。"""
        return False

    def ref(self, item: Any) -> tuple[str, bool] | None:
        """交回的事 → (引用, 没做成)，供回合末随回复推「做完告诉我」；这一家的条目不算交回的就 None。"""
        return None


class Entry:
    """一条待交回的结果：来源 + 来源自己的条目。"""

    __slots__ = ("source", "item")

    def __init__(self, source: Source, item: Any) -> None:
        self.source, self.item = source, item

    @property
    def kind(self) -> str:
        return self.source.kind

    @property
    def id(self) -> str:
        return self.source.item_id(self.item)

    @property
    def text(self) -> str:
        return self.source.text(self.item)

    @property
    def finished_at(self) -> float | None:
        return self.source.finished_at(self.item)

    @property
    def tier(self) -> int | None:
        return self.source.tier(self.item)

    @property
    def ref(self) -> tuple[str, bool] | None:
        return self.source.ref(self.item)


def register(app: Any, source: Source) -> None:
    """装配时登记；同名来源后登记的换掉先登记的（同一个 App 重装配不叠）。"""
    reg = [s for s in _REGISTRY.get(app, []) if s.kind != source.kind]
    reg.append(source)
    reg.sort(key=lambda s: FIRST.index(s.kind) if s.kind in FIRST else len(FIRST))
    _REGISTRY[app] = reg


def sources(app: Any) -> list[Source]:
    return list(_REGISTRY.get(app, []))


def source(app: Any, kind: str) -> Source:
    for s in sources(app):
        if s.kind == kind:
            return s
    raise KeyError(kind)


def pending(app: Any, sid: str, skip: Iterable[str] = ()) -> list[Entry]:
    """这个会话所有来源里还没交回的结果，按固定顺序（子任务 → 后台命令 → 手机）；skip：不取的来源名。"""
    out: list[Entry] = []
    for s in sources(app):
        if s.kind not in skip:
            out.extend(Entry(s, i) for i in s.undelivered(sid))
    return out


def owned(app: Any, sid: str, session: dict) -> set[str]:
    """有别人自己接的来源名（每个来源的 owned 钩子问一遍，按固定顺序）。"""
    return {s.kind for s in sources(app) if s.owned(app, sid, session)}


def mark_all(entries: Iterable[Entry], delivered: bool = True) -> None:
    for e in entries:
        e.source.mark(e.id, delivered)


def ledger(entries: Iterable[Entry]) -> dict[str, list[str]]:
    """交回账：{来源名: [id…]}。"""
    out: dict[str, list[str]] = {}
    for e in entries:
        out.setdefault(e.kind, []).append(e.id)
    return out


def undo(app: Any, led: dict) -> None:
    """把交回账里的结果退回「未交回」。账按 led["handed"] = {来源名: [id…]} 读；没有这一项（旧格式、或别的回合的账）就当没有、什么都不退。"""
    handed = led.get("handed")
    if not isinstance(handed, dict):
        return
    for s in sources(app):
        for i in handed.get(s.kind) or ():
            s.mark(i, False)
