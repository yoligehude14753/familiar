// 应用锁界面（specs/app-lock.md，照 Muse settings-re/muse-android.md §7）：锁屏层 AppLockGate（盖在告知页、引导页、主界面上，不卸载下面的界面）、
// 设置子页 AppLockPage（要求使用生物特征 + 锁定时间）。验证与计时在 dev.yoli.pam.AppLock。
package dev.yoli.pam.ui

import android.app.Activity
import androidx.activity.BackEventCompat
import androidx.activity.OnBackPressedCallback
import androidx.activity.OnBackPressedDispatcher
import androidx.activity.OnBackPressedDispatcherOwner
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.draw.clip
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.res.painterResource
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.AppLock
import dev.yoli.pam.R
import dev.yoli.pam.tr

/** 外包一层：锁着时整屏不透明盖住，下面的界面照常运行；锁着时下层不可被读屏聚焦（§3.5）。
 *  返回键：下层界面拿到的是一个子 dispatcher，Gate 只在系统 dispatcher 上注册一个回调。锁着时退到后台，
 *  没锁时把返回（含预测式返回的进度）转给子 dispatcher。这样锁着时后打开的覆盖页注册的返回也排在 Gate 下面。 */
@Composable
fun AppLockGate(content: @Composable () -> Unit) {
    val ctx = LocalContext.current
    val act = ctx as? Activity
    val locked by AppLock.locked.collectAsStateWithLifecycle()
    val blocker by AppLock.blocker.collectAsStateWithLifecycle()
    // 出现时（并且 Activity 在前台、设备能验证）自动弹一次验证；取消后停在锁屏，点「解锁」再弹
    var resumed by remember { mutableStateOf(false) }
    LifecycleResumeEffect(Unit) { resumed = true; onPauseOrDispose { resumed = false } }
    LaunchedEffect(locked, resumed, blocker) {
        if (locked && resumed && blocker != AppLock.Blocker.NoPin && !AppLock.prompted && !AppLock.authenticating && act != null) {
            AppLock.prompted = true
            AppLock.authenticate(act, AppLock.Purpose.Unlock) {}
        }
    }
    val parent = LocalOnBackPressedDispatcherOwner.current?.onBackPressedDispatcher
    val lifecycleOwner = LocalLifecycleOwner.current
    val gate = remember { arrayOfNulls<OnBackPressedCallback>(1) }
    val child = remember {
        OnBackPressedDispatcher(null) { has -> gate[0]?.isEnabled = AppLock.locked.value || has }
    }
    val owner = remember(lifecycleOwner) {
        object : OnBackPressedDispatcherOwner {
            override val onBackPressedDispatcher = child
            override val lifecycle = lifecycleOwner.lifecycle
        }
    }
    DisposableEffect(parent) {
        var forwarding = false
        val cb = object : OnBackPressedCallback(false) {
            override fun handleOnBackStarted(backEvent: BackEventCompat) {
                forwarding = !AppLock.locked.value
                if (forwarding) child.dispatchOnBackStarted(backEvent)
            }
            override fun handleOnBackProgressed(backEvent: BackEventCompat) { if (forwarding) child.dispatchOnBackProgressed(backEvent) }
            override fun handleOnBackCancelled() { if (forwarding) child.dispatchOnBackCancelled(); forwarding = false }
            override fun handleOnBackPressed() {
                val fwd = forwarding; forwarding = false
                if (AppLock.locked.value) { if (fwd) child.dispatchOnBackCancelled(); act?.moveTaskToBack(true) } else child.onBackPressed()
            }
        }
        gate[0] = cb
        cb.isEnabled = AppLock.locked.value || child.hasEnabledCallbacks()
        parent?.addCallback(lifecycleOwner, cb)
        onDispose { cb.remove(); gate[0] = null }
    }
    LaunchedEffect(locked) { gate[0]?.isEnabled = locked || child.hasEnabledCallbacks() }
    Box(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxSize().then(if (locked) Modifier.clearAndSetSemantics { } else Modifier)) {
            CompositionLocalProvider(LocalOnBackPressedDispatcherOwner provides owner) { content() }
        }
        AnimatedVisibility(locked, enter = EnterTransition.None, exit = fadeOut(motion(200))) {
            LockScreen(blocker,
                onUnlock = { act?.let { AppLock.prompted = true; AppLock.authenticate(it, AppLock.Purpose.Unlock) {} } },
                onSettings = { AppLock.openEnroll(ctx) })
        }
    }
}

/** 照 Muse AppBiometricLockScreen：Logo、「应用已锁定」、说明、「解锁」。Muse 的「退出」是退出账号，一期没有账号，不做。
 *  设备没有锁屏密码时说明换成 0x7f1200e3 对应文案，按钮换成「打开设置」；生物特征不可用时换说明，解锁退到锁屏密码。
 *  版式：居中限宽内容栏，栏内居左（和 macOS 一致）。 */
