// 应用锁（specs/app-lock.md）：系统 BiometricPrompt（生物识别 + 锁屏密码）验证；App 不存、不碰任何密码。
// 设置两项存 pam_plain：app_lock_enabled、app_lock_after_ms（照 Muse AppLockTimeout：0 / 1 / 5 / 15 分钟，默认 15 分钟）。“离开时刻”只在内存。
// 照 Muse（settings-re/muse-android.md §7）：验证弹窗标题「解锁 Familiar」、副标题、否定按钮「取消」；API 30 起生物特征或锁屏密码，API 29 只认生物特征。
// 开关打开、关闭都先验证；没录入生物特征时去系统录入页。应用锁模块关着只是不能再打开（canTurnOn）：已经开着的照常锁，在这台手机上解锁后自己关（不能从别的设备远程解除）。
// 设备没有锁屏密码、生物特征不可用时锁屏换专门文案（Blocker），不自动关闭应用锁。
// 何时锁（§3.9）：冷启动必锁；所有 Activity 都停了（旋转除外）记离开，选「立即」当场盖锁屏；回前台超时才锁。
// 验证中离开先记下，验证没成功或回调前没回来就补记（不漏锁）；发起验证的 Activity 被销毁而回调没来时清掉“验证中”。
// 锁屏只盖主窗口；对话框、底部弹层、弹出菜单是独立窗口，锁着时由 SecondaryWindows 藏起来、不收触摸、读屏不进（§3.5）。
package dev.yoli.pam

import android.app.Activity
import android.app.Application
import android.app.KeyguardManager
import android.content.Context
import android.hardware.biometrics.BiometricManager
import android.hardware.biometrics.BiometricPrompt
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.os.SystemClock
import dev.yoli.pam.service.NotifyPrefs
import dev.yoli.pam.ui.Modules
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

object AppLock {
    const val KEY_AFTER = "app_lock_after_ms"
    val AFTER_OPTIONS = listOf(0L, 60_000L, 300_000L, 900_000L)
    const val AFTER_DEFAULT = 900_000L

    /** Unlock：锁屏解锁；Toggle：应用锁页开、关开关。弹窗文案同一套（Muse 只有「解锁Muse」一套） */
    enum class Purpose { Unlock, Toggle }
    enum class Result { Success, Cancelled, Lockout, NoCredential, Failed }
    /** 锁屏说明替换（§3.7）：null = 默认说明 */
    enum class Hint { TooMany, Failed }
    /** 锁屏换专门文案（Muse 0x7f1200e3 / 0x7f1200e5）：NoPin 设备没有锁屏密码；Unavailable 生物特征不可用（API 29 没录入等） */
    enum class Blocker { NoPin, Unavailable }

    private lateinit var app: Application
    private val _locked = MutableStateFlow(false)
    val locked: StateFlow<Boolean> = _locked
    val hint = MutableStateFlow<Hint?>(null)
    /** 锁屏时设备不能验证的原因；每次上锁、回前台、验证失败时重算 */
    val blocker = MutableStateFlow<Blocker?>(null)
    /** 这次上锁后是否已经自动弹过验证；用户取消后不再自动弹，点「解锁」再弹 */
    @Volatile var prompted = false
    @Volatile var authenticating = false
        private set

    private var started = 0
    private var leftAt: Long? = null
    /** 验证进行中所有 Activity 都停了的时刻（输锁屏密码是系统另起的页面，也会触发）；验证结束再决定算不算离开 */
    private var pendingLeftAt: Long? = null
    private var authSeq = 0
    private var authActivity: java.lang.ref.WeakReference<Activity>? = null

    const val MODULE = "app_lock"
    private fun prefs() = app.getSharedPreferences(NotifyPrefs.FILE, Context.MODE_PRIVATE)
    /** 用户在这台手机的应用锁页设的开关 */
    val configured: Boolean get() = prefs().getBoolean(NotifyPrefs.KEY_APP_LOCK, false)
    /** 锁只跟这台手机自己的开关走：别的设备关掉「应用锁」模块不会解开这里的锁 */
    val enabled: Boolean get() = configured
    /** 模块确定关着时不能再打开（模块表还不知道时照常能开）；已经开着的不受影响 */
    fun canTurnOn(modules: Modules): Boolean = !modules.isOff(MODULE)
    /** 设置里显示「应用锁」一行：模块开着，或这台手机的锁开着（要能进去关掉） */
    fun rowShown(configured: Boolean, modules: Modules): Boolean = configured || canTurnOn(modules)
    val afterMs: Long get() = prefs().getLong(KEY_AFTER, AFTER_DEFAULT).takeIf { it in AFTER_OPTIONS } ?: AFTER_DEFAULT

