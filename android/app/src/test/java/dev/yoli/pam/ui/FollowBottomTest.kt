package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 手机任务卡步骤框「跟随底部」状态机（PhoneCardLogic FollowBottom），按界面接线的顺序喂 observe */
class FollowBottomTest {
    private val unmeasured = Int.MAX_VALUE

    private fun idle(state: FollowBottomState, value: Int, maxValue: Int) = FollowBottom.observe(state, value, maxValue, userScrolling = false)
    private fun dragging(state: FollowBottomState, value: Int, maxValue: Int) = FollowBottom.observe(state, value, maxValue, userScrolling = true)

    @Test fun unmeasuredStartCountsAsFollowing() {
        val initial = FollowBottomState()
        assertEquals(FollowMode.Unknown, initial.mode)
        assertTrue(initial.follows)
        // effect 早于测量：maxValue 还是哨兵值，不下结论、不自动滚
        val beforeMeasure = idle(initial, 0, unmeasured)
        assertEquals(FollowMode.Unknown, beforeMeasure.mode)
        assertFalse(FollowBottom.wantsAutoScroll(beforeMeasure, 0, unmeasured))
        // 量出来了：不在底也照样跟随并滚到底（旧实现这里会判成 stuck=false 停在最旧一步）
        val measured = idle(beforeMeasure, 0, 400)
        assertEquals(FollowMode.Following, measured.mode)
        assertTrue(FollowBottom.wantsAutoScroll(measured, 0, 400))
    }

    @Test fun contentFitsNeedsNoScroll() {
        val measured = idle(FollowBottomState(), 0, 0)
        assertEquals(FollowMode.Following, measured.mode)
        assertFalse(FollowBottom.wantsAutoScroll(measured, 0, 0))
    }

    @Test fun newStepKeepsFollowing() {
        var state = idle(FollowBottomState(), 0, 400)
        state = idle(state, 400, 400) // 自动滚到底
        assertFalse(FollowBottom.wantsAutoScroll(state, 400, 400))
        // 新步骤让 maxValue 变大、value 没动：仍跟随，并要滚到新的底
        state = idle(state, 400, 520)
        assertEquals(FollowMode.Following, state.mode)
        assertTrue(FollowBottom.wantsAutoScroll(state, 400, 520))
    }

    @Test fun userScrollUpIsNotPulledBack() {
        var state = idle(idle(FollowBottomState(), 0, 400), 400, 400)
        state = dragging(state, 300, 400)
        state = dragging(state, 120, 400)
        assertEquals(FollowMode.Detached, state.mode)
        state = idle(state, 120, 400)
        assertEquals(FollowMode.Detached, state.mode)
        assertFalse(state.userScrolling)
        // 他翻上去之后来了新步骤：不拽回
        state = idle(state, 120, 520)
        assertEquals(FollowMode.Detached, state.mode)
        assertFalse(FollowBottom.wantsAutoScroll(state, 120, 520))
    }

    @Test fun userReturningToBottomResumesFollowing() {
        var state = idle(idle(FollowBottomState(), 0, 400), 400, 400)
        state = idle(dragging(state, 100, 400), 100, 400)
        assertEquals(FollowMode.Detached, state.mode)
        state = dragging(state, 390, 400) // 离底 10px，在 STICK_SLACK_PX 内
        state = idle(state, 390, 400)
        assertEquals(FollowMode.Following, state.mode)
        state = idle(state, 390, 600)
        assertTrue(FollowBottom.wantsAutoScroll(state, 390, 600))
    }

    @Test fun contentGrowthDuringGestureDoesNotStealScroll() {
        var state = idle(idle(FollowBottomState(), 0, 400), 400, 400)
        // 他按住了还没拖动，这时新步骤进来
        state = dragging(state, 400, 400)
        state = dragging(state, 400, 560)
        assertTrue(state.userScrolling)
        assertEquals(FollowMode.Following, state.mode) // 内容长高不算他离开底部
        assertFalse(FollowBottom.wantsAutoScroll(state, 400, 560)) // 手势中不抢
        // 手势结束、位置没动：仍跟随，这时才补滚到底
        state = idle(state, 400, 560)
        assertFalse(state.userScrolling)
        assertTrue(FollowBottom.wantsAutoScroll(state, 400, 560))
    }

    @Test fun gestureThatMovesUpWhileContentGrowsDetaches() {
        var state = idle(idle(FollowBottomState(), 0, 400), 400, 400)
        state = dragging(state, 400, 560)
        state = dragging(state, 200, 560)
        assertEquals(FollowMode.Detached, state.mode)
        assertFalse(FollowBottom.wantsAutoScroll(idle(state, 200, 560), 200, 560))
    }

    @Test fun interruptedAutoScrollLeavesConsistentState() {
        // 自动滚到一半被他的手势打断：之后看的是他的手势停在哪，不残留「以为已经到底」
        var state = idle(FollowBottomState(), 0, 400)
        state = dragging(state, 150, 400)
        state = idle(state, 150, 400)
        assertEquals(FollowMode.Detached, state.mode)
        assertFalse(FollowBottom.wantsAutoScroll(state, 150, 400))
    }

    @Test fun contentShrinkingToBottomReattaches() {
        var state = idle(idle(FollowBottomState(), 0, 400), 400, 400)
        state = idle(dragging(state, 100, 400), 100, 400)
        // 内容变短（例如重新渲染），离底已在容差内：不是他滚的，也恢复跟随
        state = idle(state, 100, 110)
        assertEquals(FollowMode.Following, state.mode)
    }

    @Test fun gestureWhileUnmeasuredKeepsUnknown() {
        var state = dragging(FollowBottomState(), 0, unmeasured)
        assertTrue(state.userScrolling)
        state = idle(state, 0, unmeasured)
        assertEquals(FollowMode.Unknown, state.mode)
        assertFalse(state.userScrolling)
        assertTrue(state.follows)
    }

    @Test fun reduceEventsDirectly() {
        var state = FollowBottom.reduce(FollowBottomState(), FollowEvent.Position(0, 300))
        assertEquals(FollowMode.Following, state.mode)
        state = FollowBottom.reduce(state, FollowEvent.UserScrollEnd(0, 300)) // 没开始的结束：忽略
        assertFalse(state.userScrolling)
        state = FollowBottom.reduce(state, FollowEvent.UserScrollStart)
        state = FollowBottom.reduce(state, FollowEvent.UserScrollEnd(50, 300))
        assertEquals(FollowMode.Detached, state.mode)
        assertFalse(state.userScrolling)
    }

    @Test fun scrollMeasuredTreatsSentinelAsUnknown() {
        assertFalse(PhoneCards.scrollMeasured(Int.MAX_VALUE))
        assertTrue(PhoneCards.scrollMeasured(0))
        assertTrue(PhoneCards.scrollMeasured(1234))
    }
}
