// 把系统的 StatusBarNotification 转成纯数据 RawNotification（照 Muse NotificationSerializer 取字段）：
// title、MessagingStyle 逐条消息、InboxStyle textLines、bigText / text、category、flags、是否带 RemoteInput。
// 只在采集时调用，不缓存结果。
package dev.yoli.pam.notify

import android.app.Notification
import android.content.Context
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat

object Extract {
    private val labelCache = HashMap<String, String>()

    fun appLabel(ctx: Context, pkg: String): String = synchronized(labelCache) {
        labelCache.getOrPut(pkg) {
            runCatching {
                val pm = ctx.packageManager
                @Suppress("DEPRECATION")
                pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString()
            }.getOrDefault(pkg)
        }
    }

    fun raw(ctx: Context, sbn: StatusBarNotification): RawNotification {
        val n = sbn.notification
        val ex = n.extras
        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(n)
        val messages = style?.messages.orEmpty().mapNotNull { m ->
            val text = m.text?.toString() ?: return@mapNotNull null
            RawMessage(sender = m.person?.name?.toString(), text = text, ts = m.timestamp)
        }
        val lines = ex.getCharSequenceArray(Notification.EXTRA_TEXT_LINES)?.map { it.toString() }.orEmpty()
        return RawNotification(
            key = sbn.key,
            packageName = sbn.packageName,
            appName = appLabel(ctx, sbn.packageName),
            postTime = sbn.postTime,
            title = ex.getCharSequence(Notification.EXTRA_TITLE)?.toString(),
            conversationTitle = style?.conversationTitle?.toString(),
            isGroupConversation = style?.isGroupConversation ?: false,
            selfName = style?.user?.name?.toString(),
            messages = messages,
            textLines = lines,
            bigText = ex.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString(),
            text = ex.getCharSequence(Notification.EXTRA_TEXT)?.toString(),
            category = n.category,
            flags = n.flags,
            hasRemoteInput = replyAction(n) != null,
        )
    }

    /** 第一个带 RemoteInput 的 action（照 Muse executeReply） */
    fun replyAction(n: Notification): Notification.Action? =
        n.actions?.firstOrNull { !it.remoteInputs.isNullOrEmpty() }

    /** 只用于回复前二次校验：取会话名 */
    fun conversationOf(ctx: Context, sbn: StatusBarNotification): String {
        val r = raw(ctx, sbn)
        return (r.conversationTitle ?: r.title ?: r.appName).trim()
    }
}