    fun setEnabled(on: Boolean) {
        prefs().edit().putBoolean(NotifyPrefs.KEY_APP_LOCK, on).apply()
        if (!on) unlock()
        applyRecents()
    }
    fun setAfter(ms: Long) { prefs().edit().putLong(KEY_AFTER, ms).apply() }

    fun init(a: Application) {
        app = a
        SecondaryWindows.install()
        if (enabled) lock() // 冷启动：不知道离开了多久，一律先锁
        a.registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityStarted(act: Activity) { if (started++ == 0) cameBack() }
            override fun onActivityStopped(act: Activity) {
                started = (started - 1).coerceAtLeast(0)
                if (started == 0 && !act.isChangingConfigurations) {
                    if (authenticating) pendingLeftAt = pendingLeftAt ?: SystemClock.elapsedRealtime() else left()
                }
            }
            override fun onActivityCreated(act: Activity, b: Bundle?) { recents(act) }
            override fun onActivityResumed(act: Activity) { recents(act) }
            override fun onActivityPaused(act: Activity) {}
            override fun onActivitySaveInstanceState(act: Activity, b: Bundle) {}
            override fun onActivityDestroyed(act: Activity) {
                // 发起验证的 Activity 真被销毁（不是旋转）而回调没来：清掉“验证中”，否则以后永远不记离开
                if (authenticating && !act.isChangingConfigurations && authActivity?.get() === act) endAuth(authSeq, false)
            }
        })
    }

    private var resumedRef: java.lang.ref.WeakReference<Activity>? = null
    private fun recents(act: Activity) {
        resumedRef = java.lang.ref.WeakReference(act)
        // §3.12：Android 13 起最近任务里只显示空白卡片
        if (Build.VERSION.SDK_INT >= 33) act.setRecentsScreenshotEnabled(!enabled)
    }
    private fun applyRecents() { resumedRef?.get()?.let(::recents) }

    private fun left(at: Long = SystemClock.elapsedRealtime()) {
        val lockNow = LockRules.leave(enabled, _locked.value, afterMs) ?: return
        leftAt = at
        if (lockNow) lock() // 回来第一帧就是锁屏
    }

    /** 验证结束：成功就当没离开过（输锁屏密码的系统页不算离开）；没成功就把验证中那次离开补记上，人已回来就当场按时长判断 */
    private fun endAuth(seq: Int, success: Boolean) {
        if (seq != authSeq || !authenticating) return
        authenticating = false
        authActivity = null
        val p = pendingLeftAt
        pendingLeftAt = null
        if (success) return
        if (started == 0) left(p ?: SystemClock.elapsedRealtime())
        else if (p != null) { left(p); cameBack() }
    }

    private fun cameBack() {
        if (!enabled) { leftAt = null; return }
        if (authenticating) return // 输完锁屏密码回来，等验证结果再算
        if (_locked.value) blocker.value = blockerNow(app) // 锁着回来：去系统设置补了锁屏密码或录入后，锁屏文案跟着变
        val t = leftAt ?: return
        leftAt = null
        if (LockRules.comeBack(t, SystemClock.elapsedRealtime(), afterMs)) lock()
    }

    private fun lock() {
        if (!_locked.value) { prompted = false; hint.value = null }
        blocker.value = blockerNow(app)
        _locked.value = true
        SecondaryWindows.apply(true)
    }
    private fun unlock() { _locked.value = false; hint.value = null; leftAt = null; SecondaryWindows.apply(false) }

    /** 照 Muse AppLockBiometricSettings：API 30 起 BIOMETRIC_WEAK | DEVICE_CREDENTIAL，API 29 只有 BIOMETRIC_WEAK */
    private const val AUTHENTICATORS = BiometricManager.Authenticators.BIOMETRIC_WEAK or BiometricManager.Authenticators.DEVICE_CREDENTIAL

    fun deviceSecure(ctx: Context): Boolean = ctx.getSystemService(KeyguardManager::class.java)?.isDeviceSecure == true

    /** 生物特征是否已录入可用（打开开关前判断要不要去录入，照 Muse launchBiometricEnrollment） */
    fun biometricState(ctx: Context): Int {
        val bm = ctx.getSystemService(BiometricManager::class.java) ?: return BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE
        return if (Build.VERSION.SDK_INT >= 30) bm.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_WEAK)
        else @Suppress("DEPRECATION") bm.canAuthenticate()
    }

    /** 锁屏上设备能不能验证：没有锁屏密码 → NoPin（只能去设置）；API 29 生物特征不可用 → Unavailable（换说明，解锁退到锁屏密码） */
    fun blockerNow(ctx: Context): Blocker? = when {
        !deviceSecure(ctx) -> Blocker.NoPin
        Build.VERSION.SDK_INT < 30 && biometricState(ctx) != BiometricManager.BIOMETRIC_SUCCESS -> Blocker.Unavailable
        else -> null
    }

    /** 系统录入生物特征页（Muse：BIOMETRIC_ENROLL，旧系统退到 SECURITY_SETTINGS）；都解析不到时打开系统设置 */
    fun openEnroll(ctx: Context) {
        val list = buildList {
            if (Build.VERSION.SDK_INT >= 30) add(android.content.Intent(android.provider.Settings.ACTION_BIOMETRIC_ENROLL)
                .putExtra(android.provider.Settings.EXTRA_BIOMETRIC_AUTHENTICATORS_ALLOWED, BiometricManager.Authenticators.BIOMETRIC_WEAK))
            add(android.content.Intent(android.provider.Settings.ACTION_SECURITY_SETTINGS))
            add(android.content.Intent(android.provider.Settings.ACTION_SETTINGS))
        }
        list.firstOrNull { runCatching { ctx.startActivity(it) }.isSuccess }
    }

    /** 弹系统验证（照 Muse：标题、副标题、否定按钮「取消」）。API 30 起允许锁屏密码，系统不让设否定按钮，取消由系统给。 */
    fun authenticate(act: Activity, purpose: Purpose, done: (Result) -> Unit) {
        if (authenticating) return
        var onNegative: (() -> Unit)? = null
        val b = BiometricPrompt.Builder(act).setTitle(act.getString(R.string.auth_title_unlock)).setSubtitle(act.getString(R.string.auth_subtitle))
        when {
            Build.VERSION.SDK_INT >= 30 -> b.setAllowedAuthenticators(AUTHENTICATORS)
            // 点「取消」只回调这个监听，不走 onAuthenticationError：在这里结束验证，否则“验证中”标记一直不清
            biometricState(act) == BiometricManager.BIOMETRIC_SUCCESS -> b.setNegativeButton(act.getString(R.string.cancel), act.mainExecutor) { _, _ -> onNegative?.invoke() }
            // 自定：API 29 生物特征不可用时退到锁屏密码。Muse 这时让用户退出账号重登，一期没有账号，不退就会被锁在外面
            else -> @Suppress("DEPRECATION") b.setDeviceCredentialAllowed(true)
        }
        val prompt = runCatching { b.build() }.getOrElse { done(Result.Failed); return }
        authenticating = true
        val seq = ++authSeq
        authActivity = java.lang.ref.WeakReference(act)
        var done1 = false
        val finish = { r0: Result ->
            val r = r0
            if (!done1) {
                done1 = true
                if (seq == authSeq && r == Result.Success && purpose == Purpose.Unlock) unlock()
                endAuth(seq, r == Result.Success)
                if (purpose == Purpose.Unlock && r != Result.Success) {
                    blocker.value = blockerNow(act)
                    hint.value = when (r) { Result.Lockout -> Hint.TooMany; Result.Failed -> Hint.Failed; else -> hint.value }
                }
                done(r)
            }
        }
        onNegative = { finish(Result.Cancelled) }
        runCatching {
            prompt.authenticate(CancellationSignal(), act.mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) = finish(Result.Success)
                override fun onAuthenticationError(code: Int, msg: CharSequence) = finish(when (code) {
                    BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED, BiometricPrompt.BIOMETRIC_ERROR_CANCELED,
                    BiometricPrompt.BIOMETRIC_ERROR_TIMEOUT -> Result.Cancelled
                    BiometricPrompt.BIOMETRIC_ERROR_LOCKOUT, BiometricPrompt.BIOMETRIC_ERROR_LOCKOUT_PERMANENT -> Result.Lockout
                    BiometricPrompt.BIOMETRIC_ERROR_NO_DEVICE_CREDENTIAL, BiometricPrompt.BIOMETRIC_ERROR_NO_BIOMETRICS -> Result.NoCredential
                    else -> Result.Failed
                })
                // 单次不匹配由系统弹窗自己提示
            })
        }.onFailure { finish(Result.Failed) }
    }

    /** 统一入口（给快速对话浮层等）：锁着就先验证，过了再执行；没锁直接执行。取消、失败、设备不能验证时调 onCancel（去主 App 的锁屏处理）。 */
    fun requireUnlock(act: Activity, onCancel: () -> Unit = {}, block: () -> Unit) {
        if (!_locked.value) { block(); return }
        if (blockerNow(act) != null) { onCancel(); return }
        prompted = true
        authenticate(act, Purpose.Unlock) { r -> if (r == Result.Success) block() else onCancel() }
    }
}

/** 何时锁的纯规则（app-lock §3.9，单测 AppLockModuleTest）：离开时记时刻、「立即」当场锁；回来时离开满所选时长才锁 */
object LockRules {
    /** 没开或已锁：不记离开（null）；否则返回是否当场锁 */
    fun leave(enabled: Boolean, locked: Boolean, afterMs: Long): Boolean? = if (!enabled || locked) null else afterMs == 0L
    fun comeBack(leftAt: Long, now: Long, afterMs: Long): Boolean = now - leftAt >= afterMs
}
