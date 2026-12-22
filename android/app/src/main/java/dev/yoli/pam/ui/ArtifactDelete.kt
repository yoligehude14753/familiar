// 产物删除（ART-05，与 web lib/artifactDelete.ts 同一规则）：可恢复的删除不先确认。
// 回收站开着、或模块表还不知道（trash 默认开）直接 artifacts.trash 并给「撤销」；回收站关着、或 Core 回 module_disabled，才退回「先确认、再 artifacts.remove 永久删除」。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CancellationException

object ArtifactDelete {
    enum class Step { Trashed, Confirm, Gone, Failed }

    /** trash = Modules.state("trash")：null 表示模块表还不知道 */
    suspend fun trashOrConfirm(trash: Boolean?, trashCall: suspend () -> Unit): Step {
        if (trash == false) return Step.Confirm
        return try {
            trashCall(); Step.Trashed
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            when ((e as? RpcException)?.code) { "module_disabled" -> Step.Confirm; "not_found" -> Step.Gone; else -> Step.Failed }
        }
    }
}
