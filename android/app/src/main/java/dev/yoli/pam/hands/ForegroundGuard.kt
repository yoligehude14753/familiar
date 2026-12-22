// 手机操作的「前台核对」：任一步会碰屏的动作（点、输入、滑、滚、回车、清空、返回、回桌面）做之前，被操作的那块屏上的前台包必须是这件任务要操作的 App。
// 不符就不做：目标 App 被顶掉时先把它拉回前台一次（次数有上限，拉回后原动作也不做，让引擎按新的一屏重新决定），拉不回来或次数用完就停下交回（ActResult.handoff）。
// 背景（11-19 真机）：mika 以 failed 结束就换 S1，S1 把「当前前台」当操作对象，携程被用户在用的「小宇宙」顶掉后去点了小宇宙里的「订阅」。
// 根因是「谁是操作对象」没有一个出处：两个引擎各读各的屏、换引擎时只交接文字。现在统一成这一处，两个引擎的 port 都套 [GuardedMikaPort] / [GuardedVisionPort]，
// 换引擎、重试、恢复、协助后切回都走同一个 port 的 act，绕不过去。
//
// 目标包的来源（[ForegroundGuard.forTask]）：任务的 app_hint（App 名或包名，手机按桌面名解析）+ Core 随任务发来的 target_packages（App 使用知识里这个 App 的包名）。
// 有声明目标（或点名了 App 但手机上解析不出）= 严格：只认声明的包，open_app 到别的 App 之后再碰屏也不放行。
// 没有任何声明（Core 没点名 App）= 跟随：只认这件任务自己 open_app / open_link 打开并确实到了前台的包，开之前不碰屏。
// 允许的系统界面（[Config.systemAllow]：权限框、小米关联启动确认、安装确认）在名单里就不算「不是目标」，名单可由 Core 随任务下发的 foreground_guard 配置覆盖；
// 这些界面上能不能点仍由 PhoneGuard 决定（一律交给用户，不替点）。
// 副屏（display id）：前台来自 port.foreground()，MikaScreen 里就是这件任务那块屏上的窗口，不会拿主屏的前台来判。
// 纯 Kotlin，测试：hands/ForegroundGuardTest.kt
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.vision.VisionPort
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

class ForegroundGuard(
    /** 声明的目标包（app_hint 解析出的 + Core 的 target_packages），去掉 [Config.never] */
    declared: Collection<String>,
    /** 任务点名了 App（app_hint 非空）：即使手机上解析不出包名也按严格算——不知道目标就一律不碰屏 */
    private val named: Boolean,
    val config: Config = Config(),
) {
    /**
     * [systemAllow]：不算「不是目标」的系统界面包名；[maxPulls]：一次交回之前最多把目标拉回前台几次（用户答复回来后重新计）；
     * [never]：无论如何不算目标的包（Familiar 自己）。
     */
    data class Config(
        val systemAllow: Set<String> = DEFAULT_SYSTEM_ALLOW,
        val maxPulls: Int = DEFAULT_MAX_PULLS,
        val never: Set<String> = emptySet(),
    ) {
        companion object {
            /** Core 随任务下发的 foreground_guard：{"system_allow":[包名…],"max_pulls":n}；缺的用默认，值不像话也用默认 */
            fun parse(o: JsonObject?, never: Set<String> = emptySet()): Config {
                val allow = (o?.get("system_allow") as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf(String::isNotEmpty) }?.toSet()
                val pulls = (o?.get("max_pulls") as? JsonPrimitive)?.longOrNull?.takeIf { it in 0..5 }?.toInt()
                return Config(allow ?: DEFAULT_SYSTEM_ALLOW, pulls ?: DEFAULT_MAX_PULLS, never)
            }
        }
    }

    sealed class Verdict {
        data object Ok : Verdict()
        /** 前台不是目标：先把 [pkg] 拉回前台（调用方做完要 [pulled]），原动作不做 */
        data class Pull(val pkg: String) : Verdict()
        /** 前台不是目标且拉不了：不做，交回；[reason] 里 {fg} {target} 是包名占位，由调用方换成用户看得懂的名字 */
        data class Stop(val reason: String) : Verdict()
    }

    private val declared: Set<String> = declared.filter { it.isNotBlank() && it !in config.never }.toCollection(LinkedHashSet())
    private val opened = LinkedHashSet<String>()
    private var pulls = 0

    /** 声明了目标（或点名了 App）：只认声明的包 */
    val strict: Boolean get() = declared.isNotEmpty() || named

    /** 现在认哪些包算「这件任务要操作的」 */
    val targets: Set<String> get() = synchronized(this) { if (strict) declared else opened.toSet() }

    /** 要拉回前台的那一个：声明的第一个；跟随模式取最近打开的 */
    private fun pullTarget(): String? = if (strict) declared.firstOrNull() else opened.lastOrNull()

    /** 这个动作要不要先核对前台：碰屏的都要；open_app / open_link（启动目标）、等待、收尾类（done / ask / hand）不碰屏。 */
    fun operates(a: MikaAction): Boolean = when (a) {
        is MikaAction.Tap, is MikaAction.Type, is MikaAction.Clear, MikaAction.Enter, is MikaAction.Scroll, is MikaAction.Swipe, MikaAction.Back, MikaAction.Home -> true
        else -> false
    }

    @Synchronized fun check(a: MikaAction, foreground: String?): Verdict {
        if (!operates(a)) return Verdict.Ok
        if (foreground != null && foreground in config.systemAllow) return Verdict.Ok
        val ok = if (strict) declared else opened
        if (foreground != null && foreground in ok) return Verdict.Ok
        val target = pullTarget()
        if (target != null && pulls < config.maxPulls) return Verdict.Pull(target)
        return handBack(foreground)
    }

    /** 停下交回：他答复回来后重新给拉回的机会，不把次数耗在同一次交回上 */
    @Synchronized fun handBack(foreground: String?): Verdict.Stop {
        pulls = 0
        return Verdict.Stop(stopReason(foreground, pullTarget()))
    }

    @Synchronized fun pulled() { pulls++ }

    /** 这件任务自己打开了 [pkg]（open_app / open_link 成功、并确实在前台）：跟随模式从此认它；严格模式不变 */
    @Synchronized fun opened(pkg: String?) {
        if (pkg.isNullOrBlank() || pkg in config.never || pkg in config.systemAllow) return
        opened += pkg
    }

    private fun stopReason(foreground: String?, target: String?): String {
        val fg = foreground?.let { "「{fg}」" } ?: "别的界面（读不到是哪个 App）"
        return if (target != null) "手机现在停在$fg，不是这件任务要操作的「{target}」。为了不误操作你正在用的 App，Familiar 没有点任何东西。" +
            "你用完后告诉我，我会把{target}拉回前台接着做。"
        else "手机现在停在$fg，而这件任务还没有打开过要操作的 App（也没有指定是哪个）。Familiar 没有点任何东西；告诉我要在哪个 App 里做，我再接着做。"
    }

    companion object {
        /** 系统权限 / 安全确认框所在的包（与 PhoneGuard.SYSTEM_DIALOGS、VisionSafety.SYSTEM_DIALOGS 同一份） */
        val DEFAULT_SYSTEM_ALLOW: Set<String> = PhoneGuard.SYSTEM_DIALOGS
        const val DEFAULT_MAX_PULLS = 1

        /** 一件任务一个：[hint] app_hint 原文；[hintPackage] 手机把它解析出的包名（解析不出为 null）；[coreTargets] Core 发来的 target_packages */
        fun forTask(hint: String?, hintPackage: String?, coreTargets: Collection<String>, config: Config = Config()): ForegroundGuard =
            ForegroundGuard(listOfNotNull(hintPackage) + coreTargets, named = !hint.isNullOrBlank(), config = config)
    }
}

