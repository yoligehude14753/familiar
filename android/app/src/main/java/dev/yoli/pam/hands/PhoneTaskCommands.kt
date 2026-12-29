// 手机操作器的节点命令（契约「手机无障碍服务」§5）：phone.task（整件任务；Mika 节点树引擎优先，Android 11+ 且 Core 有能看图的模型时 S1 截图引擎兜底，
// 结果的 vision 照实报这次有没有）、phone.task.status、
// phone.task.cancel、phone.observe（当前屏的降噪摘要 + 节点树，给 Core 侧 agent 临时看一眼）。由 Core 的 phone.use 工具调用并发 run_token。
// 有 shell 通道（hands/shell/ShellChannel：无线调试配对过，或电脑 adb 起了助手）时整件任务在副屏上做（hands/display/AgentScreen），结果 channel=display；
// 没有就在用户的主屏上用无障碍做，channel=foreground。任务要用的 App 在 ForegroundApps 名单里（微信：在虚拟屏上整个窗口防截屏）时不建副屏，直接走主屏这条路。
// 取代 Mika 自带的手机本地 Remote Task API（/api/v1 端口不开）与模型配置（模型经 Core 的 llm.proxy）。
package dev.yoli.pam.hands

import dev.yoli.pam.R
import android.content.Context
import android.os.Build
import dev.yoli.pam.App
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.display.TaskEndScreen
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.hands.mika.AppResolve
import dev.yoli.pam.hands.mika.ScreenReader
import dev.yoli.pam.hands.mika.UiTreeJson
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.observe.ScreenObserver
import dev.yoli.pam.hands.vision.VisionEngine
import dev.yoli.pam.hands.Settle
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.node.Arg
import dev.yoli.pam.node.CommandModule
import dev.yoli.pam.node.CommandSpec
import dev.yoli.pam.node.NodeCtx
import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.node.arr
import dev.yoli.pam.node.fail
import dev.yoli.pam.node.int
import dev.yoli.pam.node.invalid
import dev.yoli.pam.node.str
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.bool
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

class PhoneTaskCommands : CommandModule {
    companion object {
        const val A11Y_OFF = "accessibility_off"
        val A11Y_OFF_MSG get() = phoneText(R.string.phone_step_a11y_off)

        /** 任务没做成（outcome 失败 / 抛了异常）而无障碍服务这时已经不在：按「无障碍被关了」报，不按内部错误。被停下、已报了别的码的不改 */
        fun a11yLost(outcome: String?, thrown: Throwable?, serviceUp: Boolean): Boolean {
            if (serviceUp) return false
            if (thrown != null) return thrown !is CancellationException && (thrown as? RpcException)?.code.let { it == null || it == "internal" || it == "unavailable" }
            return outcome in setOf("failed", "infeasible")
        }
        /** 一件任务连同等用户（问 15 分钟、交给用户 30 分钟、做完待续 10 分钟，可能来回几次）的上限；干活本身由步数管 */
        const val MAX_RUN_MS = 3 * 60 * 60_000L
        /** 喊停后给规划循环这么久自己收尾（做完手上这一下、交回最后一屏）；到点还没完直接结束 */
        const val STOP_GRACE_MS = 6_000L
        /** 同时做几件的用户上限（Mika 默认 2，最多 3；Core 再按系统条件收紧） */
        const val USER_MAX_PARALLEL = 2
        /** 要在主屏上做、用户没同意占屏：最多等他这么久锁屏 */
        const val CONSENT_WAIT_MS = 30 * 60_000L
    }

