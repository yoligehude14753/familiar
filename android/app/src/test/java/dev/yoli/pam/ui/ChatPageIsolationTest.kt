// A3 Android 页面隔离：直接覆盖 ChatLogic 中由 ChatViewModel 实际调用的页代 / 请求代次协调函数。
// 场景：fork 两段式接续、旧 locate / 审批回包、同代主聊 null→main 归一、旧流 / 重试 / 核对 / 停止回包与同页正常流程。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.StreamV2
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ChatPageIsolationTest {
    private fun page(
        sid: String?,
        main: Boolean = false,
        epoch: Long = 1L,
        title: String = "page",
        messages: List<ChatMsg> = emptyList(),
    ) = ChatState(sessionId = sid, isMain = main, pageEpoch = epoch, title = title, messages = messages)

    private fun msg(
        id: String,
        role: String = "assistant",
        text: String = id,
        streaming: Boolean = false,
        stepping: Boolean = false,
        status: String? = null,
        tools: List<ToolCall> = emptyList(),
    ) = ChatMsg(id, role, text, streaming = streaming, stepping = stepping, status = status, tools = tools)

    private fun ap(id: String, status: String = "pending", session: String? = "s1", at: Long = 1L) =
        Approval(id, ApprovalCard("send"), status, null, false, "chat", "", session, null, at)

    private fun brief(goal: String) =
        Brief("other", goal, emptyList(), emptyList(), emptyList(), emptyList(), null, false)

    @Test fun forkResultOnlyOpensWhileStillOnOriginPage() {
        val origin = page("a", epoch = 4L)
        val switched = page("b", epoch = 5L)
        val reopenedSameSid = page("a", epoch = 5L)

        // 发起页已切走 / 同 sid 重建：ViewModel 收到 null 后不会 openSession。
        assertNull(ChatLogic.forkBranchOnOrigin(switched, origin.isMain, origin.sessionId, origin.pageEpoch, "branch"))
        assertNull(ChatLogic.forkBranchOnOrigin(reopenedSameSid, origin.isMain, origin.sessionId, origin.pageEpoch, "branch"))
        assertNull(ChatLogic.forkBranchOnOrigin(origin, origin.isMain, origin.sessionId, origin.pageEpoch, " "))
        assertEquals("branch", ChatLogic.forkBranchOnOrigin(origin, origin.isMain, origin.sessionId, origin.pageEpoch, "branch"))

        // 同代主聊 id 从 null 补成 main 不误伤 fork 回包。
        val mainOrigin = page(null, main = true, epoch = 7L)
        val mainWithId = page("main", main = true, epoch = 7L)
        assertEquals("branch", ChatLogic.forkBranchOnOrigin(mainWithId, mainOrigin.isMain, mainOrigin.sessionId, mainOrigin.pageEpoch, "branch"))

        // 失败提示也按原页身份过滤。
        assertFalse(ChatLogic.samePageOrigin(switched, origin.isMain, origin.sessionId, origin.pageEpoch))
        assertTrue(ChatLogic.samePageOrigin(origin, origin.isMain, origin.sessionId, origin.pageEpoch))
        assertTrue(ChatLogic.samePageOrigin(mainWithId, true, null, 7L))
    }

    @Test fun forkTitleAndRestOnlyContinueOnTheOpenedBranchPageEpoch() {
        val openedState = page("branch", epoch = 6L, title = "旧标题")
        val opened = ChatLogic.openedForkPage(openedState, "branch")
        assertNotNull(opened)

        // 同页正常：openSession.join() 后仍是该代分支页，可改标题并发送 rest。
        assertTrue(ChatLogic.forkStillOpened(openedState, opened!!))
        val titled = ChatLogic.applyForkTitle(openedState, opened, "分支标题")
        assertEquals("分支标题", titled.title)
        assertEquals("旧标题", ChatLogic.applyForkTitle(openedState, opened, " ").title)
        assertTrue(ChatLogic.forkStillOpened(titled, opened))

        // join 期间切到别的页，或切走后又回到同 sid（pageEpoch 已新）：都不改标题、不发送。
        val switched = page("other", epoch = 7L, title = "当前页")
        val reopened = page("branch", epoch = 8L, title = "重开的分支")
        assertFalse(ChatLogic.forkStillOpened(switched, opened))
        assertFalse(ChatLogic.forkStillOpened(reopened, opened))
        assertSame(switched, ChatLogic.applyForkTitle(switched, opened, "分支标题"))
        assertSame(reopened, ChatLogic.applyForkTitle(reopened, opened, "分支标题"))

        // openSession 未落到该旁聊页（例如误去主聊）不会生成接续凭据。
        assertNull(ChatLogic.openedForkPage(page("main", main = true, epoch = 6L), "branch"))
    }

    @Test fun staleLocateCannotTouchNewPageOrSupersededRequest() {
        val current = page("b", epoch = 3L, messages = listOf(msg("m-b", role = "user")))
            .copy(wide = true, highlightId = "h-b", focusApprovalId = "ap-b", error = "当前页提示")
        // 旧页 A 的 locate 回包到达新页 B：哪怕旧请求序号仍为 latest，也不得改任何字段。
        assertSame(current, ChatLogic.resetLocateWide(current, false, "a", 2L, requestCurrent = true))
        assertSame(current, ChatLogic.finishLocate(current, false, "a", 2L, requestCurrent = true,
            highlightId = "m-a", focusApprovalId = "ap-a", error = "旧定位失败"))

        // 同一页但已有新 locate：旧请求（requestCurrent=false）同样不能改。
        val samePage = page("a", epoch = 2L, messages = listOf(msg("m-a", role = "user")))
        assertSame(samePage, ChatLogic.resetLocateWide(samePage, false, "a", 2L, requestCurrent = false))
        assertSame(samePage, ChatLogic.finishLocate(samePage, false, "a", 2L, requestCurrent = false,
            highlightId = "m-a", focusApprovalId = "ap-a", error = "旧定位失败"))

        // 同 sid 重新打开（pageEpoch 已变）不是同一页。
        val reopened = page("a", epoch = 4L, messages = listOf(msg("m-new", role = "user")))
        assertSame(reopened, ChatLogic.resetLocateWide(reopened, false, "a", 2L, requestCurrent = true))
        assertSame(reopened, ChatLogic.finishLocate(reopened, false, "a", 2L, requestCurrent = true,
            highlightId = "m-a", error = "旧定位失败"))
    }

    @Test fun currentLocateStillResetsWidePagesOlderHistoryAndHighlightsOrErrors() {
        val start = page("a", epoch = 2L, messages = listOf(msg("m-top", role = "user"))).copy(clearedAt = 100L)
        val wide = ChatLogic.resetLocateWide(start, false, "a", 2L, requestCurrent = true)
        assertTrue(wide.wide)
        assertTrue(wide.messages.isEmpty())
        assertTrue(wide.hasMore)

        val loaded = wide.copy(messages = listOf(msg("m0"), msg("target", role = "user")), hasMore = false)
        val found = ChatLogic.finishLocate(loaded, false, "a", 2L, requestCurrent = true, highlightId = "target")
        assertEquals("target", found.highlightId)
        assertNull(found.error)

        val missing = ChatLogic.finishLocate(loaded, false, "a", 2L, requestCurrent = true, error = "已不在聊天记录里")
        assertEquals("已不在聊天记录里", missing.error)
        assertNull(missing.highlightId)
    }

    @Test fun staleApprovalLocateCannotMergeFocusOrErrorCurrentPage() {
        val current = page("b", epoch = 3L, messages = listOf(msg("m-b"))).copy(
            approvals = listOf(ap("ap-existing", at = 1L)), focusApprovalId = "ap-current", error = "保留",
        )
        val incoming = ap("ap-old", at = 2L)

        // 全局事件默认 expectedEpoch=null：仍按原行为合并到当前页。
        val event = ChatLogic.mergeApprovals(current, listOf(incoming))
        assertTrue(event.approvals.any { it.id == "ap-old" })

        // locateApproval 携带旧页 epoch：putApprovals 不落地。
        val staleMerge = ChatLogic.mergeApprovals(page("a", epoch = 2L), listOf(incoming), expectedEpoch = 1L)
        assertTrue(staleMerge.approvals.none { it.id == "ap-old" })
        assertSame(current, ChatLogic.finishLocate(current, false, "a", 2L, requestCurrent = true,
            focusApprovalId = "ap-old", error = "已处理过"))

        // 同页但旧请求，或同 sid 的旧页代，都不能聚焦 / 写错误。
        assertSame(current, ChatLogic.finishLocate(current, false, "b", 3L, requestCurrent = false,
            focusApprovalId = "ap-old", error = "已处理过"))
        val focused = ChatLogic.finishLocate(current, false, "b", 3L, requestCurrent = true, focusApprovalId = "ap-new")
        assertEquals("ap-current", current.focusApprovalId)
        assertEquals("ap-new", focused.focusApprovalId)
        assertEquals("保留", focused.error)
        val handled = ChatLogic.finishLocate(current.copy(focusApprovalId = null), false, "b", 3L, requestCurrent = true,
            error = "已处理过")
        assertEquals("已处理过", handled.error)
        assertNull(handled.focusApprovalId)

        // expectedEpoch 命中目标页才合并。
        val merged = ChatLogic.mergeApprovals(current, listOf(ap("ap-new", at = 3L)), expectedEpoch = 3L)
        assertTrue(merged.approvals.any { it.id == "ap-new" })
        assertTrue(merged.approvals.any { it.id == "ap-existing" })
    }

    @Test fun mainNullToMainNormalizationKeepsApprovalAndBriefResponses() {
        val origin = ChatState(sessionId = null, isMain = true, pageEpoch = 10L,
            approvals = listOf(ap("pending-local", session = "main", at = 1L)))
        val normalized = origin.copy(sessionId = "main")
        val fresh = ap("fresh", status = "approved", session = "main", at = 2L)

        // 同代主聊拿到真实 id / 别名 main 后，合法 approvals.list 回包仍可对账落地。
        val approved = ChatLogic.applyApprovalsForPage(normalized, true, origin.sessionId, origin.pageEpoch,
            requestCurrent = true, fresh = listOf(fresh)) { it.sessionId == "main" }
        assertTrue(approved.approvals.any { it.id == "fresh" })
        assertTrue(approved.approvals.none { it.id == "pending-local" })

        // 旧页代或旧请求：回包被丢弃，当前审批列表原样保留。
        val later = normalized.copy(pageEpoch = 11L)
        assertSame(later, ChatLogic.applyApprovalsForPage(later, true, null, 10L,
            requestCurrent = true, fresh = listOf(fresh)) { true })
        assertSame(normalized, ChatLogic.applyApprovalsForPage(normalized, true, null, 10L,
            requestCurrent = false, fresh = listOf(fresh)) { true })

        // brief.get：同代主聊补 id 不丢；换页 / 同 sid 重建 / 旧请求不覆盖。
        val b = brief("新简报")
        assertEquals(b, ChatLogic.applyBriefForPage(normalized, true, origin.sessionId, origin.pageEpoch, true, b).brief)
        assertSame(later, ChatLogic.applyBriefForPage(later, true, null, 10L, true, b))
        assertSame(normalized, ChatLogic.applyBriefForPage(normalized, true, null, 10L, false, b))
        val side = page("s1", epoch = 5L)
        val otherSide = page("s2", epoch = 6L)
        assertSame(otherSide, ChatLogic.applyBriefForPage(otherSide, false, "s1", 5L, true, b))
        assertEquals(b, ChatLogic.applyBriefForPage(side, false, "s1", 5L, true, b).brief)
    }

    @Test fun pagingClearsLoadingOlderAcrossMainSidNormalizationAndRejectsStaleResponses() {
        val origin = ChatState(
            sessionId = null, isMain = true, pageEpoch = 20L, loadingOlder = true, hasMore = true,
            messages = listOf(msg("m2", role = "user")),
        )
        val normalized = origin.copy(sessionId = "main")
        val older = msg("m1")

        val applied = ChatLogic.applyOlderResult(normalized, true, origin.sessionId, origin.pageEpoch,
            requestCurrent = true, older = listOf(older), ok = true, cut = false)
        assertEquals(listOf("m1", "m2"), applied.messages.map { it.id })
        assertFalse("主聊 null→main 归一后必须收口 loadingOlder", applied.loadingOlder)
        assertTrue(applied.hasMore)

        val failed = ChatLogic.applyOlderResult(normalized, true, origin.sessionId, origin.pageEpoch,
            requestCurrent = true, older = emptyList(), ok = false, cut = false)
        assertFalse(failed.loadingOlder)
        assertEquals(normalized.messages, failed.messages)
        assertTrue(failed.hasMore)

        // 清空后「没办完的事」翻页后仍排最上（保持原 ChatClear.keptFirst 行为）。
        val withKept = normalized.copy(messages = listOf(msg("m2", role = "user"), msg("kept").copy(kept = true)))
        val keptFirst = ChatLogic.applyOlderResult(withKept, true, origin.sessionId, origin.pageEpoch,
            requestCurrent = true, older = listOf(older), ok = true, cut = false)
        assertEquals(listOf("kept", "m1", "m2"), keptFirst.messages.map { it.id })

        val cut = ChatLogic.applyOlderResult(normalized, true, origin.sessionId, origin.pageEpoch,
            requestCurrent = true, older = listOf(older), ok = true, cut = true)
        assertFalse(cut.hasMore)

        // 新页 / 同 sid 重建 / 旧请求都不得改当前页消息或 loadingOlder。
        val pendingNew = page("b", epoch = 21L, messages = listOf(msg("new", role = "user"))).copy(loadingOlder = true)
        assertSame(pendingNew, ChatLogic.applyOlderResult(pendingNew, false, "a", 20L, true, listOf(older), true, false))
        val reopenedSameSid = pendingNew.copy(sessionId = "a", pageEpoch = 22L)
        assertSame(reopenedSameSid, ChatLogic.applyOlderResult(reopenedSameSid, false, "a", 20L, true, listOf(older), true, false))
        val staleRequest = ChatLogic.applyOlderResult(pendingNew, false, "b", 21L, false, listOf(older), true, false)
        assertSame(pendingNew, staleRequest)
    }

    @Test fun staleRetryAndStreamErrorsDoNotClearOrOverwriteNewPage() {
        val newPage = ChatState(
            sessionId = "b", isMain = false, pageEpoch = 2L, turnActive = true, error = "新页提示",
            messages = listOf(msg("live", text = "", streaming = true)),
        )

        // 旧页 A、或同 sid 重开后的旧页代：失败 / 流错误都不能清新页 turnActive、改 error 或流式消息。
        assertSame(newPage, ChatLogic.applyRetryFailure(newPage, false, "a", 1L, requestCurrent = true))
        assertSame(newPage, ChatLogic.applyStreamErrorForPage(newPage, false, "a", 1L, requestCurrent = true, error = "旧流错误"))
        val reopened = page("a", epoch = 3L).copy(turnActive = true, messages = listOf(msg("a-live", streaming = true)))
        assertSame(reopened, ChatLogic.applyRetryFailure(reopened, false, "a", 1L, requestCurrent = true))
        assertSame(reopened, ChatLogic.applyStreamErrorForPage(reopened, false, "a", 1L, requestCurrent = true, error = "旧流错误"))

        // 同页旧重试请求（被新重试取代）也不清乐观忙碌。
        assertSame(newPage, ChatLogic.applyRetryFailure(newPage, false, "b", 2L, requestCurrent = false))

        // 同页合法回包保持原行为。
        val retryFailed = ChatLogic.applyRetryFailure(newPage, false, "b", 2L, requestCurrent = true)
        assertFalse(retryFailed.turnActive)
        assertEquals("新页提示", retryFailed.error)
        assertTrue(retryFailed.messages.single().streaming)

        val streamFailed = ChatLogic.applyStreamErrorForPage(newPage, false, "b", 2L, requestCurrent = true, error = "新流错误")
        assertEquals("新流错误", streamFailed.error)
        assertTrue(streamFailed.turnActive)
        assertTrue(streamFailed.messages.single().streaming)
    }

    @Test fun streamSnapshotRequiresBothOriginPageAndCurrentRequestId() {
        val origin = page(null, main = true, epoch = 10L)
        val normalized = origin.copy(sessionId = "main")
        val switched = page("b", epoch = 11L)
        val streams = StreamV2()
        streams.begin("m1")
        assertTrue(streams.request("m1", "req-1"))

        // 发起页仍是同一代（含主聊 null→main）且 request_id 仍被接受：快照才可消费。
        assertTrue(ChatLogic.requestStillOn(normalized, origin.isMain, origin.sessionId, origin.pageEpoch,
            streams.acceptsSnapshot("m1", "req-1")))
        // 页面切走 / 新请求取代旧请求：接受快照失败。
        assertFalse(ChatLogic.requestStillOn(switched, origin.isMain, origin.sessionId, origin.pageEpoch,
            streams.acceptsSnapshot("m1", "req-1")))
        streams.requestFailed("m1", "req-1")
        assertTrue(streams.request("m1", "req-2"))
        assertFalse(ChatLogic.requestStillOn(normalized, true, null, 10L, streams.acceptsSnapshot("m1", "req-1")))
        assertTrue(ChatLogic.requestStillOn(normalized, true, null, 10L, streams.acceptsSnapshot("m1", "req-2")))

        // 旧页清理只释放自己的 request_id，不会把新页的新请求标失败。
        streams.requestFailed("m1", "req-1")
        assertTrue(streams.acceptsSnapshot("m1", "req-2"))
        assertFalse(ChatLogic.requestStillOn(switched, true, null, 10L, streams.acceptsSnapshot("m1", "req-2")))
        assertFalse(ChatLogic.requestStillOn(normalized, true, null, 10L, requestCurrent = false))
    }

    @Test fun staleCoreVerificationIdleDoesNotSettleNewPageWhileSamePageIdleStillWorks() {
        val newPage = ChatState(
            sessionId = "b", isMain = false, pageEpoch = 2L, activity = "working", turnActive = true,
            turn = TurnInfo("thinking", "正在处理"), messages = listOf(msg("live", text = "半截", streaming = true)),
        )
        assertSame(newPage, ChatLogic.applyVerifiedForPage(newPage, false, "a", 1L, "idle", 0))
        assertTrue(newPage.turnActive)
        assertTrue(newPage.messages.single().streaming)

        val reopened = newPage.copy(sessionId = "a", pageEpoch = 3L)
        assertSame(reopened, ChatLogic.applyVerifiedForPage(reopened, false, "a", 1L, "idle", 0))

        val settled = ChatLogic.applyVerifiedForPage(newPage, false, "b", 2L, "idle", 0)
        assertFalse(settled.turnActive)
        assertEquals("idle", settled.activity)
        assertFalse(settled.messages.single().streaming)
        assertNull(settled.turn)

        val working = ChatLogic.applyVerifiedForPage(newPage, false, "b", 2L, "working", 3)
        assertTrue(working.turnActive)
        assertEquals(3, working.background)

        val mainNow = newPage.copy(sessionId = "main", isMain = true, pageEpoch = 5L)
        val mainSettled = ChatLogic.applyVerifiedForPage(mainNow, true, null, 5L, "idle", 0)
        assertFalse(mainSettled.turnActive)
        assertEquals("idle", mainSettled.activity)
    }

    @Test fun staleStopCallbacksDoNotRestoreOrIdleNewPageWhileSamePageStillRestores() {
        val original = msg("a1", text = "半截", streaming = true, stepping = true, tools = listOf(ToolCall("t1", "tool", "running")))
        val markedState = page("a", epoch = 4L, messages = listOf(original)).copy(stopping = true, turnActive = false)
        val marked = mapOf("a1" to original)
        val live = setOf("a1")

        val newPage = ChatState(
            sessionId = "b", isMain = false, pageEpoch = 5L, activity = "working", turnActive = true,
            messages = listOf(msg("b1", text = "新页还在写", streaming = true)),
        )
        assertSame(newPage, ChatLogic.applyStopSuccess(newPage, false, "a", 4L, requestCurrent = true, background = 2))
        assertSame(newPage, ChatLogic.applyStopFailure(newPage, false, "a", 4L, requestCurrent = true, marked = marked, live = live, ended = false))
        assertSame(newPage, ChatLogic.applyStopFailure(newPage, false, "b", 5L, requestCurrent = false, marked = marked, live = live, ended = false))
        assertSame(newPage, ChatLogic.applyStopSuccess(newPage, false, "b", 5L, requestCurrent = false, background = 2))

        val succeeded = ChatLogic.applyStopSuccess(markedState, false, "a", 4L, requestCurrent = true, background = 2)
        assertFalse(succeeded.stopping)
        assertEquals("idle", succeeded.activity)
        assertEquals(2, succeeded.background)

        val failed = ChatLogic.applyStopFailure(markedState, false, "a", 4L, requestCurrent = true, marked = marked, live = live, ended = false)
        assertFalse(failed.stopping)
        assertTrue(failed.turnActive)
        assertTrue(failed.stopFailed)
        val restored = failed.messages.single()
        assertTrue(restored.streaming)
        assertTrue(restored.stepping)
        assertNull(restored.status)
        assertEquals("running", restored.tools.single().status)

        val ended = ChatLogic.applyStopFailure(markedState.copy(note = StatusNote("stopped", "a1")), false, "a", 4L,
            requestCurrent = true, marked = marked, live = live, ended = true)
        assertFalse(ended.stopping)
        assertNull(ended.note)
    }

    @Test fun staleApprovalFailureAndSuccessCannotMutateNewPage() {
        val oldFailure = "A 页审批失败"
        val approvedFromOldPage = ap("a-approved", status = "approved", session = "a", at = 2L)
        val newPage = ChatState(
            sessionId = "b", isMain = false, pageEpoch = 5L, error = "B 当前提示",
            approvals = listOf(ap("b-existing", session = "b", at = 1L)),
        )

        // A 页审批失败 / 成功回包迟到，B 页错误提示、审批列表和页面状态均保持原样。
        assertSame(newPage, ChatLogic.applyErrorForPage(newPage, false, "a", 4L, true, oldFailure))
        assertSame(newPage, ChatLogic.applyApprovalDecisionForPage(newPage, false, "a", 4L, true, approvedFromOldPage))

        // A→B→A：同 sid 重开也是新页代，旧审批回包不能写进重开的 A。
        val reopened = page("a", epoch = 6L).copy(
            error = "重开的 A 提示", approvals = listOf(ap("a-new", session = "a", at = 1L)),
        )
        assertSame(reopened, ChatLogic.applyErrorForPage(reopened, false, "a", 4L, true, oldFailure))
        assertSame(reopened, ChatLogic.applyApprovalDecisionForPage(reopened, false, "a", 4L, true, approvedFromOldPage))

        // 同页但已被新决定的请求代次取代（requestCurrent=false）：错误与成功回包均不落地。
        assertSame(newPage, ChatLogic.applyErrorForPage(newPage, false, "b", 5L, false, oldFailure))
        assertSame(newPage, ChatLogic.applyApprovalDecisionForPage(newPage, false, "b", 5L, false, approvedFromOldPage))
    }

    @Test fun currentPageApprovalFailureAndSuccessStillApplyIncludingMainNormalization() {
        val pending = ap("a-pending", status = "pending", session = "main", at = 1L)
        val decided = ap("a-pending", status = "approved", session = "main", at = 1L)
        val origin = ChatState(sessionId = null, isMain = true, pageEpoch = 10L, error = "旧提示", approvals = listOf(pending))
        val normalized = origin.copy(sessionId = "main")

        val failed = ChatLogic.applyErrorForPage(normalized, true, origin.sessionId, origin.pageEpoch, true, "审批失败")
        assertEquals("审批失败", failed.error)
        val applied = ChatLogic.applyApprovalDecisionForPage(normalized, true, origin.sessionId, origin.pageEpoch, true, decided)
        assertEquals("approved", applied.approvals.single().status)

        val side = page("a", epoch = 4L).copy(error = "A 提示", approvals = listOf(ap("ap-1", session = "a")))
        assertEquals("A 审批失败", ChatLogic.applyErrorForPage(side, false, "a", 4L, true, "A 审批失败").error)
        assertEquals("denied", ChatLogic.applyApprovalDecisionForPage(side, false, "a", 4L, true,
            ap("ap-1", status = "denied", session = "a")).approvals.single().status)
    }

    @Test fun staleQuoteJumpCannotNotifyOrMutateNewPage() {
        val newPage = ChatState(
            sessionId = "b", isMain = false, pageEpoch = 5L, error = "B 当前提示", flashId = "b-flash",
            messages = listOf(msg("b1", role = "user")), loadingOlder = true, hasMore = true,
        )
        val oldOlder = msg("a-old", role = "user")

        // A 页 loadOlderNow 回包迟到：B 的消息、loadingOlder、错误提示与闪烁均原样。
        assertSame(newPage, ChatLogic.applyOlderResult(newPage, false, "a", 4L, true, listOf(oldOlder), true, false))
        // 旧页发送的引用定位请求即使序号仍是 latest，也因页代不符而不得提示“消息不存在”/ 设置或清除闪烁。
        assertFalse("旧页 loadOlder 回包后不得在 B 页弹消息不存在", ChatLogic.locateRequestStillOn(newPage, false, "a", 4L, 1L, 1L))
        assertSame(newPage, ChatLogic.applyQuoteFlash(newPage, false, "a", 4L, 1L, 1L, "a-old", clear = false))
        assertSame(newPage, ChatLogic.applyQuoteFlash(newPage, false, "a", 4L, 1L, 1L, "a-old", clear = true))
        assertSame(newPage, ChatLogic.applyQuoteFlash(newPage, false, "a", 4L, 1L, 1L, "b-flash", clear = true))

        // 同页 B 上旧引用请求已被更新一轮定位 / 审批请求取代：旧请求不再提示，也不能清掉新闪烁。
        val samePage = newPage.copy(loadingOlder = false)
        assertFalse(ChatLogic.locateRequestStillOn(samePage, false, "b", 5L, 1L, 2L))
        assertSame(samePage, ChatLogic.applyQuoteFlash(samePage, false, "b", 5L, 1L, 2L, "b1", clear = false))
        assertSame(samePage, ChatLogic.applyQuoteFlash(samePage, false, "b", 5L, 1L, 2L, "b-flash", clear = true))
    }

    @Test fun samePageQuoteJumpAndMultiRoundNavigationStillWork() {
        val start = page("a", epoch = 4L, messages = listOf(msg("top", role = "user"))).copy(hasMore = true)
        // 同页正常引用：向前翻到被引用的旧消息，页面仍收下结果。
        val loaded = ChatLogic.applyOlderResult(start, false, "a", 4L, true,
            listOf(msg("quoted", role = "user")), ok = true, cut = false)
        assertTrue(loaded.messages.any { it.id == "quoted" })
        assertFalse(loaded.loadingOlder)

        // 当前引用请求 2 设置闪烁，2 秒后清掉；新请求 3 接手后，旧请求 2 不再清/改新闪烁。
        val flashed = ChatLogic.applyQuoteFlash(loaded, false, "a", 4L, 2L, 2L, "quoted", clear = false)
        assertEquals("quoted", flashed.flashId)
        assertSame(flashed, ChatLogic.applyQuoteFlash(flashed, false, "a", 4L, 2L, 3L, "quoted", clear = true))
        assertNull(ChatLogic.applyQuoteFlash(flashed, false, "a", 4L, 2L, 2L, "quoted", clear = true).flashId)
        val newFlash = ChatLogic.applyQuoteFlash(flashed, false, "a", 4L, 3L, 3L, "quoted", clear = false)
        assertEquals("quoted", newFlash.flashId)
        assertSame(newFlash, ChatLogic.applyQuoteFlash(newFlash, false, "a", 4L, 2L, 3L, "quoted", clear = true))
        assertSame(newFlash, ChatLogic.applyQuoteFlash(newFlash, false, "a", 4L, 3L, 3L, "other", clear = true))
        assertNull(ChatLogic.applyQuoteFlash(newFlash, false, "a", 4L, 3L, 3L, "quoted", clear = true).flashId)

        // 多轮 locate / 审批定位：同页只有最新请求可继续；切到 B 后即使拿着最新序号也不能提示或写状态。
        assertFalse(ChatLogic.locateRequestStillOn(loaded, false, "a", 4L, 1L, 2L))
        assertTrue(ChatLogic.locateRequestStillOn(loaded, false, "a", 4L, 2L, 2L))
        assertTrue(ChatLogic.locateRequestStillOn(start, false, "a", 4L, 2L, 2L))
        assertFalse(ChatLogic.locateRequestStillOn(page("b", epoch = 5L), false, "a", 4L, 2L, 2L))

        // 主聊 null→main 归一的同页引用闪烁仍可落地。
        val mainNow = ChatState(sessionId = "main", isMain = true, pageEpoch = 8L, messages = listOf(msg("m", role = "user")))
        assertEquals("m", ChatLogic.applyQuoteFlash(mainNow, true, null, 8L, 1L, 1L, "m", clear = false).flashId)
    }
    // ── P1-04：历史恢复归页面所有：按正式连接代次触发一次，普通历史与翻页各自固定请求归属 ──

    @Test fun chatViewModelOwnsHistoryRecoveryByConnectionGenerationAndRequestSeq() {
        val vm = (File("src/main/java/dev/yoli/pam/ui/ChatViewModel.kt").takeIf { it.exists() }
            ?: File("app/src/main/java/dev/yoli/pam/ui/ChatViewModel.kt")).readText()
        assertTrue("恢复入口由 generationFlow 驱动", "g.client.generationFlow.collect" in vm)
        assertTrue("只处理非零且仍属于当前正式连接的 generation",
            "gen == 0L" in vm && "g.client.generationFlow.value != gen || g.client.connectionGeneration != gen" in vm)
        assertTrue("不再用 state 的 Connected 布尔变化触发恢复", "g.client.state.collect" !in vm)
        assertTrue("普通历史请求有独立递增序号", "private var historyRequestSeq = 0L" in vm && "++historyRequestSeq" in vm)
        assertTrue("页面历史读取显式关闭传输层断线补发并绑定连接代次",
            "retryOnDisconnect = false" in vm && "expectedGeneration = ownership.connectionGeneration" in vm)
        assertTrue("历史归属同时核对页代、会话、连接代次、请求序号与 locate 序号",
            "owner.connectionGeneration == g.client.connectionGeneration" in vm &&
                "owner.requestSeq == historyRequestSeq" in vm &&
                "ChatLogic.historyStillOn(st, owner.isMain, owner.sid, owner.pageEpoch)" in vm)
        assertTrue("翻页保留自己的序号并补上连接代次",
            "loadOlderSeq" in vm && "generation == g.client.connectionGeneration" in vm)
        assertTrue("后续 loadBrief 共用同一历史归属", "private suspend fun loadBrief(ownership: HistoryOwnership)" in vm)
    }

}
