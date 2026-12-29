// 节点树引擎的规划循环：看屏 → 经 Core 调模型（llm.proxy）→ 护栏 / 审批 → 动作 → 比效果，直到 done / 问用户 / 做不到 / 停。
// 结构照 Mika core/src/main/kotlin/com/wangzan101/mika/core/agent/AgentLoop.kt 与 StopRules.kt（Apache-2.0，commit 7172c913）：
// 每步重新观察、动作带效果反馈（done / no_effect）、历史只留最近几步的完整屏幕；改动：一步一个 JSON 动作（llm.proxy 只回文字），
// 连续 MAX_PLAN_FAILURES 次规划失败（解析不了 / 动作失败 / 没效果）回 outcome=fallback 交给 S1，护栏与循环检测见 PhoneGuard / MikaLoopWatch。
// 收尾（bugs-0.3.9.2 A4：到了待收货页、答案就在屏上，却点着子标签走满 40 步报失败）：剩 WRAP_WARN 步时提醒先把读到的交回来；
// 步数用完、原地打转被停、连续规划失败时，不动手再问模型一次，读到了就 done，做不完就照实 infeasible。
// 纯 Kotlin：屏幕经 MikaPort、Core 经 PhoneCoreLink，单测用假实现驱动。
package dev.yoli.pam.hands.mika

import dev.yoli.pam.R
import dev.yoli.pam.hands.phoneAppName
import dev.yoli.pam.hands.phoneText
import dev.yoli.pam.hands.Settle
import dev.yoli.pam.hands.AskKind
import dev.yoli.pam.hands.MikaLoopWatch
import dev.yoli.pam.hands.PageBounce
import dev.yoli.pam.hands.UserDenials
import dev.yoli.pam.hands.ModelRetry
import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneAsk
import dev.yoli.pam.hands.PhoneCoreLink
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneGuard
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.PhoneTaskResult
import dev.yoli.pam.hands.StallClock
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.StoppableLink
import dev.yoli.pam.hands.vision.NodeSparse
import dev.yoli.pam.hands.vision.ShotFirst
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.delay

/** 一次动作的结果：[ok] 动作发出去了；[changed] 界面随后变了；[message] 给模型看的补充（读回的文字、失败原因）；
 *  [handoff] 非空 = 卡在只能用户自己点的系统确认上（小米「Familiar 想要打开 X」），本次任务以 needs_user 结束，question 就是它。
 *  [waitedMs]：动手前给用户让开（他在用手机、锁屏）等了多久，不算卡住的时间。 */
data class ActResult(val ok: Boolean, val changed: Boolean, val message: String? = null, val handoff: String? = null, val settleMs: Long = 0,
                     val waitedMs: Long = 0,
                     /** 动作已经发出去、但结果没确认（手势到点没回执、字可能没打进去）：可能已经做了，不能当失败重做（S15-F2 / PV-02） */
                     val unconfirmed: Boolean = false)

interface MikaPort {
    suspend fun observe(): ScreenSnapshot
    suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult
    fun watchTree(before: Long): Settle.Tree? = null
    /** 把这一页交给用户：在后台屏上做的挪到用户的屏幕前台；返回它现在是不是在前台（本来就在前台做的为 true）。 */
    suspend fun handToUser(): Boolean = true
    /** 用户做好了：挪回后台屏接着做。 */
    suspend fun takeBack() {}
    /** 包名 → 用户看得懂的 App 名（进展里写「美团」不写包名）；没有就 null */
    fun appLabel(pkg: String): String? = null
    /** 来电 / 通话中（T-169）：挂着等到通话结束，返回给模型的那句；没在通话为 null */
    suspend fun holdForCall(stop: StopSignal): String? = null
    /** 被操作的那块屏（副屏就是那块虚拟屏，不是主屏）此刻最上面的 App 包名，动作前的前台核对（ForegroundGuard）用；读不到为 null。
     *  默认 null = 核对不过：新 port 不实现它，套了 Guarded 后就一个动作也做不了，不会悄悄放行。 */
    suspend fun foreground(): String? = null
}

/** 连做几步时找元素：上一屏的 ref 在新的一屏上还是不是同一个元素，按文字找按钮。纯函数。 */
object BatchTarget {
    /** [old] 在 [now] 上的同一个元素：同角色同名字（没有名字的按位置差不超过 [NEAR] 个 0–999 格）；找不到为 null。 */
    fun same(old: UiElement, now: ScreenSnapshot): UiElement? {
        val pool = now.elements.filter { it.role == old.role && it.name == old.name }
        if (old.name.isNotBlank()) return pool.minByOrNull { dist(it, old) }
        return pool.filter { dist(it, old) <= NEAR }.minByOrNull { dist(it, old) }
    }

