package dev.yoli.pam.hands.display

import dev.yoli.pam.hands.display.TaskEndScreen.Plan
import org.junit.Assert.assertEquals
import org.junit.Test

/** 任务结束时后台屏上的 App 要不要挪到主屏：默认不挪，录屏 / 用户屏幕上不闪美团、12306。 */
class TaskEndScreenTest {
    private val own = "dev.yoli.pam"
    private val meituan = "com.sankuai.meituan"
    private val train = "com.MobileTicket"

    private fun plan(onDisplay: Boolean = true, handover: Boolean = false, userAsked: Boolean = false, front: String? = own, app: String? = meituan) =
        TaskEndScreen.plan(onDisplay, handover, userAsked, front, app)

    @Test fun userInFamiliarSeesNothingMove() {
        assertEquals(Plan.STAY, plan(front = own))
    }

    @Test fun userInAnotherAppSeesNothingMove() {
        assertEquals(Plan.STAY, plan(front = "com.tencent.mm"))
        assertEquals(Plan.STAY, plan(front = "com.android.launcher", app = train))
    }

    @Test fun lockedOrUnknownFrontStaysToo() {
        // 以前「用户不用手机（锁屏 / 2 分钟没碰）」就还回主屏；现在读不到前台也不挪
        assertEquals(Plan.STAY, plan(front = null))
        assertEquals(Plan.STAY, plan(front = null, app = null))
    }

    @Test fun doneStoppedOrFailedAllStayOnTheBackgroundScreen() {
        // 结果是什么不影响：plan 不看 outcome，只看是不是要用户亲手做、用户有没有明确要看
        assertEquals(Plan.STAY, plan(front = own, app = meituan))
        assertEquals(Plan.STAY, plan(front = meituan, app = meituan)) // 用户自己把它拿到了主屏：更不用再挪
    }

    @Test fun pageThatNeedsUserHandsIsHandedNotMovedTwice() {
        assertEquals(Plan.HANDED, plan(handover = true))
        assertEquals(Plan.HANDED, plan(handover = true, userAsked = true))
    }

    @Test fun onlyExplicitAskMovesIt() {
        assertEquals(Plan.MOVE, plan(userAsked = true, front = own))
        assertEquals(Plan.MOVE, plan(userAsked = true, front = "com.tencent.mm"))
        assertEquals(Plan.MOVE, plan(userAsked = true, front = null))
        assertEquals("用户已经在看这个 App：不重复挪", Plan.STAY, plan(userAsked = true, front = meituan))
    }

    @Test fun tasksOnTheMainScreenAreNotThisFunctionsBusiness() {
        assertEquals(Plan.STAY, plan(onDisplay = false, userAsked = true))
        assertEquals(Plan.STAY, plan(onDisplay = false, handover = true))
    }
}