    override val specs = listOf(
        CommandSpec(
            "phone.task",
            "在这台手机屏幕上替用户做完一件事：Android 12+ 用节点树引擎（读无障碍树、点、输入、滑动）。" +
                "密码、验证码不代输，会交给用户；付款、发送、删除类点按先经 Core 审批。返回 outcome（done / needs_user / infeasible / stopped / failed）、" +
                "answer|question|message、engine、fallback、steps、trace。由 Core 的 phone.use 调用并带 run_token；模型不要直接调。",
            required = mapOf("goal" to str("要做的事，一句话说清楚并带上所有细节"), "run_token" to str("Core 发的这次任务凭证"), "run_id" to str("Core 给这次任务的 id")),
            optional = mapOf(
                "app_hint" to str("先打开哪个 App（名字或包名）"), "constraints" to arr("必须遵守的条件"), "engine" to str("auto / mika / s1"),
                "max_steps" to int("步数上限，0 = 默认 40"), "session_id" to str("会话 id"), "language" to str("最后答复用的语言"),
                "task" to str("goal 的别名"), "app" to str("app_hint 的别名"),
                "bounce_max" to int("在几页之间（含返回）来回同一圈：第二圈起把圈数告诉操作器，超过这么多圈才停下交回，0 = 不查"),
                "vision" to Arg("object", "Core 有没有能看图的模型：{available, reason}；没有就不用截图模式"),
                "settle" to Arg("object", "截图模式动作后等画面落定的阈值：{poll_ms, stable_cap_ms, load_cap_ms, quiet_ms}；不给用默认"),
                "frames" to Arg("object", "没人看手机卡时每步传不传后台屏画面：{unmetered, metered}，取 every_step / key_steps / none；不给用默认"),
            ),
            hitl = NodePolicy.Group.ScreenControl,
            timeoutOverrideMs = MAX_RUN_MS,
            durable = true,
        ),
        CommandSpec("phone.task.status", "手机上在跑的 phone.task：running、run_id、engine、step、last、started_ms、background（后台巡视）、stopping；" +
            "runs（每件一项，含 paused）、parallel（sdk、low_ram、second_display_failed、user_max、exclusive、pausable、main_only_apps：Core 据此定同时几件、哪些只能独占主屏）、" +
            "a11y（enabled 系统设置里开没开、running 服务连没连上：Core 派之前据此换手机）。"),
        CommandSpec("phone.task.cancel", "停下正在跑的 phone.task：当前动作做完就停，等审批 / 等模型 / 等用户时立刻停；几秒内没收尾就直接结束并收掉后台屏。" +
            "可给 run_id 只停这一件；force=true 请求取消执行协程。cancelled 表示已请求，stopped=true 才表示后台屏和任务占位已释放。由 Core 发；模型不要直接调。",
            optional = mapOf("run_id" to str("只停这一件"), "force" to Arg("boolean", "不等它自己收尾，直接结束"))),
        CommandSpec("phone.task.pause", "让这件 phone.task 让路：下一次调模型、审批或问用户前停住，页面和做到哪都留着。返回 paused。由 Core 发；模型不要直接调。",
            required = mapOf("run_id" to str("哪一件"))),
        CommandSpec("phone.task.resume", "让路的 phone.task 接着做。返回 resumed。由 Core 发；模型不要直接调。", required = mapOf("run_id" to str("哪一件"))),
        CommandSpec("phone.task.attach", "Core 重启后接回还在跑的 phone.task：等它做完，回同 phone.task 的结果；刚做完的直接回。手机上没有这件回 not_found。由 Core 发；模型不要直接调。",
            required = mapOf("run_id" to str("哪一件")), timeoutOverrideMs = MAX_RUN_MS, durable = true),
        CommandSpec(
            "phone.observe",
            "读当前前台界面：summary（降噪文本，稀疏编号，密码 [redacted]）、tree（窗口节点树）、package。密码管理器和银行类 App 不读。",
            hitl = NodePolicy.Group.ScreenRead,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "phone.task" -> task(p, x)
        "phone.task.status" -> status(x)
        "phone.task.cancel" -> {
            val runId = p.str("run_id")
            val requested = PhoneTaskRunner.cancel(runId, phoneText(R.string.phone_step_cancelled), force = p.bool("force") == true)
            val stopped = PhoneTaskRunner.all().none { if (runId != null) it.runId == runId else !it.background }
            jsonOf("cancelled" to requested, "stopped" to stopped)
        }
        "phone.task.pause" -> jsonOf("paused" to PhoneTaskRunner.pause(p.str("run_id") ?: invalid(phoneText(R.string.phone_step_invalid_task))))
        "phone.task.resume" -> jsonOf("resumed" to PhoneTaskRunner.resume(p.str("run_id") ?: invalid(phoneText(R.string.phone_step_invalid_task))))
        "phone.task.attach" -> PhoneTaskRunner.attach(p.str("run_id") ?: invalid(phoneText(R.string.phone_step_invalid_task))) ?: fail("not_found", phoneText(R.string.phone_step_missing_task))
        "phone.observe" -> observe()
        else -> invalid(phoneText(R.string.phone_step_invalid_task))
    }

    private fun status(x: NodeCtx): JsonObject {
        fun one(c: PhoneTaskRunner.Current) = jsonOf("run_id" to c.runId, "engine" to c.engine, "step" to c.step, "last" to c.last, "started_ms" to c.startedMs,
            "background" to c.background, "stopping" to (c.stop.requested != null), "paused" to c.gate.paused, "foreground" to c.foreground)
        val head = PhoneTaskRunner.now()?.let { JsonObject(one(it) + ("running" to JsonPrimitive(true))) } ?: jsonOf("running" to false)
        // Core 派任务前用这一问确认能不能操作（不读屏）：服务连没连上才算数，系统设置里开着不算
        val a11y = jsonOf("enabled" to dev.yoli.pam.node.PermGuide.a11yEnabled(x.ctx), "running" to (PamAccessibilityService.get() != null))
        return JsonObject(head + ("runs" to JsonArray(PhoneTaskRunner.all().map(::one))) + ("parallel" to parallel(x)) + ("a11y" to a11y))
    }

    /** 同时能做几件的依据（照 Mika ParallelCapability）：Core 按 SDK ≥ 34、不是低内存机、第二块后台屏没建失败过、有 shell 通道定上限。 */
    private fun parallel(x: NodeCtx): JsonObject {
        mainOnly(x.ctx)
        val am = x.ctx.getSystemService(android.app.ActivityManager::class.java)
        return jsonOf("sdk" to Build.VERSION.SDK_INT, "low_ram" to (am?.isLowRamDevice == true), "second_display_failed" to PhoneTaskRunner.secondDisplayFailed,
            "user_max" to USER_MAX_PARALLEL, "exclusive" to !shellReady(x), "pausable" to true,
            "main_only_apps" to JsonArray(ForegroundApps.packages.map(::JsonPrimitive)))
    }

    private fun shellReady(x: NodeCtx) = Build.VERSION.SDK_INT >= ShellChannel.MIN_SDK && (ShellChannel.running || ShellChannel.paired(x.ctx))

    private suspend fun observe(): JsonObject {
        val svc = PamAccessibilityService.get() ?: fail("unavailable", phoneText(R.string.phone_step_a11y_setup))
        return withContext(Dispatchers.IO) {
            val obs = ScreenObserver.capture(svc) ?: fail("blocked", phoneText(R.string.phone_step_unreadable))
            val dm = svc.resources.displayMetrics
            val read = ScreenReader.read(svc.windows ?: emptyList(), dm.widthPixels, dm.heightPixels)
            val snap = ScreenSnapshot("o", read.topPackage, read.entries.map { it.element }, dm.widthPixels, dm.heightPixels, windows = read.windows)
            jsonOf("summary" to obs.summary, "package" to obs.packageName, "tree" to UiTreeJson.windows(snap))
        }
    }

    private suspend fun task(p: JsonObject, x: NodeCtx): JsonObject {
        val goal = (p.str("goal") ?: p.str("task"))?.trim()?.takeIf { it.isNotEmpty() } ?: invalid(phoneText(R.string.phone_step_invalid_task))
        val token = p.str("run_token") ?: invalid(phoneText(R.string.phone_step_invalid_task))
        val runId = p.str("run_id") ?: invalid(phoneText(R.string.phone_step_invalid_task))
        val engine = p.str("engine") ?: "auto"
        if (engine !in setOf("auto", PhoneEngines.MIKA, PhoneEngines.S1)) invalid(phoneText(R.string.phone_step_invalid_task))
        val constraints = (p["constraints"] as? JsonArray ?: invalid(phoneText(R.string.phone_step_invalid_task))).mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf(String::isNotEmpty) }.orEmpty()
        val appHint = p.str("app_hint") ?: p.str("app")
        // 前台核对：操作对象 = app_hint（按桌面名解析成包名）+ Core 发来的 target_packages（App 使用知识里这个 App 的包名）；两个引擎、换引擎、重试都共用这一个
        val guard = ForegroundGuard.forTask(
            appHint, appHint?.let { AppResolve.resolve(x.ctx, it) },
            (p["target_packages"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf(String::isNotEmpty) }.orEmpty(),
            ForegroundGuard.Config.parse(p.obj("foreground_guard"), never = setOf(x.ctx.packageName)),
        )
        val req = PhoneTaskRequest(
            goal = goal, runId = runId, appHint = appHint, constraints = constraints, guard = guard,
            maxSteps = (p.long("max_steps") ?: 0).toInt().coerceAtLeast(0), sessionId = p.str("session_id") ?: invalid(phoneText(R.string.phone_step_invalid_task)), language = p.str("language"),
            links = (p["allowed_links"] as? JsonArray)?.mapNotNull { (it as? JsonObject)?.let { o -> o.str("uri")?.let { u -> PhoneLink(u, o.str("package")) } } }.orEmpty(),
            bounceMax = (p.long("bounce_max") ?: 0).toInt().coerceAtLeast(0),
            settle = Settle.Config.parse(p.obj("settle")),
        )
        // 在副屏上做不了的 App（微信，和真实结果里学到的）：不建副屏，整件任务在用户的主屏上用无障碍做；没有 shell 通道时也只能在主屏上做
        mainOnly(x.ctx)
        val onMain = ForegroundApps.match(req.goal, req.appHint)
        val waits = PhoneWaits.parse(p["waits"] as? JsonObject)
        val inherited = p.obj("consent")?.let { MainShare.Presence.inherits(System.currentTimeMillis(), it.long("at_ms") ?: 0, it.long("ttl_ms") ?: 0) } == true
        // 选屏（ScreenPolicy 是唯一决策）：后台屏能用且这个 App 能在后台屏上做才用后台屏；要去主屏的先问用户同意，不静默占他的屏
        val kind = TaskKind.of(p.str("intent"))
        var screenIn = ScreenInput(if (shellReady(x)) HelperState.READY else HelperState.NONE, onMain != null, MainShare.userState(x.ctx),
            if (inherited) Consent.GRANTED else Consent.NONE, kind)
        var decision = ScreenPolicy.decide(screenIn)
        val cur = PhoneTaskRunner.Current(runId, engine, System.currentTimeMillis(), StopSignal(), token).apply {
            foreground = decision !is Decision.Virtual
            keepResultMs = waits.keepResultMs
            this.goal = goal
        }
        if (!PhoneTaskRunner.claim(cur)) {
            // 占着的是后台巡视：让它停下再占；是别的交办任务且这件没法同时做：照实报在忙（谁先谁后由 Core 的任务中心排，这里不教任何人去停它）
            if (!PhoneTaskRunner.yieldBackground() || !PhoneTaskRunner.claim(cur)) {
                val step = PhoneTaskRunner.now()?.step
                fail("busy", if (step != null && step > 0) phoneText(R.string.phone_step_other_step, step) else phoneText(R.string.phone_step_other_task))
            }
        }
        var screen: AgentScreen? = null
        var screenKept = false
        var core: CoreRpcLink? = null
        var completion: JsonObject? = null
        var failure: Throwable? = null
        try {
            val trace = PhoneTrace(x.ctx, runId)
            if (decision is Decision.Virtual) {
                screen = AgentScreen.open(x.ctx)
                // 后台屏没建出来：不直接回退主屏，按「后台屏建失败」重新过一遍选屏策略（要同意就问同意）
                if (screen == null) { screenIn = screenIn.copy(helper = HelperState.DISPLAY_FAILED); decision = ScreenPolicy.decide(screenIn) }
            }
            if (screen == null && !cur.foreground && !PhoneTaskRunner.toForeground(cur)) {
                fail("busy", phoneText(R.string.phone_step_other_task))
            }
            val pm = x.ctx.packageManager
            val rpc = CoreRpcLink(token, waits) { pkg -> runCatching { pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString().trim() }.getOrNull()?.takeIf { it.isNotEmpty() } }
            core = rpc
            trace.tee = rpc::timing
            rpc.frameRule = FrameRule.parse(p.obj("frames"))
            val cm = x.ctx.getSystemService(android.net.ConnectivityManager::class.java)
            rpc.metered = { cm?.isActiveNetworkMetered ?: true }
            // 聊天里的手机卡要看后台屏：有后台屏才有画面（在主屏上做的用户自己看得到）
            screen?.let { s -> rpc.frames = { s.jpeg(CoreRpcLink.FRAME_WIDTH, CoreRpcLink.FRAME_QUALITY) } }
            // 主屏上做的任务：做完待续时把手机还给 Familiar，回话接着做再重新打开那个 App；收尾时还没退回的在下面退
            val back = FamiliarReturn(cur.foreground, x.ctx.packageName) { FamiliarReturn.userTookOver(MainShare.lastUserMs, MainShare.lastOwn, cur.startedMs) }
            val link = HandoverNotice(StoppableLink(rpc, cur.stop, cur.gate) { step, text ->
                cur.step = step
                cur.last = text
            }, runId, back, x.ctx)
            // 截图引擎每次按 Core 给的 vision 新建。用不了时（没有能看图的模型 / Android 11 以下）auto 不排它，保留节点树引擎自己的结果；
            // 只有它这一支（点名 s1、Android 12 以下）时照样交给它，由它如实报原因
            var policyReq = req
            val vision = VisionEngine(x.ctx, trace, VisionEngine.gate(p), token, screen, req.settle)
            val sdk = Build.VERSION.SDK_INT
            val canLook = vision.unavailable(sdk) == null
            val s1 = PhoneEngines.s1 ?: vision.takeIf { canLook || engine == PhoneEngines.S1 || sdk < PhoneEngines.MIKA_MIN_SDK }
            // Core 放弃（超时 / 取消）时让引擎在当前动作后停下，不留一个没人收结果的跑屏
            var stopped: String? = null
            val ran = coroutineScope {
                val watcher = launch { try { awaitCancellation() } finally { cur.stop.request(phoneText(R.string.phone_step_cancelled)) } }
                // 喊停后超过宽限还没收尾（卡在一次读屏、注入或截图模式的请求里）：直接结束，后台屏在下面的 finally 里收
                val reaper = launch { cur.stop.await(); delay(STOP_GRACE_MS); PhoneTaskRunner.force(cur) }
                // 连同等用户在内超过 Core 定的任务总长：照喊停收尾（Core 那边同一时刻也不再等了）
                val limit = launch { delay(waits.maxRunMs); cur.stop.request(phoneText(R.string.phone_step_timeout, waits.maxRunMs / 60_000)) }
                val work = async {
                    screenConsent(x.ctx, cur, link, engine, screenIn, decision, ForegroundApps.why(onMain)) { gate -> policyReq = req.copy(screenGate = gate) }
                        ?: PhoneEngines.run(engine, sdk, MikaEngine(x.ctx, trace, canLook = canLook, screen = screen), s1, policyReq, link, cur.stop)
                }
                cur.job = work
                try {
                    work.await().also { stopped = cur.stop.requested }
                } catch (e: CancellationException) {
                    if (!cur.forced) throw e
                    stopped = cur.stop.requested ?: phoneText(R.string.phone_step_stopped)
                    PhoneTaskResult("stopped", if (engine == PhoneEngines.S1) PhoneEngines.S1 else PhoneEngines.MIKA, message = stopped, steps = cur.step)
                } finally {
                    limit.cancel()
                    reaper.cancel()
                    watcher.cancel()
                }
            }
            // 喊停时循环正卡在等模型里，会以「调模型失败」收场：照实记成被停下
            val r = if (stopped != null && ran.outcome in setOf("failed", "infeasible")) ran.copy(outcome = "stopped", message = stopped) else ran
            r.backgroundBlocked?.let { (pkg, name) -> ForegroundApps.learn(pkg, name) }
            // 做到一半无障碍被关（用户关的、系统杀的）：照实报 accessibility_off，Core 告诉用户怎么打开，不按内部错误结束
            if (a11yLost(r.outcome, null, PamAccessibilityService.get() != null)) fail(A11Y_OFF, A11Y_OFF_MSG)
            val shot = runCatching { trace.lastScreen(screen) }.getOrNull()
            if (PhoneTrace.isPayment(kind, rpc.moneyCarded)) trace.dropScreen() // 付款类：截图交给 Core 之后，本机这份不留
            rpc.keyFrame() // 最后一步的画面，在把界面挪走 / 还回最近任务之前
            // 要用户亲手做的（登录、验证码、系统授权框）：把副屏上的 App 挪到用户的屏幕前台再结束
            val moved = if (r.handover) screen?.handToUser() else null
            // 在主屏上做的：做完 / 停下 / 失败都把手机还给 Familiar（交给用户亲手做的不动）
            if (back.atEnd(FamiliarReturn.topPackage(), stoppedOrFailed = r.outcome != "done", handover = r.handover)) FamiliarReturn.bring(x.ctx)
            // 其余的：副屏上的 App 不挪回主屏，留在后台屏上随屏关闭（用户前台是 Familiar 或别的 App 都不闪屏）；只有用户在卡上明确要看才挪（TaskEndScreen）
            val returned = screen?.let { s ->
                val plan = TaskEndScreen.plan(onDisplay = true, handover = r.handover, userAsked = false,
                    front = FamiliarReturn.topPackage(), appPkg = s.topPackage())
                plan == TaskEndScreen.Plan.MOVE && runCatching { s.returnToRecents() }.getOrDefault(false)
            } == true
            val out = r.copy(trace = r.trace ?: trace.relative, lastScreenB64 = shot, channel = if (screen != null) "display" else "foreground",
                returnedToMain = moved != null || returned,
                notices = r.notices + listOfNotNull(
                    if (screen == null && onMain == null) ShellChannel.offWifiTaskNote(x.ctx) else null,
                    onMain?.takeIf { ShellChannel.running || ShellChannel.paired(x.ctx) }?.let { phoneText(R.string.phone_step_main_screen) },
                    moved?.let { phoneText(R.string.phone_step_moved) },
                    if (r.handover && screen != null && moved == null) phoneText(R.string.phone_step_move_failed) else null,
                ))
            if (r.handover && moved != null) screen?.let { s -> HandoffWatch.keep(App.graph.scope, x.ctx, s, moved); screenKept = true }
            return JsonObject(toJson(out) + ("vision" to vision.report(sdk)) + ("timings" to rpc.drainTimings()) + listOfNotNull(cur.consentAtMs.takeIf { it > 0 }?.let { "consent_at_ms" to JsonPrimitive(it) },
                decision.code().let { (a, r) -> "screen_policy" to jsonOf("action" to a, "reason" to r.orEmpty()) })).also { completion = it }
        } catch (e: Throwable) {
            val err = if (a11yLost(null, e, PamAccessibilityService.get() != null)) RpcException(A11Y_OFF, A11Y_OFF_MSG, A11Y_OFF_MSG) else e
            failure = err
            throw err
        } finally {
            core?.close()
            if (!screenKept) screen?.let { if (it.takeBack()) FamiliarReturn.bring(x.ctx); it.close() }
            PhoneTaskRunner.release(cur)
            completion?.let { PhoneTaskRunner.finished(cur, it) }
            failure?.let { cur.result.completeExceptionally(it) }
            App.graph.notifier.cancelPhoneHandover(runId)
        }
    }

    /**
     * 选屏策略的执行（[ScreenPolicy.decide] 的结果）：用后台屏不用管；要去主屏的——有同意 / 手机灭屏的直接做（灭屏的还带 [ScreenGate] 在用户回来时再问）；
     * 没同意的先问「要占用你的屏幕，现在可以吗」（说明为什么只能占屏、怎么开启后台屏）。他点「现在可以」就做；说等一等、没回、或 Core 不认 phone.task.ask：
     * 付款类立刻照实交回，其余等他锁屏（灭屏）再做，[CONSENT_WAIT_MS] 内等不到也照实交回、不占他的屏。[onGate]：把主屏上每步要用的闸交给引擎。
     */
    private suspend fun screenConsent(ctx: Context, cur: PhoneTaskRunner.Current, link: PhoneCoreLink, engine: String, input: ScreenInput, decision: Decision, why: ForegroundApps.Why?, onGate: (ScreenGate?) -> Unit): PhoneTaskResult? {
        if (decision is Decision.Virtual) return null
        val eng = if (engine == PhoneEngines.S1) PhoneEngines.S1 else PhoneEngines.MIKA
        val ask: suspend (ScreenReason) -> String? = { r ->
            val a = link.ask(AskKind.ASK, ScreenPolicy.askText(r, why), MainShare.consentOptions)
            (a as? PhoneAsk.Reply)?.text?.also { if (MainShare.Presence.consented(it)) cur.consentAtMs = System.currentTimeMillis() }
        }
        fun refuse(r: ScreenReason) = PhoneTaskResult("needs_user", eng, question = ScreenPolicy.refuseText(r))
        when (decision) {
            Decision.Virtual -> return null
            is Decision.Main -> { onGate(if (decision.basis == MainBasis.AWAY) ScreenGate(decision.reason, input.kind, input.consent, ask) else null); return null }
            is Decision.Refuse -> return refuse(decision.reason)
            is Decision.AskConsent -> {
                val answer = ask(decision.reason)
                if (cur.stop.requested != null) return PhoneTaskResult("stopped", eng, message = cur.stop.requested ?: phoneText(R.string.phone_step_stopped))
                if (ScreenPolicy.consentOf(answer) == Consent.GRANTED) return null
                if (input.kind == TaskKind.PAY) return refuse(decision.reason)
                runCatching { link.progress(0, phoneText(R.string.phone_step_await_lock)) }
                if (MainShare.awaitAway(ctx, CONSENT_WAIT_MS, cur.stop)) { onGate(ScreenGate(decision.reason, input.kind, Consent.DECLINED, ask)); return null }
                if (cur.stop.requested != null) return PhoneTaskResult("stopped", eng, message = cur.stop.requested)
                return refuse(decision.reason)
            }
        }
    }

    /** 交给用户亲手做时发一条带「好了」的通知（点了经 phone.task.handback 交还），答复回来就撤。 */
    private class HandoverNotice(private val inner: PhoneCoreLink, private val runId: String, private val back: FamiliarReturn? = null, private val ctx: Context? = null) : PhoneCoreLink by inner {
        override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
            if (kind == AskKind.DONE && back != null && ctx != null) {
                // 结果已经交给 Familiar：手机先还给 Familiar，页面留在后面等下一句；用户回话要接着做时把那个 App 重新打开
                if (back.atDone(FamiliarReturn.topPackage())) FamiliarReturn.bring(ctx)
                val got = inner.ask(kind, question, options, foreground)
                if (got is PhoneAsk.Reply) back.onFollowUp()?.let { FamiliarReturn.reopen(ctx, it) }
                return got
            }
            if (kind != AskKind.HANDOVER) return inner.ask(kind, question, options, foreground)
            runCatching { App.graph.notifier.phoneHandover(runId, question) }
            try {
                return coroutineScope {
                    val scan = ctx?.takeIf { foreground }?.let { c ->
                        launch {
                            when (HandoffWatch.await(c)) {
                                HandoffJudge.Outcome.TIMEOUT -> PhoneTaskRunner.cancel(runId, HandoffWatch.UNFINISHED_STOP)
                                else -> PhoneTaskRunner.handBack(runId)
                            }
                        }
                    }
                    try { inner.ask(kind, question, options, foreground) } finally { scan?.cancel() }
                }
            } finally {
                runCatching { App.graph.notifier.cancelPhoneHandover(runId) }
            }
        }
    }