/**
 * 在 [act] 前核对前台；[foreground] 取被操作那块屏的前台，[name] 包名 → 用户看得懂的名字，[note] 记一句原因（进任务进展 / trace）。
 * 两个引擎的 port 共用这一处。
 */
internal suspend fun guardedAct(
    guard: ForegroundGuard, a: MikaAction, foreground: suspend () -> String?, name: (String) -> String,
    note: suspend (String) -> Unit, act: suspend (MikaAction) -> ActResult,
): ActResult {
    fun shown(text: String, fg: String?, target: String?) = text.replace("{fg}", fg?.let(name) ?: "未知").replace("{target}", target?.let(name) ?: "目标 App")
    suspend fun stop(fg: String?, v: ForegroundGuard.Verdict.Stop): ActResult {
        val q = shown(v.reason, fg, guard.targets.firstOrNull())
        note("前台核对：$q")
        return ActResult(true, true, handoff = q)
    }
    val fg = foreground()
    when (val v = guard.check(a, fg)) {
        ForegroundGuard.Verdict.Ok -> {}
        is ForegroundGuard.Verdict.Stop -> return stop(fg, v)
        is ForegroundGuard.Verdict.Pull -> {
            guard.pulled()
            note("前台核对：现在是「${fg?.let(name) ?: "别的界面"}」，不是要操作的「${name(v.pkg)}」，没有点；把它拉回前台一次")
            val r = act(MikaAction.OpenApp(v.pkg))
            if (r.handoff != null) return r // 拉回时又弹出系统确认：照它交给用户
            val after = if (r.ok) foreground() else null
            if (after != null && guard.check(a, after) == ForegroundGuard.Verdict.Ok) {
                return ActResult(true, true, "刚才前台不是「${name(v.pkg)}」，原来那一步没有做；已把它拉回前台，请按现在这一屏重新决定下一步")
            }
            return stop(after, guard.handBack(after))
        }
    }
    val r = act(a)
    if (r.ok && (a is MikaAction.OpenApp || a is MikaAction.OpenLink)) {
        // 跟随模式只认「点名要开的那个 App 确实到了前台」：开不起来、前台还是用户在用的别的 App 时，不能把它记成目标
        val fg = foreground()
        val want = when (a) { is MikaAction.OpenApp -> a.app; is MikaAction.OpenLink -> a.pkg; else -> null }
        if (fg != null && want != null && (fg == want || name(fg).let { it.equals(want, true) || it.contains(want, true) || (want.length >= 2 && want.contains(it, true)) })) guard.opened(fg)
    }
    return r
}

/** 节点树引擎的 port 外面套一层前台核对 */
internal class GuardedMikaPort(
    private val inner: MikaPort, private val guard: ForegroundGuard, private val note: suspend (String) -> Unit = {},
) : MikaPort by inner {
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult =
        guardedAct(guard, a, { inner.foreground() }, { inner.appLabel(it) ?: it }, note) { inner.act(it, s) }
}

/** 截图引擎的 port 外面套同一层前台核对 */
internal class GuardedVisionPort(
    private val inner: VisionPort, private val guard: ForegroundGuard, private val note: suspend (String) -> Unit = {},
) : VisionPort by inner {
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult =
        guardedAct(guard, a, { inner.foreground() }, { inner.appLabel(it) ?: it }, note) { inner.act(it, s) }
}
