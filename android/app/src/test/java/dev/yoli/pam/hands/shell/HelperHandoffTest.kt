// 出处：Mika core/src/test/kotlin/com/wangzan101/mika/core/shell/HelperHandoffTest.kt（Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/）。改动：包名换成 Familiar 的，去掉 Familiar 没搬的部分。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.HelperHandoff.Reject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Test

class HelperHandoffTest {
    private class MemStore : NonceStore {
        var slots = NonceSlots()
        override fun load() = slots
        override fun save(slots: NonceSlots) { this.slots = slots }
    }

    private var now = 1_000L
    private var wall = 1_700_000_000_000L

    private fun nonces(store: NonceStore = MemStore()): HandoffNonces {
        var n = 0
        return HandoffNonces(store, clock = { now }, wallClock = { wall }) { "n${++n}" }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun usbScriptIsRewrittenWithAFreshNonceWhenNoncesAreClearedWhileNoHelperIsConnected() = runTest {
        var n = 0
        val gate = HandoffNonces(MemStore(), clock = { now }, wallClock = { wall }) { "f00d%04d".format(++n) }
        val helper = MutableStateFlow<Any?>(null)
        val written = mutableListOf<String>()
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) {
            HelperHandoff.usbScriptWrites(helper, gate.resets).collect { connected ->
                written += HelperHandoff.usbFile(connected, "/a.apk", "p", 1, { "pin" }, gate::usbNonce, "/s.sh")
            }
        }
        assertEquals(1, written.size)
        val stale = gate.usbNonce()
        assertTrue(written[0].contains(stale))
        // 解除配对:助手一直不在,也要重写,新脚本里是新口令,旧的不再认
        gate.clear()
        assertEquals(2, written.size)
        assertFalse(written[1].contains(stale))
        assertFalse(gate.matches(stale))
        assertTrue(gate.matches(gate.usbNonce()))
        assertTrue(written[1].contains(gate.usbNonce()))
    }

    @Test
    fun onlyShellWithMatchingIdsAndCurrentApkPasses() {
        fun check(uid: Int = 2000, pid: Int = 77, rUid: Int = uid, rPid: Int = pid, apk: String? = "/a.apk", binder: Boolean = true) =
            HelperHandoff.check(uid, pid, rUid, rPid, apk, "/a.apk", binder)
        assertNull(check())
        assertEquals(Reject.NotShell, check(uid = 10123))
        assertEquals(Reject.NotShell, check(uid = 0))
        assertEquals(Reject.IdMismatch, check(rPid = 78))
        assertEquals(Reject.IdMismatch, check(rUid = 0))
        assertEquals(Reject.StaleApk, check(apk = "/old.apk"))
        assertEquals(Reject.StaleApk, check(apk = null))
        assertEquals(Reject.NoBinder, check(binder = false))
    }

    // ---- Familiar 自更新后，更新前起的旧助手自己再起新助手（不用电脑跑 usb-start.sh） ----

    @Test
    fun staleHelperIsOnlyRecognizedAfterShellAndIdChecks() {
        // 不是 shell / 自报身份对不上的，不会被当成「旧 APK 的助手」去借它的 runCommand：先是 NotShell / IdMismatch
        assertEquals(Reject.NotShell, HelperHandoff.check(10123, 77, 10123, 77, "/old.apk", "/a.apk", true))
        assertEquals(Reject.IdMismatch, HelperHandoff.check(2000, 77, 2000, 78, "/old.apk", "/a.apk", true))
        assertEquals(Reject.StaleApk, HelperHandoff.check(2000, 77, 2000, 77, "/old.apk", "/a.apk", true))
    }

