// 设置项「结果不明」对账：点了开关、请求发出去后本地没等到回包（超时 / 掉线）时，Core 可能已经改了。
// 这时不能退回点之前的值（页面会和 Core 不一致），以 Core 现在的值为准；Core 明确回错才退回；重拉也失败才退回。
package dev.yoli.pam.ui

import kotlinx.coroutines.CancellationException

object PrefRecon {
    /** 返回页面该显示的值：[before] 是点之前的值，[reload] 向 Core 读现在的值（读不到回 null 或抛错） */
    suspend fun <T> settle(e: Throwable, before: T, reload: suspend () -> T?): T {
        if (!ApprovalRecon.outcomeUnknown(e)) return before
        return try { reload() ?: before } catch (c: CancellationException) { throw c } catch (_: Exception) { before }
    }

    /** 撤销 / 忘掉这类「删一条」操作失败后页面该怎么办 */
    enum class Revoke { Done, Rollback, Reload }

    /** not_found = 已经不在了，结果一样；Core 明确回错才恢复原行；超时 / 掉线结果不明：以 Core 现在的为准，重拉，不要本地回滚（回滚会把已撤销的又画回来） */
    fun revokeOutcome(e: Throwable): Revoke = when {
        (e as? dev.yoli.pam.net.RpcException)?.code == "not_found" -> Revoke.Done
        ApprovalRecon.outcomeUnknown(e) -> Revoke.Reload
        else -> Revoke.Rollback
    }
}
