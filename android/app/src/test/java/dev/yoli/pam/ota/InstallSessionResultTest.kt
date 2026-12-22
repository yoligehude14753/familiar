package dev.yoli.pam.ota

import android.content.pm.PackageInstaller
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

/** K20 冒烟 P0：点「安装更新」被系统拒绝（INSTALL_FAILED_ABORTED）后界面零反馈。用假的安装会话回执检查三条出路各走哪条。 */
class InstallSessionResultTest {
    private val ready = Updater.State.Ready(Updater.Release("0.3.9.73+458386", 458386, "/x.apk", "a".repeat(64)), File("update-458386.apk"))

    private class Fx : Updater.SessionFx {
        val calls = mutableListOf<String>()
        override fun fallbackToView(ready: Updater.State.Ready) { calls += "view:${ready.rel.build}" }
        override fun cancelled() { calls += "cancelled" }
        override fun failed(status: Int, message: String?) { calls += "failed:$status" }
    }

    private fun run(status: Int, since: Long?, r: Updater.State.Ready? = ready): Pair<Updater.SessionOutcome, List<String>> {
        val fx = Fx()
        return Updater.handleSession(status, "msg", since, r, fx) to fx.calls
    }

    @Test fun abortedWithoutConfirmPageIsSystemRefusalAndFallsBackToView() {
        // K20：点击后 47ms 内 INSTALL_FAILED_ABORTED「User rejected permissions」，没出过确认页
        val (o, calls) = run(PackageInstaller.STATUS_FAILURE_ABORTED, null)
        assertEquals(Updater.SessionOutcome.FallbackView, o)
        assertEquals(listOf("view:458386"), calls)
    }

    @Test fun abortedRightAfterConfirmPageOpenedIsAlsoRefusal() {
        assertEquals(listOf("view:458386"), run(PackageInstaller.STATUS_FAILURE_ABORTED, 120).second)
        assertEquals(listOf("view:458386"), run(PackageInstaller.STATUS_FAILURE_ABORTED, Updater.REJECT_WINDOW_MS - 1).second)
    }

    @Test fun blockedFallsBackToView() {
        assertEquals(listOf("view:458386"), run(PackageInstaller.STATUS_FAILURE_BLOCKED, null).second)
    }

    @Test fun userCancelOnConfirmPageOnlyHintsLater() {
        // 确认页开了 8 秒后才 ABORTED：你点了取消。不报错、不退回、不进失败态
        val (o, calls) = run(PackageInstaller.STATUS_FAILURE_ABORTED, 8_000)
        assertEquals(Updater.SessionOutcome.Cancelled, o)
        assertEquals(listOf("cancelled"), calls)
        assertEquals(listOf("cancelled"), run(PackageInstaller.STATUS_FAILURE_ABORTED, Updater.REJECT_WINDOW_MS).second)
    }

    @Test fun abortedWithNothingReadyToRetryIsReportedNotSwallowed() {
        // 没有可装的包（比如已被清掉）：没法退回 ACTION_VIEW，也不是用户取消——走失败说原因，不能静默吞掉
        val (o, calls) = run(PackageInstaller.STATUS_FAILURE_ABORTED, null, r = null)
        assertEquals(Updater.SessionOutcome.Failed, o)
        assertEquals(listOf("failed:${PackageInstaller.STATUS_FAILURE_ABORTED}"), calls)
    }

    @Test fun otherFailuresReportReason() {
        listOf(PackageInstaller.STATUS_FAILURE_STORAGE, PackageInstaller.STATUS_FAILURE_INVALID, PackageInstaller.STATUS_FAILURE_CONFLICT, PackageInstaller.STATUS_FAILURE).forEach {
            val (o, calls) = run(it, 5_000)
            assertEquals(Updater.SessionOutcome.Failed, o)
            assertEquals(listOf("failed:$it"), calls)
        }
    }
}