    @Test
    fun relaunchCommandReadsNonceFromFileAndNeverPutsItOnTheCommandLine() {
        val nonce = "deadbeef".repeat(8)
        val cmd = HelperHandoff.relaunchCommand("/data/app/new/base.apk", "dev.yoli.pam", 10234, "pinpin", "/storage/emulated/0/Android/data/dev.yoli.pam/files/.helper-relaunch")
        assertFalse(cmd.contains(nonce))
        // 同一个助手：类、进程名、包名、uid、签名指纹都和普通启动一样，APK 是新的
        assertTrue(cmd.contains("CLASSPATH='/data/app/new/base.apk'"))
        assertTrue(cmd.contains("--nice-name='dev.yoli.pam:helper'"))
        assertTrue(cmd.contains("${HelperHandoff.HELPER_CLASS} 'dev.yoli.pam' 10234 'pinpin'"))
        // 读完立刻删文件；没读到口令就不起
        assertTrue(cmd.indexOf("rm -f") > cmd.indexOf("cat "))
        assertTrue(cmd.contains("[ -n \"\$n\" ] || exit 1"))
        assertTrue(cmd.contains("setsid"))
        // 命令要能在 runCommand 里很快返回：助手放进后台、输出丢掉
        assertTrue(cmd.endsWith(">/dev/null 2>&1 &)"))
        // 路径里的单引号被转义，不会截断命令
        assertTrue(HelperHandoff.relaunchCommand("/a'b.apk", "p", 1, "x", "/f").contains("'/a'\\''b.apk'"))
    }

    @Test
    fun relaunchCooldownStopsLoops() {
        assertTrue(HelperHandoff.mayRelaunch(null, 5))
        assertFalse(HelperHandoff.mayRelaunch(1_000, 1_000 + HelperHandoff.RELAUNCH_COOLDOWN_MS - 1))
        assertTrue(HelperHandoff.mayRelaunch(1_000, 1_000 + HelperHandoff.RELAUNCH_COOLDOWN_MS))
        var t = 0L
        val launched = mutableListOf<String>()
        val r = StaleRelauncher<String>({ t }) { launched += it; it != "bad" }
        assertTrue(r.relaunch("a"))
        t += 10_000
        assertFalse(r.relaunch("b")) // 冷却内：新助手要是又被认成旧的，不会无限互相重起
        t += HelperHandoff.RELAUNCH_COOLDOWN_MS
        assertFalse(r.relaunch("bad")) // 起不成功就是 false，也记一次时间
        t += 1
        assertFalse(r.relaunch("c"))
        assertEquals(listOf("a", "bad"), launched)
    }

    @Test
    fun relaunchNonceIsAValidLaunchNonceUsedOnce() {
        val g = nonces()
        val resume = g.accept(g.issueLaunch())!! // 旧助手手里的口令（上次交接换发的）
        assertTrue(g.matches(resume)) // 旧助手来交接，口令对 → 才会被借用
        val launch = g.issueLaunch() // Familiar 给新助手签的
        assertTrue(g.matches(resume) && g.matches(launch))
        assertNotNull(g.accept(launch)) // 新助手收下 → 旧助手手里的口令作废
        assertFalse(g.matches(resume))
        assertFalse(g.matches("forged"))
    }

    @Test
    fun launchNonceIsSingleUseAndRotates() {
        val g = nonces()
        val launch = g.issueLaunch()
        assertFalse(g.matches("nope"))
        assertFalse(g.matches(null))
        assertTrue(g.matches(launch))
        val next = g.accept(launch)
        assertNotNull(next)
        assertNotEquals(launch, next)
        // 用过就不认了
        assertNull(g.accept(launch))
        // 换发的口令也只能用一次
        val after = g.accept(next)
        assertNotNull(after)
        assertNull(g.accept(next))
    }

    @Test
    fun acceptingEitherSlotVoidsTheOther() {
        val g = nonces()
        val resume = g.accept(g.issueLaunch())!!
        val launch = g.issueLaunch()
        // 旧助手先交接:新起的那个口令作废,它会被拒绝并自己退出
        assertNotNull(g.accept(resume))
        assertNull(g.accept(launch))

        val resume2 = g.accept(g.issueLaunch())!!
        val launch2 = g.issueLaunch()
        assertNotNull(g.accept(launch2))
        assertNull(g.accept(resume2))
    }

    @Test
    fun resumeNonceSurvivesProcessRestart() {
        val store = MemStore()
        val resume = nonces(store).accept(nonces(store).issueLaunch())
        // 新进程:新对象读同一份存储
        assertNotNull(nonces(store).accept(resume))
    }

    @Test
    fun clearVoidsEverything() {
        val g = nonces()
        val launch = g.issueLaunch()
        g.clear()
        assertNull(g.accept(launch))
    }

