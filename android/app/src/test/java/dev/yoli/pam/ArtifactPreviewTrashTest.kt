// 产物删除的回收站门控：验证请求次数与删除/确认/失败结果。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.ui.ArtifactDelete
import dev.yoli.pam.ui.ArtifactDelete.Step
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

class ArtifactPreviewTrashTest {
    private fun step(trash: Boolean?, err: String? = null): Pair<Step, Int> {
        var calls = 0
        val s = runBlocking { ArtifactDelete.trashOrConfirm(trash) { calls++; if (err != null) throw RpcException(err, shown = err) } }
        return s to calls
    }

    /** 回收站开着、或模块表还不知道（trash 默认开）：直接进回收站，不先确认 */
    @Test fun trashWithoutConfirmWhenOnOrUnknown() {
        assertEquals(Step.Trashed to 1, step(true))
        assertEquals(Step.Trashed to 1, step(null))
    }

    /** 回收站关着：不发请求，弹确认框（永久删除）；Core 回 module_disabled 也退回确认框 */
    @Test fun confirmOnlyWhenDeleteIsPermanent() {
        assertEquals(Step.Confirm to 0, step(false))
        assertEquals(Step.Confirm to 1, step(null, "module_disabled"))
        assertEquals(Step.Gone to 1, step(true, "not_found"))
        assertEquals(Step.Failed to 1, step(true, "internal"))
    }

}
