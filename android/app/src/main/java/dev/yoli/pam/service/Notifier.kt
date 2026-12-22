// 本地通知（specs/notifications-delivery.md）：渠道与渠道组、常驻通知、消息类通知（BigText / Inbox，一个“会话 × 渠道”一条、分组、
// 直接回复）、审批（拒绝 / 批准）、设备操作。不用 FCM：前台服务收到 WS 事件后在本地弹出（design.md §10.2）。
// 推不推由 Core 的 push 戳定（docs/design/push.md），这里只管怎么弹。不显示桌面图标角标、不带数字：所有渠道 showBadge=false，不 setNumber，小米桌面另把消息数清零。
// 通知里的助理名跟 Core identity 走（名字 + 签名 emoji，P-EMO-1；和 web 通知标题一致），没取到时是 mili；不用 app_name（global 包叫 Familiar Global）。
package dev.yoli.pam.service

import dev.yoli.pam.tr

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationChannelGroup
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.Person
import androidx.core.app.RemoteInput
import androidx.core.content.ContextCompat
import androidx.core.graphics.drawable.IconCompat
import dev.yoli.pam.MainActivity
import dev.yoli.pam.R
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import java.util.concurrent.ConcurrentHashMap

class Notifier(private val ctx: Context, private val assistantName: () -> String = { dev.yoli.pam.IdentityCache.DEFAULT_NAME }, private val plainName: () -> String = assistantName) {
    /** 消息类通知的三个渠道；序号即通知 id（tag = session_id） */
    enum class Kind(val channel: String, val id: Int) {
        Proactive(CH_PROACTIVE, 1),
        Task(CH_TASK, 2),
        Other(CH_MSG, 3),
        /** 「提醒我…」的一次性任务到点（bot_message.notify_kind=reminder，N8）：到点提醒渠道，标题写「提醒」，锁屏可见、亮屏 */
        Reminder(CH_REMINDER, 4),
        /** 卡在你身上的（push.cls=blocked：浏览器接管、手机要你选 / 亲手做）：审批级，横幅加声音 */
        Blocked(CH_APPROVAL, 5),
        /** 你要的、但不是到点提醒的（push.cls=asked：说过「做完告诉我」的回复）：提醒级，标题照来源，锁屏不露内容 */
        Asked(CH_REMINDER, 6);

        companion object {
            fun of(source: String?, notifyKind: String? = null) = when {
                notifyKind == "reminder" -> Reminder
                source == "proactive" -> Proactive
                source == "task" -> Task
                else -> Other
            }
            /** 响到什么程度按 Core 给的类（docs/design/push.md）：blocked 审批级、asked 提醒级，其余按来源；来源（base）只决定标题 */
            fun forLevel(cls: String?, base: Kind): Kind = when (cls) {
                "blocked" -> Blocked
                "asked" -> if (base == Reminder) Reminder else Asked
                else -> base
            }
            fun byId(id: Int) = entries.firstOrNull { it.id == id }
        }
    }

    /** 一条消息类通知里的一行：Familiar 说的、你说的、或一行系统提示（发送失败、应用锁） */
    /** title：主动结果 / 定时任务结果这一条是什么（产物或结果标题，Core 的 notify_title），聊天回复没有 */
    data class Line(val text: String, val ts: Long, val who: Who, val messageId: String? = null, val title: String? = null)
    enum class Who { Familiar, Me, System }

    private class Thread(val kind: Kind, val sessionId: String) {
        var postedAt = 0L
        val lines = ArrayList<Line>()
        var title: String? = null
        var firstUnreadId: String? = null
        var failedText: String? = null   // 回复没发出去：点通知打开主聊天并预填
        var openMain = false             // 回复不确定发没发出去：点通知打开主聊天（不预填，免得重发）
        var replyToId: String? = null    // 回复时带的引用（最近一条 Familiar 消息）
    }

    /** openOnly：通知上列不全（附件太多、某项太长被截断），只给「打开查看」、不给直接批（原则 24） */
    data class ApprovalNote(val approvalId: String, val sessionId: String?, val title: String, val detail: String, val payment: Boolean,
                            val openOnly: Boolean = false)

    /** 一个渠道的设定：打扰程度、锁屏显示只在第一次建时生效，之后用户说了算（N1、N6）；desc 是系统「通知管理」里渠道名下面那句（N2）。
     *  lockscreen：PRIVATE = 锁屏显示「Familiar 有新消息」这种公开版，PUBLIC = 锁屏直接显示内容（到点提醒），SECRET = 锁屏不显示 */
    data class ChannelSpec(val id: String, val name: Int, val desc: Int, val importance: Int, val group: String,
                           val lockscreen: Int = Notification.VISIBILITY_PRIVATE)

