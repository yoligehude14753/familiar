// 从系统通知抽出的纯数据（不依赖 Android 类型，便于单测）。Extract.raw 产生；渠道采集（Collector）和手机节点命令读通知都用它。
package dev.yoli.pam.notify

data class RawMessage(val sender: String?, val text: String, val ts: Long)

data class RawNotification(
    val key: String,
    val packageName: String,
    val appName: String,
    val postTime: Long,
    val title: String?,
    /** MessagingStyle 的会话名（群名），没有时为 null */
    val conversationTitle: String?,
    val isGroupConversation: Boolean,
    /** MessagingStyle 里「我」的名字，消息 sender 为空时用它 */
    val selfName: String?,
    val messages: List<RawMessage>,
    /** InboxStyle 的 android.textLines */
    val textLines: List<String>,
    val bigText: String?,
    val text: String?,
    val category: String?,
    val flags: Int,
    val hasRemoteInput: Boolean,
)
