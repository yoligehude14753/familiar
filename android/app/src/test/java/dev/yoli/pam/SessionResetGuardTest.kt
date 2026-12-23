// 会话清理与防死循环回归：
//  1. SecureStore.clearSession 默认保留 boundHost（同主机防串台），并总是清 AuthApi 手边票；
//     clearBindingAndSession 连 boundHost 一起清；
//  2. 主动退出 / 回首开重置 / 换主机走清绑定路径；普通重新登录保留绑定；
//  3. 中继上的 WrongCore 有「重新加入（回首启）」+ 加入链接出口；Offline 遮罩保留重试与换入口。
package dev.yoli.pam

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class SessionResetGuardTest {
    private fun src(rel: String): String =
        listOf(File("src/main/$rel"), File("app/src/main/$rel"), File("android/app/src/main/$rel"))
            .first { it.exists() }.readText()

    @Test fun clearSessionSplitsBindingFromOrdinaryRelogin() {
        val store = src("java/dev/yoli/pam/data/SecureStore.kt")
        assertTrue("clearSession 默认保留绑定", "fun clearSession(keepBinding: Boolean = true)" in store)
        assertTrue("清会话必须清手边票", "AuthApi.clearTicket()" in store)
        assertTrue("不保留绑定时移除 bound_host", "if (!keepBinding) remove(\"bound_host\")" in store)
        assertTrue("独立的清绑定+会话入口", "fun clearBindingAndSession() = clearSession(keepBinding = false)" in store)

        val app = src("java/dev/yoli/pam/App.kt")
        assertTrue("主动退出连绑定一起清", "relogin(keepBinding = false)" in app)
        assertTrue("普通重新登录默认保留绑定", "fun relogin(keepBinding: Boolean = true)" in app)
        assertTrue("回首开重置走 clearBindingAndSession", "store.clearBindingAndSession()" in app)
        assertTrue("切主机走 clearBindingAndSession", app.split("fun switchHere(").getOrNull(1)?.substringBefore("fun ").orEmpty().contains("store.clearBindingAndSession()"))
    }

    @Test fun wrongCoreOnRelayKeepsRejoinAndJoinExits() {
        val s = src("java/dev/yoli/pam/ui/DevicesScreen.kt")
        assertTrue("中继不能换连时给回首启重新加入", "wrong_core_rejoin" in s && "g.useOwnFamiliar()" in s)
        assertTrue("总是保留扫码 / 粘贴加入链接出口", "JoinEntry(kind = PillKind.Ghost)" in s)
    }

    @Test fun offlineCoverKeepsRetryAndEntryActions() {
        val cover = src("java/dev/yoli/pam/ui/ConnectCover.kt")
        assertTrue("Offline 也传重试回调", "kind == PageKind.Unreachable || kind == PageKind.Offline" in cover)
        assertTrue("Offline 不把 extra 置空", "kind == PageKind.Offline -> null" !in cover)
        val kit = src("java/dev/yoli/pam/ui/UiKit.kt")
        assertTrue("PageState 允许 Offline 渲染按钮", "kind == PageKind.Connecting)" in kit)
    }
}
