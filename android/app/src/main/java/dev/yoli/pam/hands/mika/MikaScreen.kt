// 节点树引擎的读屏与动作（MikaPort 的 Android 实现）。两条路：
// - 有 shell 通道（[screen] 非空，首选）：照 Mika 的做法在副屏上做——App 由 shell 启动到副屏，读这块屏的无障碍窗口，坐标点按 / 划动 / 返回由 shell 注入；
//   节点点击、输入文字仍用无障碍的 performAction（跨屏有效）。用户的主屏不被占。
// - 没有 shell（兜底）：在用户的主屏上只用无障碍能力（performAction、dispatchGesture、performGlobalAction、ACTION_IME_ENTER）。
//   打开 App 被小米拦下时不再回桌面翻页 / 搜索 / 进文件夹找图标（0.3.9.5 删掉，副屏通道取代），只把系统确认框交给用户。
// 出处：Mika app/src/main/java/com/wangzan101/mika/cap/phone/a11y/AndroidScreen.kt（Apache-2.0，commit 7172c91311b2b9142bc395b0f2af4571f4c39c51）的
// click / tapAt / scroll / typeText / setText / ancestorOrSelf / focusedEditable / launchableApps 改写；没有节奏模拟。
// 节点树里看不到的输入框照 Mika type_text 的 x/y 先点再打字，打字经内置助手（ASCII 逐键、其余剪贴板粘贴后还原，见 shell/ShellClip.kt）。
package dev.yoli.pam.hands.mika

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.DisplayMetrics
import android.view.WindowManager
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import dev.yoli.pam.accessibility.GestureWait
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.CallGuard
import dev.yoli.pam.hands.CallState
import dev.yoli.pam.hands.LinkGate
import dev.yoli.pam.hands.MainYield
import dev.yoli.pam.hands.PhoneLink
import dev.yoli.pam.hands.FamiliarReturn
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.Settle
import dev.yoli.pam.hands.shell.ShellClip
import dev.yoli.pam.hands.shell.ShellService
import kotlinx.coroutines.delay
import java.util.concurrent.atomic.AtomicLong

