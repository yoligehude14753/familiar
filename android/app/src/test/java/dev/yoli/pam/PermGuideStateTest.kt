// bugs-0.3.9.3 Android A1/A2/A4：引导页按读得到的真实状态写每行（读不到不写「没开」），开头一句按这一轮有没有弹过授权框写，
// 小米专有权限写准路径并说明系统只有「拒绝 / 始终允许」。
package dev.yoli.pam

import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.node.PermGuide.RowStatus
import dev.yoli.pam.node.PermGuide.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class PermGuideStateTest {
    @Test fun notifLockIsUnknownWhenEverythingReadableIsOn() {
        // A2：HyperOS 应用级「悬浮通知」「锁屏通知」读不到；能读的都开着时不能判成「没开」
        assertEquals(State.Unknown, PermGuide.notifLockState(appNotif = true, keyChannelsHeadsUp = true, lockscreenGlobal = true))
        assertEquals(State.Unknown, PermGuide.notifLockState(appNotif = true, keyChannelsHeadsUp = true, lockscreenGlobal = null))
    }

    @Test fun notifLockIsOffWhenAReadablePartIsOff() {
        assertEquals(State.Off, PermGuide.notifLockState(appNotif = false, keyChannelsHeadsUp = true, lockscreenGlobal = true))
        assertEquals(State.Off, PermGuide.notifLockState(appNotif = true, keyChannelsHeadsUp = false, lockscreenGlobal = true))
        assertEquals(State.Off, PermGuide.notifLockState(appNotif = true, keyChannelsHeadsUp = true, lockscreenGlobal = false))
    }

    @Test fun visitedUnknownRowSaysSeenNotOff() {
        assertEquals(RowStatus.TurnOn, PermGuide.rowStatus(State.Unknown, visited = false))
        assertEquals(RowStatus.Seen, PermGuide.rowStatus(State.Unknown, visited = true))
        assertEquals(RowStatus.NotOn, PermGuide.rowStatus(State.Off, visited = true))
        assertEquals(RowStatus.TurnOn, PermGuide.rowStatus(State.Off, visited = false))
        assertEquals(RowStatus.On, PermGuide.rowStatus(State.On, visited = true))
        assertEquals(RowStatus.On, PermGuide.rowStatus(State.On, visited = false))
    }

    @Test fun miuiExtrasStateFollowsTheThreeAppOps() {
        assertEquals(State.On, PermGuide.miuiExtrasState(popup = true, lockscreen = true, notifSms = true))
        assertEquals(State.Off, PermGuide.miuiExtrasState(popup = true, lockscreen = true, notifSms = false)) // 0.3.9.3 真机：10018 = ignore
        assertEquals(State.Off, PermGuide.miuiExtrasState(popup = null, lockscreen = false, notifSms = true))
        assertEquals(State.Unknown, PermGuide.miuiExtrasState(popup = true, lockscreen = true, notifSms = null))
    }

    @Test fun visitedUnknownStepIsNotOfferedAgain() {
        // 读不到的项去过一次就不再是「下一项」，引导一定走得完
        val todo = listOf(PermGuide.MIUI_NOTIF, PermGuide.MIUI_POPUP)
        val granted: (String) -> Boolean = { false }
        assertEquals(PermGuide.MIUI_NOTIF, PermGuide.nextStep(todo, emptySet(), granted))
        assertEquals(PermGuide.MIUI_POPUP, PermGuide.nextStep(todo, setOf(PermGuide.MIUI_NOTIF), granted))
        assertEquals(null, PermGuide.nextStep(todo, todo.toSet(), granted))
    }

    @Test fun bodyMentionsPromptsOnlyWhenTheyWereShown() {
        // A4：一个框都没弹（没有要申请的，或系统直接拒了没弹框）就不说「刚才弹出的授权框之外」
        assertFalse(PermGuide.promptsShown(asked = 0, autoDenied = 0))
        assertFalse(PermGuide.promptsShown(asked = 3, autoDenied = 3))
        assertTrue(PermGuide.promptsShown(asked = 3, autoDenied = 0))
    }

    private fun load(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        return root.listFiles { f -> f.name.endsWith(".xml") }.orEmpty().flatMap { f ->
            Regex("""<string name="([^"]+)">(.*?)</string>""", RegexOption.DOT_MATCHES_ALL).findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList()
        }.toMap()
    }

    @Test fun guideStringsExistInBothChannels() {
        val zh = load("src/main/res/values")
        val en = load("src/global/res/values")
        val keys = listOf("pg_body", "pg_body_after_prompts", "pg_how_notifications_access", "pg_how_usage_access", "pg_how_background", "pg_how_accessibility",
            "pg_how_miui_notif_lock", "pg_how_miui_extras_hyperos", "pg_how_miui_extras", "pg_how_app_perms", "pg_only_always_allow", "pg_seen", "pg_unknown",
            "pg_cant_read_notif_lock", "pg_sub_lockscreen", "pg_sub_popup")
        keys.forEach { k ->
            assertFalse("zh 缺少或留空 $k", zh[k].isNullOrBlank())
            assertFalse("en 缺少或留空 $k", en[k].isNullOrBlank())
        }
    }
}
