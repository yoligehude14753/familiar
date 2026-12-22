// 往节点树里看不到的输入框（内嵌网页、自绘输入框）里打字用的剪贴板换出 / 还原与按键文字。
// 出处：Mika app/src/main/java/com/wangzan101/mika/cap/phone/shell/ShellClip.kt、ShellClipboard.kt、AsciiTextKeys.kt 与 ShellService.setClipText / restoreClip / injectCtrlKey
// （Apache-2.0，Copyright 2026 wangzan101，main@c8178d21；见 third_party/mika/）。改动：合成一次调用（存下 → 放进去 → Ctrl+V → 还原），没有剪贴板浮层的留底记录和跨调用的补还原。
// 纯逻辑部分（read / restore / ascii / inputCommand）测试：android/app/src/test/java/dev/yoli/pam/hands/shell/ShellClipTest.kt
package dev.yoli.pam.hands.shell

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PersistableBundle
import android.os.Process
import java.lang.reflect.Method

object ShellClip {
    /** typeText 的结果：没发出去 / 发出去了 / 发了一部分或拿不准 / 用户的剪贴板读不到（没动它，也没粘） */
    const val NOT_SENT = 0
    const val DISPATCHED = 1
    const val UNCONFIRMED = 2
    const val CLIP_UNREADABLE = 3

    enum class Read { Empty, Has, Unreadable }

    /** 读剪贴板可能被系统悄悄拦下：内容为空但「有没有」「描述」说有，这时分不清原来是不是空的，一律当读不到。 */
    fun read(clipPresent: Boolean, hasPrimaryClip: Boolean, descriptionPresent: Boolean): Read = when {
        clipPresent -> Read.Has
        hasPrimaryClip || descriptionPresent -> Read.Unreadable
        else -> Read.Empty
    }

    enum class Now { Ours, Empty, Other, Unreadable }
    enum class Restore { PutBack, Clear, Leave }

    /** 还原：还是 Familiar 放的就放回原来的（原来是空的就清掉）；用户中途复制了别的、或此刻读不到就不动。 */
    fun restore(priorEmpty: Boolean, now: Now): Restore = when (now) {
        Now.Ours -> if (priorEmpty) Restore.Clear else Restore.PutBack
        Now.Empty -> if (priorEmpty) Restore.Leave else Restore.PutBack
        Now.Other, Now.Unreadable -> Restore.Leave
    }

    /** 能直接按键打出来的：可打印 ASCII（拼音、字母、数字、常见符号），1–256 个字。 */
    fun ascii(text: String): Boolean = text.length in 1..256 && text.all { it in ' '..'~' }

    /** 旧助手没有 typeText 时的退路：shell 的 `input -d <屏> text`（空格要写成 %s，整段用单引号包住）。只认 [ascii] 的文字。 */
    fun inputCommand(displayId: Int, text: String): String? {
        if (!ascii(text)) return null
        val arg = text.replace("%", "\\%").replace(" ", "%s").replace("'", "'\\''")
        return "input -d $displayId text '$arg'"
    }

    const val LABEL = "Familiar"
    const val PASTE_WAIT_MS = 400L
    const val EXTRA_IS_SENSITIVE = "android.content.extra.IS_SENSITIVE"
    const val EXTRA_SUPPRESS_OVERLAY = "com.android.systemui.SUPPRESS_CLIPBOARD_OVERLAY"
}

/**
 * shell 进程里的系统剪贴板。读取直接走 IClipboard（ClipboardManager 的读取在 app_process 里会先查 Settings 而失败），写入走 ClipboardManager。
 * 读不到用户原来的内容就不动剪贴板：分不清原来是空的还是有内容但看不到，覆盖了就还原不回去。
 */
@SuppressLint("PrivateApi")
internal class ShellClipboard(private val context: Context) {
    private val manager: ClipboardManager by lazy {
        ClipboardManager::class.java.getDeclaredConstructor(Context::class.java, Handler::class.java)
            .apply { isAccessible = true }.newInstance(context, Handler(Looper.getMainLooper() ?: Looper.myLooper()!!))
    }
    private val service: Any? by lazy {
        runCatching {
            val binder = Class.forName("android.os.ServiceManager").getMethod("getService", String::class.java).invoke(null, "clipboard") as IBinder
            Class.forName("android.content.IClipboard\$Stub").getMethod("asInterface", IBinder::class.java).invoke(null, binder)
        }.getOrNull()
    }
    private val getClip by lazy { method("getPrimaryClip") }
    private val getDescription by lazy { method("getPrimaryClipDescription") }
    private val hasClip by lazy { method("hasPrimaryClip") }

    val primaryClip: ClipData? get() = getClip.let { if (it == null) manager.primaryClip else call(it) as ClipData? }
    private val described: Boolean get() = getDescription.let { if (it == null) manager.primaryClipDescription != null else call(it) != null }
    private fun has(): Boolean = hasClip.let { if (it == null) manager.hasPrimaryClip() else call(it) as Boolean }

    fun state(): ShellClip.Read = ShellClip.read(primaryClip != null, has(), described)

    fun now(ours: String): ShellClip.Now {
        val clip = primaryClip
        return when (ShellClip.read(clip != null, has(), described)) {
            ShellClip.Read.Empty -> ShellClip.Now.Empty
            ShellClip.Read.Unreadable -> ShellClip.Now.Unreadable
            ShellClip.Read.Has -> if (clip!!.description.label == ShellClip.LABEL && clip.itemCount == 1 && clip.getItemAt(0).text?.toString() == ours)
                ShellClip.Now.Ours else ShellClip.Now.Other
        }
    }

    fun put(clip: ClipData) = manager.setPrimaryClip(clip)
    fun clear() = manager.clearPrimaryClip()

    /** Familiar 放进去的字标成敏感、不弹「已复制」浮层：可能是地址、手机号，系统和输入法的剪贴板预览不显示原文。 */
    fun ours(text: String): ClipData = ClipData.newPlainText(ShellClip.LABEL, text).also { quiet(it, sensitive = true) }

    fun quiet(clip: ClipData, sensitive: Boolean = false): ClipData {
        val extras = clip.description.extras?.let { PersistableBundle(it) } ?: PersistableBundle()
        extras.putBoolean(ShellClip.EXTRA_SUPPRESS_OVERLAY, true)
        if (sensitive && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) extras.putBoolean(ShellClip.EXTRA_IS_SENSITIVE, true)
        clip.description.extras = extras
        return clip
    }

    private fun method(name: String): Method? {
        if (service == null) return null
        val type = runCatching { Class.forName("android.content.IClipboard") }.getOrNull() ?: return null
        val s = String::class.java
        val i = Int::class.javaPrimitiveType!!
        val shapes = listOf(arrayOf(s, s, i, i), arrayOf(s, s, i), arrayOf(s, s, s, s, i, i, Boolean::class.javaPrimitiveType!!))
        return shapes.firstNotNullOfOrNull { runCatching { type.getMethod(name, *it) }.getOrNull() }
    }

    private fun call(method: Method): Any? {
        val userId = Process.myUid() / 100_000
        val args: Array<Any?> = when (method.parameterTypes.size) {
            7 -> arrayOf(ShellContext.SHELL_PACKAGE, ShellContext.SHELL_PACKAGE, "", null, userId, 0, false)
            4 -> arrayOf(ShellContext.SHELL_PACKAGE, null, userId, 0)
            else -> arrayOf(ShellContext.SHELL_PACKAGE, null, userId)
        }
        return method.invoke(service, *args)
    }
}