    /** 名字就是 [text] 的元素（几个都是就取能点的那个）；没有全等的、只有一个元素包含它时取那一个。 */
    fun byText(text: String, s: ScreenSnapshot): UiElement? {
        val t = text.trim()
        if (t.isEmpty()) return null
        val exact = s.elements.filter { it.name.trim() == t }
        if (exact.isNotEmpty()) return exact.firstOrNull { it.clickable } ?: exact.first()
        return s.elements.filter { it.name.contains(t) }.singleOrNull()
    }

    /** 这一屏有没有 [text] 这几个字。 */
    fun has(text: String, s: ScreenSnapshot): Boolean = s.elements.any { it.name.contains(text) }

    private fun dist(a: UiElement, b: UiElement): Int = maxOf(kotlin.math.abs(a.bounds.getOrElse(0) { 0 } - b.bounds.getOrElse(0) { 0 }),
        kotlin.math.abs(a.bounds.getOrElse(1) { 0 } - b.bounds.getOrElse(1) { 0 }))

    const val NEAR = 30
}

/** 每步一行 trace（契约 §8）。[timed] 多带这一步各段的毫秒数（[StepTiming]），默认只记总时长。 */
fun interface MikaTrace {
    fun step(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long)
    fun timed(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) =
        step(step, screenHash, action, risk, result, ms)
}

/** 一步的分段：read 读屏、model 手机发出到收到模型回复（含 Core 的 core / model / ttft，差值是线路）、approve 等审批、act 执行动作、settle 等界面落定，chars 这一步发给模型的字数。 */
object StepTiming {
    fun of(read: Long, model: Long, approve: Long, act: Long, settle: Long, chars: Int, core: Map<String, Long>): Map<String, Long> =
        linkedMapOf("read" to read, "model" to model, "approve" to approve, "act" to (act - settle).coerceAtLeast(0), "settle" to settle, "chars" to chars.toLong()) +
            core.mapKeys { (k, _) -> "core_$k" }
}

