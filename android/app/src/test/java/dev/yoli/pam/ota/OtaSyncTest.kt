// 版本跟上（docs/design/ota-sync.md）：后台检查的间隔、用流量时不自动下、下好时什么时候发系统通知、「稍后」回前台再提醒。
package dev.yoli.pam.ota

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OtaSyncTest {
    @Test fun autoChecksAtMostOncePerMinute() {
        assertTrue(Updater.autoThrottled(now = 30_000, last = 0))
        assertFalse(Updater.autoThrottled(now = Updater.AUTO_GAP_MS, last = 0))
        assertFalse("时钟回退（重启后 elapsedRealtime 从头算）不卡住", Updater.autoThrottled(now = 5_000, last = 900_000))
    }

    @Test fun meteredWaitsForWifiUnlessAskedOrAlreadyDownloaded() {
        assertTrue(Updater.shouldDownload(metered = false, allowMetered = false, alreadyDownloaded = false))
        assertFalse(Updater.shouldDownload(metered = true, allowMetered = false, alreadyDownloaded = false))
        assertTrue("关于页点了「现在下载」", Updater.shouldDownload(metered = true, allowMetered = true, alreadyDownloaded = false))
        assertTrue("已下好的包只差校验，用流量也照样认回来", Updater.shouldDownload(metered = true, allowMetered = false, alreadyDownloaded = true))
    }

    @Test fun notifyOncePerVersionAndOnlyInBackground() {
        assertTrue(Updater.shouldNotify(foreground = false, build = 454513, notifiedBuild = 454474))
        assertFalse("同一版只发一次", Updater.shouldNotify(foreground = false, build = 454513, notifiedBuild = 454513))
        assertFalse("在前台由弹窗提醒", Updater.shouldNotify(foreground = true, build = 454513, notifiedBuild = 0))
    }

    @Test fun readyPackageRecognisedByBuildAndSha() {
        val sha = "a".repeat(64)
        val fromManifest = Updater.Release("0.3.9.59+454474", 454474, "/v1/app/i/aaaa/android-cn.apk", sha, "说明", 118290722)
        val fromDisk = Updater.Release("0.3.9.59+454474", 454474, "", sha.uppercase())
        assertTrue(Updater.samePackage(fromDisk, fromManifest))
        assertFalse(Updater.samePackage(null, fromManifest))
        assertFalse("更新的一版不是手上这份", Updater.samePackage(fromDisk, fromManifest.copy(build = 454513, sha256 = "b".repeat(64))))
    }

    @Test fun laterRemindsAgainOnForegroundAfterHalfAnHour() {
        val t0 = 10_000_000L
        Updater.snooze(454513, now = t0)
        assertEquals(454513L, Updater.snoozed.value)
        Updater.onForeground(now = t0 + Updater.SNOOZE_MS - 1)
        assertEquals("半小时内切回来不再问", 454513L, Updater.snoozed.value)
        Updater.onForeground(now = t0 + Updater.SNOOZE_MS)
        assertEquals(0L, Updater.snoozed.value)
        assertTrue("时钟往回走（重启）算过了", Updater.remindAgain(5, t0))
    }
}