    companion object {
        const val CH_CONN = "conn_v3"
        const val CH_MSG = "messages_v3"
        const val CH_PROACTIVE = "proactive_v3"
        const val CH_TASK = "task_results_v3"
        const val CH_APPROVAL = "approvals_v2"
        const val CH_REMINDER = "reminders_v2"
        const val CH_NODE = "node_v2"
        /** 新版本下好、等你点安装（每个版本一条）：push.md 里「后台进展只在站内」的例外，见 docs/design/ota-sync.md */
        const val CH_UPDATE = "app_update_v3"
        /** 旧渠道 → 新渠道。安卓的渠道建好后，打扰程度和桌面角标开关只认第一次建时的值，之后改代码、再建一次都不生效，只能换 id 再删旧的：
         *  0.3.9.1 及以前的四个建成了高优先级（聊天回复也弹横幅响铃）；0.3.9.3x 以前所有渠道都开着桌面角标（图标上的数字 / 小红点），这一版起一律不要。
         *  同一个新渠道对着几代旧 id 时，按表里的顺序取最后一个还在的（最近那代）的打扰程度。 */
        val LEGACY = linkedMapOf("conn" to CH_CONN, "conn_v2" to CH_CONN, "messages" to CH_MSG, "messages_v2" to CH_MSG,
            "proactive" to CH_PROACTIVE, "proactive_v2" to CH_PROACTIVE, "task_results" to CH_TASK, "task_results_v2" to CH_TASK,
            "approvals" to CH_APPROVAL, "reminders" to CH_REMINDER, "node" to CH_NODE)
        /** 不再用的渠道：只删不建。动态更新、升级下载进度都是后台进展，只在站内显示，不发系统通知（docs/design/push.md）；
         *  升级只在「下好了、等你点安装」时用新渠道 CH_UPDATE 发一条 */
        val RETIRED = setOf("feed", "app_update", "app_update_v2")
        /** 审批、到点提醒要你马上看：高（横幅 + 声音）；聊天回复、主动结果、定时任务结果：默认（进通知栏、响一声、不弹横幅）；
         *  后台连接：最低（不响、状态栏不显示图标） */
        val CHANNELS = listOf(
            ChannelSpec(CH_APPROVAL, R.string.ch_approval, R.string.ch_approval_desc, NotificationManager.IMPORTANCE_HIGH, GROUP_NOTIFY),
            ChannelSpec(CH_REMINDER, R.string.ch_reminder, R.string.ch_reminder_desc, NotificationManager.IMPORTANCE_HIGH, GROUP_NOTIFY,
                lockscreen = Notification.VISIBILITY_PUBLIC),
            ChannelSpec(CH_MSG, R.string.ch_msg, R.string.ch_msg_desc, NotificationManager.IMPORTANCE_DEFAULT, GROUP_NOTIFY),
            ChannelSpec(CH_PROACTIVE, R.string.ch_proactive, R.string.ch_proactive_desc, NotificationManager.IMPORTANCE_DEFAULT, GROUP_NOTIFY),
            ChannelSpec(CH_TASK, R.string.ch_task_results, R.string.ch_task_results_desc, NotificationManager.IMPORTANCE_DEFAULT, GROUP_NOTIFY),
            ChannelSpec(CH_UPDATE, R.string.ch_update, R.string.ch_update_desc, NotificationManager.IMPORTANCE_DEFAULT, GROUP_NOTIFY),
            ChannelSpec(CH_NODE, R.string.ch_node, R.string.ch_node_desc, NotificationManager.IMPORTANCE_DEFAULT, GROUP_BG),
            ChannelSpec(CH_CONN, R.string.ch_conn, R.string.ch_conn_desc, NotificationManager.IMPORTANCE_MIN, GROUP_BG,
                lockscreen = Notification.VISIBILITY_SECRET),
        )
        /** 结果类通知的版式：lines=null 用 BigText（只有一条），否则 Inbox 每条一行 */
        data class ResultLayout(val title: String, val text: String, val lines: List<String>?)

        /** 一条结果：标题写这件事（产物 / 结果标题，没有就用会话标题、助理名），正文一句摘要。
         *  几条：标题写会话，折叠态是最新一条「标题：摘要」，展开后每条单独一行；你在通知里回的那句写成「你：…」 */
        fun resultLayout(lines: List<Line>, threadTitle: String?, assistant: String, me: String = "", join: (String, String) -> String = { a, b -> "$a：$b" }): ResultLayout {
            fun row(l: Line) = when {
                l.who == Who.Me && me.isNotEmpty() -> join(me, l.text)
                l.title != null -> join(l.title, l.text)
                else -> l.text
            }
            val latest = lines.lastOrNull { it.who == Who.Familiar } ?: lines.lastOrNull() ?: return ResultLayout(threadTitle ?: assistant, "", null)
            if (lines.size == 1) return ResultLayout(latest.title ?: threadTitle ?: assistant, latest.text, null)
            return ResultLayout(threadTitle ?: assistant, row(latest), lines.map(::row))
        }

        /** 迁移到新渠道时的打扰程度：用户把旧渠道关掉过的，新渠道也关着；其余按新设定 */
        fun migratedImportance(legacy: Int?, target: Int): Int = if (legacy == NotificationManager.IMPORTANCE_NONE) NotificationManager.IMPORTANCE_NONE else target
        /** 审批级、提醒级：横幅加声音（渠道是高优先级，旧系统看 priority） */
        val LOUD = setOf(Kind.Reminder, Kind.Blocked, Kind.Asked)
        /** 到点提醒点亮屏幕多久 */
        const val WAKE_MS = 5_000L
        const val GROUP_NOTIFY = "notify"
        const val GROUP_BG = "background"
        const val GROUP_MESSAGES = "familiar.messages"
        const val GROUP_APPROVALS = "familiar.approvals"
        const val ID_CONN = 1
        const val ID_MSG_SUMMARY = 9
        const val ID_APPROVAL_SUMMARY = 10
        const val ID_UPDATE = 11
        const val ID_UNRESTRICTED = 12
        /** 无限制模式结果通知点开：只把 App 带到前台，结果卡由 UnrestrictedNoticeHost 自己画 */
        const val UNRESTRICTED_RESULT_TAB = "unrestricted:result"
        /** 点「新版本准备好了」通知打开 MainActivity 时带的：直接调起系统安装确认 */
        const val EXTRA_INSTALL_UPDATE = "pam_install_update"
        /** 点「Familiar 想用<功能>」授权通知打开 MainActivity 时带的：权限页那一行的 key、要弹框的系统权限名（String[]）、是不是任一给了就算 */
        const val EXTRA_ASK_ITEM = "pam_ask_item"
        const val EXTRA_ASK_PERMS = "pam_ask_perms"
        const val EXTRA_ASK_ANY = "pam_ask_any"
        const val KEY_REPLY = "reply_text"
        const val EXTRA_SESSION = "session_id"
        const val EXTRA_APPROVAL = "approval_id"
        const val EXTRA_KIND = "kind_id"
        const val EXTRA_TAB = "tab"
        const val EXTRA_MESSAGE = "message_id"
        const val EXTRA_EDITION = "edition_id"
        const val EXTRA_PREFILL = "prefill"
        const val EXTRA_TEXT = "text"
        const val EXTRA_RUN = "pam_phone_run" // 手机任务交给用户的通知：点「好了」交还的是哪一件
        private const val EXTRA_PAYMENT = "pam_payment"
        private const val EXTRA_OPEN_ONLY = "pam_open_only"
        private const val EXTRA_TITLE = "pam_title"
        private const val EXTRA_DETAIL = "pam_detail"
        private const val MAX_LINES = 5
        private const val EXTRA_LINE_ID = "pam_mid"   // 每行 Familiar 消息的 message_id：进程重启后取回时用来去重
        // 每条消息类通知把自己的行原样存在 extras 里（结果类不是 MessagingStyle，取回时从这里读）
        private const val EXTRA_L_TEXT = "pam_l_text"
        private const val EXTRA_L_TITLE = "pam_l_title"
        private const val EXTRA_L_WHO = "pam_l_who"
        private const val EXTRA_L_TS = "pam_l_ts"
        private const val EXTRA_L_ID = "pam_l_id"
        private const val EXTRA_T_TITLE = "pam_t_title"
        private const val GRACE_MS = 3_000L          // 刚发出的通知可能还没进 activeNotifications

        /** 到点提醒在锁屏上露不露正文：只有提醒、且应用锁没开才露全文，其余（含应用锁开着时的提醒）只露公开版。postThread 和 reminder() 共用这一处 */
        fun lockVisibility(reminder: Boolean, appLocked: Boolean): Int =
            if (reminder && !appLocked) NotificationCompat.VISIBILITY_PUBLIC else NotificationCompat.VISIBILITY_PRIVATE

        fun approvalId(approvalId: String) = 3_000_000 + (approvalId.hashCode() and 0xFFFFF)

        /** PendingIntent request code：按“类型 + tag”算，避免 FLAG_UPDATE_CURRENT 互相覆盖 extras（ND-25） */
        fun req(type: String, tag: String = "") = ("$type:$tag".hashCode() and 0x7FFFFFFF)

        /** 崩溃频发安全模式下前台服务的临时通知（diag/CrashGuard.kt）：不经 Graph，自己建常驻通知渠道；服务马上就退 */
        fun safeModeStub(ctx: Context): Notification {
            ctx.getSystemService(NotificationManager::class.java)
                .createNotificationChannel(NotificationChannel(CH_CONN, ctx.getString(R.string.ch_conn), NotificationManager.IMPORTANCE_MIN).apply { setShowBadge(false) })
            return NotificationCompat.Builder(ctx, CH_CONN).setSmallIcon(R.drawable.ic_stat).setContentTitle(ctx.getString(R.string.fgs_title))
                .setSilent(true).setOngoing(false).build()
        }
    }

