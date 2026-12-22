// 出处：Mika core/src/main/kotlin/com/wangzan101/mika/core/shell/HelperRestore.kt、RecoveryPolicy.kt、AccessibilityRepair.kt
// （Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/shell-grant-all.md）。
// Familiar 被系统清理 / 强行停止后自己回来的三件事，这里只放规则（数字照 Mika），执行在 HelperProcess（助手进程）、ShellChannel、A11yGrant：
// 1. 助手还在、Familiar 进程没了：等 8 秒 Familiar 没自己回来，助手先把无障碍服务写回系统列表，再拿 Familiar 的 provider 把进程拉起来；10 分钟里最多 3 次。
// 2. 助手不在（重启、拔 USB、adbd 重启）：Familiar 按 0、2、4、8、16 秒退避重连 5 次。
// 3. 无障碍服务在系统列表里却没绑定（进程被杀后系统当它崩溃了）：等 3 秒还没连上就从列表里去掉再加回，最多 2 次。
// 4.（Familiar 自己加的，Mika 没有）小米 / HyperOS 把后台的 Familiar 整个进程冻住：见 FreezeGuard。
// 删掉的：Mika 的 RestoreWish.of 只在「胶囊一直显示或有任务在跑」时才拉起来——Familiar 是常驻采集和通知，一直要；HelperRestoreReport（给设置页显示上次拉起时间）没搬。
// 测试：android/app/src/test/java/dev/yoli/pam/hands/shell/HelperRestoreTest.kt
package dev.yoli.pam.hands.shell

import dev.yoli.pam.accessibility.A11yGrant

/** Familiar 交给助手的心愿（经 IPamShell.setRestoreWish）：助手读不到 Familiar 的设置，只认最后交来的这一份 */
object RestoreWish {
    const val REVIVE = 1
    const val ACCESSIBILITY = 2

    /** 无障碍只在用户没亲手关过、此刻系统列表里确实有 Familiar 时才让助手写回：用户趁 Familiar 活着在系统设置里关掉的，不替他打开 */
    fun flags(accessibilityDeclined: Boolean, accessibilityListed: Boolean): Int =
        REVIVE or (if (!accessibilityDeclined && accessibilityListed) ACCESSIBILITY else 0)
}

/** 助手一侧：Familiar 进程没了、过了 [GRACE_MS] 还没回来时要不要拉。[windowMs] 里最多 [maxAttempts] 次，拉起来又马上死就停手 */
class HelperRestorePolicy(private val maxAttempts: Int = MAX_ATTEMPTS, private val windowMs: Long = WINDOW_MS) {
    enum class Decision { Restore, NotWanted, AppBack, BackedOff }

    private val attempts = ArrayDeque<Long>()

    @Synchronized
    fun decide(wish: Int, appBack: Boolean, now: Long): Decision {
        if (appBack) return Decision.AppBack
        if (wish and RestoreWish.REVIVE == 0) return Decision.NotWanted
        // 时钟倒退时也清掉：看不清就不算
        while (attempts.isNotEmpty() && (now - attempts.first() >= windowMs || now < attempts.first())) attempts.removeFirst()
        if (attempts.size >= maxAttempts) return Decision.BackedOff
        attempts.addLast(now)
        return Decision.Restore
    }

    companion object {
        const val GRACE_MS = 8_000L
        const val MAX_ATTEMPTS = 3
        const val WINDOW_MS = 10 * 60_000L
    }
}

object ShellRecovery {
    /**
     * 助手不在时的状态：没配对过、但助手曾由电脑（usb-start.sh）起来过，就说「助手停了，要电脑重新拉起」，而不是「还没配对」——
     * 后者会让人去走无线调试配对（真机 11-19：USB 起的助手随 adbd 重启死掉后，页面和 Core 都说没配对）。
     */
    fun lostWithoutPairing(paired: Boolean, usbStarted: Boolean): Boolean = !paired && usbStarted

    const val USB_LOST_DETAIL = "手机助手没在运行（上次是用电脑启动的）：电脑上的守护会自动重新拉起，也可以重新运行启动命令"

    const val MAX_ATTEMPTS = 5
    const val BASE_DELAY_MS = 2_000L
    const val MAX_DELAY_MS = 30_000L

    /** 第一次马上试，之后 2、4、8、16 秒……封顶 30 秒 */
    fun backoffMs(attempt: Int): Long =
        if (attempt <= 0) 0L else (BASE_DELAY_MS shl (attempt - 1).coerceAtMost(20)).coerceAtMost(MAX_DELAY_MS)

    /** 一次没连上后还试不试：要重新配对的不试；无线调试关着时只有 Familiar 自己能把它打开（有修改系统设置的授权，等 Wi-Fi 连上）才接着试；
     *  [offWifi]（[offWifi] 判出来的：没连 Wi-Fi、无线调试关着）不试——系统在没有 Wi-Fi 时不让打开无线调试，再试只是白扫端口，等连上 Wi-Fi 的回调再来 */
    fun worthRetrying(rePair: Boolean, wirelessOff: Boolean, canTurnOnWireless: Boolean, offWifi: Boolean = false): Boolean =
        !rePair && !offWifi && (!wirelessOff || canTurnOnWireless)

