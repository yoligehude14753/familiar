// 出处：Mika app/src/main/java/com/wangzan101/mika/cap/phone/shell/HelperHub.kt（Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/）。
// 改动：包名、接口名换成 Familiar 的；去掉 WebView 调试套接字和「助手拉起 App」的记录；落点从 PhoneServices 换成 ShellChannel。
package dev.yoli.pam.hands.shell

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.Binder
import android.os.Bundle
import android.os.IBinder
import android.os.SystemClock
import android.util.Log
import dev.yoli.pam.shell.IPamShell
import java.io.File
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Familiar 进程里内置助手 Binder 的落点。助手经 [HandoffProvider] 交来 Binder,在这里核对后收下;
 * 整个进程一份([ShellChannel.hub]),助手只认一个进程里的一个落点。
 */
class HelperHub(context: Context) {
    private val app = context.applicationContext

    private val _shell = MutableStateFlow<IPamShell?>(null)
    /** 现在手里的助手接口;助手进程死了就变回 null。 */
    val shell: StateFlow<IPamShell?> = _shell.asStateFlow()

    /** 交给助手的本进程令牌:Familiar 进程一死,助手就从它的死亡通知得知,撤掉 Familiar 留下的改动。 */
    private val token = Binder()
    private val nonces: HandoffNonces by lazy { HandoffNonces(PrefsNonceStore(app), SystemClock::elapsedRealtime, System::currentTimeMillis) }

    /** 经 adbd 起新助手前调:这个一次性口令经 exec 流的标准输入交给助手。 */
    fun issueLaunchNonce(): String = nonces.issueLaunch()

    /** 写进「用电脑启动」脚本的一次性口令(见 [HandoffNonces.usbNonce]);交接走的是同一个 [offer]。 */
    fun usbNonce(): String = nonces.usbNonce()

    /** 口令被整体作废的次数(见 [HandoffNonces.resets]):「用电脑启动」脚本跟着它重写。 */
    val nonceResets: StateFlow<Int> get() = nonces.resets

    /** 解除配对:口令全部作废(还活着的助手下次交接会被拒绝并退出),手里的接口也放掉。 */
    fun forget() {
        nonces.clear()
        _shell.value = null
    }

    /**
     * 助手来交接。只收 shell(uid 2000)、自报 uid/pid 与调用方一致、跑的是当前这份 APK、口令对的;
     * 再调一次 Binder 确认它确实在来交接的这个进程里,最后才用掉口令并换发下一枚。
     */
    @Synchronized
    fun offer(extras: Bundle?, callingUid: Int, callingPid: Int): Bundle {
        val binder = extras?.getBinder(HelperHandoff.KEY_BINDER)
        val why = HelperHandoff.check(
            callingUid, callingPid,
            reportedUid = extras?.getInt(HelperHandoff.KEY_UID, -1) ?: -1,
            reportedPid = extras?.getInt(HelperHandoff.KEY_PID, -1) ?: -1,
            helperApk = extras?.getString(HelperHandoff.KEY_APK),
            appApk = app.applicationInfo.sourceDir,
            hasBinder = binder != null,
        )
        // Familiar 自更新后，更新前起的助手还活着、却跑着旧 APK：过去只是让它退出，之后要人拿电脑跑 usb-start.sh 才有助手（2026-11-16 V3/V7）。
        // 现在先借它自己（它仍是 shell 身份）再起一个跑新 APK 的，再让它退出。
        if (why == HelperHandoff.Reject.StaleApk) {
            if (binder != null) relaunchFromStale(extras, binder, callingUid, callingPid)
            return reject(why)
        }
        why?.let { return reject(it) }
        val gate = nonces
        val nonce = extras?.getString(HelperHandoff.KEY_NONCE)
        // 口令不对就不碰对方给的 Binder
        if (!gate.matches(nonce)) return reject(HelperHandoff.Reject.BadNonce)
        val shell = IPamShell.Stub.asInterface(binder!!)
        val ids = runCatching { shell.identity() }.getOrNull()
        if (ids == null || ids.size < 2 || ids[0] != callingUid || ids[1] != callingPid) {
            return reject(HelperHandoff.Reject.BinderElsewhere)
        }
        val next = gate.accept(nonce) ?: return reject(HelperHandoff.Reject.BadNonce)
        try {
            binder.linkToDeath({ _shell.compareAndSet(shell, null) }, 0)
        } catch (e: Exception) {
            return reject(HelperHandoff.Reject.NoBinder)
        }
        // 换了新的助手:旧的随后会被新的结束,它的死亡通知因为不是当前这个而被忽略
        _shell.value = shell
        Log.i(TAG, "helper pid $callingPid handed off")
        return Bundle().apply {
            putBoolean(HelperHandoff.KEY_ACCEPTED, true)
            putString(HelperHandoff.KEY_NEXT, next)
            putBinder(HelperHandoff.KEY_TOKEN, token)
        }
    }

