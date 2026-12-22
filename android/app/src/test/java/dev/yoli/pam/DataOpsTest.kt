package dev.yoli.pam

import dev.yoli.pam.ui.DataOps
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** G-D30-05：别的设备恢复 / 重置后推 data.replaced——前台马上重启，后台等回前台，发起的这台不跟着重启 */
class DataOpsTest {
    @After fun reset() { DataOps.mine = false; DataOps.takePending() }

    @Test fun foregroundRestartsNow() {
        assertTrue(DataOps.onReplaced(foreground = true))
        assertFalse(DataOps.takePending())
    }

    @Test fun backgroundWaitsForForeground() {
        assertFalse(DataOps.onReplaced(foreground = false))
        assertTrue(DataOps.takePending())
        assertFalse(DataOps.takePending())
    }

    @Test fun initiatorIgnores() {
        DataOps.mine = true
        assertFalse(DataOps.onReplaced(foreground = true))
        assertFalse(DataOps.onReplaced(foreground = false))
        assertFalse(DataOps.takePending())
    }

    /** R3-37：恢复、重置前的系统验证——过了或设备没设锁屏才发请求，取消、失败、锁定都不发 */
    @Test fun verifyPassesOnlyOnSuccessOrNoCredential() {
        assertTrue(DataOps.passes(AppLock.Result.Success))
        assertTrue(DataOps.passes(AppLock.Result.NoCredential))
        for (r in listOf(AppLock.Result.Cancelled, AppLock.Result.Failed, AppLock.Result.Lockout)) assertFalse(DataOps.passes(r))
    }
}