    /**
     * 现在起不了助手、也不必去试：手机没连 Wi-Fi，无线调试读到明确关着（[wireless] = false；读不到为 null，不下结论）。
     * 安卓原版在没有 Wi-Fi 时会把无线调试拨回关（Mika WirelessDebuggingAutoOn 的注释、AutoOnSkip.NoWifi），本机 adbd 没有可连的端口，
     * 连接那一步只会白等 mDNS、再把临时端口段扫一遍。无线调试还开着（热点等少见情况）照常去连。
     */
    fun offWifi(wifi: Boolean, wireless: Boolean?): Boolean = !wifi && wireless == false

    /** 断 Wi-Fi 时给人看的一句：为什么后台助手起不来、什么时候自己回来、怎么让它以后断 Wi-Fi 也不停（[usbDebugging]：「USB 调试」开没开） */
    /** 无线调试开关变了（用户关了、系统因换网络 / 重启关了、又被打开）：配对过而助手不在就马上连一次，不等每分钟的那一下；助手在着不用动 */
    fun reconnectOnWirelessChange(running: Boolean, paired: Boolean, probe: Boolean = false): Boolean = (paired || probe) && !running

    /** 没记「配对过」的试连间隔：被拒或没连上后隔这么久才再试（无线调试开关变了就重新算） */
    const val PROBE_GAP_MS = 10 * 60_000L

    /**
     * 「配对过」的记号不是配对本身：配对到一半进程被杀、重装后记号没了、助手是电脑起的，设备那边的授权都还在，记号却是空的，
     * 于是重连、自动打开无线调试、被杀后拉起全都不动。手里有钥匙、连着 Wi-Fi、无线调试明确开着时，试一次真连接，连上了就补记；
     * 被拒（钥匙不是配对时那把）隔 [PROBE_GAP_MS] 才再试，不会每分钟去扫端口；无线调试开关变了就重新算。
     */
    fun probeUnmarked(paired: Boolean, keyStored: Boolean, wifi: Boolean, wireless: Boolean?, lastFailedAt: Long, now: Long): Boolean =
        !paired && keyStored && wifi && wireless == true &&
            (lastFailedAt <= 0L || now < lastFailedAt || now - lastFailedAt >= PROBE_GAP_MS)

    fun offWifiDetail(usbDebugging: Boolean): String =
        if (usbDebugging) "手机没连 Wi-Fi，后台的手机助手现在起不来（要靠无线调试启动）；回到 Wi-Fi 后 Familiar 会自己连回来"
        else "手机没连 Wi-Fi，后台的手机助手停了，起不来（要靠无线调试启动）；回到 Wi-Fi 后 Familiar 会自己连回来。" +
            "想以后断 Wi-Fi 也不停：打开「USB 调试」（不用插线）"

    /** 手机任务只能在前台做时，对用户说的一句（后台助手因断 Wi-Fi 起不来） */
    fun offWifiTaskNote(usbDebugging: Boolean): String =
        "手机没连 Wi-Fi，后台的手机助手起不来，这次直接在手机屏幕前台做；回到 Wi-Fi 后会自动恢复" +
            if (usbDebugging) "" else "，或者打开「USB 调试」（不用插线），以后断 Wi-Fi 助手也不停"

    /** 断 Wi-Fi 的提醒最多隔这么久发一次：天天出门都弹就成了骚扰 */
    const val OFF_WIFI_NOTICE_GAP_MS = 24 * 60 * 60_000L

    /** 要不要发「断 Wi-Fi 手机助手停了」的提醒：助手不在、断 Wi-Fi 起不来、「USB 调试」关着（开着的话已起的助手本不会停，提醒也没用），离上次提醒够久 */
    fun tellOffWifi(offWifi: Boolean, usbDebugging: Boolean, lastToldAt: Long, now: Long): Boolean =
        offWifi && !usbDebugging && (lastToldAt <= 0L || now - lastToldAt >= OFF_WIFI_NOTICE_GAP_MS)

    /** 助手把 Familiar 拉起来之前写回无障碍服务的命令：列表里没有就追加（别的服务一个不动），有就只把总开关打开；[current] 是 `settings get` 的原样输出 */
    fun accessibilityCommands(current: String?, pkg: String): List<String> {
        val enable = "settings put secure accessibility_enabled 1"
        val raw = current?.trim()
        if (dev.yoli.pam.node.PermGuide.a11yOn(raw, pkg)) return listOf(enable)
        return listOf("settings put secure enabled_accessibility_services '${A11yGrant.withService(raw, A11yGrant.component(pkg))}'", enable)
    }
}