    private fun toJson(r: PhoneTaskResult): JsonObject = jsonOf(
        "ok" to r.ok, "outcome" to r.outcome, "engine" to r.engine, "answer" to r.answer, "question" to r.question, "message" to r.message,
        "steps" to r.steps, "notices" to r.notices, "channel" to r.channel, "returned_to_main" to r.returnedToMain, "stuck" to r.stuck.takeIf { it },
        "fallback" to r.fallback?.let { jsonOf("from" to it.first, "reason" to it.second) },
        "trace" to r.trace, "last_screen_b64" to r.lastScreenB64, "steps_log" to r.log.takeLast(PhoneEngines.REPORT_LOG_LINES), // 只在回给 Core 这一处截断（S15-F3）
        "background_blocked" to r.backgroundBlocked?.let { jsonOf("package" to it.first, "app" to it.second) },
    )

    /** 学到的「只走主屏」App 存在手机上，进程重启后接着用 */
    private fun mainOnly(ctx: Context) = attachMainOnly(ctx)
}

/** 学到的「只走主屏」名单接上手机存储（任务开始时、设置页重置时都要先接）；有效期可在同一份 SharedPreferences 里用 learn_ttl_hours 覆盖 */
fun attachMainOnly(ctx: Context) {
    val sp = ctx.applicationContext.getSharedPreferences("phone_main_only", Context.MODE_PRIVATE)
    sp.getLong("learn_ttl_hours", 0).takeIf { it > 0 }?.let { ForegroundApps.ttlMs = it * 3600_000L }
    ForegroundApps.restore(sp.getString("learned", null))
    if (ForegroundApps.persist == null) ForegroundApps.persist = { sp.edit().putString("learned", it).apply() }
}
