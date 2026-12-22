// 手机任务「在哪块屏上做」的唯一决策（纯函数，穷举测试：android/app/src/test/java/dev/yoli/pam/hands/ScreenPolicyTest.kt）。
// 之前的规则散在四处：PhoneTaskCommands 里 shellReady()/ForegroundApps 定 foreground、AgentScreen.open 失败后 toForeground 静默回退、
// mainConsent 只在「2 分钟内碰过屏」时才问、换引擎沿用同一块屏——结果是没有后台屏能力（助手没起 / 没配对）时任务静默落在用户正在用的主屏上，
// 说明和开启路径一句没有（11-19 真机：携程任务落在用户正在看的 App 上）。现在所有要去主屏的路径都过 [ScreenPolicy.decide]：
//   - 后台屏能用、这个 App 也能在后台屏上做 → [Decision.Virtual]；
//   - 要去主屏：用户已同意（[Consent.GRANTED]，含 Core 带来的同意有效期内的继承） → [Decision.Main]；
//     用户没同意：只有「手机灭屏 / 锁着」且不是付款类的任务才能先上主屏（[MainBasis.AWAY]，用户回来时由 [ScreenGate] 再判一次）；其余一律先问同意（[Decision.AskConsent]）；
//     用户明确说了不 → 拒绝并说明和开启路径（[Decision.Refuse]），不再自己等「他不碰屏 2 分钟」就占主屏。
// 「用户碰没碰屏」的检测（MainShare.Presence.idle / userEvent）不变，只是多一个粗分类 [UserState] 当输入。
package dev.yoli.pam.hands

enum class HelperState {
    /** 有后台屏能力：助手在跑，或配对过、可以拉起（拉起 / 建屏失败时用 [DISPLAY_FAILED] 重判） */
    READY,
    /** 没有：助手没起 / 没配对 / 系统太旧 */
    NONE,
    /** 有助手，但这次后台屏没建出来 */
    DISPLAY_FAILED,
}

enum class UserState {
    /** 亮屏没锁，[MainShare.IDLE_MS] 内碰过屏 */
    ACTIVE,
    /** 亮屏没锁，没碰屏（在看视频 / 读文章 / 放着）：屏幕仍是他的 */
    SCREEN_ON_IDLE,
    /** 灭屏或锁着 */
    AWAY,
}

enum class Consent {
    /** 没问过 / 没有有效的 */
    NONE,
    /** 点了「现在可以」，或 Core 带来的上次同意还在有效期内 */
    GRANTED,
    /** 明确说了等一等 / 不行 */
    DECLINED,
}

enum class TaskKind {
    NORMAL,
    /** 要下单付款（Core 派任务时 intent=buy） */
    PAY;

    companion object {
        fun of(intent: String?): TaskKind = if (intent?.trim()?.lowercase() == "buy") PAY else NORMAL
    }
}

/** 为什么要去主屏。 */
enum class ScreenReason(val code: String) {
    NO_HELPER("no_helper"),
    DISPLAY_FAILED("display_failed"),
    MAIN_ONLY_APP("main_only_app"),
}

enum class MainBasis { CONSENT, AWAY }

sealed class Decision {
    object Virtual : Decision()
    data class Main(val basis: MainBasis, val reason: ScreenReason) : Decision()
    data class AskConsent(val reason: ScreenReason) : Decision()
    data class Refuse(val reason: ScreenReason) : Decision()

    /** 给 Core 的结构化记号（phone.task 结果的 screen_policy）：模型 / 卡片据此照实说，不靠解析文案。 */
    fun code(): Pair<String, String?> = when (this) {
        Virtual -> "virtual" to null
        is Main -> "main_${basis.name.lowercase()}" to reason.code
        is AskConsent -> "ask_consent" to reason.code
        is Refuse -> "refuse" to reason.code
    }
}

data class ScreenInput(
    val helper: HelperState,
    /** 这个 App 在后台屏上做不了（微信这类整窗防截屏，或真机学到的黑屏名单） */
    val mainOnlyApp: Boolean,
    val user: UserState,
    val consent: Consent,
    val kind: TaskKind,
)

object ScreenPolicy {
    fun decide(i: ScreenInput): Decision {
        if (i.helper == HelperState.READY && !i.mainOnlyApp) return Decision.Virtual
        val reason = reasonOf(i)
        val awayOk = i.user == UserState.AWAY && i.kind == TaskKind.NORMAL
        return when (i.consent) {
            Consent.GRANTED -> Decision.Main(MainBasis.CONSENT, reason)
            Consent.DECLINED -> if (awayOk) Decision.Main(MainBasis.AWAY, reason) else Decision.Refuse(reason)
            Consent.NONE -> if (awayOk) Decision.Main(MainBasis.AWAY, reason) else Decision.AskConsent(reason)
        }
    }

