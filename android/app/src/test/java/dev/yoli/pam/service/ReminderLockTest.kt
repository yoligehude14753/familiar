// 到点提醒的锁屏可见性：应用锁开着时提醒也只露公开版（Notifier.lockVisibility，postThread 与 reminder() 共用）。
package dev.yoli.pam.service

import androidx.core.app.NotificationCompat
import org.junit.Assert.assertEquals
import org.junit.Test

class ReminderLockTest {
    @Test fun reminderShowsInFullOnlyWhenAppLockIsOff() {
        assertEquals(NotificationCompat.VISIBILITY_PUBLIC, Notifier.lockVisibility(reminder = true, appLocked = false))
    }

    @Test fun appLockHidesReminderBodyFromLockScreen() {
        assertEquals(NotificationCompat.VISIBILITY_PRIVATE, Notifier.lockVisibility(reminder = true, appLocked = true))
    }

    @Test fun nonRemindersAreAlwaysPrivate() {
        assertEquals(NotificationCompat.VISIBILITY_PRIVATE, Notifier.lockVisibility(reminder = false, appLocked = false))
        assertEquals(NotificationCompat.VISIBILITY_PRIVATE, Notifier.lockVisibility(reminder = false, appLocked = true))
    }
}
