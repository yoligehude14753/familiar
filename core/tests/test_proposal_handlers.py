# 提议确认的统一处理接口（base.proposal_handlers）：登记在应用装配时发生；没登记的提议种类明确报错，不会被当普通卡静默放过或丢掉。
from __future__ import annotations

import pytest

from pam.base.proposal_handlers import DuplicateProposalKind, ProposalHandlers, UnregisteredProposalKind


class Recorder:
    def __init__(self, kind: str):
        self.kind = kind
        self.calls: list[tuple[str, str]] = []

    def accept(self, proposal_id: str):
        self.calls.append(("accept", proposal_id))

    def dismiss(self, proposal_id: str):
        self.calls.append(("dismiss", proposal_id))


def test_registered_kind_is_routed_to_its_own_handler():
    handlers, first, second = ProposalHandlers(), Recorder("a"), Recorder("b")
    handlers.register(first)
    handlers.register(second)
    handlers.accept("b", {"proposal_id": "p1"})
    handlers.dismiss("a", {"proposal_id": "p2"})
    assert first.calls == [("dismiss", "p2")] and second.calls == [("accept", "p1")]


def test_proposal_card_of_unregistered_kind_raises():
    handlers = ProposalHandlers()
    handlers.register(Recorder("a"))
    with pytest.raises(UnregisteredProposalKind):
        handlers.accept("mystery", {"proposal_id": "p1"})
    with pytest.raises(UnregisteredProposalKind):
        handlers.dismiss("mystery", {"proposal_id": "p1"})


def test_ordinary_card_without_proposal_id_is_not_a_proposal():
    handlers = ProposalHandlers()
    assert handlers.accept("media", {}) is None
    assert handlers.for_card("media", {}) is None


def test_duplicate_kind_and_malformed_handler_are_rejected():
    handlers = ProposalHandlers()
    handlers.register(Recorder("a"))
    with pytest.raises(DuplicateProposalKind):
        handlers.register(Recorder("a"))
    with pytest.raises(TypeError):
        handlers.register(object())


def test_app_wiring_registers_both_real_proposal_kinds(app):
    assert set(app.proactive_exits.proposal_handlers.kinds()) == {"agents_proposal", "goal_loop_proposal", "staged_effect"}


async def test_unregistered_proposal_card_fails_loudly_when_confirmed(app):
    card = app.proactive_exits.post(exit="one_step", own=True, kind="mystery_proposal", topic="mystery p1", seen="x", did="y",
                                    button=("ok", "confirm"), payload={"proposal_id": "p1"})
    with pytest.raises(UnregisteredProposalKind):
        await app.proactive_exits.act(card["item_id"], "confirm")