    @Test
    fun randomNoncesAreLongAndDistinct() {
        val a = HandoffNonces.randomNonce()
        assertEquals(64, a.length)
        assertNotEquals(a, HandoffNonces.randomNonce())
    }

    @Test
    fun unusedLaunchNonceExpires() {
        val g = nonces()
        val launch = g.issueLaunch()
        now += HandoffNonces.LAUNCH_TTL_MS
        assertTrue(g.matches(launch))
        now += 1
        assertFalse(g.matches(launch))
        assertNull(g.accept(launch))
    }

    @Test
    fun launchNonceFromTheFutureIsNotTrusted() {
        // 记录的签发时间晚于现在(比如重启后时钟从零开始):当作过期
        val store = MemStore()
        val launch = nonces(store).issueLaunch()
        now -= 1
        assertFalse(nonces(store).matches(launch))
    }

    @Test
    fun resumeNonceDoesNotExpire() {
        val g = nonces()
        val resume = g.accept(g.issueLaunch())
        now += 10 * HandoffNonces.LAUNCH_TTL_MS
        assertNotNull(g.accept(resume))
    }

    @Test
    fun commandRunsHelperDetachedAndFeedsNonceThroughStdin() {
        val cmd = HelperHandoff.command("/data/app/~~x/dev.yoli.pam-y/base.apk", "dev.yoli.pam", 10234, "ab'cd")
        assertEquals(
            "read n; (echo \"\$n\" | CLASSPATH='/data/app/~~x/dev.yoli.pam-y/base.apk' setsid app_process /system/bin " +
                "--nice-name='dev.yoli.pam:helper' dev.yoli.pam.shell.HelperMain " +
                "'dev.yoli.pam' 10234 'ab'\\''cd' >/dev/null 2>&1 &); read _",
            cmd,
        )
        assertEquals("dev.yoli.pam.helper", HelperHandoff.authority("dev.yoli.pam"))
    }

    @Test
    fun nonceGoesOnItsOwnLine() {
        assertEquals("abc\n", String(HelperHandoff.stdinLine("abc"), Charsets.UTF_8))
    }

    @Test
    fun certPinIsSha256HexAndIgnoresSignerOrder() {
        val a = "abc".toByteArray()
        val b = "xyz".toByteArray()
        assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", HelperHandoff.certPin(listOf(a)))
        assertEquals(HelperHandoff.certPin(listOf(a, b)), HelperHandoff.certPin(listOf(b, a)))
        assertNotEquals(HelperHandoff.certPin(listOf(a)), HelperHandoff.certPin(listOf(a, b)))
        assertNull(HelperHandoff.certPin(emptyList()))
        assertNull(HelperHandoff.certPin(null))
    }

    // ---------- 用电脑经 USB 启动 ----------

    private val apk = "/data/app/~~x/dev.yoli.pam-y/base.apk"
    private val scriptPath = "/storage/emulated/0/Android/data/dev.yoli.pam/files/usb-start.sh"

    @Test
    fun usbCommandUsesTheShortSdcardPathForTheMainUser() {
        assertEquals("adb shell sh /sdcard/Android/data/dev.yoli.pam/files/usb-start.sh", HelperHandoff.usbCommand(scriptPath))
        // 别的用户的存储照实际路径写
        assertEquals(
            "adb shell sh /storage/emulated/10/Android/data/dev.yoli.pam/files/usb-start.sh",
            HelperHandoff.usbCommand("/storage/emulated/10/Android/data/dev.yoli.pam/files/usb-start.sh"),
        )
    }

