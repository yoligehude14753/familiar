// 超长文字的两处守卫（纯逻辑，单测用）：
// 1. 粘贴 / 分享进来超过 [ATTACH_FROM] 字的文字不塞进输入框，转成 txt 附件（思路出自 nanoMuse ui/chat/PastedTextBuffer.kt、share/ShareReceiverActivity.kt）。
//    门槛取 nanoMuse 粘贴的 15000：Core 对文本附件只给模型一行说明、要再读文件，短一些的长文直接进输入框更直接。
// 2. 已收完的消息超过 [FOLD_FROM] 字时先只渲染开头 [PREVIEW] 字，点「展开全文」再整条渲染（思路出自 nanoMuse ui/chat/LargeContentGuard.kt）：
//    几十 KB 的工具结果整条喂 Markdown 解析 + Compose 排版会卡主线程。流式中的消息不折叠。
package dev.yoli.pam.ui

object LongText {
    const val ATTACH_FROM = 15_000
    const val FOLD_FROM = 32_000
    const val PREVIEW = 8_000

    fun shouldAttach(text: String?) = text != null && text.length > ATTACH_FROM

    /** 附件文件名：shared-text-<时刻>.txt / pasted-text-<时刻>.txt */
    fun fileName(prefix: String, now: Long = System.currentTimeMillis()) = "$prefix-text-$now.txt"

    /** 折叠时显示的开头（不切断代理对，尽量切在换行处）；不用折叠返回 null */
    fun preview(body: String, streaming: Boolean, expanded: Boolean): String? {
        if (streaming || expanded || body.length <= FOLD_FROM) return null
        var end = PREVIEW
        if (Character.isHighSurrogate(body[end - 1])) end--
        val nl = body.lastIndexOf('\n', end - 1)
        if (nl > PREVIEW / 2) end = nl
        return body.substring(0, end)
    }

    /** 折叠提示里的大小：按 UTF-8 字节算 KB，至少 1 */
    fun kb(body: String) = (body.toByteArray(Charsets.UTF_8).size / 1024).coerceAtLeast(1)
}
