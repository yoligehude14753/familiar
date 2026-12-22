package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class Rc6ReviewR4ClientTest {
    @Test fun resolvedMainChatNormalizesActualIdAndReconcilesSamePage() {
        val parsedMain = ChatState(sessionId = "main", isMain = true, pageEpoch = 3)
        assertTrue(ChatLogic.samePageOrigin(parsedMain, true, null, 3))
        assertTrue(ChatLogic.samePageOrigin(ChatState(sessionId = null, isMain = true, pageEpoch = 3), true, null, 3))
        assertFalse(ChatLogic.samePageOrigin(parsedMain, true, null, 2)) // 切到新页后旧回执不能对账
    }

    @Test fun twoNullIdSideDraftsHaveDistinctPageLifecycle() {
        val draftA = ChatState(sessionId = null, isMain = false, pageEpoch = 7)
        val draftB = ChatState(sessionId = null, isMain = false, pageEpoch = 8)
        assertTrue(ChatLogic.samePageOrigin(draftA, false, null, 7))
        assertFalse(ChatLogic.samePageOrigin(draftB, false, null, 7)) // A 回执不能把 sid 填进新旁聊 B
        assertFalse(ChatLogic.samePageOrigin(ChatState(sessionId = "other", isMain = false, pageEpoch = 8), false, "side-a", 8))
    }

    @Test fun needsApprovalIsNonIdleActivity() {
        val waiting = ChatState(activity = "needs_approval", turnActive = false)
        assertTrue(waiting.busy == "needs_approval")
        val working = ChatLogic.reconcileDuplicate(waiting, "cmid", emptyList(), emptyList(), "working", 0)
        assertTrue(working.activity == "working" && working.turnActive)
        val approved = ChatLogic.reconcileDuplicate(waiting, "cmid", emptyList(), emptyList(), "needs_approval", 0)
        assertTrue(approved.activity == "needs_approval" && approved.turnActive)
    }
}

class Rc6ReviewR6SendFailureTest {
    @Test fun oldDraftFailureCannotClearBusyOrPrefillNewDraft() {
        val currentB = ChatState(sessionId = null, isMain = false, pageEpoch = 8L, turnActive = true, prefill = "keep")
        val next = ChatLogic.applySendFailure(currentB, 7L, false, "overflow", "too long", "local1", false, true, true, true)
        assertTrue(next.turnActive && next.prefill == "keep")
    }

    @Test fun oldDraftFailureCannotMutateWorkingOtherSession() {
        val working = ChatState(sessionId = "side-2", isMain = false, pageEpoch = 9L, turnActive = true, activity = "working", prefill = "draft")
        val next = ChatLogic.applySendFailure(working, 7L, false, "overflow", "too long", "local1", true, true, true, true)
        assertTrue(next.turnActive && next.activity == "working" && next.prefill == "draft")
    }

    @Test fun sameDraftNormalFailureStillUpdatesBusyAndRestoresOverflow() {
        val same = ChatState(sessionId = null, isMain = false, pageEpoch = 7L, turnActive = true)
        val next = ChatLogic.applySendFailure(same, 7L, false, "overflow", "too long", "local1", false, true, true, false)
        assertFalse(next.turnActive)
        assertTrue(next.prefill == "overflow")
        // 原先另有回合在跑时不能被这次失败误停
        val stillRunning = ChatLogic.applySendFailure(same, 7L, false, "x", "err", "local1", false, false, false, true)
        assertTrue(stillRunning.turnActive)
    }

    @Test fun sameDraftQueuedFailureUpdatesQueueAndRestoresOverflow() {
        val same = ChatState(sessionId = null, isMain = false, pageEpoch = 7L, queue = listOf(QueuedMsg("local1", "overflow", emptyList(), local = true)))
        val next = ChatLogic.applySendFailure(same, 7L, false, "overflow", "too long", "local1", true, true, true, false)
        assertTrue(next.prefill == "overflow" && next.queue.isEmpty())
    }

    @Test fun resolvedSideDraftStillBelongsToSamePageAfterSidAssigned() {
        val filled = ChatState(sessionId = "side-a", isMain = false, pageEpoch = 7L)
        assertTrue(ChatLogic.samePageOrigin(filled, false, null, 7L))
        assertFalse(ChatLogic.samePageOrigin(filled, true, null, 7L))
        assertTrue(ChatLogic.samePageOrigin(filled, false, "side-a", 7L))
        assertFalse(ChatLogic.samePageOrigin(filled, false, "side-a", 8L))
    }
}

class Rc6ReviewR7HistoryGuardTest {
    @Test fun oldHistoryReturnsWhileNewPageLoadsKeepsNewLoadingState() {
        val newA = ChatState(sessionId = "side-a", isMain = false, pageEpoch = 10L, loading = true, loaded = false, queue = emptyList())
        val staleSuccessStill = ChatLogic.historyStillOn(newA, false, "side-a", 9L)
        val staleFailureStill = ChatLogic.historyStillOn(newA, false, "side-a", 9L)
        assertFalse(staleSuccessStill || staleFailureStill)
        // 生产回包按 still 失败原样返回状态，不得提前把新页 loading 清为 false
        val afterStaleSuccess = if (ChatLogic.historyStillOn(newA, false, "side-a", 9L)) newA.copy(loading = false, loaded = true) else newA
        val afterStaleFailure = if (ChatLogic.historyStillOn(newA, false, "side-a", 9L)) newA.copy(loading = false, loadFailed = true) else newA
        assertTrue(afterStaleSuccess.loading && afterStaleFailure.loading)
        assertFalse(afterStaleSuccess.loaded || afterStaleFailure.loadFailed)
    }

    @Test fun currentPageHistoryStillApplies() {
        val current = ChatState(sessionId = "side-a", isMain = false, pageEpoch = 10L, loading = true)
        assertTrue(ChatLogic.historyStillOn(current, false, "side-a", 10L))
        assertTrue(ChatLogic.historyStillOn(ChatState(sessionId = "main", isMain = true, pageEpoch = 10L, loading = true), true, null, 10L))
    }
}
