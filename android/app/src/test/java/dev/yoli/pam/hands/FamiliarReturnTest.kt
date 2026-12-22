package dev.yoli.pam.hands

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** K20 冒烟 P1：在手机主屏上做完 / 被停后，手机还停在被操作的那一页。任务进入终态要把手机还给 Familiar。 */
class FamiliarReturnTest {
    private val own = "dev.yoli.pam"
    private val settings = "com.android.settings"

    @Test fun doneOnMainScreenReturnsToFamiliarRightAway() {
        val r = FamiliarReturn(foreground = true, own = own)
        assertTrue(r.atDone(settings))
        assertTrue(r.away)
    }

    @Test fun alreadyInFamiliarOrUnknownTopDoesNothing() {
        assertFalse(FamiliarReturn(true, own).atDone(own))
        assertFalse(FamiliarReturn(true, own).atDone(null))
        assertFalse(FamiliarReturn(true, own).atEnd(own, stoppedOrFailed = true, handover = false))
    }

    @Test fun backgroundScreenTasksAreNotTouched() {
        // 在副屏上做的：用户的屏幕没动过，不用「还给 Familiar」
        val r = FamiliarReturn(foreground = false, own = own)
        assertFalse(r.atDone(settings))
        assertFalse(r.atEnd(settings, stoppedOrFailed = true, handover = false))
    }

    @Test fun userWhoTookOverIsNotInterruptedExceptOnStopOrFailure() {
        val r = FamiliarReturn(true, own) { true }
        assertFalse("用户接手了：做完时不抢他的屏幕", r.atDone(settings))
        assertFalse(r.atEnd(settings, stoppedOrFailed = false, handover = false))
        assertTrue("被停 / 失败是用户或 Familiar 自己叫停的：照样还回", r.atEnd(settings, stoppedOrFailed = true, handover = false))
    }

    @Test fun handoverToUserKeepsThePageInFront() {
        assertFalse(FamiliarReturn(true, own).atEnd(settings, stoppedOrFailed = false, handover = true))
    }

    @Test fun followUpReopensTheAppAndEndsReturnOnlyOnce() {
        val r = FamiliarReturn(true, own)
        assertTrue(r.atDone(settings))
        assertFalse("已经还回去了，收尾不再来一次", r.atEnd(own, stoppedOrFailed = false, handover = false))
        assertEquals("用户回话接着做：先把刚才那个 App 打开", settings, r.onFollowUp())
        assertFalse(r.away)
        assertNull("只重开一次", r.onFollowUp())
        // 接着做完再收尾：这时前台是那个 App，要还给 Familiar
        assertTrue(r.atEnd(settings, stoppedOrFailed = false, handover = false))
    }

    @Test fun endWithoutParkReturnsOnce() {
        val r = FamiliarReturn(true, own)
        assertTrue(r.atEnd(settings, stoppedOrFailed = true, handover = false))
        assertFalse(r.atEnd(settings, stoppedOrFailed = true, handover = false))
    }

    @Test fun touchBeforeFamiliarActedOrBeforeStartIsNotATakeover() {
        // 点「现在可以」在任务开始之后、Familiar 第一次动手之前：不算用户接手
        assertFalse(FamiliarReturn.userTookOver(lastUserMs = 1_000, lastOwnMs = 2_000, startedMs = 500))
        assertFalse(FamiliarReturn.userTookOver(lastUserMs = 100, lastOwnMs = 0, startedMs = 500))
        assertTrue("Familiar 最后一次动手之后他碰了屏幕", FamiliarReturn.userTookOver(lastUserMs = 3_000, lastOwnMs = 2_000, startedMs = 500))
    }
}
