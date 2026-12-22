// 一次从聊天文件卡发起的预览。随该次导航传递，不能用产物 ID 反查卡片。
// FileOpenReceiptTest 覆盖重绘、重试和同一文件对应多张卡的情况。
package dev.yoli.pam.ui

class FileOpenReceipt(
    private val presentationId: String,
    val artifactId: String,
    private val report: (String, String, Boolean) -> Unit,
) {
    private var result: Boolean? = null

    /** 渲染器在主线程通知。失败后重试可成功，已显示后再刷新或删除不改变这次打开的结果。 */
    fun record(ok: Boolean) {
        if (result == true || result == ok) return
        result = ok
        report(presentationId, artifactId, ok)
    }
}