    private val nm = NotificationManagerCompat.from(ctx)
    private val sys = ctx.getSystemService(NotificationManager::class.java)
    private val threads = ConcurrentHashMap<String, Thread>()
    private val approvals = ConcurrentHashMap<String, ApprovalNote>()
    @Volatile private var restored = false

    fun createChannels() {
        sys.createNotificationChannelGroups(listOf(
            NotificationChannelGroup(GROUP_NOTIFY, tr(R.string.ch_group_notify)),
            NotificationChannelGroup(GROUP_BG, tr(R.string.ch_group_bg)),
        ))
        val legacy = LEGACY.keys.associateWith { runCatching { sys.getNotificationChannel(it) }.getOrNull() }
        // 已有的渠道再建一次只会更新名字和说明（N2），打扰程度保持用户设的
        sys.createNotificationChannels(CHANNELS.map { s ->
            val old = LEGACY.entries.filter { it.value == s.id }.mapNotNull { legacy[it.key] }.lastOrNull()
            NotificationChannel(s.id, tr(s.name), migratedImportance(old?.importance, s.importance)).apply {
                group = s.group; description = tr(s.desc); setShowBadge(false); lockscreenVisibility = s.lockscreen
            }
        })
        // 前台服务的常驻通知还挂在旧 conn 上时系统不让删（SecurityException）：下次进程启动再删
        legacy.forEach { (id, ch) -> if (ch != null) runCatching { sys.deleteNotificationChannel(id) } }
        RETIRED.forEach { id -> runCatching { sys.deleteNotificationChannel(id) } }
    }

    private fun canPost() = ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun post(tag: String?, id: Int, n: Notification) {
        if (!canPost()) return
        miuiNoCount(n)
        try { nm.notify(tag, id, n) } catch (_: SecurityException) { }
    }

    /** 小米 / 红米桌面不看渠道的角标开关时按每条通知的 extraNotification.messageCount 画数字：清零（非小米系统没有这个字段，什么都不做） */
    private fun miuiNoCount(n: Notification) = runCatching {
        val extra = n.javaClass.getDeclaredField("extraNotification").apply { isAccessible = true }.get(n) ?: return@runCatching
        extra.javaClass.getDeclaredMethod("setMessageCount", Int::class.javaPrimitiveType).invoke(extra, 0)
    }

    fun cancel(id: Int) = nm.cancel(id)

    private fun openApp(req: Int, sessionId: String? = null, tab: String? = null, messageId: String? = null,
                        approvalId: String? = null, editionId: String? = null, prefill: String? = null): PendingIntent {
        val i = Intent(ctx, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            sessionId?.let { putExtra(EXTRA_SESSION, it) }
            messageId?.let { putExtra(EXTRA_MESSAGE, it) }
            tab?.let { putExtra(EXTRA_TAB, it) }
            approvalId?.let { putExtra(EXTRA_APPROVAL, it) }
            editionId?.let { putExtra(EXTRA_EDITION, it) }
            prefill?.let { putExtra(EXTRA_PREFILL, it) }
        }
        return PendingIntent.getActivity(ctx, req, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun broadcast(req: Int, action: String, fill: Intent.() -> Unit, mutable: Boolean = false): PendingIntent =
        PendingIntent.getBroadcast(
            ctx, req, Intent(ctx, NotificationActionReceiver::class.java).apply { this.action = action; fill() },
            PendingIntent.FLAG_UPDATE_CURRENT or (if (mutable) PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE),
        )

    // ---------- 常驻通知（§3.4） ----------
    fun connection(text: String): Notification =
        NotificationCompat.Builder(ctx, CH_CONN)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.fgs_title))
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setShowWhen(false)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setContentIntent(openApp(req("conn")))
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()

    fun updateConnection(text: String) = post(null, ID_CONN, connection(text))