    @Test
    fun usbScriptStartsTheSameHelperDetachedWithTheNonceOnStdin() {
        val script = HelperHandoff.usbScript(apk, "dev.yoli.pam", 10234, "ab'cd", "f00d", scriptPath)
        assertTrue(script.startsWith("#!/system/bin/sh\n"))
        // 和无线调试同一个入口、同样的参数;指纹里的单引号转义好;忽略挂断信号、另起会话、放到后台、输出丢掉
        assertTrue(
            script,
            script.contains(
                "(echo \"\$n\" | CLASSPATH='$apk' nohup setsid app_process /system/bin --nice-name='dev.yoli.pam:helper' " +
                    "dev.yoli.pam.shell.HelperMain 'dev.yoli.pam' 10234 'ab'\\''cd' >/dev/null 2>&1 &)",
            ),
        )
        // 口令只在变量里,经内建 echo 走管道,不进命令行参数
        assertTrue(script.contains("\nn='f00d'\n"))
        assertEquals(1, script.split("f00d").size - 1)
        // 只有 shell 身份才起;APK 不在(更新过)就请用户先打开 Familiar
        assertTrue(script.contains("if [ \"\$(id -u)\" != \"2000\" ]; then"))
        assertTrue(script.contains("if [ ! -f '$apk' ]; then"))
        // 等 setsid 生效再返回,并说清结果和怎么确认
        assertTrue(script.contains("\nsleep 2\n"))
        assertTrue(script.contains("if pidof 'dev.yoli.pam:helper' >/dev/null 2>&1; then"))
        assertTrue(script.contains("Familiar helper starting... Open Familiar to confirm"))
        assertTrue(script.contains("adb shell sh /sdcard/Android/data/dev.yoli.pam/files/usb-start.sh"))
        assertTrue(script.endsWith("fi\n"))
    }

    @Test
    fun usbScriptQuotesEverythingItInterpolates() {
        val script = HelperHandoff.usbScript("/a b/it's.apk", "p", 1, "pin", "n'; rm -rf /; '", scriptPath)
        assertTrue(script.contains("CLASSPATH='/a b/it'\\''s.apk'"))
        assertTrue(script.contains("n='n'\\''; rm -rf /; '\\'''"))
        assertFalse(script.contains("n='n'; rm"))
    }

    @Test
    fun connectedGetsAStubWithoutANonce() {
        var asked = 0
        val stub = HelperHandoff.usbFile(true, apk, "dev.yoli.pam", 10234, { asked++; "pin" }, { asked++; "secret" }, scriptPath)
        assertEquals(0, asked)
        assertFalse(stub.contains("secret"))
        assertFalse(stub.contains("app_process"))
        assertTrue(stub.contains("already running"))
        assertTrue(stub.contains("pidof 'dev.yoli.pam:helper'"))
        val live = HelperHandoff.usbFile(false, apk, "dev.yoli.pam", 10234, { "pin" }, { "secret" }, scriptPath)
        assertTrue(live.contains("n='secret'"))
        assertTrue(live.contains("app_process"))
    }

    @Test
    fun usbNonceIsReusedWhileFreshAndHandsOffOnce() {
        val g = nonces()
        val usb = g.usbNonce()
        // 重写脚本时还新:沿用,电脑正在跑的那份不作废
        wall += HandoffNonces.USB_TTL_MS / 2
        assertEquals(usb, g.usbNonce())
        assertTrue(g.matches(usb))
        assertNotNull(g.accept(usb))
        // 用过就作废;下一份脚本是新口令
        assertNull(g.accept(usb))
        assertNotEquals(usb, g.usbNonce())
    }

    @Test
    fun usbNonceRotatesWhenHalfUsedAndExpires() {
        val g = nonces()
        val usb = g.usbNonce()
        wall += HandoffNonces.USB_TTL_MS / 2 + 1
        val fresh = g.usbNonce()
        assertNotEquals(usb, fresh)
        assertFalse(g.matches(usb))
        wall += HandoffNonces.USB_TTL_MS
        assertTrue(g.matches(fresh))
        wall += 1
        assertFalse(g.matches(fresh))
        assertNull(g.accept(fresh))
    }

    @Test
    fun usbNonceFromTheFutureIsNotTrusted() {
        val g = nonces()
        val usb = g.usbNonce()
        wall -= 1
        assertFalse(g.matches(usb))
    }

    @Test
    fun usbNonceSurvivesARebootButNotAnotherHandoff() {
        val store = MemStore()
        val usb = nonces(store).usbNonce()
        // 重启后开机计时归零,墙上时钟照走:脚本照样能用
        now = 0
        val g = nonces(store)
        assertTrue(g.matches(usb))
        // 无线调试那边起的助手先被收下:脚本里的口令作废
        assertNotNull(g.accept(g.issueLaunch()))
        assertFalse(g.matches(usb))
        assertNull(store.slots.usb)
    }

    @Test
    fun clearVoidsTheUsbNonce() {
        val g = nonces()
        val usb = g.usbNonce()
        g.clear()
        assertFalse(g.matches(usb))
    }
}
