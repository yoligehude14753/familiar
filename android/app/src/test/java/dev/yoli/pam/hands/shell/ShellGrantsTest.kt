// shell 一次开齐权限的纯逻辑（hands/shell/ShellGrants.kt）：清单、只补没开过的、结论要回读、权限页「没开完」只算必需项、摘无障碍悬浮按钮。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.ui.SysPerms
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ShellGrantsTest {
    private val pkg = "dev.yoli.pam"
    private val listener = "$pkg/dev.yoli.pam.channels.collect.ChannelListenerService"

    /** 清单文件里声明的全部权限 */
    private val declared: Set<String> = Regex("""<uses-permission[^>]*android:name="([^"]+)"""")
        .findAll(listOf("src/main/AndroidManifest.xml", "app/src/main/AndroidManifest.xml", "android/app/src/main/AndroidManifest.xml")
            .map(::File).first { it.exists() }.readText()).map { it.groupValues[1] }.toSet()

    private fun plan(sdk: Int = 35, miui: Boolean = true) = ShellGrants.plan(pkg, sdk, miui, declared, listener)
    private fun cmds(key: String, sdk: Int = 35, miui: Boolean = true) = plan(sdk, miui).first { it.key == key }.commands

    @Test fun `every declared runtime permission is granted by some item`() {
        val granted = plan().flatMap { it.commands }.filter { it.startsWith("pm grant $pkg ") }.map { it.removePrefix("pm grant $pkg ") }.toSet()
        // 清单里要用户点头的权限（危险权限 + 健康连接）一条不落；装时自动给的、专门走 appop / 设置页的不在这里
        val expect = declared.filter { p ->
            p.startsWith("android.permission.health.") || p.removePrefix("android.permission.") in setOf(
                "RECORD_AUDIO", "POST_NOTIFICATIONS", "ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION", "ACCESS_BACKGROUND_LOCATION",
                "READ_CALENDAR", "WRITE_CALENDAR", "READ_CONTACTS", "WRITE_CONTACTS", "READ_SMS", "RECEIVE_SMS", "RECEIVE_MMS", "SEND_SMS",
                "READ_CALL_LOG", "CALL_PHONE", "READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO", "READ_MEDIA_AUDIO", "ACCESS_MEDIA_LOCATION",
            )
        }.toSet()
        assertTrue(expect.size >= 28)
        assertEquals(expect, granted)
        assertEquals(11, cmds("health").size)
    }

    @Test fun `special access uses the stock commands`() {
        assertEquals(listOf("cmd notification allow_listener $listener"), cmds("notifications_access"))
        assertEquals(listOf("appops set $pkg GET_USAGE_STATS allow"), cmds("usage_access"))
        assertEquals(listOf("cmd deviceidle whitelist +$pkg"), cmds("background")) // Mika PermissionCommands.whitelistAdd
        assertEquals(listOf("appops set $pkg REQUEST_INSTALL_PACKAGES allow"), cmds(ShellGrants.INSTALL))
    }

    @Test fun `xiaomi ops only on xiaomi`() {
        assertEquals(listOf("appops set $pkg 10018 allow"), cmds("miui_notif_sms"))
        assertEquals(listOf("appops set $pkg 10020 allow"), cmds("miui_lockscreen"))
        assertEquals(listOf("appops set $pkg 10021 allow"), cmds("miui_background_popup"))
        assertEquals(listOf("appops set $pkg 10008 allow"), cmds(ShellGrants.AUTOSTART))
        val keys = plan(miui = false).map { it.key }
        assertTrue(keys.none { it.startsWith("miui_") || it == ShellGrants.AUTOSTART })
    }

    @Test fun `permissions follow the system version and background location comes after foreground`() {
        assertEquals(listOf("pm grant $pkg android.permission.READ_EXTERNAL_STORAGE", "pm grant $pkg android.permission.ACCESS_MEDIA_LOCATION"), cmds("photos", sdk = 32))
        assertTrue(cmds("photos", sdk = 34).none { it.endsWith("READ_EXTERNAL_STORAGE") })
        assertTrue(plan(sdk = 32).none { it.key == "notifications" }) // 通知权限 API 33 起才有
        val keys = plan().map { it.key }
        assertTrue(keys.indexOf("location") < keys.indexOf("location_always"))
        // 没声明的权限不授；一条命令都没有的项不列
        assertTrue(ShellGrants.plan(pkg, 35, false, emptySet(), listener).map { it.key } == listOf("notifications_access", "usage_access", "background"))
    }

    @Test fun `writing calendar and contacts is left out until accounts is on`() {
        val off = ShellGrants.plan(pkg, 35, false, declared, listener, writes = false)
        val granted = off.flatMap { it.commands }
        assertTrue(granted.none { it.endsWith("WRITE_CALENDAR") || it.endsWith("WRITE_CONTACTS") })
        assertTrue(off.none { it.key == "calendar_write" })
        assertEquals(listOf("pm grant $pkg android.permission.READ_CONTACTS"), off.first { it.key == "contacts" }.commands)
        assertTrue(plan().flatMap { it.commands }.any { it.endsWith("WRITE_CONTACTS") })
    }

    @Test fun `only items never applied are pending`() {
        val p = plan()
        assertEquals(p, ShellGrants.pending(p, emptySet()))
        // 开过的不再自动开：之后关着是用户自己关的
        assertTrue(ShellGrants.pending(p, setOf("sms", "location")).none { it.key == "sms" || it.key == "location" })
        assertTrue(ShellGrants.pending(p, p.map { it.key }.toSet()).isEmpty())
    }

    @Test fun `an item counts only when the system really changed`() {
        assertTrue(ShellGrants.verdict(exitOk = true, on = true))
        assertTrue(ShellGrants.verdict(exitOk = true, on = null)) // 读不到状态：只看命令
        assertFalse(ShellGrants.verdict(exitOk = true, on = false)) // appops set 回 0 却没写进去
        assertFalse(ShellGrants.verdict(exitOk = false, on = null))
        assertEquals("Exception occurred while executing 'grant':", ShellGrants.firstLine("\n  Exception occurred while executing 'grant':\njava.lang.SecurityException: x"))
        assertNull(ShellGrants.firstLine(" \n"))
        assertTrue(ShellGrants.needsMiuiSecurity("java.lang.SecurityException: grantRuntimePermission: Neither user 2000 nor current process has android.permission.GRANT_RUNTIME_PERMISSIONS."))
        assertFalse(ShellGrants.needsMiuiSecurity("Unknown permission: x"))
        assertFalse(ShellGrants.needsMiuiSecurity(null))
    }

    @Test fun `readback waits out a command that hasn't flushed yet`() {
        // 命令成功、这一项立刻回读还没开（cmd notification allow_listener 刚返回设置没落盘）：先别判失败，继续轮询
        assertNull(ShellGrants.readbackDone(exitOk = true, on = false))
        // 成功且读到开了：收工算开
        assertTrue(ShellGrants.readbackDone(exitOk = true, on = true)!!)
        // 成功但读不到状态（小米自启动 / 读应用列表）：只认命令，直接算开，不白等
        assertTrue(ShellGrants.readbackDone(exitOk = true, on = null)!!)
        // 命令本身没成功：不用等，失败
        assertFalse(ShellGrants.readbackDone(exitOk = false, on = false)!!)
        assertFalse(ShellGrants.readbackDone(exitOk = false, on = null)!!)
    }

    @Test fun `reconcile fixes items the system shows as on`() {
        // 系统此刻确实开着、却没记成开过（回读时序误判）：纠正成开过
        assertTrue(ShellGrants.needsReconcile(onNow = true, applied = false, hasFail = false))
        // 开着、还留着失败记录：纠正并清掉失败
        assertTrue(ShellGrants.needsReconcile(onNow = true, applied = true, hasFail = true))
        // 已经记成开过、也没失败记录：不用动
        assertFalse(ShellGrants.needsReconcile(onNow = true, applied = true, hasFail = false))
        // 系统此刻没开 / 读不到：不替用户记成开过（关着是用户自己关的）
        assertFalse(ShellGrants.needsReconcile(onNow = false, applied = false, hasFail = true))
        assertFalse(ShellGrants.needsReconcile(onNow = null, applied = false, hasFail = true))
    }

    @Test fun `notification access is read from the service, not the lagging setting`() {
        val on = dev.yoli.pam.notify.SystemPerms
        // allow_listener 刚返回：通知服务已批准、secure 设置还是旧值 → 以服务为准算开，设置不该被读
        assertTrue(on.listenerOn(true) { error("服务答得上来就不读设置") })
        // 服务说没开：设置里残留的旧值不算
        assertFalse(on.listenerOn(false) { true })
        // 问不到服务（异常）才退回设置
        assertTrue(on.listenerOn(null) { true })
        assertFalse(on.listenerOn(null) { false })
    }

    @Test fun `not finished counts required rows only`() {
        val keys = listOf("notifications", "sms", "location", "photos", "health", "location_always", "autostart", "miui_notif_sms")
        val st = mapOf(
            "notifications" to SysPerms.State.Granted, "sms" to SysPerms.State.Denied, "location" to SysPerms.State.Approximate,
            "photos" to SysPerms.State.NotDetermined, "health" to SysPerms.State.NotDetermined, "location_always" to SysPerms.State.Denied,
            "autostart" to SysPerms.State.Unknown, "miui_notif_sms" to SysPerms.State.Unknown,
        )
        // 健康、后台定位是可选项；读不到的小米开关不算没开；大致位置算开了
        assertEquals(listOf("sms", "photos"), SysPerms.missingRequired(keys) { st.getValue(it) })
        assertTrue(SysPerms.missingRequired(keys) { SysPerms.State.Granted }.isEmpty())
    }

    @Test fun `accessibility shortcut is removed and other targets stay`() {
        val own = "$pkg/dev.yoli.pam.accessibility.PamAccessibilityService"
        assertEquals("settings put secure accessibility_button_targets 'com.x/com.x.Svc'",
            ShellChannel.dropShortcutCommand("accessibility_button_targets", "com.x/com.x.Svc:$own\n", pkg))
        assertEquals("settings delete secure accessibility_button_targets", ShellChannel.dropShortcutCommand("accessibility_button_targets", own, pkg))
        assertNull(ShellChannel.dropShortcutCommand("accessibility_button_targets", "null", pkg))
        assertNull(ShellChannel.dropShortcutCommand("accessibility_button_targets", "com.x/com.x.Svc", pkg))
    }

    @Test fun `xiaomi no-freeze list keeps other apps and adds Familiar once`() {
        // 名单是电量管理写的 "a, b, c"：按逗号拆、去空格后整词比对，包名是别人的前缀不算
        assertTrue(FreezeGuard.listed("com.tencent.mm, $pkg", pkg))
        assertTrue(FreezeGuard.listed(pkg, pkg))
        assertFalse(FreezeGuard.listed("com.tencent.mm, $pkg.global", pkg))
        assertFalse(FreezeGuard.listed(null, pkg))
        assertFalse(FreezeGuard.listed("", pkg))
        // 命令：先读现值，不在里面才追加，别的应用原样保留；只在小米手机的清单里
        val cmd = cmds(ShellGrants.MIUI_NO_FREEZE).single()
        assertEquals(FreezeGuard.listCommand(pkg), cmd)
        assertTrue(cmd.startsWith("v=\$(settings get system MILLET_NO_RESTRICT_APP)"))
        assertTrue(cmd.contains("settings put system MILLET_NO_RESTRICT_APP \"\${v:+\$v, }$pkg\""))
        assertTrue(cmd.contains("*,$pkg,*) ;;"))
        assertTrue(plan(miui = false).none { it.key == ShellGrants.MIUI_NO_FREEZE })
    }

    @Test fun `helper thaws Familiar only when a process is frozen, then puts it back on the list`() {
        assertTrue(FreezeGuard.frozen(listOf("0\n", "1\n")))
        assertFalse(FreezeGuard.frozen(listOf("0\n", "0")))
        assertFalse(FreezeGuard.frozen(listOf(null))) // 读不到（进程刚没了）不算冻住
        assertFalse(FreezeGuard.frozen(emptyList()))
        assertEquals(listOf("cmd greezer thuid 10265 1", FreezeGuard.listCommand(pkg)), FreezeGuard.rescue(pkg, 10265)) // 先解冻再补名单
    }

    @Test fun `sticky item is redone when the system dropped it, others stay untouched`() {
        val p = plan()
        val all = p.map { it.key }.toSet()
        // 都开过、名单里也还在：这一轮没事做
        assertTrue(ShellGrants.autoTodo(p, all, emptySet()).isEmpty())
        // 都开过，但系统把名单重写了、Familiar 不在里面：只补这一项
        assertEquals(listOf(ShellGrants.MIUI_NO_FREEZE), ShellGrants.autoTodo(p, all, setOf(ShellGrants.MIUI_NO_FREEZE)).map { it.key })
        // 别的项开过之后关着是用户自己关的，不因为「此刻没开」重做
        assertTrue(ShellGrants.autoTodo(p, all, setOf("sms", "notifications_access")).isEmpty())
        // 没开过的照旧都做
        assertEquals(p, ShellGrants.autoTodo(p, emptySet(), emptySet()))
    }

    @Test fun `items the user turned off are never reopened, only ones the system took back`() {
        val p = plan()
        val all = p.map { it.key }.toSet()
        // 用户自己关的打电话、发短信、后台定位、自启动：不管升没升级都不补
        val off = setOf("phone_call", "sms_send", "location_always", ShellGrants.AUTOSTART)
        assertTrue(ShellGrants.autoTodo(p, all, off).isEmpty())
        assertEquals(off, ShellGrants.userOff(all, off, emptySet()))
        // 系统因长期不用收回的照常补，补的只有它
        assertEquals(listOf("sms"), ShellGrants.autoTodo(p, all, off + "sms", revoked = setOf("sms")).map { it.key })
        assertEquals(off, ShellGrants.userOff(all, off + "sms", setOf("sms")))
        // 盯着的项不算用户关的
        assertTrue(ShellGrants.userOff(all, setOf(ShellGrants.MIUI_NO_FREEZE), emptySet()).isEmpty())
    }

    @Test fun `reads system auto-revoked permissions from dumpsys`() {
        val out = """
            |    runtime permissions:
            |      android.permission.READ_SMS: granted=false, flags=[ USER_SENSITIVE_WHEN_GRANTED|AUTO_REVOKED ]
            |      android.permission.RECEIVE_SMS: granted=false, flags=[ USER_SENSITIVE_WHEN_GRANTED|AUTO_REVOKED ]
            |      android.permission.CALL_PHONE: granted=false, flags=[ USER_SET|USER_SENSITIVE_WHEN_GRANTED ]
            |      android.permission.READ_CONTACTS: granted=true, flags=[ USER_SENSITIVE_WHEN_GRANTED ]
        """.trimMargin()
        assertEquals(setOf("READ_SMS", "RECEIVE_SMS"), ShellGrants.autoRevokedPerms(out))
        assertEquals(setOf("sms"), ShellGrants.revokedKeys(plan(), ShellGrants.autoRevokedPerms(out)))
        assertTrue(ShellGrants.autoRevokedPerms(null).isEmpty())
    }

    @Test fun `approximate location is the user's choice and is not upgraded to precise`() {
        assertEquals(true, ShellGrants.stateOn("location", SysPerms.State.Approximate))
        assertEquals(false, ShellGrants.stateOn("photos", SysPerms.State.Approximate))
        assertEquals(false, ShellGrants.stateOn("location", SysPerms.State.Denied))
        assertNull(ShellGrants.stateOn("health", SysPerms.State.Unknown))
    }

    @Test fun `auto revoke guidance only for users without the helper`() {
        assertTrue(dev.yoli.pam.ui.autoRevokeGuide(35, paired = false, exempt = false))
        assertFalse(dev.yoli.pam.ui.autoRevokeGuide(35, paired = true, exempt = false))
        assertFalse(dev.yoli.pam.ui.autoRevokeGuide(35, paired = false, exempt = true))
        assertFalse(dev.yoli.pam.ui.autoRevokeGuide(35, paired = false, exempt = null))
        assertFalse(dev.yoli.pam.ui.autoRevokeGuide(29, paired = false, exempt = false))
    }

    @Test fun `half granted runtime rows are repaired on every connect`() {
        // 0.3.9.28 真机：精确定位 granted、大致定位 granted=false，升级前后都没补回
        assertTrue(ShellGrants.brokenGrant("location", mapOf("ACCESS_FINE_LOCATION" to true, "ACCESS_COARSE_LOCATION" to false)))
        assertFalse(ShellGrants.brokenGrant("location", mapOf("ACCESS_FINE_LOCATION" to false, "ACCESS_COARSE_LOCATION" to true))) // 用户选了大致位置
        assertFalse(ShellGrants.brokenGrant("location", mapOf("ACCESS_FINE_LOCATION" to false, "ACCESS_COARSE_LOCATION" to false)))
        assertTrue(ShellGrants.brokenGrant("contacts", mapOf("READ_CONTACTS" to true, "WRITE_CONTACTS" to false)))
        assertFalse(ShellGrants.brokenGrant("photos", mapOf("READ_MEDIA_IMAGES" to true, "READ_MEDIA_VIDEO" to false)))
        assertFalse(ShellGrants.brokenGrant("microphone", mapOf("RECORD_AUDIO" to false)))
        val p = plan()
        val all = p.map { it.key }.toSet()
        assertEquals(listOf("location"), ShellGrants.autoTodo(p, all, emptySet(), broken = setOf("location")).map { it.key })
    }

    @Test fun `reads a xiaomi app op from appops output`() {
        val out = "MIUIOP(10004): ignore\nMIUIOP(10008): ignore; time=+3h ago; rejectTime=+4m ago\nMIUIOP(10022): allow\n"
        assertEquals(false, ShellGrants.appOpAllowed(out, 10008))
        assertEquals(true, ShellGrants.appOpAllowed(out, 10022))
        assertNull(ShellGrants.appOpAllowed(out, 10018))
        assertEquals(true, ShellGrants.appOpAllowed("10008: allow", 10008))
        assertNull(ShellGrants.appOpAllowed(null, 10008))
    }

    @Test fun `helper only rewrites the background restriction when it is on`() {
        val cmd = FreezeGuard.unrestrictCommand("dev.yoli.pam")
        fun run(get: String): String { // 用假的 cmd 跑一遍真命令：get 返回给定文本，set 记一笔
            val dir = java.nio.file.Files.createTempDirectory("fz").toFile()
            java.io.File(dir, "cmd").apply {
                writeText("#!/bin/sh\nif [ \"\$2\" = get ]; then printf '%s\\n' \"$get\"; else echo \"\$*\" >> ${dir.path}/set; fi\n"); setExecutable(true)
            }
            val p = ProcessBuilder("/bin/sh", "-c", cmd).apply { environment()["PATH"] = dir.path + ":/usr/bin:/bin" }.redirectErrorStream(true).start()
            val out = p.inputStream.bufferedReader().readText(); p.waitFor()
            return out.trim() + "|" + (java.io.File(dir, "set").takeIf { it.exists() }?.readText()?.trim() ?: "")
        }
        assertEquals("fixed|appops set dev.yoli.pam RUN_ANY_IN_BACKGROUND allow", run("RUN_ANY_IN_BACKGROUND: ignore; time=+1m ago"))
        assertEquals("|", run("RUN_ANY_IN_BACKGROUND: allow; time=+46m7s746ms ago")) // 本机 2026-11-11 的实际输出
        assertEquals("|", run("No operations.\nDefault mode: allow"))
    }

    // ---- 权限页「配对后自动开启的」：哪些是 Familiar 自己开的、怎么逐项关掉
    @Test fun `every command in the real plan has its own reverse command except the freeze list`() {
        val sms = plan().first { it.key == "sms" }
        assertEquals(sms.commands.map { it.replaceFirst("pm grant ", "pm revoke ") }, sms.commands.map { GrantLedger.reverseCommand(it) })
        fun reverseOf(key: String) = plan().first { it.key == key }.commands.map(GrantLedger::reverseCommand)
        assertEquals(listOf("cmd notification disallow_listener $listener"), reverseOf("notifications_access"))
        assertEquals(listOf("appops set $pkg GET_USAGE_STATS default"), reverseOf("usage_access"))
        assertEquals(listOf("cmd deviceidle whitelist -$pkg"), reverseOf("background"))
        assertEquals(listOf("appops set $pkg 10008 default"), reverseOf(ShellGrants.AUTOSTART))
        // 不是权限的（小米后台冻结豁免）不给关
        assertEquals(listOf<String?>(null), reverseOf(ShellGrants.MIUI_NO_FREEZE))
        // 每条权限各是一个单元：照片一行的几条命令各自能单独收回
        val photos = plan().first { it.key == "photos" }.commands
        assertTrue(photos.size > 1)
        assertEquals(photos.size, photos.mapNotNull(GrantLedger::reverseCommand).distinct().size)
    }

    @Test fun `an item the user turned off is not opened again by the automatic round`() {
        // 开过（applied）、此刻关着、不是系统收回的 = 用户关的：自动补不碰它（设计不变，只是用户现在能在权限页自己关）
        val p = plan()
        assertTrue(ShellGrants.autoTodo(p, applied = p.map { it.key }.toSet(), offNow = setOf("sms")).none { it.key == "sms" })
    }
}