/** 无障碍服务「列表里有却没绑定」时的修法（去掉再加回）用的几个数 */
object A11yRepair {
    const val GRACE_MS = 3_000L
    const val MAX_ATTEMPTS = 2
    /** 去掉和加回之间的停顿，逐次拉长（1 秒、2 秒）：两次写入挨得太近，系统可能只看到最后的列表 */
    const val GAP_MS = 1_000L
    const val BACKOFF_MS = 5_000L
    const val CONNECT_TIMEOUT_MS = 8_000L

    /** 要不要修：服务没连着、开过、用户没亲手关、手机解锁过（没解锁时服务本来就绑不上）、有办法写系统设置（自己有授权或助手在） */
    fun eligible(connected: Boolean, everGranted: Boolean, declined: Boolean, unlocked: Boolean, canWrite: Boolean): Boolean =
        !connected && everGranted && !declined && unlocked && canWrite
}

/**
 * 小米 / HyperOS 的后台冻结（Familiar 自己加的，Mika 没有；2026-11-11 真机取证见 status/batch-release/perm-zero-touch.md「D」）。
 * 系统服务 greezer（miui-services.jar 的 GreezeManagerService / AurogonImmobulusMode）在别的 App 启动时把后台 App 的进程整个冻住
 * （/sys/fs/cgroup/uid_<uid>/pid_<pid>/cgroup.freeze = 1，dumpsys greezer 里记「LM FZ」），前台服务挡不住；第三方应用冻住后不会到点解冻，
 * 冻结期间 Familiar 回不了心跳、收不到消息、发不出通知、手机操作一步不动。
 * 两层：
 * 1. 根上不让冻：greezer 冻之前先查一张豁免名单，读自 Settings.System 的 [LIST_KEY]（逗号分隔的包名）——电量管理把「省电策略 = 无限制」的
 *    应用镜像在这里。省电策略本身存在电量管理的库里（要 signature|privileged），shell 改不了；这张名单 shell 能写。ShellGrants 把 Familiar 追加进去。
 * 2. 兜底解冻：电量管理在用户改任何应用的省电策略、或重启时会把名单整张重写；极端省电模式下系统也不认这张名单。助手（shell 身份，自己不会被冻）
 *    每 [POLL_MS] 看一次 Familiar 的进程，冻住了就 `cmd greezer thuid` 解冻、再把名单补回去。Familiar 被冻着时自己什么都做不了，所以看守在助手里。
 */
object FreezeGuard {
    const val LIST_KEY = "MILLET_NO_RESTRICT_APP"
    const val POLL_MS = 2_000L

    /** 名单 [value]（"a, b, c"）里有没有 [pkg]：按逗号拆、去空格后整词比对 */
    fun listed(value: String?, pkg: String): Boolean = value.orEmpty().split(',').any { it.trim() == pkg }

    /** 把 [pkg] 加进名单的那条 shell 命令：读出现值（没设过时 settings 回 null），不在里面才追加，写法同电量管理（", " 分隔），别的应用原样保留 */
    fun listCommand(pkg: String): String =
        "v=\$(settings get system $LIST_KEY); [ \"\$v\" = null ] && v=; " +
            "case \",\$(echo \"\$v\" | tr -d ' '),\" in *,$pkg,*) ;; *) settings put system $LIST_KEY \"\${v:+\$v, }$pkg\" ;; esac"

    /** 解冻 [uid] 的全部进程。第二个参数是 greezer 记的调用方编号，1 是真机上试过能解开「LM FZ」的那个 */
    fun thawCommand(uid: Int): String = "cmd greezer thuid $uid 1"

    /** Familiar 各进程的 cgroup.freeze 内容（读不到为 null）里有没有被冻住的 */
    fun frozen(states: List<String?>): Boolean = states.any { it?.trim() == "1" }

    /** 每隔多少轮查一次「后台受限」：查一次要起一个 cmd 进程，不必每轮都查 */
    const val BG_CHECK_EVERY = 30

    /**
     * 电量管理在 Familiar 没有前台服务的那一瞬间（升级装包、被杀后重启）会把它标成后台受限（appop RUN_ANY_IN_BACKGROUND=ignore），
     * 之后 Familiar 不在前台时系统就把它的前台服务降级。是受限就改回 allow 并输出 fixed；本来就没受限时什么都不改。
     */
    fun unrestrictCommand(pkg: String): String =
        "cmd appops get $pkg RUN_ANY_IN_BACKGROUND | grep -qE 'RUN_ANY_IN_BACKGROUND: (ignore|deny|errored)' " +
            "&& cmd appops set $pkg RUN_ANY_IN_BACKGROUND allow && echo fixed"

    /** 发现冻住后助手依次跑的命令：先解冻（几十毫秒，Familiar 马上能回心跳），再把名单补回去（下一次别的 App 启动时不再被冻） */
    fun rescue(pkg: String, uid: Int): List<String> = listOf(thawCommand(uid), listCommand(pkg))
}
