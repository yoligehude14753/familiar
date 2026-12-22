package dev.yoli.pam.hands.shell

/**
 * 配对按手机当前状态自动选路（纯逻辑，界面和 [PairingFlow] 只执行）。决策只依赖 [PhoneSnapshot] 一份快照（[next]）：
 * 能直接办的直接办（持有 WRITE_SECURE_SETTINGS 时开发者选项 / 无线调试 / 无障碍都由 Familiar 自己写）→ 不能办的才引导，引导只指到真正缺的那一项 →
 * 在等的状态（Wi‑Fi 正在重连）等 → 都齐了才是配对：无障碍开着最省事，其次引导开无障碍，实在不行才让用户填 6 位码；端口永远不问用户。
 */
object PairPlan {
    enum class Mode { Auto, EnableA11y, Unlock, CodeOnly }

    data class Input(
        val a11yOn: Boolean,
        val restricted: Boolean,
        val skipA11y: Boolean,
        /** 这次配对里已经把用户送去开无障碍 / 解锁几回了 */
        val rounds: Int,
        /** 自动流程已经跑了多久（没在跑为 0） */
        val autoMs: Long = 0,
    )

    const val STUCK_ROUNDS = 4
    const val AUTO_GIVE_UP_MS = 40_000L

    /** 能直接办的事（Familiar 自己写系统设置，不跳页） */
    enum class Action { EnableDeveloperOptions, TurnOnWirelessDebugging, EnableAccessibility }

    /** 引导去哪一页。[WifiPanel] 是系统的 Wi‑Fi 开关浮层（只在总开关关着时用，不必进整个设置页）；[WifiList] 是 Wi‑Fi 列表（开着但没连上） */
    enum class Page { AboutPhone, WifiPanel, WifiList, WirelessDebugging }

    /** 为什么走到这一步（界面据此写一句话，日志里也记） */
    enum class Why {
        DeveloperOff, DeveloperWriteRefused,
        WifiRadioOff, WifiNotConnected, WifiReconnecting,
        WirelessOff, WirelessNoPermission, WirelessNotAllowedHere,
    }

    sealed interface Next {
        /** 已经能用 shell 了，不用配对 */
        data object Done : Next
        /** 直接办，办完重新读快照再决定 */
        data class Do(val action: Action) : Next
        /** 办不了，引导到这一页（只指真正缺的那项） */
        data class Guide(val page: Page, val why: Why) : Next
        /** 等一等状态自己变（不跳页） */
        data class Wait(val why: Why) : Next
        /** 前提都齐了：进入配对，按 [Mode] 取码 */
        data class Pair(val mode: Mode) : Next
    }

    /** 这次配对里已经发生的事（不是手机状态，是流程的记忆） */
    data class Progress(
        val skipA11y: Boolean = false,
        val rounds: Int = 0,
        val autoMs: Long = 0,
        /** Wi‑Fi 没连上已经等了多久 */
        val wifiWaitMs: Long = 0,
        /** 写了无线调试被系统拨回 / 拒绝（这个网络还没被允许，或系统不让写）：别再写，改引导 */
        val wirelessWriteFailed: Boolean = false,
        val developerWriteFailed: Boolean = false,
        val a11yWriteFailed: Boolean = false,
    )

    /** Wi‑Fi 刚断 / 正在重连时先等这么久，再让用户去 Wi‑Fi 页（MIUI 休眠唤醒后几秒内会自己连回） */
    const val WIFI_RECONNECT_WAIT_MS = 8_000L

    /** Pairing may guide the user to Android settings, but may not change their switches. */
    fun userManagedNext(snapshot: PhoneSnapshot, progress: Progress): Next =
        next(snapshot.copy(canWriteSecure = snapshot.canWriteSecure.copy(value = false)), progress)

    /**
     * 下一步该做什么。顺序：开发者选项（不需要 Wi‑Fi）→ Wi‑Fi（没连上系统会把刚写的无线调试拨回去，所以先于它）→ 无线调试 → 无障碍/取码。
     * 读不到的项（[Trust.Unknown]）一律不拦路，更不据此跳页。
     */
    fun next(s: PhoneSnapshot, p: Progress = Progress()): Next {
        if (s.shellRunning) return Next.Done
        val canWrite = s.canWriteSecure.value
        if (s.developerOptions.known && !s.developerOptions.value) {
            return if (canWrite && !p.developerWriteFailed) Next.Do(Action.EnableDeveloperOptions)
            else Next.Guide(Page.AboutPhone, if (p.developerWriteFailed) Why.DeveloperWriteRefused else Why.DeveloperOff)
        }
        if (s.wifi.known) when (s.wifi.value) {
            WifiLink.RadioOff -> return Next.Guide(Page.WifiPanel, Why.WifiRadioOff)
            WifiLink.NotConnected -> return if (p.wifiWaitMs < WIFI_RECONNECT_WAIT_MS) Next.Wait(Why.WifiReconnecting) else Next.Guide(Page.WifiList, Why.WifiNotConnected)
            WifiLink.Connected -> Unit
        }
        if (s.wirelessDebugging.known && !s.wirelessDebugging.value) {
            return when {
                canWrite && !p.wirelessWriteFailed -> Next.Do(Action.TurnOnWirelessDebugging)
                canWrite -> Next.Guide(Page.WirelessDebugging, Why.WirelessNotAllowedHere)
                else -> Next.Guide(Page.WirelessDebugging, Why.WirelessNoPermission)
            }
        }
        if (s.a11yOn.known && !s.a11yOn.value && canWrite && !p.a11yWriteFailed && !p.skipA11y && p.rounds < STUCK_ROUNDS) return Next.Do(Action.EnableAccessibility)
        return Next.Pair(modeOf(s, p))
    }

    /** 只看取码这一步（不管前提）：界面在前提没齐时也要知道取码走哪条 */
    fun modeOf(s: PhoneSnapshot, p: Progress): Mode =
        mode(Input(s.a11yOn.known && s.a11yOn.value, s.restrictedLocked.known && s.restrictedLocked.value, p.skipA11y, p.rounds, p.autoMs))

    fun mode(i: Input): Mode = when {
        i.a11yOn -> if (i.autoMs > AUTO_GIVE_UP_MS) Mode.CodeOnly else Mode.Auto
        i.skipA11y || i.rounds >= STUCK_ROUNDS -> Mode.CodeOnly
        i.restricted -> Mode.Unlock
        else -> Mode.EnableA11y
    }

    enum class UnlockPage { Accessibility, AppInfo }

    /** 「允许受限制的设置」要先在无障碍里点一下 Familiar 才会出现在应用信息右上角：第一回去无障碍，之后去应用信息 */
    fun unlockPage(rounds: Int): UnlockPage = if (rounds == 0) UnlockPage.Accessibility else UnlockPage.AppInfo

    enum class NotFound { NoWifi, DeveloperOff, WirelessOff, WindowClosed }

    /** 三条找端口的路都没找到时，最可能的原因（告诉用户，不让他填端口） */
    fun notFound(developerOptions: Boolean, wifi: Boolean, wirelessDebugging: Boolean): NotFound = when {
        !wifi -> NotFound.NoWifi
        !developerOptions -> NotFound.DeveloperOff
        !wirelessDebugging -> NotFound.WirelessOff
        else -> NotFound.WindowClosed
    }

    /** 同上，直接从快照取 */
    fun notFound(s: PhoneSnapshot): NotFound = notFound(
        !s.developerOptions.known || s.developerOptions.value,
        !s.wifi.known || s.wifi.value == WifiLink.Connected,
        !s.wirelessDebugging.known || s.wirelessDebugging.value,
    )
}