@Composable
private fun LockScreen(blocker: AppLock.Blocker?, onUnlock: () -> Unit, onSettings: () -> Unit) {
    val hint by AppLock.hint.collectAsStateWithLifecycle()
    val title = tr(R.string.locked_title)
    Box(
        Modifier.fillMaxSize().background(Muse.bg)
            .clickable(remember { MutableInteractionSource() }, indication = null) {} // 吃掉触摸，不漏到下层
            .semantics { paneTitle = title }
            .systemBarsPadding().padding(horizontal = 24.dp),
        contentAlignment = Alignment.TopCenter,
    ) {
        Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(top = 64.dp, bottom = 24.dp)) {
            FamiliarLogo(64)
            Spacer(Modifier.size(24.dp))
            Text(title, style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
            Text(
                when {
                    blocker == AppLock.Blocker.NoPin -> tr(R.string.lock_no_pin)
                    hint == AppLock.Hint.TooMany -> tr(R.string.too_many_attempts)
                    hint == AppLock.Hint.Failed -> tr(R.string.auth_failed)
                    blocker == AppLock.Blocker.Unavailable -> tr(R.string.lock_unavailable)
                    else -> tr(R.string.lock_hint)
                },
                style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 8.dp),
            )
            Spacer(Modifier.size(24.dp))
            if (blocker == AppLock.Blocker.NoPin) Pill(tr(R.string.app_lock_open_settings), onSettings, kind = PillKind.Primary)
            else Pill(tr(R.string.unlock), onUnlock, kind = PillKind.Primary)
        }
    }
}

@Composable
private fun FamiliarLogo(sizeDp: Int) {
    Image(painterResource(R.drawable.mili_icon), null, Modifier.size(sizeDp.dp).clip(CircleShape))
}

/** 设置 > 应用锁（§3.3、§3.4，照 Muse BiometricsSettingsScreen）：开关「要求使用生物特征」+ 说明；开着时出现「锁定」和四档。
 *  打开：没录入生物特征就去系统录入页，开关不动；否则先验证，过了才保存。关闭也先验证。 */
@Composable
fun AppLockPage() {
    val ctx = LocalContext.current
    val act = ctx as? Activity
    var on by remember { mutableStateOf(AppLock.configured) }
    var after by remember { mutableLongStateOf(AppLock.afterMs) }
    LifecycleResumeEffect(Unit) { on = AppLock.configured; onPauseOrDispose { } }
    // 「应用锁」模块关着：不能再打开；已经开着的照常能关（在这台手机上验证后关）
    val canOn = AppLock.canTurnOn(LocalModules.current)
    fun toggle(want: Boolean) {
        if (act == null || AppLock.authenticating) return
        if (want && !canOn) return
        if (want && AppLock.biometricState(ctx) != android.hardware.biometrics.BiometricManager.BIOMETRIC_SUCCESS) { AppLock.openEnroll(ctx); return }
        AppLock.authenticate(act, AppLock.Purpose.Toggle) { r ->
            // 关闭时设备已经没有任何可验证的凭据（锁屏密码删了）：没法验证，直接关，否则开关永远关不掉（自定）
            if (r == AppLock.Result.Success || (!want && r == AppLock.Result.NoCredential)) { AppLock.setEnabled(want); on = want }
        }
    }
    val label = tr(R.string.require_biometrics)
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 56.dp).toggleable(value = on, enabled = on || canOn, role = Role.Switch, onValueChange = ::toggle).padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(label, style = MuseType.body, modifier = Modifier.weight(1f))
            Switch(on, onCheckedChange = null, enabled = on || canOn,
                colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
        }
    }
    Text(tr(R.string.require_biometrics_desc), style = MuseType.caption, modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 8.dp))
    if (!canOn) Text(tr(if (on) R.string.app_lock_module_off_on else R.string.app_lock_module_off), style = MuseType.caption, color = Muse.textSecondary,
        modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 8.dp))
    if (on) {
        Text(tr(R.string.lock_section), style = MuseType.section, modifier = Modifier.padding(top = 24.dp, bottom = 8.dp).semantics { heading() })
        MuseCard(padding = PaddingValues(0.dp)) {
            val opts = listOf(R.string.auto_lock_now, R.string.auto_lock_1m, R.string.auto_lock_5m, R.string.auto_lock_15m)
            AppLock.AFTER_OPTIONS.forEachIndexed { i, ms ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 56.dp)
                        .selectable(after == ms, role = Role.RadioButton) { AppLock.setAfter(ms); after = ms }
                        .padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(tr(opts[i]), style = MuseType.body, modifier = Modifier.weight(1f))
                    if (after == ms) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.accent)
                }
            }
        }
    }
}