    // ---------- 新版本准备好了（docs/design/ota-sync.md） ----------
    /** 新版本下好、校验过：一条通知，点了打开 Familiar 直接到系统安装确认。总开关、「推到系统通知的事」没有「要你亲手做」、渠道被关时不发，返回 false */
    fun updateReady(version: String): Boolean {
        if (!canPost() || !nm.areNotificationsEnabled() || !NotifyPrefs.allowed(ctx) || !NotifyPrefs.pushes(ctx, "blocked")) return false
        if (android.os.Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CH_UPDATE)?.importance == NotificationManager.IMPORTANCE_NONE) return false
        val i = Intent(ctx, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_INSTALL_UPDATE, true)
        }
        val pi = PendingIntent.getActivity(ctx, req("update"), i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val body = tr(R.string.ota_notif_body_fmt, version)
        post(null, ID_UPDATE, NotificationCompat.Builder(ctx, CH_UPDATE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.ota_notif_title))
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(pi)
            .build())
        return true
    }

    fun cancelUpdateReady() = nm.cancel(ID_UPDATE)

    // ---------- 进程被杀后从系统里取回已显示的通知（§4.2 兜底） ----------
    private fun ensureRestored() {
        if (restored) return
        synchronized(this) {
            if (restored) return
            restored = true
            val active = runCatching { sys.activeNotifications }.getOrNull() ?: return
            for (sbn in active) {
                val n = sbn.notification
                val kind = Kind.byId(sbn.id)
                if (kind != null && sbn.tag != null) {
                    val t = Thread(kind, sbn.tag)
                    val texts = n.extras.getStringArray(EXTRA_L_TEXT)
                    if (texts != null) {
                        val titles = n.extras.getStringArray(EXTRA_L_TITLE); val whos = n.extras.getStringArray(EXTRA_L_WHO)
                        val tss = n.extras.getLongArray(EXTRA_L_TS); val ids = n.extras.getStringArray(EXTRA_L_ID)
                        t.title = n.extras.getString(EXTRA_T_TITLE)
                        texts.forEachIndexed { i, s ->
                            val who = runCatching { Who.valueOf(whos?.getOrNull(i) ?: "") }.getOrDefault(Who.Familiar)
                            t.lines += Line(s, tss?.getOrNull(i) ?: sbn.postTime, who, ids?.getOrNull(i)?.ifEmpty { null }, titles?.getOrNull(i)?.ifEmpty { null })
                        }
                    } else {
                        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(n) ?: continue
                        t.title = style.conversationTitle?.toString()
                        style.messages.forEach { m ->
                            val who = when (m.person?.key) { "familiar" -> Who.Familiar; "sys" -> Who.System; else -> Who.Me }
                            t.lines += Line(m.text?.toString() ?: "", m.timestamp, who, m.extras.getString(EXTRA_LINE_ID))
                        }
                    }
                    t.firstUnreadId = n.extras.getString(EXTRA_MESSAGE)
                    t.replyToId = t.lines.lastOrNull { it.who == Who.Familiar }?.messageId ?: t.firstUnreadId
                    t.postedAt = sbn.postTime
                    threads.putIfAbsent(key(kind, sbn.tag), t)
                }
                n.extras.getString(EXTRA_APPROVAL)?.let { aid ->
                    approvals.putIfAbsent(aid, ApprovalNote(aid, n.extras.getString(EXTRA_SESSION), n.extras.getString(EXTRA_TITLE) ?: "",
                        n.extras.getString(EXTRA_DETAIL) ?: "", n.extras.getBoolean(EXTRA_PAYMENT), n.extras.getBoolean(EXTRA_OPEN_ONLY)))
                }
            }
        }
    }

    private fun key(kind: Kind, sid: String) = "${kind.id}:$sid"

    /** 这条通知还在系统里吗：点组 summary、“全部清除”时子通知可能被系统撤掉而不走 deleteIntent，内存里的行要跟着作废 */
    private fun live(t: Thread): Boolean {
        if (System.currentTimeMillis() - t.postedAt < GRACE_MS) return true
        val active = runCatching { sys.activeNotifications }.getOrNull() ?: return true
        return active.any { it.id == t.kind.id && it.tag == t.sessionId }
    }

    /** 取这个“会话 × 渠道”的通知内容；系统里已经没有了就从头开始 */
    private fun thread(kind: Kind, sessionId: String): Thread {
        val k = key(kind, sessionId)
        threads[k]?.let { if (!live(it)) threads.remove(k, it) }
        return threads.getOrPut(k) { Thread(kind, sessionId) }
    }

    // ---------- 消息类通知（§4.2–§4.4、§5） ----------
    /** 新的一条 Familiar 消息（bot_message）：追加进“会话 × 渠道”那一条通知，响一次。已经在通知里（进程重启后重连补推）就不再追加。
     *  正文是 Core 的 notify_body 成品；itemTitle 是这一条结果的标题（没有就只显示正文） */
    /** alert=false：Core 说这条在两条会响的通知的间隔内（push.alert），静静并进通知栏里那条，不响不弹 */
    fun botMessage(kind: Kind, sessionId: String, messageId: String, title: String?, preview: String, ts: Long = System.currentTimeMillis(), itemTitle: String? = null,
                   alert: Boolean = true) {
        ensureRestored()
        val t = thread(kind, sessionId)
        synchronized(t) {
            if (t.lines.any { it.messageId == messageId }) return
            if (title != null) t.title = title
            t.failedText = null
            t.openMain = false
            t.lines += Line(preview, ts, Who.Familiar, messageId, itemTitle)
            if (t.firstUnreadId == null) t.firstUnreadId = messageId
            t.replyToId = messageId
        }
        postThread(t, alert = alert)
    }

    /** 你在通知里回复的那句：立刻追加进通知（Android 要求回复后更新通知），不响。 */
    fun appendMine(kind: Kind, sessionId: String, text: String) {
        ensureRestored()
        val t = thread(kind, sessionId)
        synchronized(t) { t.lines += Line(text, System.currentTimeMillis(), Who.Me) }
        postThread(t, alert = false)
    }

    /** 回复没发出去：追加一行提示，点通知打开主聊天并预填那句（§5.3 第 6 步）。 */
    fun replyFailed(kind: Kind, sessionId: String, text: String) {
        ensureRestored()
        val t = thread(kind, sessionId)
        synchronized(t) {
            t.lines += Line(tr(R.string.reply_not_sent), System.currentTimeMillis(), Who.System)
            t.failedText = text
        }
        postThread(t, alert = false)
    }

    /** 回复的请求发出去了但没等到回执，也查不到主聊天记录：不说“没发出去”（可能已发出，免得重发），提示去主聊天看看 */
    fun replyUnsure(kind: Kind, sessionId: String) {
        ensureRestored()
        val t = thread(kind, sessionId)
        synchronized(t) {
            t.lines += Line(tr(R.string.reply_unsure), System.currentTimeMillis(), Who.System)
            t.failedText = null
            t.openMain = true
        }
        postThread(t, alert = false)
    }

    /** 应用锁开着时按了旧通知上的“回复”：不发，追加一行提示（AL-15）。 */
    fun replyLocked(kind: Kind, sessionId: String) {
        ensureRestored()
        val t = thread(kind, sessionId)
        synchronized(t) { t.lines += Line(tr(R.string.notif_lock_open), System.currentTimeMillis(), Who.System) }
        postThread(t, alert = false)
    }

    /** 通知里回复后，主聊天这一轮的回答（§5.4）：追加进同一条通知并提醒一次。 */
    /** echo：从旁聊等别的会话的通知回复时，这条主聊天通知里先补上用户那句作上文 */
    fun replyAnswer(kind: Kind, sessionId: String, messageId: String, text: String, echo: String? = null) {
        if (echo != null) { ensureRestored(); val t = thread(kind, sessionId); synchronized(t) { t.lines += Line(echo, System.currentTimeMillis() - 1, Who.Me) } }
        botMessage(kind, sessionId, messageId, null, text)
    }

    private fun postThread(t: Thread, alert: Boolean) {
        val locked = NotifyPrefs.appLocked(ctx)
        val n = synchronized(t) {
            while (t.lines.size > MAX_LINES) t.lines.removeAt(0)
            val tag = t.sessionId
            val b = NotificationCompat.Builder(ctx, t.kind.channel).setSmallIcon(R.drawable.ic_stat)
            // 不用 MessagingStyle（含聊天回复）：MIUI 折叠态给头像和多行留位置，卡片下面空一大块（N4、N9）；系统通知保留紧凑标题（N10）。
            // 标题是会话名（主聊天是助理名，不带签名 emoji），一条时 BigText，几条时 Inbox 每条一行
            val lay = resultLayout(t.lines, t.title, plainName(), tr(R.string.me)) { a, s -> tr(R.string.summary_line_fmt, a, s) }
            b.setContentTitle(lay.title).setContentText(lay.text)
                .setStyle(lay.lines?.let { ls -> NotificationCompat.InboxStyle().setBigContentTitle(lay.title).also { st -> ls.forEach(st::addLine) } }
                    ?: NotificationCompat.BigTextStyle().setBigContentTitle(lay.title).bigText(lay.text))
                .setCategory(when (t.kind) {
                    Kind.Other -> NotificationCompat.CATEGORY_MESSAGE
                    Kind.Reminder, Kind.Blocked, Kind.Asked -> NotificationCompat.CATEGORY_REMINDER
                    else -> NotificationCompat.CATEGORY_RECOMMENDATION
                })
            b.extras.putStringArray(EXTRA_L_TEXT, t.lines.map { it.text }.toTypedArray())
            b.extras.putStringArray(EXTRA_L_TITLE, t.lines.map { it.title ?: "" }.toTypedArray())
            b.extras.putStringArray(EXTRA_L_WHO, t.lines.map { it.who.name }.toTypedArray())
            b.extras.putLongArray(EXTRA_L_TS, t.lines.map { it.ts }.toLongArray())
            b.extras.putStringArray(EXTRA_L_ID, t.lines.map { it.messageId ?: "" }.toTypedArray())
            t.title?.let { b.extras.putString(EXTRA_T_TITLE, it) }
            b
                .setGroup(GROUP_MESSAGES)
                .setGroupAlertBehavior(NotificationCompat.GROUP_ALERT_CHILDREN)
                .setOnlyAlertOnce(!alert)
                .setSilent(!alert)
                .setAutoCancel(true)
                .setVisibility(lockVisibility(t.kind == Kind.Reminder, locked)) // 应用锁开着：提醒也只露公开版
                .setPublicVersion(publicVersion(t.kind.channel, tr(R.string.public_message, plainName())))
                .setPriority(if (t.kind in LOUD) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
                .setDeleteIntent(broadcast(req("dismiss", "${t.kind.id}:$tag"), NotificationActionReceiver.ACTION_DISMISS, {
                    putExtra(EXTRA_KIND, t.kind.id); putExtra(EXTRA_SESSION, tag)
                }))
                .setContentIntent(
                    t.failedText?.let { openApp(req("reply_failed", "${t.kind.id}:$tag"), sessionId = "main", tab = "chat", prefill = it) }
                        ?: openApp(req("reply_unsure", "${t.kind.id}:$tag"), sessionId = "main", tab = "chat").takeIf { t.openMain }
                        ?: openApp(req("msg", "${t.kind.id}:$tag"), sessionId = tag, tab = "chat", messageId = t.firstUnreadId),
                )
            t.firstUnreadId?.let { b.extras.putString(EXTRA_MESSAGE, it) }
            if (!locked) b.addAction(replyAction(t))
            t.postedAt = System.currentTimeMillis()
            b.build()
        }
        post(t.sessionId, t.kind.id, n)
        if (alert && t.kind == Kind.Reminder) wakeScreen()
        refreshMessageSummary()
    }

    /** 到点提醒时屏幕是灭的：点亮几秒，锁屏上能看到这条（N6）。系统没有给普通应用「通知亮屏」的开关，只能用带 ACQUIRE_CAUSES_WAKEUP 的唤醒锁 */
    @Suppress("DEPRECATION")
    private fun wakeScreen() = runCatching {
        val pm = ctx.getSystemService(android.os.PowerManager::class.java) ?: return@runCatching
        if (pm.isInteractive) return@runCatching
        pm.newWakeLock(android.os.PowerManager.SCREEN_BRIGHT_WAKE_LOCK or android.os.PowerManager.ACQUIRE_CAUSES_WAKEUP or
            android.os.PowerManager.ON_AFTER_RELEASE, "pam:reminder").acquire(WAKE_MS)
    }

    private fun replyAction(t: Thread): NotificationCompat.Action {
        val pi = broadcast(req("reply", "${t.kind.id}:${t.sessionId}"), NotificationActionReceiver.ACTION_REPLY, {
            putExtra(EXTRA_KIND, t.kind.id); putExtra(EXTRA_SESSION, t.sessionId); t.replyToId?.let { putExtra(EXTRA_MESSAGE, it) }
        }, mutable = true)
        return NotificationCompat.Action.Builder(R.drawable.ic_stat, tr(R.string.reply), pi)
            .addRemoteInput(RemoteInput.Builder(KEY_REPLY).setLabel(tr(R.string.reply_muse, plainName())).build())
            .setAllowGeneratedReplies(false)
            .setSemanticAction(NotificationCompat.Action.SEMANTIC_ACTION_REPLY)
            .setShowsUserInterface(false)
            .build()
    }

    /** 锁屏公开版（§4.6）：标题是助理名，正文只写“有新消息 / 需要你批准一件事” */
    private fun publicVersion(channel: String, text: String): Notification =
        NotificationCompat.Builder(ctx, channel).setSmallIcon(R.drawable.ic_stat).setContentTitle(assistantName()).setContentText(text).build()

    private fun summaryShown(id: Int): Boolean =
        runCatching { sys.activeNotifications.any { it.id == id && it.tag == null } }.getOrDefault(false)

    /** 消息组 summary：同时有两条及以上消息类通知时补一条（§4.3） */
    private fun refreshMessageSummary() {
        threads.entries.removeIf { !live(it.value) }
        val live = threads.values.filter { synchronized(it) { it.lines.isNotEmpty() } }
        // 只剩一条时不撤 summary：系统撤 summary 会连带撤掉组里剩下的那条（AOSP NotificationManagerService.CancelNotificationRunnable → cancelGroupChildrenLocked）。
        // 一条都没有才撤；只有一条且还没有 summary 时不新建
        if (live.isEmpty()) { nm.cancel(ID_MSG_SUMMARY); return }
        if (live.size < 2 && !summaryShown(ID_MSG_SUMMARY)) return
        // 点 summary 去最近一条通知的会话、它最早一条未读（§7）；summary 不 autoCancel，免得系统连带撤掉别的会话的通知，
        // 打开那个会话后由 clearSession 只撤它自己的
        val newest = live.maxBy { it.postedAt }
        val inbox = NotificationCompat.InboxStyle()
        live.forEach { t -> synchronized(t) {
            val latest = t.lines.lastOrNull { it.who == Who.Familiar }?.text ?: t.lines.last().text
            inbox.addLine(tr(R.string.summary_line_fmt, t.title ?: assistantName(), latest))
        } }
        val title = tr(R.string.public_message, plainName())
        inbox.setSummaryText(title)
        post(null, ID_MSG_SUMMARY, NotificationCompat.Builder(ctx, CH_MSG)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setStyle(inbox)
            .setGroup(GROUP_MESSAGES)
            .setGroupSummary(true)
            .setGroupAlertBehavior(NotificationCompat.GROUP_ALERT_CHILDREN)
            .setSilent(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicVersion(CH_MSG, tr(R.string.public_message, plainName())))
            .setContentIntent(openApp(req("msg_summary"), sessionId = newest.sessionId, tab = "chat", messageId = newest.firstUnreadId))
            // 划掉整组 / 点 summary 连带撤掉子通知：内存里全部作废，下一条从头开始
            .setDeleteIntent(broadcast(req("dismiss_all"), NotificationActionReceiver.ACTION_DISMISS, { putExtra(EXTRA_KIND, 0) }))
            .build())
    }

    /** 用户划掉：只清本机内存里这条的消息列表（§8），不通知 Core；kindId=0 是整组 summary 被撤，全部清掉 */
    fun dismissed(kindId: Int, sessionId: String?) {
        if (kindId == 0) { threads.clear(); return }
        val k = Kind.byId(kindId) ?: return
        threads.remove(key(k, sessionId ?: return))
        refreshMessageSummary()
    }

    /** 在 App 里打开了这个会话：撤掉该会话三个渠道的消息通知，清未读（§8） */
    fun clearSession(sessionId: String?) {
        val ids = if (sessionId == null || sessionId == "main") setOf("main", sessionId ?: "main") else setOf(sessionId)
        ensureRestored()
        for (sid in ids) for (k in Kind.entries) {
            threads.remove(key(k, sid))
            nm.cancel(sid, k.id)
        }
        refreshMessageSummary()
    }

    // ---------- 登录安全通知（security.notice：新设备加入、退出登录、其他设备被退出；文案由 Core 写好，不经模型；总开关由 App 判） ----------
    fun securityNotice(eventId: String, title: String, text: String) {
        val b = NotificationCompat.Builder(ctx, CH_APPROVAL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicVersion(CH_APPROVAL, title))
            .setContentIntent(openApp(req("security", eventId)))
        post(null, req("security", eventId), b.build())
    }

    // ---------- 代装服务器没装成（要你回来处理：重试或改表单；总开关和「推到系统通知的事」由调用方判） ----------
    fun installFailed(title: String, text: String) {
        val b = NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(openApp(req("install", "own")))
        post(null, req("install", "own"), b.build())
    }

    // ---------- 审批（§6） ----------
    /** 新的待批审批；用户划掉过的不再弹（进程内重连补弹、进程重启后补弹都一样，§8） */
    fun approval(a: ApprovalNote) {
        if (isDismissed(a.approvalId)) return
        approvals[a.approvalId] = a
        postApproval(a)
    }

    // 划掉的审批 id 存本机（最多 200 个），审批被决定 / 超时后删掉。不通知 Core：审批照样在 App 里等你处理
    private val dismissPrefs by lazy { ctx.getSharedPreferences("pam_notify_state", Context.MODE_PRIVATE) }
    private fun dismissedIds(): List<String> = dismissPrefs.getString("dismissed_approvals", "")!!.split(',').filter { it.isNotEmpty() }
    private fun isDismissed(aid: String) = aid in dismissedIds()
    private fun setDismissed(ids: List<String>) = dismissPrefs.edit().putString("dismissed_approvals", ids.takeLast(200).joinToString(",")).apply()

    /** 用户划掉一条审批通知（aid=null 是划掉整组 summary）：内存里去掉，组 summary 重算，之后不再补弹 */
    fun approvalDismissed(aid: String?) {
        ensureRestored()
        val ids = if (aid != null) listOf(aid) else approvals.keys.toList()
        ids.forEach { approvals.remove(it) }
        setDismissed((dismissedIds() - ids.toSet()) + ids)
        if (aid == null) ids.forEach { nm.cancel(approvalId(it)) }
        refreshApprovalSummary()
    }

    /** 审批通知（规矩《审批卡》§7 未决 1 推荐 A）：只提醒、不带任何按钮，点开 App 里的卡再批（付款、危险命令、列不全的、普通 send 类一律同一个样子）。
     *  按钮字只来自模型，端上不再写死「允许 / 拒绝」；通知上也没有决定入口，所以 Core 的 via=notification 拒收只是兜底。 */
    private fun postApproval(a: ApprovalNote) {
        val id = approvalId(a.approvalId)
        val text = a.detail.trim()
        val open = openApp(req("approval", a.approvalId), sessionId = a.sessionId ?: "main", tab = "chat", approvalId = a.approvalId)
        val b = NotificationCompat.Builder(ctx, CH_APPROVAL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(a.title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setGroup(GROUP_APPROVALS)
            .setOnlyAlertOnce(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicVersion(CH_APPROVAL, tr(R.string.public_approval, plainName())))
            .setContentIntent(open)
        b.extras.putString(EXTRA_APPROVAL, a.approvalId)
        a.sessionId?.let { b.extras.putString(EXTRA_SESSION, it) }
        b.extras.putString(EXTRA_TITLE, a.title)
        b.extras.putString(EXTRA_DETAIL, a.detail)
        b.extras.putBoolean(EXTRA_PAYMENT, a.payment)
        b.extras.putBoolean(EXTRA_OPEN_ONLY, a.openOnly)
        // 审批通知划掉只是不再提醒
        b.setDeleteIntent(broadcast(req("dismiss_approval", a.approvalId), NotificationActionReceiver.ACTION_DISMISS, { putExtra(EXTRA_APPROVAL, a.approvalId) }))
        approvalPostedAt[a.approvalId] = System.currentTimeMillis()
        post(null, id, b.build())
        refreshApprovalSummary()
    }

    fun cancelApproval(aid: String) {
        approvals.remove(aid)
        approvalPostedAt.remove(aid)
        if (isDismissed(aid)) setDismissed(dismissedIds() - aid)
        nm.cancel(approvalId(aid))
        refreshApprovalSummary()
    }

    /** 重连对账（S10-F1）：通知里挂着、却不在 Core 待批列表里的审批（断线期间在别处决定 / 删掉，事件补不到）逐个撤掉 */
    fun cancelApprovalsExcept(pending: Set<String>) {
        ensureRestored()
        approvals.keys.filter { it !in pending }.forEach(::cancelApproval)
    }

    /** 已弹过且还挂着，或用户划掉过：补弹时跳过 */
    fun approvalShown(aid: String): Boolean { ensureRestored(); return approvals.containsKey(aid) || isDismissed(aid) }

    private val approvalPostedAt = ConcurrentHashMap<String, Long>()

    /** 组 summary 只算还在系统里的审批通知（被系统连带撤掉而没走 deleteIntent 的也去掉） */
    private fun refreshApprovalSummary() {
        val active = runCatching { sys.activeNotifications }.getOrNull()
        if (active != null) approvals.keys.removeIf { aid ->
            val id = approvalId(aid)
            System.currentTimeMillis() - (approvalPostedAt[aid] ?: 0L) >= GRACE_MS && active.none { it.id == id && it.tag == null }
        }
        val n = approvals.size
        // 同消息组：只剩一条时不撤 summary（撤 summary 会连带撤掉剩下那条审批）
        if (n == 0) { nm.cancel(ID_APPROVAL_SUMMARY); return }
        if (n < 2 && !summaryShown(ID_APPROVAL_SUMMARY)) return
        val title = tr(R.string.public_approval, plainName())
        val inbox = NotificationCompat.InboxStyle().setSummaryText(title)
        approvals.values.forEach { inbox.addLine(it.title) }
        post(null, ID_APPROVAL_SUMMARY, NotificationCompat.Builder(ctx, CH_APPROVAL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setStyle(inbox)
            .setGroup(GROUP_APPROVALS)
            .setGroupSummary(true)
            .setGroupAlertBehavior(NotificationCompat.GROUP_ALERT_CHILDREN)
            .setSilent(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicVersion(CH_APPROVAL, tr(R.string.public_approval, plainName())))
            .setContentIntent(openApp(req("approval_summary"), tab = "chat"))
            .setDeleteIntent(broadcast(req("dismiss_approvals"), NotificationActionReceiver.ACTION_DISMISS, { putExtra(EXTRA_APPROVAL, "") }))
            .build())
    }

    // ---------- 设备操作（node 渠道，不分组，维持现状） ----------
    /** cls：手机自己发起的这条属于哪类站外通知（blocked / asked），Core 设置里关了这类就不弹；null = Core 下发的 notify 命令，Core 已经判过 */
    fun nodeNotify(title: String, body: String, cls: String? = null) {
        if (cls != null && !NotifyPrefs.pushes(ctx, cls)) return
        post(null, 2_000_000 + (System.nanoTime().toInt() and 0xFFFF), NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setContentIntent(openApp(req("node")))
            .build())
    }

    // ---------- 到点提醒（reminders 渠道，高优先级：到点就该看到） ----------
    fun reminder(title: String, body: String) {
        if (!NotifyPrefs.pushes(ctx, "asked")) return
        post(null, 6_000_000 + ((title + "\n" + body).hashCode() and 0xFFFF), NotificationCompat.Builder(ctx, CH_REMINDER)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(lockVisibility(true, NotifyPrefs.appLocked(ctx))) // 应用锁开着：提醒标题和正文不上锁屏
            .setPublicVersion(publicVersion(CH_REMINDER, tr(R.string.public_message, plainName())))
            .setAutoCancel(true)
            .setContentIntent(openApp(req("reminder", title)))
            .build())
        wakeScreen()
    }

    /** 到点提醒弹得出来：通知权限、总开关、到点提醒渠道都没关 */
    fun canRemind(): Boolean = canPost() && nm.areNotificationsEnabled() && NotifyPrefs.pushes(ctx, "asked") &&
        nm.getNotificationChannel(CH_REMINDER)?.importance != NotificationManager.IMPORTANCE_NONE

    /** 后台缺系统授权（settings-permissions 4.12）：点通知打开 设置 > 权限 并定位到那一行、立即弹系统授权框 */
    fun permissionNeeded(label: String, item: String) {
        if (!NotifyPrefs.pushes(ctx, "blocked")) return
        post(null, 4_000_000 + label.hashCode().and(0xFFFF), NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.perm_needed_fmt, label))
            .setContentText(tr(R.string.open_app_retry))
            .setAutoCancel(true)
            .setContentIntent(openApp(req("perm", label), tab = "permissions:$item"))
            .build())
    }

    /** 受限模式下节点命令第一次用到某项系统授权、又弹不了系统框（App 不在前台 / 被应用锁挡着，node/Cmd.kt NodeCtx.need）：
     *  「Familiar 想用<功能>，点这里允许」，点了打开 App 并直接弹这几项的系统授权框（MainActivity.handleIntent）。
     *  每项全程只发一次，由调用方记 guided_v.<项> 保证；用户划掉后不会再发 */
    fun permissionAsk(label: String, item: String, systemPermissions: Array<String>, anyOf: Boolean) {
        val intent = Intent(ctx, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_ASK_ITEM, item)
            putExtra(EXTRA_ASK_PERMS, systemPermissions)
            putExtra(EXTRA_ASK_ANY, anyOf)
        }
        val tapIntent = PendingIntent.getActivity(ctx, req("perm_ask", item), intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        post(null, 4_100_000 + item.hashCode().and(0xFFFF), NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.perm_ask_title_fmt, label))
            .setContentText(tr(R.string.perm_ask_body))
            .setAutoCancel(true)
            .setContentIntent(tapIntent)
            .build())
    }

    /** 无限制模式开 / 关时 App 不在前台（hands/shell/UnrestrictedGrant）：去配对、开齐的结果、要自己去关的项。
     *  点了打开 App：[tab] 为 null 时回到主界面，那张结果卡还在等着看；配对的带 [tab] 直接进配对引导。同一时间只留一条 */
    fun unrestrictedGrant(title: String, text: String, tab: String?) {
        if (!canNode()) return
        post(null, ID_UNRESTRICTED, NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(openApp(req("unrestricted", tab ?: ""), tab = tab ?: UNRESTRICTED_RESULT_TAB))
            .build())
    }

    /** 询问通知能不能让用户看到：通知权限、App 通知总开关、设备操作渠道都没关，Core 设置里也没关「等你处理的事」 */
    fun canAsk(): Boolean = canNode() && NotifyPrefs.pushes(ctx, "blocked")

    /** 设备操作渠道发得出去（不看 Core 的站外通知设置：Core 下发的 notify 命令 Core 已经判过） */
    fun canNode(): Boolean = canPost() && nm.areNotificationsEnabled() &&
        (android.os.Build.VERSION.SDK_INT < 26 || nm.getNotificationChannel(CH_NODE)?.importance != NotificationManager.IMPORTANCE_NONE)

    /** 每次询问档、App 在后台（settings-permissions 4.6）：只提醒、不带按钮（规矩《审批卡》§7 推荐 A），点正文打开 App，看到排着的同一个对话框（NodePolicy.queue）。
     *  发不出（通知被关）返回 false，调用方直接按拒绝，不白等 */
    fun nodeAsk(askId: String, title: String): Boolean {
        if (!canAsk()) return false
        postNodeAsk(askId, title)
        return true
    }

    private fun postNodeAsk(askId: String, title: String) {
        val b = NotificationCompat.Builder(ctx, CH_NODE) // 设备操作渠道（§3.1）：它是一次正在进行的手机操作的一步，不受通知开关管
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(tr(R.string.np_ask_note))
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setOnlyAlertOnce(true)
            .setTimeoutAfter(120_000)
            .setContentIntent(openApp(req("nodeask", askId)))  // 不 autoCancel：回到 App 前台答完才撤（onDone → cancelNodeAsk）
        post(null, nodeAskId(askId), b.build())
    }

    fun cancelNodeAsk(askId: String) = nm.cancel(nodeAskId(askId))
    private fun nodeAskId(askId: String) = 4_500_000 + (askId.hashCode() and 0xFFFF)

    /** 手机任务交给用户亲手做的那一步（登录、验证码、系统授权框）：那一页已经在屏幕前台，做好点「好了」交还给 Familiar 在原地接着做。 */
    fun phoneHandover(runId: String, question: String) {
        if (!canAsk() || !NotifyPrefs.allowed(ctx)) return // 总开关关着：只在 App 里的手机任务卡上交还
        val b = NotificationCompat.Builder(ctx, CH_APPROVAL) // 卡在你身上：审批级（横幅加声音，docs/design/push.md）
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.phone_handover_title))
            .setContentText(question)
            .setStyle(NotificationCompat.BigTextStyle().bigText(question))
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setOnlyAlertOnce(true)
            .setOngoing(true)
            .addAction(NotificationCompat.Action.Builder(R.drawable.ic_stat, tr(R.string.phone_handover_done),
                broadcast(req("handback", runId), NotificationActionReceiver.ACTION_HAND_BACK, { putExtra(EXTRA_RUN, runId) })).build())
        post(null, handoverId(runId), b.build())
    }

    fun cancelPhoneHandover(runId: String) = nm.cancel(handoverId(runId))

    /**
     * 手机上有 Familiar 交办的任务在做时常驻一条「Familiar 正在操作」，带停止（T-030，原则 13：每样派出去的都有停止入口）。[goals] 是在做的那几件（run_id → 目标），
     * 空了就撤。不响、不弹，只是常驻；停止停的是这里列的全部，Core 收到的结果是「停下了」。
     */
    fun phoneOperating(goals: List<Pair<String, String>>) {
        if (goals.isEmpty() || !canNode()) { nm.cancel(OPERATING_ID); return }
        val text = goals.joinToString("\n") { it.second.take(60) }
        val b = NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.phone_operating_title))
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setCategory(NotificationCompat.CATEGORY_PROGRESS)
            .setOngoing(true)
            .setSilent(true)
            .setOnlyAlertOnce(true)
            .addAction(NotificationCompat.Action.Builder(R.drawable.ic_stat, tr(R.string.phone_operating_stop),
                broadcast(req("phonestop", "all"), NotificationActionReceiver.ACTION_PHONE_STOP, {})).build())
        post(null, OPERATING_ID, b.build())
    }
    private fun handoverId(runId: String) = 4_600_000 + (runId.hashCode() and 0xFFFF)
    private val OPERATING_ID = 4_599_999

    /** 后台打不开别的 App（Android 10+ 禁止后台启动 Activity，例如闹钟交给时钟 App）：发一条通知，用户点它才打开 intent。
     *  通知发不出去（没权限 / 被关）返回 false，调用方要把原因告诉模型 */
    fun nodeIntent(title: String, body: String, intent: Intent): Boolean {
        if (!canAsk()) return false
        val key = title + "\n" + body
        val pi = PendingIntent.getActivity(ctx, req("nodeintent", key), intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        post(null, 5_500_000 + key.hashCode().and(0xFFFF), NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build())
        return true
    }

    /** 发不出去（系统通知权限、通知总开关或设备操作渠道被关）返回 false，调用方照实说草稿没送到 */
    fun smsDraft(to: String, body: String, intent: Intent): Boolean {
        if (!canNode()) return false
        val pi = PendingIntent.getActivity(ctx, req("sms", body), intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        post(null, 5_000_000 + body.hashCode().and(0xFFFF), NotificationCompat.Builder(ctx, CH_NODE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(tr(R.string.sms_draft) + if (to.isNotBlank()) " → $to" else "")
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body + "\n\n" + tr(R.string.sms_draft_hint)))
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build())
        return true
    }
}