    fun reasonOf(i: ScreenInput): ScreenReason = when {
        i.mainOnlyApp -> ScreenReason.MAIN_ONLY_APP
        i.helper == HelperState.DISPLAY_FAILED -> ScreenReason.DISPLAY_FAILED
        else -> ScreenReason.NO_HELPER
    }

    fun userState(interactive: Boolean, locked: Boolean, now: Long, lastUser: Long): UserState = when {
        !interactive || locked -> UserState.AWAY
        MainShare.Presence.idle(now, interactive, locked, lastUser) -> UserState.SCREEN_ON_IDLE
        else -> UserState.ACTIVE
    }

    /** 点了同意 / 说了「等」之类的回答 → 同意状态（回答不是文字，例如被停 / Core 不认问句，按没同意算）。 */
    fun consentOf(answer: String?): Consent = when {
        answer == null -> Consent.NONE
        MainShare.Presence.consented(answer) -> Consent.GRANTED
        else -> Consent.DECLINED
    }

    // ── 用户看得到的话：固定句子，叫法按术语表（「手机后台屏」；不出现内部术语、不用「配对码」）。开启路径是设置里「权限 › 手机操作」那一行。 ──
    const val ENABLE_PATH = "到「设置 › 权限 › 手机操作」完成开启后，这类任务就在手机后台屏上做，不占用你的屏幕"

    fun askText(r: ScreenReason): String = when (r) {
        ScreenReason.NO_HELPER -> "手机后台屏还没开启，这件事只能占用你正在用的屏幕来做，现在可以吗？（$ENABLE_PATH）"
        ScreenReason.DISPLAY_FAILED -> "手机后台屏这次没能建起来，这件事只能占用你正在用的屏幕来做，现在可以吗？"
        ScreenReason.MAIN_ONLY_APP -> "这个 App 不能在手机后台屏上做，要占用你的屏幕，现在可以吗？"
    }

    /** 带上是哪个 App、为什么的询问句；[why] 为 null（不知道哪个 App）退回 [askText]。学到的那种说明怎么重置，用户才知道这条记录能改。 */
    fun askText(r: ScreenReason, why: ForegroundApps.Why?): String = when {
        r != ScreenReason.MAIN_ONLY_APP || why == null -> askText(r)
        why.learned -> "「${why.app}」之前在手机后台屏上打开时画面是黑的，所以这次先问你：要占用你正在用的屏幕来做，现在可以吗？（记录 3 天后自动作废，也可以在「设置 › 权限」里重置）"
        else -> "「${why.app}」在手机后台屏上会被系统防截屏、看不到画面，只能占用你正在用的屏幕来做，现在可以吗？"
    }

    fun refuseText(r: ScreenReason): String = when (r) {
        ScreenReason.NO_HELPER -> "Familiar 没有占用你的屏幕：手机后台屏还没开启。$ENABLE_PATH；或者回一句「现在可以」，这次先在屏幕上做。"
        ScreenReason.DISPLAY_FAILED -> "Familiar 没有占用你的屏幕：手机后台屏这次没能建起来。稍后再试一次，或者回一句「现在可以」，这次先在屏幕上做。"
        ScreenReason.MAIN_ONLY_APP -> "Familiar 没有占用你的屏幕：这个 App 只能在屏幕前台做。等你空下来，回一句「现在可以」我就开始。"
    }
}

/**
 * 在主屏上做的这件任务每一步动手前再过一遍：开始时凭「手机灭屏 / 锁着」先上了主屏（[MainBasis.AWAY]）、没有用户同意，
 * 他回来用手机了就不能接着占他的屏——先问；他说不就停下。有同意的（[MainBasis.CONSENT]）不再问。
 */
class ScreenGate(
    private val reason: ScreenReason,
    private val kind: TaskKind,
    consent: Consent,
    /** 问「要占用你的屏幕，现在可以吗」，返回他的回答文字；没回 / 被停 / Core 不认问句返回 null */
    private val ask: suspend (ScreenReason) -> String?,
) {
    @Volatile var consent: Consent = consent
        private set

    /** 返回 null：可以接着动手；非 null：要停下的话（用户可见）。 */
    suspend fun check(user: UserState): String? {
        if (consent == Consent.GRANTED) return null
        val d = ScreenPolicy.decide(ScreenInput(HelperState.NONE, mainOnlyApp = reason == ScreenReason.MAIN_ONLY_APP, user = user, consent = consent, kind = kind)
            .let { if (reason == ScreenReason.DISPLAY_FAILED) it.copy(helper = HelperState.DISPLAY_FAILED) else it })
        return when (d) {
            is Decision.Main, Decision.Virtual -> null
            is Decision.Refuse -> ScreenPolicy.refuseText(d.reason)
            is Decision.AskConsent -> {
                consent = ScreenPolicy.consentOf(ask(d.reason))
                if (consent == Consent.GRANTED) null else ScreenPolicy.refuseText(d.reason)
            }
        }
    }
}