class MikaLoop(
    private val port: MikaPort,
    private val link: PhoneCoreLink,
    private val trace: MikaTrace = MikaTrace { _, _, _, _, _, _ -> },
    private val now: () -> Long = { System.nanoTime() / 1_000_000 },
    /** 有截图模式兜底：连续 NodeSparse.STEPS 屏读不到几个元素、或模型回 look，就以 fallback 交给它 */
    private val canLook: Boolean = false,
    private val sleep: suspend (Long) -> Unit = { delay(it) },
    private val retry: ModelRetry = ModelRetry(),
    /** 记着哪些 App 要看截图（生产用 [ShotFirst.shared]） */
    private val shots: ShotFirst = ShotFirst(),
) {
    companion object {
        const val DEFAULT_MAX_STEPS = 40
        const val KEEP_SCREENS = 2
        const val KEEP_TURNS = 12
        const val WRAP_WARN = 5
        /** 发给模型的历史超过这么多字才压（照 Mika：平常原样重发，只在压缩那一次裁旧屏）。前缀不变，服务端前缀缓存才命中：
         *  11-11 在 daheng Qwen 上回放 15 步任务，每步都压（旧做法）模型段均 1.82 s，24000 字才压均 1.35 s，16000 字没有明显差别 */
        const val VIEW_BUDGET = 24_000
        /** 连做几步时等 expect 出现，每隔这么久看一次屏 */
        const val EXPECT_POLL_MS = 300L
    }

    suspend fun run(req: PhoneTaskRequest, stop: StopSignal): PhoneTaskResult {
        val system = MikaPrompt.system(req, canLook)
        var sparse = 0
        var blanks = 0
        var opened = false
        val maxSteps = if (req.maxSteps > 0) req.maxSteps else DEFAULT_MAX_STEPS
        val turns = ArrayList<Pair<String, String>>() // (role, content)
        val view = ArrayList<Pair<String, String>>() // 每步实际发给模型的历史：只往后追加，超过 VIEW_BUDGET 才压一次
        val log = ArrayList<String>()
        val notices = ArrayList<String>()
        val said = ArrayList<String>()
        val watch = MikaLoopWatch()
        val bounce = PageBounce(req.bounceMax)
        val denials = UserDenials()
        var bounced: String? = null
        var failures = 0
        var feedback: String? = null
        var note: String? = null
        val retrySpent = ModelRetry.Spent()
        var page: String? = null
        var handoffQuestion: String? = null
        var handoffMove = false
        val stall = StallClock(now)
        var appName: String? = null
        fun where(): String? = listOfNotNull(appName, page).joinToString(" · ").ifBlank { null }

        /** 问模型；一时的故障（超时、断线、Core 调模型出错）就地等一会儿再问同一步，最多 [ModelRetry.maxRetries] 次。 */
        suspend fun ask(view: List<Pair<String, String>>): String =
            retry.call(retrySpent, now, sleep, giveUp = { stop.requested != null },
                onRetry = { e, wait, n -> log += "调模型出错（${e.message ?: e.javaClass.simpleName}），${wait} ms 后第 $n 次重试" }) { link.model(system, view) }

        fun result(outcome: String, step: Int, answer: String? = null, question: String? = null, message: String? = null) =
            PhoneTaskResult(outcome, PhoneEngines.MIKA, answer = answer, question = question, message = message, steps = step, notices = notices, log = log.toList(), said = said.toList())

        /** 放弃前最后问一次：不再动手，只能 done / infeasible / ask_user；拿不到这几种就回 [otherwise]。 */
        suspend fun wrapUp(step: Int, why: String, otherwise: PhoneTaskResult): PhoneTaskResult {
            if (stop.requested != null) return otherwise
            val snap = runCatching { port.observe() }.getOrNull() ?: return otherwise
            val msgs = prune(turns + ("user" to MikaPrompt.wrapUp(step, snap, why)))
            var text = runCatching { ask(msgs) }.getOrNull() ?: return otherwise
            if (MikaAction.parse(text)?.terminal != true) { // 回了个动作：再问一次，只认 done / infeasible / ask_user
                trace.step(step, snap.hash, "收尾时回了动作：${text.take(80)}", null, "ignored", 0)
                text = runCatching { ask(msgs + ("assistant" to text) + ("user" to MikaPrompt.WRAP_AGAIN)) }.getOrNull() ?: return otherwise
            }
            return when (val a = MikaAction.parse(text)) {
                is MikaAction.Done -> {
                    trace.step(step, snap.hash, a.describe(), null, "done", 0)
                    result("done", step, answer = a.answer, message = phoneText(R.string.phone_step_wrap, why.trimEnd('。', '.')))
                }
                is MikaAction.Infeasible -> result("infeasible", step, message = phoneText(R.string.phone_step_reason, a.reason.trimEnd('。', ' '), why.trimEnd('。', '.'))) // 先说做到哪、停在哪，再说为什么收了
                is MikaAction.AskUser -> result("needs_user", step, question = a.question)
                is MikaAction.HandToUser -> result("needs_user", step, question = a.reason).copy(handover = true)
                else -> otherwise
            }
        }

        suspend fun planFailed(step: Int, why: String): PhoneTaskResult? {
            failures++
            feedback = why
            if (failures < PhoneEngines.MAX_PLAN_FAILURES) {
                runCatching { link.progress(step, StallClock.retrying(failures), appName, page) }
                return null
            }
            val summary = phoneText(R.string.phone_step_paused_no_progress, failures, step)
            val give = result(PhoneEngines.FALLBACK, step, message = summary)
            return wrapUp(step, summary, give).takeIf { it.outcome != "infeasible" } ?: give
        }

        var limit = maxSteps

        /** 挂在这一页等用户（Mika RunInbox：ask_user 在原步骤等答、hand_to_user 交还后接着做、做完不收尾等下一句）。
         *  拿到用户的话回 null：写进下一步的反馈、步数重新算，接着做；否则回这件任务的结果——Core 不认 phone.task.ask、没等到、收尾时是 [otherwise]。
         *  [move]：交给用户前把后台屏上的这一页挪到前台（系统确认框本来就在前台，不挪）。 */
        suspend fun waitUser(step: Int, kind: AskKind, question: String, options: List<String>, move: Boolean, otherwise: PhoneTaskResult): PhoneTaskResult? {
            val front = if (move) runCatching { port.handToUser() }.getOrDefault(false) else kind == AskKind.HANDOVER
            val got = stall.excluding { try { link.ask(kind, question, options, front) } catch (e: Exception) { PhoneAsk.Unsupported } }
            if (got !is PhoneAsk.Reply) {
                return if (got == PhoneAsk.Stop && kind != AskKind.DONE) result("stopped", step, message = stop.requested ?: StoppableLink.STOPPED) else otherwise
            }
            stall.moved()
            if (move) runCatching { port.takeBack() }
            feedback = when {
                got.handedBack -> "用户说交给他的那一步做好了。重新看屏，接着做原来的任务。"
                kind == AskKind.DONE -> "用户接着说：「${got.text}」。这是同一件事的后续，在当前这一页接着做，做完再 done。"
                kind == AskKind.HANDOVER -> "用户回来了，说：「${got.text}」。重新看屏，接着做。"
                else -> "用户回答：「${got.text}」。照这个在这一页接着做。"
            }
            log += if (got.handedBack) "用户做好了交还" else "用户：${got.text.take(60)}"
            if (!got.handedBack && got.text.isNotBlank()) said += got.text.trim().take(400)
            limit = step + maxSteps
            failures = 0
            bounce.reset()
            return null
        }

        /** 送审：带上谁判的要审批（risk_source），Core 记进审计。 */
        suspend fun askApproval(v: PhoneGuard.Verdict.NeedsApproval, snap: ScreenSnapshot): PhoneApproval {
            val detail = if (v.risk == RiskClass.MONEY) PhoneGuard.checkoutDetail(snap) else PhoneGuard.detail(snap)
            return stall.excluding { link.approve(v.risk, v.label, snap.packageName, v.reason, detail.ifBlank { null }, v.unlabeled, v.source) }
        }

        /** 动作做完以后的共同一段：trace、进展、记效果。返回 "done" / "failed" / "no_effect" / "unconfirmed"。把 [ActResult] 变成效果只在这一处。 */
        suspend fun record(step: Int, snap: ScreenSnapshot, action: MikaAction, desc: String, risk: String?, r: ActResult, t: Map<String, Any>, ms: Long): String {
            val effect = when {
                !r.ok -> "failed"
                r.changed -> "done"
                r.unconfirmed -> "unconfirmed"
                action is MikaAction.Type || action is MikaAction.Clear -> "done"
                else -> "no_effect"
            }
            stall.credit(r.waitedMs)
            if (effect == "done") stall.moved()
            trace.timed(step, snap.hash, desc, risk, effect, ms, t)
            log += "$desc → $effect"
            runCatching { link.progress(step, action.said(), snap.packageName?.let(port::appLabel)?.let(::phoneAppName), page) }
            return effect
        }

        /**
         * 连做几步（Mika BatchRunner）：每步做之前重新看屏，上一屏的 ref 换成新屏上的同一个元素、按文字点的找到那个按钮；
         * 动作没做成、换了 App、出现密码框、要审批、目标找不到、等的字没出现、循环检测要停，就停下，后面的不做。
         * 返回 (做了几步, 给模型的结果) 或者整件任务的结果（交给用户 / 停下）。
         */
        suspend fun batch(first: Int, snap0: ScreenSnapshot, steps: List<MikaAction.Step>, tRead: Long, tModel: Long, chars: Int): Pair<Int, String>? {
            val lines = ArrayList<String>()
            var why: String? = null
            var cur = snap0
            var step = first
            for ((i, st) in steps.withIndex()) {
                if (stop.requested != null) { why = "用户按了停止"; break }
                if (step > limit) { why = "到了步数上限"; break }
                val t0 = now()
                if (i > 0) {
                    cur = port.observe()
                    if (cur.packageName != snap0.packageName) { why = "换了 App（现在前台是 ${cur.packageName ?: "读不到"}）"; break }
                    if (cur.passwordField && !snap0.passwordField) { why = "这一屏出现了密码框"; break }
                }
                val tObs = now()
                val target = resolve(st, snap0, cur, i == 0)
                if (target == null) { why = "第 ${i + 1} 步的目标（${st.describe()}）在这一屏上找不到"; break }
                val action = target
                if (action is MikaAction.Wait) { why = "需要等待后重新观察倒计时"; break }
                when (watch.step(cur.hash, action)) {
                    MikaLoopWatch.Verdict.STOP -> { why = "连着 ${watch.streak} 次做同一件事没有进展"; note = watch.note; break }
                    MikaLoopWatch.Verdict.NOTE -> { note = watch.note }
                    MikaLoopWatch.Verdict.FINE -> {}
                }
                bounce.add(action)?.let { bounced = it; why = it; break }
                bounce.note?.let { note = it }
                // 用户拒绝过的按钮：连做几步里也不许再点（单步路径有这道检查，这里原先没有，模型改用 steps 报 risk=none 就绕过了）
                if (action is MikaAction.Tap && denials.blocks(action, cur.packageName, cur)) {
                    log += "${action.describe()}：用户刚拒绝过这个按钮，没有点"
                    why = "第 ${i + 1} 步「${action.label.trim().ifBlank { st.describe() }}」用户刚拒绝过，这一件任务里不能再点"
                    break
                }
                when (val v = PhoneGuard.checkMika(action, cur)) {
                    PhoneGuard.Verdict.Ok -> {}
                    is PhoneGuard.Verdict.Handoff -> { handoffQuestion = v.reason; handoffMove = true; return null }
                    is PhoneGuard.Verdict.NeedsApproval -> {
                        // 模型没给 risk 的这一步照样走审批（付款除外，付款要单独一步走付款流程）；有 risk 的审批类仍是停下让它单独回
                        if (v.source != PhoneGuard.RiskSource.MISSING || v.risk == RiskClass.MONEY) {
                            why = "第 ${i + 1} 步「${v.label}」要用户审批，没做；要做就单独回这一步"; break
                        }
                        link.approvalAction = action.toString()
                        val ap = try { askApproval(v, cur) } catch (e: Exception) {
                            log += "approval: ${e.message ?: e.javaClass.simpleName}"
                            why = phoneText(R.string.phone_step_approval_failed)
                            break
                        }
                        denials.record(action, cur.packageName, ap, cur)
                        if (!ap.allowed) { why = "第 ${i + 1} 步「${v.label}」${ap.refusal()}，没做"; break }
                        notices += phoneText(R.string.phone_step_approved, v.label)
                    }
                }
                val tAct0 = now()
                var r = try { port.act(action, cur) } catch (e: Exception) {
                    log += "action: ${e.message ?: e.javaClass.simpleName}"
                    ActResult(false, false)
                }
                if (r.handoff != null) {
                    trace.step(step, cur.hash, st.describe(), null, "needs_user", now() - t0)
                    handoffQuestion = r.handoff
                    handoffMove = action is MikaAction.Type || action is MikaAction.Clear
                    return null
                }
                val settled = if (r.ok) Settle.await(port.watchTree(cur.hash), null, { null }, now, sleep, cfg = req.settle) else null
                if (settled != null) r = r.copy(changed = r.changed || settled.changed, settleMs = settled.ms)
                val tEnd = now()
                val t = if (i == 0) StepTiming.of(tRead, tModel, 0, tEnd - tAct0, r.settleMs, chars, link.lastTiming)
                    else StepTiming.of(tObs - t0, 0, 0, tEnd - tAct0, r.settleMs, 0, emptyMap())
                val effect = record(step, cur, action, st.describe(), null, r, t + mapOf("batch" to (i + 1).toLong(), "settle_by" to (settled?.by ?: "none")), tEnd - t0)
                lines += "${i + 1}. ${st.describe()} → $effect" + (r.message?.let { "（$it）" } ?: "")
                step++
                if (effect == "failed") { why = "第 ${i + 1} 步没做成"; break }
                if (effect == "unconfirmed") { why = "第 ${i + 1} 步已经发出去、结果没确认，可能已经做了：先看屏，不要原样重复"; break }
                val expect = st.expect
                val gone = st.expectGone
                if (expect != null || gone != null) {
                    val deadline = now() + st.timeoutMs
                    var seen = port.observe()
                    while ((expect != null && !BatchTarget.has(expect, seen)) || (gone != null && BatchTarget.has(gone, seen))) {
                        if (now() >= deadline || stop.requested != null || seen.packageName != snap0.packageName) break
                        sleep(EXPECT_POLL_MS)
                        seen = port.observe()
                    }
                    val met = (expect == null || BatchTarget.has(expect, seen)) && (gone == null || !BatchTarget.has(gone, seen))
                    if (!met) { why = "第 ${i + 1} 步之后等了 ${st.timeoutMs / 1000} 秒没等到「${expect ?: "「$gone」消失"}」"; break }
                }
            }
            val done = lines.size
            val text = "steps 做了 $done/${steps.size} 步：" + lines.joinToString("；") + (why?.let { "。停下：$it，后面的没做" } ?: "")
            return done to text
        }

        var step = 0
        while (step < limit) {
            step++
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            stall.excluding { port.holdForCall(stop) }?.let { feedback = listOfNotNull(feedback, it).joinToString("\n") }
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            if (stall.stalled) {
                log += "${StallClock.LIMIT_MS / 60_000} 分钟没有新进展，收尾"
                return result("failed", step - 1, message = StallClock.stuckLine(where(), step - 1))
                    .copy(stuck = true, noFallback = true)
            }
            val t0 = now()
            val snap = port.observe()
            val tRead = now()
            snap.packageName?.let { appName = port.appLabel(it)?.let(::phoneAppName) ?: appName }
            if (limit - step + 1 == WRAP_WARN && note == null) note = MikaPrompt.budget(WRAP_WARN)
            if (canLook && NodeSparse.fewChars(snap) && shots.known(snap.packageName)) {
                log += "这个 App 之前就要看截图，换截图模式"
                return result(PhoneEngines.FALLBACK, step - 1, message = phoneText(R.string.phone_step_retry_image))
            }
            sparse = if (canLook && NodeSparse.sparse(snap)) sparse + 1 else 0
            if (sparse >= NodeSparse.STEPS) {
                log += "节点树读不全，换截图模式"
                shots.mark(snap.packageName)
                return result(PhoneEngines.FALLBACK, step - 1, message = phoneText(R.string.phone_step_sparse, sparse))
            }
            blanks = if (opened && NodeSparse.blank(snap)) blanks + 1 else 0
            if (canLook && blanks >= NodeSparse.EMPTY_AFTER_OPEN) {
                log += "读树一直为空，换截图模式"
                shots.mark(snap.packageName)
                return result(PhoneEngines.FALLBACK, step - 1, message = phoneText(R.string.phone_step_blank, blanks))
            }
            val obs = "user" to MikaPrompt.observation(step, snap, feedback, note)
            turns += obs
            note = null
            feedback = null
            view += obs
            if (view.sumOf { it.second.length } > VIEW_BUDGET) { view.clear(); view += prune(turns) }
            val asked = view.toList()
            val text = try {
                ask(asked)
            } catch (e: Exception) {
                log += "model: ${e.message ?: e.javaClass.simpleName}"
                return result("failed", step - 1, message = ModelRetry.failureMessage(e)).copy(noFallback = stop.requested == null)
            }
            val tModel = now()
            val chars = system.length + asked.sumOf { it.second.length }
            link.lastInline?.let { kn -> // Core 把 App 知识接在了这一屏后面：历史里照样记上，下一次前缀和这次一样
                turns[turns.size - 1] = obs.first to "${obs.second}\n\n$kn"
                view[view.size - 1] = turns.last()
            }
            turns += "assistant" to text
            view += "assistant" to text
            MikaAction.page(text)?.let { page = it }
            val action = MikaAction.parse(text)
            if (action == null) {
                trace.step(step, snap.hash, "unparsed", null, "parse_error", now() - t0)
                planFailed(step, "上一条回复不是合法的 JSON 动作；只回一个 JSON 对象，action 取回复格式里列出的动作。")?.let { return it }
                continue
            }
            if (action is MikaAction.Wait) {
                stop.race { sleep(action.ms) }
                stop.requested?.let { return result("stopped", step, message = it) }
                trace.timed(step, snap.hash, action.describe(), null, "waited", now() - t0,
                    StepTiming.of(tRead - t0, tModel - tRead, 0, now() - tModel, now() - tModel, chars, link.lastTiming) + ("wait" to action.ms))
                feedback = "已等待，重新观察倒计时是否结束；数字或画面变化不代表结束"
                continue
            }
            when (action) {
                is MikaAction.Done -> {
                    trace.step(step, snap.hash, action.describe(), null, "done", now() - t0)
                    waitUser(step, AskKind.DONE, action.answer, emptyList(), move = false, result("done", step, answer = action.answer))?.let { return it }
                    continue
                }
                is MikaAction.AskUser -> {
                    trace.step(step, snap.hash, action.describe(), null, "ask", now() - t0)
                    waitUser(step, AskKind.ASK, action.question, action.options, move = false, result("needs_user", step, question = action.question))?.let { return it }
                    continue
                }
                is MikaAction.HandToUser -> {
                    if (canLook && NodeSparse.blank(snap) && (opened || !snap.emptyScreen)) { // 屏上一个字都读不到时说要交给用户，多半是读不到而不是真要用户：先换截图模式看一眼
                        log += "读不到屏幕时要交给用户，先换截图模式"
                        shots.mark(snap.packageName)
                        return result(PhoneEngines.FALLBACK, step, message = phoneText(R.string.phone_step_handover_image))
                    }
                    trace.step(step, snap.hash, action.describe(), null, "handover", now() - t0)
                    waitUser(step, AskKind.HANDOVER, action.reason, emptyList(), move = true,
                        result("needs_user", step, question = action.reason).copy(handover = true))?.let { return it }
                    continue
                }
                is MikaAction.Infeasible -> return result("infeasible", step, message = action.reason)
                is MikaAction.Look -> {
                    log += "节点树里找不到目标，换截图模式：${action.reason.take(80)}"
                    if (canLook) {
                        if (NodeSparse.fewChars(snap)) shots.mark(snap.packageName)
                        return result(PhoneEngines.FALLBACK, step, message = phoneText(R.string.phone_step_look_image))
                    }
                    feedback = "这次没有截图模式，只能按元素表操作；元素表里确实没有就换路径，或用 infeasible 说明看到了什么。"
                    continue
                }
                is MikaAction.Steps -> {
                    val b = batch(step, snap, action.steps, tRead - t0, tModel - tRead, chars)
                    if (b == null) {
                        log += "连做几步时停下，交给用户检查当前页面"
                        val q = handoffQuestion.orEmpty()
                        waitUser(step, AskKind.HANDOVER, q, emptyList(), move = handoffMove, result("needs_user", step, question = q).copy(handover = handoffMove))?.let { return it }
                        continue
                    }
                    val (done, said) = b
                    step += maxOf(done, 1) - 1
                    bounced?.let { return result("infeasible", step, message = it) }
                    feedback = said
                    if (done > 0) failures = 0
                    else planFailed(step, "$said。换个做法，或一步一步来。")?.let { return it }
                    stop.requested?.let { return result("stopped", step, message = it) }
                    continue
                }
                else -> {}
            }
            when (watch.step(snap.hash, action)) {
                MikaLoopWatch.Verdict.STOP -> {
                    val why = phoneText(R.string.phone_step_repeat, watch.streak, action.said())
                    return wrapUp(step, why, result("failed", step, message = why))
                }
                MikaLoopWatch.Verdict.NOTE -> note = watch.note
                MikaLoopWatch.Verdict.FINE -> {}
            }
            bounce.add(action)?.let { return result("infeasible", step, message = it) }
            bounce.note?.let { note = it }
            var risk: String? = null
            var approvedAction: MikaAction? = null
            var approvedSnap: ScreenSnapshot? = null
            val tApprove0 = now()
            if (action is MikaAction.Tap && denials.blocks(action, snap.packageName, snap)) {
                trace.step(step, snap.hash, action.describe(), null, "denied", now() - t0)
                log += "${action.describe()}：用户刚拒绝过这个按钮，没有点"
                if (denials.hit() >= UserDenials.GIVE_UP) return result("needs_user", step, question = phoneText(R.string.phone_step_declined, action.label.trim().ifBlank { phoneText(R.string.phone_step_button) }))
                feedback = denials.feedback(action)
                continue
            }
            when (val v = PhoneGuard.checkMika(action, snap)) {
                is PhoneGuard.Verdict.Handoff -> {
                    trace.step(step, snap.hash, action.describe(), null, "handover", now() - t0)
                    waitUser(step, AskKind.HANDOVER, v.reason, emptyList(), move = true,
                        result("needs_user", step, question = v.reason).copy(handover = true))?.let { return it }
                    continue
                }
                is PhoneGuard.Verdict.NeedsApproval -> {
                    risk = v.risk.wire
                    val ap = try {
                        link.approvalAction = action.toString()
                        askApproval(v, snap)
                    } catch (e: Exception) {
                        log += "approval: ${e.message ?: e.javaClass.simpleName}"
                        return result("failed", step, message = phoneText(R.string.phone_step_approval_failed))
                    }
                    denials.record(action, snap.packageName, ap, snap)
                    if (!ap.allowed) {
                        trace.step(step, snap.hash, action.describe(), risk, "denied", now() - t0)
                        feedback = ap.feedback(v.label)
                        log += "${action.describe()}：${ap.refusal()}"
                        continue
                    }
                    notices += phoneText(R.string.phone_step_approved, v.label)
                    // 审批最长等十来分钟，页面可能已经变了：按批准那一屏的元素在新屏上找回再点，找不到或风险变了就不点（S15-F1）
                    when (val again = reLocate(action, snap, v.risk)) {
                        is Relocated.Act -> { approvedAction = again.action; approvedSnap = again.snap }
                        is Relocated.Skip -> {
                            trace.step(step, snap.hash, action.describe(), risk, "stale", now() - t0)
                            log += "${action.describe()}：${again.why}"
                            feedback = "审批期间页面变了，没有点：${again.why}。先看这一屏再决定，不要原样重复"
                            continue
                        }
                    }
                }
                PhoneGuard.Verdict.Ok -> {}
            }
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            val actOn = approvedSnap ?: snap
            val toDo = approvedAction ?: action
            approvedAction = null; approvedSnap = null
            val tAct0 = now()
            var r = try { port.act(toDo, actOn) } catch (e: Exception) {
                log += "action: ${e.message ?: e.javaClass.simpleName}"
                ActResult(false, false)
            }
            if (r.handoff != null) {
                trace.step(step, snap.hash, action.describe(), risk, "needs_user", now() - t0)
                log += "${action.describe()} → 交给用户检查当前页面"
                val move = action is MikaAction.Type || action is MikaAction.Clear
                waitUser(step, AskKind.HANDOVER, r.handoff, emptyList(), move = move, result("needs_user", step, question = r.handoff).copy(handover = move))?.let { return it }
                continue
            }
            val settled = if (r.ok) Settle.await(port.watchTree(actOn.hash), null, { null }, now, sleep, cfg = req.settle) else null
            if (settled != null) r = r.copy(changed = r.changed || settled.changed, settleMs = settled.ms)
            val tEnd = now()
            if (r.ok && (action is MikaAction.OpenApp || action is MikaAction.OpenLink)) {
                opened = true
            }
            val effect = record(step, actOn, toDo, toDo.describe(), risk, r,
                StepTiming.of(tRead - t0, tModel - tRead, tAct0 - tApprove0, tEnd - tAct0, r.settleMs, chars, link.lastTiming) + mapOf("settle_by" to (settled?.by ?: "none"), "tree_ms" to (tRead - t0), "shot_ms" to 0L), tEnd - t0)
            val detail = r.message?.let { "；$it" } ?: ""
            when (effect) {
                "done" -> { failures = 0; feedback = "done（界面变了）$detail" }
                // 已发出、没确认：不算规划失败，也不让模型原样再来一次（付款 / 发送按钮上再点一次就是重复）
                "unconfirmed" -> feedback = "unconfirmed：动作已经发出去，但没确认结果$detail。可能已经做了，先看这一屏再决定，不要原样重复。"
                "failed" -> planFailed(step, "failed：动作没执行成功$detail。换个元素或做法。")?.let { return it }
                else -> planFailed(step, "no_effect：界面没有变化$detail。不要原样重复。")?.let { return it }
            }
        }
        // 两种语言都保留主机识别续做所需的步数上限字样。
        val why = phoneText(R.string.phone_step_limit, maxSteps)
        return wrapUp(limit, why, result("failed", limit, message = phoneText(R.string.phone_step_limit_incomplete, maxSteps)))
    }

    /** 批准之后要不要点、点哪个：[Act] 照这个动作在这一屏上做；[Skip] 不点，[why] 写进给模型的反馈。 */
    internal sealed class Relocated {
        data class Act(val action: MikaAction, val snap: ScreenSnapshot) : Relocated()
        data class Skip(val why: String) : Relocated()
    }

    /**
     * 送过审的那一步在批准后重读一屏（S15-F1）：没变就照原样点；变了用连做几步的同一个 [resolve] 在新屏上找回同一个元素，
     * 再跑一遍护栏——找不到（同角色同名字的元素没了，例如同位置换成了「立即支付」）、换了 App、要交给用户、或风险类别和批准的不一样，都不点。
     * 护栏的风险只看模型报的 risk、不读按钮字（M62），所以「同位置变成付款按钮」靠的是按名字找不回原元素。
     * 只对送过审的那一步做，普通动作不多读这一次树。
     */
    internal suspend fun reLocate(action: MikaAction, approvedOn: ScreenSnapshot, approvedRisk: RiskClass): Relocated {
        val cur = runCatching { port.observe() }.getOrElse { return Relocated.Skip("批准后读不到屏幕") }
        if (cur.hash == approvedOn.hash) return Relocated.Act(action, approvedOn)
        if (cur.packageName != approvedOn.packageName) return Relocated.Skip("换了 App（现在前台是 ${cur.packageName ?: "读不到"}）")
        val target = resolve(MikaAction.Step(action), approvedOn, cur, first = false)
            ?: return Relocated.Skip("「${action.describe()}」在这一屏上找不到了")
        return when (val v = PhoneGuard.checkMika(target, cur)) {
            PhoneGuard.Verdict.Ok -> Relocated.Act(target, cur)
            is PhoneGuard.Verdict.Handoff -> Relocated.Skip(v.reason.ifBlank { "这一屏要用户自己处理" })
            is PhoneGuard.Verdict.NeedsApproval ->
                if (v.risk == approvedRisk) Relocated.Act(target, cur) else Relocated.Skip("这一屏上同一个元素变成了「${v.label}」（${v.risk.wire}），和批准的不是一类")
        }
    }

    /** 连做几步的一步要点 / 输 / 滚的元素换成这一屏 [cur] 上的 ref；[first] 第一步还在模型看到的那一屏上。找不到为 null。 */
    private fun resolve(st: MikaAction.Step, seen: ScreenSnapshot, cur: ScreenSnapshot, first: Boolean): MikaAction? {
        val a = st.action
        if (st.text != null && a is MikaAction.Tap && a.ref == null) {
            val e = BatchTarget.byText(st.text, cur) ?: return null
            return a.copy(ref = e.ref, label = a.label.ifBlank { e.name })
        }
        if (first) return a
        fun moved(ref: String?): String? = ref?.let { r -> seen.element(r)?.let { BatchTarget.same(it, cur)?.ref } }
        return when (a) {
            is MikaAction.Tap -> if (a.ref == null) a else moved(a.ref)?.let { a.copy(ref = it) }
            is MikaAction.Type -> if (a.ref == null) a else moved(a.ref)?.let { a.copy(ref = it) }
            is MikaAction.Clear -> if (a.ref == null) a else moved(a.ref)?.let { a.copy(ref = it) }
            is MikaAction.Scroll -> if (a.ref == null) a else moved(a.ref)?.let { a.copy(ref = it) }
            else -> a
        }
    }

    /** 压缩：只留最近 KEEP_TURNS 条；更早的屏幕换成一句占位，保住模型输入的大小。 */
    private fun prune(turns: List<Pair<String, String>>): List<Pair<String, String>> {
        val recent = turns.takeLast(KEEP_TURNS)
        var screens = 0
        return recent.asReversed().map { (role, content) ->
            if (role == "user" && ++screens > KEEP_SCREENS) role to (content.lineSequence().first() + "（这一屏已省略）") else role to content
        }.asReversed().let { if (it.first().first == "assistant") it.drop(1) else it }
    }
}
