# 「提议 + 用户确认」的统一处理接口：主动出口的卡（initiative.proactive_exits）只认这里的注册表，
# 不再各自 import 提议所在的单元。每种提议（AGENTS.md 改动、目标 loop 开启……）在应用装配时（entry/app_wiring.proposals）
# 明确登记一个 ProposalHandler：kind 是卡的 kind，accept / dismiss 是用户点「采纳」/「不用」后的处理。
# 卡的 payload 带 proposal_id 就是提议卡；这个 kind 没登记就明确报 UnregisteredProposalKind，不会当普通卡静默放过。
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class UnregisteredProposalKind(LookupError):
    """卡带着 proposal_id，但这个 kind 没有登记处理方法：装配漏了，必须报出来，不能当成没有提议。"""


class DuplicateProposalKind(ValueError):
    pass


@runtime_checkable
class ProposalHandler(Protocol):
    kind: str

    def accept(self, proposal_id: str) -> Any: ...

    def dismiss(self, proposal_id: str) -> Any: ...


class ProposalHandlers:
    def __init__(self) -> None:
        self._by_kind: dict[str, ProposalHandler] = {}

    def register(self, handler: ProposalHandler) -> None:
        if not isinstance(handler, ProposalHandler):
            raise TypeError(f"{handler!r} 不满足 ProposalHandler（kind / accept / dismiss）")
        if handler.kind in self._by_kind:
            raise DuplicateProposalKind(f"提议种类 {handler.kind!r} 已经登记过了")
        self._by_kind[handler.kind] = handler

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._by_kind)

    def for_card(self, card_kind: str, payload: dict) -> ProposalHandler | None:
        """这张卡对应的处理方法。不是提议卡（payload 没有 proposal_id 且 kind 没登记）返回 None；是提议卡却没登记就报错。"""
        handler = self._by_kind.get(card_kind)
        if handler is None and payload.get("proposal_id"):
            raise UnregisteredProposalKind(f"提议卡 kind={card_kind!r} 没有登记处理方法（已登记：{', '.join(self._by_kind) or '无'}）")
        return handler

    def accept(self, card_kind: str, payload: dict) -> Any:
        handler = self.for_card(card_kind, payload)
        return None if handler is None else handler.accept(payload.get("proposal_id") or "")

    def dismiss(self, card_kind: str, payload: dict) -> Any:
        handler = self.for_card(card_kind, payload)
        return None if handler is None else handler.dismiss(payload.get("proposal_id") or "")
