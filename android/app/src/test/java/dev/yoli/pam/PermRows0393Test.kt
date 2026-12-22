// 权限页文案与开关（ui/PermissionsScreen.kt，bugs-0.3.9.2 P2、P3、P6）与这批新文案两渠道对齐。
package dev.yoli.pam

import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.ui.MIUI_ROWS
import dev.yoli.pam.ui.modeText
import dev.yoli.pam.ui.reportNeedsPerm
import dev.yoli.pam.ui.reportShownOn
import dev.yoli.pam.ui.sysRowLabel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class PermRows0393Test {
    @Test fun alwaysAllowWithoutSystemPermissionSaysNeedsAccess() {
        // P3：右边不再写「始终允许」，和下面「去开启」不矛盾
        assertEquals(R.string.np_mode_need, modeText(NodePolicy.Mode.Allow, sysOff = true))
        assertEquals(R.string.np_mode_allow, modeText(NodePolicy.Mode.Allow, sysOff = false))
        assertEquals(R.string.np_mode_ask, modeText(NodePolicy.Mode.Ask, sysOff = true))
        assertEquals(R.string.np_mode_deny, modeText(NodePolicy.Mode.Deny, sysOff = true))
    }

    @Test fun reportSwitchIsOffWhenPermissionMissing() {
        // P6：开着但系统没给，开关显示关并给一行「去开启」
        assertFalse(reportShownOn(enabled = true, sysOk = false))
        assertTrue(reportNeedsPerm(enabled = true, sysOk = false))
        assertTrue(reportShownOn(enabled = true, sysOk = true))
        assertFalse(reportNeedsPerm(enabled = true, sysOk = true))
        assertFalse(reportShownOn(enabled = false, sysOk = true))
        assertFalse(reportNeedsPerm(enabled = false, sysOk = false)) // 用户自己关的不提示
    }

    @Test fun miuiRowsListAllThreeXiaomiOnlyPermissions() {
        // P2：通知类短信、后台弹出界面、锁屏显示都在权限页；锁屏 / 悬浮通知不进首次引导、只在权限页列一行
        assertEquals(setOf("miui_notif_sms", "miui_background_popup", "miui_lockscreen", "miui_notif_lock"), MIUI_ROWS)
        assertFalse(dev.yoli.pam.node.PermGuide.MIUI_NOTIF in dev.yoli.pam.node.PermGuide.SETTINGS)
        MIUI_ROWS.forEach { assertNotNull(it, sysRowLabel(it)) }
        assertNotNull(sysRowLabel("sms"))
    }

    private fun load(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList() }.toMap()
    }

    @Test fun newStringsExistInBothChannels() {
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        val ph = { s: String -> Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList() }
        listOf("pg_miui_extras", "pg_why_miui_extras", "pg_app_perms", "pg_why_app_perms", "pg_blocked_fmt", "nps_miui_notif_sms_desc",
            "nps_miui_lockscreen", "nps_miui_lockscreen_desc", "np_mode_need", "nps_report_need", "nps_a11y_button_hint", "np_need_fmt",
            "about_notes_incoming_fmt", "about_notes_current_fmt", "ota_auto_started_fmt",
            "update_cant_upgrade", "update_newer_dev_fmt", "update_newer_fmt", "update_install_failed", "update_install_downgrade", "update_install_conflict", "update_install_storage",
            "update_install_invalid", "update_install_blocked", "update_install_other").forEach { k ->
            assertTrue("cn 缺 $k", !cn[k].isNullOrBlank())
            assertTrue("global 缺 $k", !global[k].isNullOrBlank())
            assertEquals("占位符不一致：$k", ph(cn[k]!!), ph(global[k]!!))
        }
        assertFalse("cn 的 np_need_fmt 不该再说「还要开启」", cn["np_need_fmt"]!!.contains("还要开启"))
    }
}