internal class MikaScreen(
    private val ctx: Context, private val screen: AgentScreen? = null, private val links: List<PhoneLink> = emptyList(),
    /** 在主屏上做时：用户碰屏 / 锁屏先让开（T-030）；副屏上做的不管 */
    private val share: MainYield? = null,
) : MikaPort {
    private var seq = 0
    private var entries: Map<String, NodeEntry> = emptyMap()

    private fun svc(): PamAccessibilityService = PamAccessibilityService.get() ?: error("无障碍服务没在运行")

    /** 被操作的那块屏上的窗口：副屏或主屏 */
    internal fun windowsOrNull(svc: PamAccessibilityService): List<AccessibilityWindowInfo>? =
        if (screen == null) svc.windows else screen.windowsOrNull(svc)

    private fun wins(svc: PamAccessibilityService) = windowsOrNull(svc).orEmpty()

    internal fun size(): Pair<Int, Int> {
        screen?.let { return it.width to it.height }
        val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        if (Build.VERSION.SDK_INT >= 30) {
            val b = wm.currentWindowMetrics.bounds
            return b.width() to b.height()
        }
        val m = DisplayMetrics()
        @Suppress("DEPRECATION") wm.defaultDisplay.getRealMetrics(m)
        return m.widthPixels to m.heightPixels
    }

    override suspend fun observe(): ScreenSnapshot {
        reclaim()
        val s = svc()
        val (w, h) = size()
        val windows = wins(s)
        val read = ScreenReader.read(windows, w, h)
        entries = read.entries.associateBy { it.element.ref }
        return ScreenSnapshot(
            snapshotId = "s${++seq}", packageName = read.topPackage, elements = read.entries.map { it.element },
            width = w, height = h, hasWindow = read.hasAppWindow, windows = read.windows, passwordField = read.passwordField, hash = read.hash,
            emptyScreen = screen != null && windows.none { it.type == AccessibilityWindowInfo.TYPE_APPLICATION },
        )
    }

    /** 被操作的那块屏上最上面的 App：有副屏读副屏的窗口（[wins]），否则读主屏；屏上没有 App 窗口为 null */
    override suspend fun foreground(): String? = ScreenReader.topPackage(wins(svc()))

    /** 副屏上最近一次打开的 App（被用户从最近任务里拿到主屏时认得出来） */
    private var lastPkg: String? = null

    /**
     * 副屏上的 App 被用户拿到主屏了（T-030：任务被挪走）：不跟他抢，等他离开它或不用手机，再挪回副屏从那一页接着做。
     * 等不到就照常读屏（副屏是空的，模型会重新打开或照实交回）。
     */
    private suspend fun reclaim() {
        val sc = screen ?: return
        val pkg = lastPkg ?: return
        if (!sc.takenAway(pkg)) return
        val label = appLabel(pkg) ?: pkg
        share?.note("你把「$label」拿到屏幕上了，等你用完 Familiar 再接着做")
        if (share?.awaitFree { sc.mainTopPackage() != pkg } == true && sc.openShared(pkg, label, share) == ShellService.START_OK) {
            sc.awaitSettled(svc(), pkg)
        }
    }

    /** 在副屏上做的：把那一页挪到主屏；在主屏上做的本来就在用户眼前。 */
    override suspend fun handToUser(): Boolean = screen == null || screen.handToUser() != null

    override suspend fun takeBack() {
        val sc = screen ?: return
        val back = sc.takeBack()
        FamiliarReturn.bring(ctx)
        if (back) delay(500) // 挪回来后等一下再读屏
    }

    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult {
        val main = if (screen == null) share else null
        val t0 = SystemClock.uptimeMillis()
        main?.before()?.let { return ActResult(false, true, it, waitedMs = SystemClock.uptimeMillis() - t0) }  // 让开过：这一步不做，重新看屏
        main?.done()  // 动作引起的界面事件可能比动作返回先到：动手前后都记一次
        try {
            return actOn(a, s)
        } finally {
            main?.done()
        }
    }

    private suspend fun actOn(a: MikaAction, s: ScreenSnapshot): ActResult {
        val svc = svc()
        val before = ScreenReader.hash(wins(svc))
        var message: String? = null
        gestureUnconfirmed = false
        val ok = when (a) {
            is MikaAction.Tap -> {
                val node = a.ref?.let { entries[it]?.node }
                when {
                    a.ref != null && node == null -> return ActResult(false, false, "ref ${a.ref} 不在最近一屏的元素表里")
                    node != null -> if (a.long) longClick(svc, node) else click(svc, node)
                    else -> tapAt(svc, denormalize(a.x!!, s.width), denormalize(a.y!!, s.height), if (a.long) 650 else 60)
                }
            }
            is MikaAction.Type -> {
                if (a.ref == null && a.x != null && a.y != null) {
                    tapAt(svc, denormalize(a.x, s.width), denormalize(a.y, s.height), AgentScreen.TAP_PRESS_MS)
                    delay(FOCUS_WAIT_MS)
                }
                // 给了 ref 就只认那个节点：不在最近一屏的元素表里时不回退到焦点输入框，免得把字写进别的框
                if (a.ref != null && entries[a.ref]?.node == null) return ActResult(false, false, "ref ${a.ref} 不在最近一屏的元素表里")
                val field = a.ref?.let { entries[it]?.node } ?: focusedEditable(svc) ?: return typeUnseen(svc, a, before)
                if (!field.isFocused) field.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
                val wrote = setText(field, a.text)
                if (!wrote && a.ref == null && screen != null) return typeUnseen(svc, a, before)
                wrote && (!a.enter || imeEnter(field))
            }
            is MikaAction.Clear -> {
                val field = if (a.ref != null) entries[a.ref]?.node else focusedEditable(svc)
                field?.let { setText(it, "") } ?: false
            }
            MikaAction.Enter -> focusedEditable(svc)?.let { imeEnter(it) } ?: false
            is MikaAction.Scroll -> scroll(svc, a, s)
            is MikaAction.Swipe -> swipe(svc, denormalize(a.x1, s.width), denormalize(a.y1, s.height), denormalize(a.x2, s.width), denormalize(a.y2, s.height))
            MikaAction.Back -> screen?.back() ?: svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)
            MikaAction.Home -> if (screen != null) return ActResult(false, false, "这次在后台的屏上操作，没有桌面；要用哪个 App 直接 open_app")
                else svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
            is MikaAction.OpenApp -> {
                val pkg = resolveApp(a.app) ?: return ActResult(false, false, "手机上找不到 App「${a.app}」")
                if (screen != null) {
                    when (screen.openShared(pkg, appLabel(pkg) ?: pkg, share)) {
                        ShellService.START_OK -> lastPkg = pkg
                        ShellService.START_NOT_FOUND -> return ActResult(false, false, "$pkg 没有可以打开的入口")
                        ShellService.START_IN_USE_ON_MAIN -> return ActResult(false, false, "${appLabel(pkg) ?: pkg} 正开在用户的屏幕前台，他一直在用，没能接过来；用 needs_user 请用户用完后告诉你再继续")
                        else -> return ActResult(false, false, "没能在后台打开 $pkg")
                    }
                    val top = screen.awaitTop(svc, pkg) { ScreenReader.topPackage(it) }
                    return if (top == pkg) ActResult(true, true, "已在后台的屏上打开：$pkg")
                        else ActResult(true, false, "已请求打开 $pkg，屏上现在是 ${top ?: "空的"}")
                }
                val intent = ctx.packageManager.getLaunchIntentForPackage(pkg)?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    ?: return ActResult(false, false, "$pkg 没有可以打开的入口")
                // 无障碍服务在绑定中，AOSP 不拦后台起 Activity；MIUI/HyperOS 另有「后台弹出界面」权限（默认拒），被拦时回桌面点图标
                val sent = runCatching { svc.startActivity(intent) }.isSuccess
                if (sent && awaitForeground(svc, pkg) == SYSTEM_CONFIRM) {
                    // 小米「关联启动」确认（Familiar 想要打开 X）：系统权限，Familiar 不替点；先等用户自己点一会儿，点了「始终允许」就接着做，
                    // 没点或点了拒绝才结束本次任务，请用户点一次「始终允许」（之后打开同一 App 不再问）
                    val name = appLabel(pkg) ?: pkg
                    return when (awaitConfirm(svc, pkg)) {
                        LaunchConfirm.Confirm.Allowed -> ActResult(true, true, "用户在系统确认框上点了允许，已在前台：$pkg")
                        LaunchConfirm.Confirm.Refused -> ActResult(true, true, handoff = "手机上弹出系统确认「Familiar 想要打开 $name」，刚才点的是拒绝，所以没打开。" +
                            "要继续的话请在手机上再试一次并点「始终允许」——这是系统权限，只需点一次，以后打开$name 不再问；点完告诉我，我接着做。")
                        LaunchConfirm.Confirm.Waiting -> ActResult(true, true, handoff = "手机上弹出了系统确认「Familiar 想要打开 $name」。请在手机上点「始终允许」" +
                            "——这是系统权限，Familiar 不会替你点，只需点一次，以后打开$name 不再问；点完告诉我，我接着做。")
                    }
                }
                val opened = sent && ScreenReader.topPackage(wins(svc)) == pkg
                message = if (opened) "已在前台：$pkg"
                    else "已请求打开 $pkg，但没到前台（小米等系统会拦后台打开，叫「后台弹出界面」）。" +
                        "用 needs_user 请用户在 Familiar 的 设置 › 权限 里完成「无线调试配对」（之后 Familiar 在后台打开 App，不再受这个限制），或自己在手机上打开它后告诉你"
                opened
            }
            is MikaAction.OpenLink -> {
                val link = when (val v = LinkGate.check(a.uri, links)) {
                    is LinkGate.Verdict.Refuse -> return ActResult(false, false, v.why)
                    is LinkGate.Verdict.Open -> v
                }
                if (screen != null) {
                    when (screen.openLink(link.uri, link.pkg)) {
                        ShellService.START_OK -> {}
                        ShellService.START_NOT_FOUND -> return ActResult(false, false, "手机上没有 App 能打开这个链接（App 没装或版本不认）；改用 open_app 进 App 后按界面走")
                        ShellService.START_IN_USE_ON_MAIN -> return ActResult(false, false, "这个 App 正开在用户的屏幕前台，没能接过来；用 needs_user 请用户先回到桌面再继续")
                        else -> return ActResult(false, false, "没能在后台打开这个链接；改用 open_app 进 App 后按界面走")
                    }
                    link.pkg?.let { screen.awaitTop(svc, it) { w -> ScreenReader.topPackage(w) } }
                    message = "已请求打开链接；先看屏确认到了哪一页"
                    true
                } else {
                    val intent = Intent(Intent.ACTION_VIEW, android.net.Uri.parse(link.uri)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    link.pkg?.let(intent::setPackage)
                    val sent = runCatching { svc.startActivity(intent) }.isSuccess // 没有 App 认这个链接时抛 ActivityNotFoundException
                    if (!sent) return ActResult(false, false, "手机上没有 App 能打开这个链接（App 没装或版本不认）；改用 open_app 进 App 后按界面走")
                    if (link.pkg != null && awaitForeground(svc, link.pkg) == SYSTEM_CONFIRM)
                        return ActResult(true, true, handoff = "手机上弹出了系统确认「Familiar 想要打开 ${appLabel(link.pkg) ?: link.pkg}」。请在手机上自己选——这是系统权限，Familiar 不会替你点；点完告诉我，我接着做。")
                    message = "已请求打开链接；先看屏确认到了哪一页"
                    true
                }
            }
            is MikaAction.Wait -> error("Wait 由执行循环处理")
            else -> true
        }
        if (!ok) return ActResult(false, false, message)
        val changed = ScreenReader.hash(wins(svc)) != before
        // 手势已派但没等到回执、界面也没变：可能已经点下去了，照实报「没确认」，不报成没做成（S15-F2）
        if (!changed && gestureUnconfirmed) return ActResult(true, false, "手势已发出、结果没确认", unconfirmed = true)
        return ActResult(true, changed, message)
    }

    /** 仅提供树信号，由两个循环外层的 Settle.await 统一等待。 */
    override fun watchTree(before: Long): Settle.Tree {
        val svc = svc()
        val last = AtomicLong(SystemClock.uptimeMillis())
        val mark: (PamAccessibilityService.RecordedEvent) -> Unit = {
            if (it.type in Settle.COUNTED && it.displayId == (screen?.displayId ?: 0) && it.packageName != ctx.packageName && it.packageName != SYSTEM_UI)
                last.set(SystemClock.uptimeMillis())
        }
        svc.addEventListener(mark)
        return Settle.Tree({ SystemClock.uptimeMillis() - last.get() },
            { ScreenReader.hash(wins(svc)) != before }, { svc.removeEventListener(mark) })
    }

    /** 等 pkg 到前台；返回最后看到的前台包名（中途出现系统启动确认就停下返回 [SYSTEM_CONFIRM]）。 */
    private suspend fun awaitForeground(svc: PamAccessibilityService, pkg: String, tries: Int = 25): String? {
        var top: String? = null
        repeat(tries) {
            top = ScreenReader.topPackage(wins(svc))
            if (top == pkg || top == SYSTEM_CONFIRM) return top
            delay(200)
        }
        return top
    }

    /** 系统确认框出现后最多等 [CONFIRM_WAIT_MS] 看用户点了什么。 */
    private suspend fun awaitConfirm(svc: PamAccessibilityService, pkg: String): LaunchConfirm.Confirm {
        repeat((CONFIRM_WAIT_MS / 250).toInt()) {
            val c = LaunchConfirm.confirm(ScreenReader.topPackage(wins(svc)), pkg, SYSTEM_CONFIRM)
            if (c != LaunchConfirm.Confirm.Waiting) return c
            delay(250)
        }
        return LaunchConfirm.Confirm.Waiting
    }

    override fun appLabel(pkg: String): String? =
        runCatching { ctx.packageManager.getApplicationLabel(ctx.packageManager.getApplicationInfo(pkg, 0)).toString() }
            .getOrNull()?.trim()?.takeIf { it.isNotEmpty() }

    override suspend fun holdForCall(stop: dev.yoli.pam.hands.StopSignal): String? =
        CallGuard.hold(stop, { CallState.busy(ctx) { screen?.mainTopPackage() ?: PamAccessibilityService.get()?.foregroundPackage()?.first } },
            onWait = { share?.note(it) })

    /** 优先对节点(或最近的可点祖先)发点击;不行再在其中心做手势。 */
    private suspend fun click(svc: PamAccessibilityService, node: AccessibilityNodeInfo): Boolean {
        val target = ancestorOrSelf(node) { it.isClickable && it.isEnabled }
        if (target != null && target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        val r = Rect().also { node.getBoundsInScreen(it) }
        return tapAt(svc, r.centerX(), r.centerY(), 60)
    }

    private suspend fun longClick(svc: PamAccessibilityService, node: AccessibilityNodeInfo): Boolean {
        val target = ancestorOrSelf(node) { it.isLongClickable && it.isEnabled }
        if (target != null && target.performAction(AccessibilityNodeInfo.ACTION_LONG_CLICK)) return true
        val r = Rect().also { node.getBoundsInScreen(it) }
        return tapAt(svc, r.centerX(), r.centerY(), 650)
    }

    private fun tapAt(svc: PamAccessibilityService, x: Int, y: Int, pressMs: Long): Boolean = gesture {
        screen?.tap(x, y, pressMs, svc) ?: svc.dispatchSimpleGesture(Path().apply { moveTo(x.toFloat(), y.toFloat()) }, 0, pressMs)
    }

    private fun swipe(svc: PamAccessibilityService, x1: Int, y1: Int, x2: Int, y2: Int): Boolean = gesture {
        screen?.swipe(x1, y1, x2, y2) ?: svc.dispatchSimpleGesture(Path().apply { moveTo(x1.toFloat(), y1.toFloat()); lineTo(x2.toFloat(), y2.toFloat()) }, 0, 400)
    }

    /** 这一个动作里有没有「手势已派、到点没回执」的一下（GestureWait 在同一线程上记的结局）；actOn 开头清零 */
    private var gestureUnconfirmed = false

    private inline fun gesture(send: () -> Boolean): Boolean {
        GestureWait.clearLast()
        val delivered = send()
        if (GestureWait.lastOutcome() == GestureWait.Outcome.UNCONFIRMED) gestureUnconfirmed = true
        return delivered
    }

    /**
     * 模型点名了要滚的列表（ref）且它滚的就是这个方向：按节点滚。其余一律用手指滑（看下面的内容 = 手指往上划）——
     * 没点名时以前挑元素表里第一个可滚动控件按节点滚，订单页上那是横向的分类页，「往下滚」变成翻到下一个分类
     * （真机：拼多多「待收货」往下滚跳到了「评价」；截图引擎 0.3.9.5 已改成滑动，这里同样处理）。
     */
    private fun scroll(svc: PamAccessibilityService, a: MikaAction.Scroll, s: ScreenSnapshot): Boolean {
        val node = a.ref?.let { entries[it]?.node }?.let { ancestorOrSelf(it) { n -> n.isScrollable } }
        val forward = a.direction == "down" || a.direction == "right"
        if (node != null && ScrollAxis.fits(a.direction, hasAction(node, VERTICAL_ACTIONS), hasAction(node, HORIZONTAL_ACTIONS), node.className?.toString()) &&
            node.performAction(if (forward) AccessibilityNodeInfo.ACTION_SCROLL_FORWARD else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)) return true
        // 滑动的范围：点名的控件里（没点名或拿不到位置就是整屏），从中线两侧各四分之一处划过
        val r = Rect()
        node?.getBoundsInScreen(r)
        if (r.width() <= 0 || r.height() <= 0) r.set(0, 0, s.width, s.height)
        val (cx, cy) = r.centerX() to r.centerY()
        val (dx, dy) = r.width() / 4 to r.height() / 4
        return when (a.direction) {
            "down" -> swipe(svc, cx, cy + dy, cx, cy - dy)
            "up" -> swipe(svc, cx, cy - dy, cx, cy + dy)
            "right" -> swipe(svc, cx + dx, cy, cx - dx, cy)
            else -> swipe(svc, cx - dx, cy, cx + dx, cy)
        }
    }

    private fun hasAction(node: AccessibilityNodeInfo, ids: Set<Int>): Boolean = node.actionList.any { it.id in ids }

    /**
     * 节点树里没有可写的框（内嵌网页、自绘输入框），但屏上可能有输入焦点：经内置助手往这块屏打字（ASCII 逐键，其余剪贴板粘贴后还原）。
     * 打进去的字从节点树看不到，下一屏由模型自己看。只在 Familiar 自己的屏上做；用户的屏上不往看不见的地方打字。
     */
    private fun typeUnseen(svc: PamAccessibilityService, a: MikaAction.Type, before: Long): ActResult {
        val agentScreen = screen ?: return ActResult(false, false, "没有拿着输入焦点的输入框：先点一下输入框，或给 ref")
        return when (agentScreen.typeText(a.text)) {
            ShellClip.CLIP_UNREADABLE -> ActResult(false, false,
                "这段字要经剪贴板粘贴，但读不到用户原来的剪贴板，没动它、也没粘；改用拼音或字母输入（逐键打字不经剪贴板）")
            ShellClip.NOT_SENT -> ActResult(false, false, "没有拿着输入焦点的输入框：先点一下输入框（给 x、y），或给 ref")
            // 字可能没打进去或只打了一半：不按回车（按了可能把空的 / 半截的消息发出去，PV-02），照实报没确认
            ShellClip.UNCONFIRMED -> ActResult(true, ScreenReader.hash(wins(svc)) != before,
                "字可能没打进去，回车没按，请看下一屏再决定", unconfirmed = true)
            else -> {
                if (a.enter && !agentScreen.enter())
                    return ActResult(false, false, "已往屏上拿着焦点的框里输入，但回车没按下去（这个框节点树里看不到）")
                ActResult(true, ScreenReader.hash(wins(svc)) != before, "已往屏上拿着焦点的框里输入（这个框节点树里看不到）")
            }
        }
    }

    private fun setText(node: AccessibilityNodeInfo, text: String): Boolean {
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    private fun imeEnter(node: AccessibilityNodeInfo): Boolean =
        (Build.VERSION.SDK_INT >= 30 && node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)) || screen?.enter() == true

    /** 这块屏上拿着输入焦点的可编辑框。 */
    private fun focusedEditable(svc: PamAccessibilityService): AccessibilityNodeInfo? {
        for (w in ScreenReader.contentWindows(wins(svc))) {
            val focused = w.root?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: continue
            if (focused.isEditable) return focused
        }
        return null
    }

    private inline fun ancestorOrSelf(node: AccessibilityNodeInfo, test: (AccessibilityNodeInfo) -> Boolean): AccessibilityNodeInfo? {
        var n: AccessibilityNodeInfo? = node
        var depth = 0
        while (n != null && depth <= 12) {
            if (test(n)) return n
            n = n.parent
            depth++
        }
        return null
    }

    /** App 名或包名 → 包名：先认包名，再按桌面显示名完全相等、包含。 */
    private fun resolveApp(app: String): String? = AppResolve.resolve(ctx, app)

    private companion object {
        /** 「Familiar 想要打开 X」出现后等用户自己点的时长；没点就结束本次任务，在聊天里请他点「始终允许」 */
        const val CONFIRM_WAIT_MS = 20_000L
        /** 点输入框后等它拿到焦点、输入法弹出 */
        const val FOCUS_WAIT_MS = 350L
        /** MIUI/HyperOS「关联启动」确认弹窗所在的包 */
        const val SYSTEM_CONFIRM = "com.miui.securitycenter"
        /** 状态栏的时钟、电量一直在发事件，不算被操作的界面在动 */
        const val SYSTEM_UI = "com.android.systemui"
        /** 控件自己报的滚动方向（API 23+ 的列表会报；老控件只报 forward / backward，两组都没有） */
        val VERTICAL_ACTIONS = setOf(android.R.id.accessibilityActionScrollUp, android.R.id.accessibilityActionScrollDown,
            android.R.id.accessibilityActionPageUp, android.R.id.accessibilityActionPageDown)
        val HORIZONTAL_ACTIONS = setOf(android.R.id.accessibilityActionScrollLeft, android.R.id.accessibilityActionScrollRight,
            android.R.id.accessibilityActionPageLeft, android.R.id.accessibilityActionPageRight)
    }
}