    private val relauncher = StaleRelauncher<IPamShell>(SystemClock::elapsedRealtime) { shell -> launchNewHelper(shell) }

    /**
     * 旧 APK 的助手来交接：口令对、Binder 确实在来交接的进程里（和正常交接同样的把关，但不用掉口令、不收它的 Binder 当助手），
     * 才请它用 [IPamShell.runCommand] 起新助手。口令、身份有一项不对就什么都不做，照旧只是拒绝。
     */
    private fun relaunchFromStale(extras: Bundle?, binder: IBinder, callingUid: Int, callingPid: Int) {
        if (!nonces.matches(extras?.getString(HelperHandoff.KEY_NONCE))) return
        val shell = IPamShell.Stub.asInterface(binder)
        val ids = runCatching { shell.identity() }.getOrNull()
        if (ids == null || ids.size < 2 || ids[0] != callingUid || ids[1] != callingPid) return
        val ok = relauncher.relaunch(shell)
        Log.i(TAG, "stale helper pid $callingPid asked to start a new helper: $ok")
    }

    private fun launchNewHelper(shell: IPamShell): Boolean = runCatching {
        val dir = app.getExternalFilesDir(null) ?: return false
        val file = File(dir, HelperHandoff.RELAUNCH_FILE)
        try {
            file.writeText(nonces.issueLaunch())
            val command = HelperHandoff.relaunchCommand(app.applicationInfo.sourceDir, app.packageName, android.os.Process.myUid(), ownCertPin(app), file.absolutePath)
            shell.runCommand(command).getInt("exitCode", -1) == 0
        } finally {
            file.delete() // 命令读完会自己删；没读到（命令没起来）也不留口令
        }
    }.onFailure { Log.w(TAG, "relaunch via stale helper failed", it) }.getOrDefault(false)

    private fun reject(why: HelperHandoff.Reject): Bundle {
        Log.w(TAG, "helper handoff rejected: $why")
        return Bundle().apply {
            putBoolean(HelperHandoff.KEY_ACCEPTED, false)
            putString(HelperHandoff.KEY_REASON, why.name)
        }
    }

    private companion object {
        const val TAG = "PamHelperHub"
        const val PREFS = "builtin_helper"
    }

    private class PrefsNonceStore(context: Context) : NonceStore {
        private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        override fun load() = NonceSlots(
            prefs.getString("resume", null), prefs.getString("launch", null), prefs.getLong("launchAt", 0),
            prefs.getString("usb", null), prefs.getLong("usbAt", 0),
        )
        // 同步写:助手拿到新口令后 Familiar 可能马上被杀,新进程要认得它
        override fun save(slots: NonceSlots) {
            prefs.edit().putString("resume", slots.resume).putString("launch", slots.launch).putLong("launchAt", slots.launchAt)
                .putString("usb", slots.usb).putLong("usbAt", slots.usbAt).commit()
        }
    }
}

/** 「让旧助手重起新助手」的冷却：[HelperHandoff.RELAUNCH_COOLDOWN_MS] 内不重复。launch 返回是否起成功；起不成也记一次时间，不连着重试。 */
class StaleRelauncher<S>(private val now: () -> Long, private val launch: (S) -> Boolean) {
    private var lastAt: Long? = null

    @Synchronized
    fun relaunch(shell: S): Boolean {
        val t = now()
        if (!HelperHandoff.mayRelaunch(lastAt, t)) return false
        lastAt = t
        return launch(shell)
    }
}

/**
 * 内置助手交接 Binder 的入口。要对 shell 开放所以是 exported,清单里另要求 INTERACT_ACROSS_USERS_FULL
 * (shell 有,普通 App 没有),普通 App 连 provider 都拿不到;真正的把关在 [HelperHub.offer]。
 * 交接调用可能早于 Application.onCreate:[ShellChannel.hub] 是同步的 lazy,谁先到谁建、只建一次。
 */
open class HandoffProvider : ContentProvider() {
    override fun onCreate() = true

    override fun call(method: String, arg: String?, extras: Bundle?): Bundle? {
        if (method != HelperHandoff.METHOD_ATTACH) return null
        val ctx = context ?: return null
        return ShellChannel.hub(ctx).offer(extras, Binder.getCallingUid(), Binder.getCallingPid())
    }

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor? = null
    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?) = 0
}
