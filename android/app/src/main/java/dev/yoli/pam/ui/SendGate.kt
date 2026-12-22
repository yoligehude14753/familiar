// 点发送那一刻的判断（R-A17）。系统分享把 Familiar 拉回前台时 MainActivity.onStart 正在重连（后台被掐的连接），
// 头几秒 online = false，发送键灰着且点了什么都不做，看起来就是「填进来的字发不出去」；等人打一个字再删掉，连接早好了。
// 现在：没连上时点发送 → 提示并等连上自动发；附件没传完 / 有失败项 → 提示原因；只有空输入不响应。
// 回复进行中照样 Send：进排队列表（T-019），以前这里回 Busy、点了什么都不做（消息被静默吞掉）。
// 与 Uploads.canSend 一致：verdict == Send ⇔ canSend。纯函数，测试：ShareSendGateTest
package dev.yoli.pam.ui

import dev.yoli.pam.net.Uploads

object SendGate {
    enum class Verdict { Send, Empty, Uploading, UploadFailed, Offline }

    @Suppress("UNUSED_PARAMETER") // turnActive：回复中也照发（进排队），留着参数让调用处读得出这一点
    fun verdict(online: Boolean, turnActive: Boolean, text: String, statuses: List<Uploads.Status>): Verdict {
        if (text.isBlank() && statuses.isEmpty()) return Verdict.Empty
        if (Uploads.Status.Error in statuses) return Verdict.UploadFailed
        if (statuses.any { it == Uploads.Status.Uploading || it == Uploads.Status.Waiting || it == Uploads.Status.Preparing }) return Verdict.Uploading
        if (text.isBlank() && Uploads.Status.Done !in statuses) return Verdict.Empty
        if (!online) return Verdict.Offline
        return Verdict.Send
    }

    /** 等连上后要不要接着发：还在同一个会话、字没被清空 */
    fun resumeAfterOnline(keyAtTap: String, keyNow: String, textNow: String, statuses: List<Uploads.Status>): Boolean =
        keyAtTap == keyNow && (textNow.isNotBlank() || Uploads.Status.Done in statuses)
}
