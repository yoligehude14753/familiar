// 系统选择器分级兜底（pick-resilience，W5-B2；K20 P1 修复见 ui/PickStates.kt 文件头）。手机「传不了图片」的断点不在上传链路，而在系统文件选择器（DocumentsUI）：
// 某个第三方 DocumentsProvider 的 queryRoots 回 null cursor → ProvidersCache NPE → 列表画得出来，但点图不响应、连 result 都不回。
// 这种故障用户清系统数据都不一定修得回来（坏 provider 不止一个），所以产品侧要有**不经过那条栈**的备用入口，并且失败必须说得出来。
//
// 三档（任一档失败自动降级到下一档，全程让用户看得见走了哪条）：
//   一档 文档选择器：ActivityResultContracts.OpenDocument / OpenMultipleDocuments（SAF，支持任意文件）；
//   二档 相册入口：API 33+（或装了照片选择器模块）走 MediaStore.ACTION_PICK_IMAGES；否则 ACTION_PICK + MediaStore.Images.Media.EXTERNAL_CONTENT_URI。
//        这条路不经过 DocumentsUI 的 provider 栈，正好绕过上面那类故障；只交图片；
//   三档 如实说清：PickFailDialog（「系统文件选择器没响应」+ 重试 / 换入口 / 取消）或一句可读提示，不再出现「点了没反应」。
//
// 「这一档失败」怎么判（三条，都不靠猜；命中任一条就降级）：
//   a) launch() 同步抛异常（ActivityNotFoundException / SecurityException / 其他 RuntimeException）；
//   b) 交回来的是**空结果**（见 ui/PickStates.kt 的三态：EMPTY ≠ CANCELED）；
//   c) 交回来的地址读不了（openInputStream 直接抛；有的图库 / provider 给的是没带读权限的地址）。
//   用户自己按返回键取消（RESULT_CANCELED 且没有 data）不算失败：不降级、不打扰。
//   ★ K20（MIUI 12.5.6）：点相册 → 勾一张 → 确定，本 App 收到的是 RESULT_CANCELED + null，旧代码当取消静默掉了。
//     2026-12-14 在真机上量清楚（真值表见 ui/PickStates.kt 文件头）：MIUI 图库**确实** setResult(RESULT_OK, clipData=1 uri)，
//     是**系统 chooser 转交时把结果吞掉了**。所以相册档现在优先写显式组件直连（不再让系统插 chooser），
//     吞掉这条路只有在「应答者不唯一」时才会走到，那时用过程证据判 EMPTY：降级一次到文档选择器。
//   ★ 时间不再参与判据：以前「拉起后 600 ms 内回来且没结果」当没起来，MIUI 的「确定」可能很快回来，按时间判会误判。
//
// 走过哪条路让用户看得见：降级当场一条 snackbar（「系统文件选择器没响应，已改用相册入口」）；附件菜单底部一行小字记住上次走的路；
// 两条都不通才弹三档对话框。上次坏掉的那一档会记住（同一台手机的坏组件不会自己好），下次排到最后，不让用户再撞一次。
//
// 好手机上怎么验兜底（debug 包）：见 [PickRoute] 的 pick_tier / pick_fail 两个 adb 开关。
package dev.yoli.pam.ui

import android.content.Context
import android.content.ComponentName
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContract
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import dev.yoli.pam.BuildConfig
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** 档位 + 上次哪档不通（只存本机 SharedPreferences，不进 Core）。档位常量在 [PickTier]。 */
object PickRoute {
    const val AUTO = PickTier.AUTO
    const val DOC = PickTier.DOC
    const val ALBUM = PickTier.ALBUM

    /** 调试用：两档都假装坏掉 */
    private const val ALL_FAIL = -1

    private const val FILE = "pick_resilience"
    private fun sp(c: Context) = c.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    /** 给提示用的档名（「系统文件选择器」/「相册入口」） */
    fun name(tier: Int): String = tr(if (tier == ALBUM) R.string.pick_tier_album else R.string.pick_tier_doc)

    @Volatile private var albumOneNoted = false

    /** 「这台手机的相册入口一次只能选一张」整个进程只说一次（Android 12 及以下 ACTION_PICK 不带多选） */
    fun takeAlbumOneNotice(): Boolean = if (albumOneNoted) false else { albumOneNoted = true; true }

    fun lastOk(c: Context): Int = sp(c).getInt("last_ok", AUTO)
    fun lastFail(c: Context): Int = sp(c).getInt("last_fail", AUTO)
    /** 这一档成功了：记住它；只有「上次坏掉的那一档」自己恢复了才把失败记录清掉（菜单小字留到那时候，用户才知道现在为什么换了入口） */
    fun noteOk(c: Context, tier: Int) {
        val e = sp(c).edit().putInt("last_ok", tier)
        if (lastFail(c) == tier) e.putInt("last_fail", AUTO)
        e.apply()
    }
    fun noteFail(c: Context, tier: Int) { sp(c).edit().putInt("last_fail", tier).putInt("last_ok", AUTO).apply() }

    /** 附件菜单底部那行小字：上次哪条没响应、现在走哪条；没出过事就是 null（不占地方） */
    fun hint(c: Context): String? {
        val bad = lastFail(c)
        if (bad != DOC && bad != ALBUM) return null
        return tr(R.string.pick_menu_hint_fmt, name(bad), name(if (bad == DOC) ALBUM else DOC))
    }

    // ---- 调试覆盖（只在 debug 包生效）：好手机上不用把系统弄坏，也能看见降级和第三档 ----
    //   强制先走某一档（真机上验两档都通、验菜单小字）：
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_tier doc
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_tier album
    //   假装某一档坏掉（走的代码路径与真失败完全一样：launch 抛异常那条），看自动降级 + 第三档对话框：
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_fail doc
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_fail all
    //   清掉（回到正常）：
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_tier auto --es pick_fail none
    fun debugTier(c: Context): Int = if (BuildConfig.DEBUG) sp(c).getInt("debug_tier", AUTO) else AUTO
    fun debugFail(c: Context): Int = if (BuildConfig.DEBUG) sp(c).getInt("debug_fail", AUTO) else AUTO

    fun setDebugTier(c: Context, v: String?) {
        val t = when (v?.trim()?.lowercase()) {
            "doc", "1" -> DOC
            "album", "2" -> ALBUM
            else -> AUTO
        }
        sp(c).edit().putInt("debug_tier", t).apply()
    }

    /** doc / album / all（两档都坏）/ 其它 = 清掉 */
    fun setDebugFail(c: Context, v: String?) {
        val t = when (v?.trim()?.lowercase()) {
            "doc", "1" -> DOC
            "album", "2" -> ALBUM
            "all", "3", "-1" -> ALL_FAIL
            else -> AUTO
        }
        sp(c).edit().putInt("debug_fail", t).apply()
    }

    /** 这一档要不要假装坏掉（调试；simulateFail 与真失败走同一条降级代码） */
    fun simulatedFail(c: Context, tier: Int): Boolean {
        val f = debugFail(c)
        return f == ALL_FAIL || f == tier
    }

    // ---- 调试：假装某一档「交回一次空结果」（EMPTY ≠ CANCELED 那条路，见 ui/PickStates.kt）----
    //   这台 K20 上 MIUI 图库交回的是正常结果，空结果复现不出来；验降级链只能用开关：
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_empty album   ← 相册交回空结果 → 降级到文档选择器
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_empty doc     ← 文档选择器交回空结果
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_empty all     ← 两档都空 → 走到底的那句提示
    //     adb shell am start -n dev.yoli.pam/.MainActivity --es pick_empty none    ← 清掉
    fun debugEmpty(c: Context): Int = if (BuildConfig.DEBUG) sp(c).getInt("debug_empty", AUTO) else AUTO

    fun setDebugEmpty(c: Context, v: String?) {
        val t = when (v?.trim()?.lowercase()) {
            "doc", "1" -> DOC
            "album", "2" -> ALBUM
            "all", "3", "-1" -> ALL_FAIL
            else -> AUTO
        }
        sp(c).edit().putInt("debug_empty", t).apply()
    }

    /** parseResult 里拿不到 Context：拉起时把调试值缓存下来，交回结果时对照 */
    @Volatile internal var debugEmptyLive = AUTO

    internal fun noteDebugEmpty(c: Context) { debugEmptyLive = debugEmpty(c) }

    /** 这一档要不要假装交回空结果（只有 debug 包会是 true） */
    internal fun simulatedEmpty(tier: Int): Boolean =
        BuildConfig.DEBUG && (debugEmptyLive == ALL_FAIL || debugEmptyLive == tier)
}

/** 一条给用户看的提示。带 action 的可以点（snackbar 上带按钮），没有 action 的显示久一点。 */
class PickNotice(val text: String, val action: String? = null, val act: (() -> Unit)? = null)

/** 提示 → snackbar：有行动键就把按钮画出来（「重试」「换入口」），没有就长时间停在屏幕上 */
fun PickNotice.show(s: Snack) {
    s.show(text, action = action, long = action == null) { act?.invoke() }
}

/**
 * launcher 交回来的**原始字段**（不在这里判三态：判据要用「这次拉起会不会被插 chooser」「有没有离开过前台」
 * 这两条过程证据，它们住在 [PickFlow] 那边）。见 ui/PickStates.kt 文件头。
 */
class PickReturned(
    val resultCode: Int,
    val hasIntent: Boolean,
    val hasClip: Boolean,
    val uris: List<Uri> = emptyList(),
    /** 这次拉起前就注定会被系统插 chooser（应答者不唯一）：K20 上正是这条路会吞掉 MIUI 图库的结果 */
    val chooserRisk: Boolean = false,
    /** 调试开关 `pick_empty` 造出来的空结果（真机复现不出「被吞」时用它验降级链） */
    val forcedEmpty: Boolean = false,
)

/** 把 clipData 与 data 都收进来，原样往上报（不自己下「空 = 取消」的结论）。 */
private fun parsePick(tier: Int, resultCode: Int, intent: Intent?, chooserRisk: Boolean): PickReturned {
    // 调试开关：假装这一档交回空结果（真机上「被 chooser 吞掉」这条现在能真复现，见 ui/PickStates.kt 文件头）
    if (PickRoute.simulatedEmpty(tier)) return PickReturned(resultCode, intent != null, false, emptyList(), chooserRisk, forcedEmpty = true)
    val clip = intent?.clipData
    val uris = buildList {
        if (clip != null) for (i in 0 until clip.itemCount) clip.getItemAt(i)?.uri?.let { add(it) }
        if (isEmpty()) intent?.data?.let { add(it) }
    }
    return PickReturned(resultCode, intent != null, clip != null, uris, chooserRisk)
}

/**
 * 一次「拉起前就知道」的过程证据：这次会不会被系统插 chooser（见 ui/PickStates.kt 的 chooserRisk）。
 *
 * **为什么它不放在 contract 的字段里**（formal/android FINDINGS P1-2）：contract 实例是每次重组都新建的，
 * `ActivityResultRegistry.register(key, contract)` 登记的是当时那个实例，结果回来时 `doDispatch` 调它的 `parseResult`。
 * 写在实例上的字段跟着旧实例一起被丢掉，`parseResult` 读到新实例的构造默认值 `false`，
 * 「被 chooser 吞掉的确定」就被判成 CANCELED（静默、不降级、不提示）。证据挪到 remember 住的
 * [PickFlowState] 这一份（`PickFlowState.launch`），contract 换多少个实例都读同一份。
 */
internal class PickLaunchFacts {
    /**
     * true = 这次拉起会被系统插 chooser（应答者不唯一 / 解析不出应答者）。
     * `@Volatile`：createIntent（主线程，launcher.launch 里同步跑）写、parseResult（结果回调，主线程）读。
     */
    @Volatile internal var chooserRisk: Boolean = false
}

/**
 * 二档：相册入口。API 33+（或这台机装了照片选择器模块）走系统照片选择器 `MediaStore.ACTION_PICK_IMAGES`；
 * 否则退回 `ACTION_PICK` + `MediaStore.Images.Media.EXTERNAL_CONTENT_URI`，由图库 App 自己应答。
 * 两条都不经过 DocumentsUI 的 provider 栈 —— 这正是「选择器点图不响应」时还能走通的那条路。
 * 结果既可能是 clipData（多选），也可能是 data（单选），两种都收；**空结果单独成一态**，不混进取消。
 *
 * **不让系统 chooser 插在中间**（K20 实测，见 ui/PickStates.kt 文件头）：拉起前先定出应答者并写死组件直达
 * （偏好规则在 ui/PickAlbumTarget.kt：**先图库**，其次其它应答者，最后才是文件管理器；跳过系统 Resolver），
 * 结果路径上少一层转发。只有连应答者都定不出来时才退回隐式 Intent 让系统弹 chooser，那时记 [PickLaunchFacts.chooserRisk]，
 * 交给 [classifyPick] 用过程证据区分「被吞掉的确定」和「真取消」。
 *
 * **过程证据不挂在 contract 实例上**（formal/android FINDINGS P1-2，与 K20 真机证据吻合）：
 * `rememberLauncherForActivityResult(contract)` 拿 contract 实例参与组合；`ActivityResultRegistry.register(key, contract)`
 * 把这个实例登记进注册表，结果回来时由 `doDispatch` 调**登记时那个 contract** 的 `parseResult`。
 * 每次重组都新建 contract 实例 → 注册表里换成新实例 → `parseResult` 读到新实例的构造默认值（`chooserRisk = false`）
 * → 被 chooser 吞掉的「确定」（`rc=0 + null`）被判成 CANCELED → 静默、不降级、不提示。
 * 所以这条证据住在 remember 住的 [PickFlowState] 里（[PickLaunchFacts]），contract 换多少个实例都读同一份；
 * contract 本身也用 `remember(multiple)` 稳定住（与「multiple 变了要新实例」不冲突，没用 `remember(Unit)` 糊）。
 */
internal class AlbumImages(
    private val multiple: Boolean,
    /** 过程证据（这次会不会被系统插 chooser）：住在 remember 住的 [PickFlowState] 里，不在 contract 实例上 */
    private val launch: PickLaunchFacts,
) : ActivityResultContract<Unit, PickReturned>() {
    override fun createIntent(context: Context, input: Unit): Intent {
        val picker = Intent(MediaStore.ACTION_PICK_IMAGES).setType("image/*")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        // API 33+ 一定有；30–32 要看有没有装照片选择器模块（Play 系统更新下发的）
        if (Build.VERSION.SDK_INT >= 33 || picker.resolveActivity(context.packageManager) != null) {
            launch.chooserRisk = false // 照片选择器是系统唯一入口，不会弹 chooser
            if (multiple) picker.putExtra(MediaStore.EXTRA_PICK_IMAGES_MAX, MAX_PICKED)
            return picker
        }
        val pick = Intent(Intent.ACTION_PICK, MediaStore.Images.Media.EXTERNAL_CONTENT_URI)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            .apply { if (multiple) putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true) }
        // 直接点名应答者，别让系统 chooser 插在中间：K20 实测同一次勾选，直连拿到 uri、经 chooser 拿到
        // RESULT_CANCELED + null（见 ui/PickStates.kt 文件头）。这一档本来就是「相册入口」，
        // 点名图库（而不是让用户在 chooser 里再选一次）与它的定位一致；文件场景有文档选择器那一档。
        val target = albumTarget(context, pick)
        launch.chooserRisk = target == null // 连应答者都定不下来才真会弹 chooser
        if (target != null) pick.component = target
        return pick
    }

    override fun parseResult(resultCode: Int, intent: Intent?): PickReturned =
        parsePick(PickRoute.ALBUM, resultCode, intent, launch.chooserRisk)

    companion object {
        /** 与输入框附件上限一致（net/Uploads.MAX_COUNT），这里写常量免得 ui 层再依赖 net 层 */
        const val MAX_PICKED = 10
    }
}

/** `resolveActivity` 在「有多个应答者」时给的是系统 chooser 自己 —— 那说明这次一定会弹选择框。 */
private fun isSystemChooser(c: ComponentName): Boolean =
    c.className == "com.android.internal.app.ResolverActivity" ||
        c.className == "com.android.internal.app.ChooserActivity"

/**
 * 相册档直达哪个 Activity：候选来自 `queryIntentActivities(ACTION_PICK, 类型 image 通配)`，再按 ui/PickAlbumTarget.kt
 * 的偏好（图库 > 其它应答者 > 文件管理器）挑一个 —— **不是**照 PackageManager 的顺序取第一个。
 * K20 上那个顺序里 `com.android.fileexplorer` 排在 `com.miui.gallery` 前面（两者 priority / preferredOrder 都是 0，
 * PackageManager 只能按包名顺序列，见 ui/PickAlbumTarget.kt 文件头的真值表），照顺序取就会把用户送进「选择文件」，
 * 上一版正是这样落到 fileexplorer 的（`resolveActivity(flags=0)` 与 `firstOrNull { package != "android" }` 两条分支
 * 都收敛到同一个第一个候选）。查不到任何应答者时才返回 null：那时只能退回隐式 Intent，让系统弹 chooser
 * （调用方置 chooserRisk=true）。
 */
private fun albumTarget(context: Context, pick: Intent): ComponentName? {
    val pm = context.packageManager
    val all = runCatching { pm.queryIntentActivities(pick, 0) }.getOrDefault(emptyList())
    val candidates = all.mapNotNull { ri ->
        val ai = ri.activityInfo ?: return@mapNotNull null
        // 系统 chooser 自己不该被当成应答者写进 component（写进去等于绕回 chooser，结果再被吞一次）
        if (isSystemChooser(ComponentName(ai.packageName, ai.name))) return@mapNotNull null
        PickResponder(ai.packageName, ai.name)
    }
    val hit = chooseAlbumResponder(candidates) ?: return null
    // 真机上验这条要用 logcat（release 也有 I 级）：tag=Familiar.Pick
    AppLog.i("Pick", "相册档点名 ${hit.full}（候选 ${candidates.size}：" +
        candidates.joinToString("、") { "${it.full}=${pickResponderKind(it)}" } + "）")
    return ComponentName(hit.packageName, hit.className)
}

/**
 * 一档：文档选择器。行为与 `ActivityResultContracts.OpenDocument` / `OpenMultipleDocuments` 完全一样（直接借它们的 Intent），
 * 只是把**原始 resultCode** 也收下来：那两个契约把「取消」和「交回空结果」都压成 null，正是 K20 那条路判不清的地方。
 *
 * 这里**没有**实例级可变状态：`parseResult` 不读 `multiple`，换多少个 contract 实例判出来的三态都一样
 * （P1-2 那类「证据挂在实例上」的问题在这一档不成立）。`rememberPicker` 仍用 `remember(multiple)` 稳定住实例，
 * 免得每次重组都去 `ActivityResultRegistry` 重新登记一次。
 */
internal class DocPick(private val multiple: Boolean) : ActivityResultContract<Array<String>, PickReturned>() {
    override fun createIntent(context: Context, input: Array<String>): Intent =
        if (multiple) ActivityResultContracts.OpenMultipleDocuments().createIntent(context, input)
        else ActivityResultContracts.OpenDocument().createIntent(context, input)

    // DocumentsUI 是系统唯一入口，不会弹 chooser：这里的 RESULT_CANCELED+null 就是用户真取消
    override fun parseResult(resultCode: Int, intent: Intent?): PickReturned =
        parsePick(PickRoute.DOC, resultCode, intent, chooserRisk = false)
}

/** 一次选择进行中的状态（remember 住，重组不丢；三档对话框的开合用 [failed]）。 */
internal class PickFlowState {
    var failed by mutableStateOf(false)
    var failedTier by mutableStateOf(PickRoute.AUTO)
    /** 第几次拉起：上一次的异步校验（读不读得开）回来时对不上就丢掉，免得把新一轮的状态搞乱 */
    var gen = 0
    /** 这一轮的三态状态机；走完 / 取消 / 直传之后置 null（迟到的结果靠它挡掉） */
    var turn: PickTurn? = null
    /**
     * 过程证据（这次会不会被系统插 chooser）。**必须住在 remember 住的这一份状态里**，不能挂在 contract 实例上：
     * 见 [PickLaunchFacts] 与 formal/android FINDINGS P1-2。
     */
    val launch = PickLaunchFacts()
    /**
     * 这一次拉起之后本 App 是不是真的离开过前台（选择器确实起来了、用户有机会点「确定」）。
     * 只作为判据的过程证据用，不驱动重组，所以不是 Compose 状态。
     */
    var wentAway = false
}

/**
 * 选中的地址读得开吗：读不开（没授权 / provider 已经坏了）就不能让用户以为文件加上了。
 * 注意它**不参与**「这一档失不失败」的判定：地址交回来了但读不开是「这张图读不出来，换一张」，
 * 与「选择器没把图交回来」是两件事，见 [PickFlow.verify]。
 */
private fun readable(ctx: Context, u: Uri): Boolean = runCatching {
    ctx.contentResolver.openInputStream(u)?.use { it.read() } != null
}.getOrDefault(false)

/**
 * 一次选择的三档状态机（不持有 Compose 状态，每次重组重建，闭包总是最新的；状态在 [PickFlowState] 里）。
 * 判据与降级顺序见文件头与 ui/PickStates.kt；这里只负责「执行」（拉起、读文件、发提示、弹对话框）。
 */
internal class PickFlow(
    private val ctx: Context,
    private val st: PickFlowState,
    private val scope: CoroutineScope,
    private val imageOnly: Boolean,
    private val multiple: Boolean,
    private val onPicked: (List<Uri>) -> Unit,
    private val onCancel: () -> Unit,
    private val onNotice: (PickNotice) -> Unit,
) {
    /** 真去拉起某一档；拉起抛异常（没有选择器 / 被系统拦）返回 false。由 [rememberPicker] 绑定到具体 launcher。 */
    var start: (Int) -> Boolean = { false }

    /** 开始一次选择。[force] 只给三档对话框的「重试 / 换入口」用。 */
    fun launch(force: Int = PickRoute.AUTO) {
        st.failed = false
        st.gen++
        st.wentAway = false // 新一轮：离开前台的证据要重新攒
        val debug = PickRoute.debugTier(ctx)
        val order = pickOrder(imageOnly, if (debug != PickRoute.AUTO) debug else force, PickRoute.lastFail(ctx))
        advance(PickTurn(order))
    }

    /** 走到 [turn] 当前这一档：拉起；拉不起来就直接按「这一档失败」往下走 */
    private fun advance(turn: PickTurn) {
        st.turn = turn
        PickRoute.noteDebugEmpty(ctx)
        val ok = !PickRoute.simulatedFail(ctx, turn.current) && runCatching { start(turn.current) }.getOrDefault(false)
        if (!ok) fail(turn, PickTrigger.LAUNCH_FAIL) // 这一档连拉都拉不起来（或调试里假装坏掉）：直接下一档
    }

    private fun fail(turn: PickTurn, trigger: PickTrigger) = act(turn, turn.fail(trigger))

    /** 状态机给出的下一步 → 用户看得见的效果 */
    private fun act(turn: PickTurn, step: PickStep) {
        when (step) {
            // 有地址：走异步验读（settle 里处理）
            PickStep.Pass -> Unit
            // 用户自己取消：静默收工，不降级、不提示（只说一声，让调用方收尾）
            PickStep.Cancel -> { finish(); onCancel() }
            is PickStep.Degrade -> {
                PickRoute.noteFail(ctx, step.from)
                onNotice(PickNotice(tr(degradeNoticeRes(step.trigger), PickRoute.name(step.from), PickRoute.name(step.to))))
                advance(turn)
            }
            is PickStep.Exhausted -> if (effectOf(step) == PickEffect.NOTICE) {
                // 空结果走到底（K20：相册空 → 文档也空）：给一句能照着做的提示，不再静默，也不弹「没响应」的对话框
                finish()
                onNotice(PickNotice(tr(R.string.pick_empty_fmt, PickRoute.name(step.last)), tr(R.string.pick_empty_retry)) { launch() })
            } else {
                // 选择器根本没起来：三档对话框（重试 / 换入口 / 取消）
                finish()
                st.failedTier = step.last
                st.failed = true
            }
        }
    }

    private fun finish() {
        st.turn = null
    }

    /**
     * launcher 交回结果：三态分开处理，空结果不再当取消。
     * 判据除了结果层（resultCode / intent / clipData / uri），还要两条过程证据：这次拉起会不会被系统插 chooser
     * （[PickReturned.chooserRisk]）和这次是不是真的离开过前台（[PickFlowState.wentAway]）。见 ui/PickStates.kt。
     */
    fun settle(tier: Int, ret: PickReturned) {
        val turn = st.turn ?: return // 这一轮已经结束（取消 / 已降级 / 已直传）：迟到的结果不认
        if (turn.current != tier) return // 不是当前这一档的结果
        val outcome = if (ret.forcedEmpty) PickOutcome.EMPTY else classifyPick(
            resultCode = ret.resultCode,
            hasData = ret.hasIntent,
            uriCount = ret.uris.size,
            hasClip = ret.hasClip,
            launchedByApp = true,
            chooserRisk = ret.chooserRisk,
            wentAway = st.wentAway,
        )
        val step = turn.onOutcome(outcome)
        if (step == PickStep.Pass) verify(turn, tier, ret.uris) else act(turn, step)
    }

    /** 有地址：先验读得开读不开（异步，回来后对一下 [PickFlowState.gen]） */
    private fun verify(turn: PickTurn, tier: Int, uris: List<Uri>) {
        finish()
        val gen = st.gen
        scope.launch {
            val ok = withContext(Dispatchers.IO) { uris.filter { readable(ctx, it) } }
            if (gen != st.gen) return@launch // 校验期间用户又点了一次：这一轮作废
            if (ok.isEmpty()) {
                // 地址交回来了但读不开（没给读权限 / provider 坏了）：这是「这张图读不出来」，不是「选择器没交回」。
                // 所以不降级、不换入口 —— 让用户在同一张图上换个文件重试才是他要的。
                onNotice(PickNotice(tr(readFailedNoticeRes())))
                return@launch
            }
            if (ok.size < uris.size) onNotice(PickNotice(tr(R.string.pick_unreadable_fmt, uris.size - ok.size)))
            val picked = if (multiple) ok else ok.take(1)
            // Android 12 及以下的图库入口一次只交一张：整个进程说一次，别让用户以为多选被吞了
            if (multiple && tier == PickRoute.ALBUM && Build.VERSION.SDK_INT < 33 && picked.size == 1 && PickRoute.takeAlbumOneNotice())
                onNotice(PickNotice(tr(R.string.pick_album_one)))
            PickRoute.noteOk(ctx, tier)
            onPicked(picked)
        }
    }
}

/** [rememberPicker] 交回来的东西：点一下就开始按三档顺序挑文件。 */
class Picker internal constructor(private val flow: PickFlow) {
    /** [force] 只给对话框的「重试 / 换入口」；平时不传 = 按记住的那条路走 */
    fun launch(force: Int = PickRoute.AUTO) = flow.launch(force)
}

/**
 * 分级兜底的选择器入口。图片场景（[imageOnly]）优先走相册（不经 DocumentsUI），文件场景走文档选择器；
 * 任一档失败自动降级，两档都不通时**它自己把提示或三档对话框画出来**（重试 / 换入口 / 取消），调用方不用再管提示。
 *
 * @param multiple 多选（相册入口在 Android 12 及以下只能给一张）
 * @param mime 一档文档选择器的类型（`arrayOf("image/*")` / `arrayOf("*/*")` / 导出包的几种 zip 类型）
 * @param onPicked 选到、且地址验过读得开之后回调（主线程）
 * @param onCancel 用户自己取消、或关掉三档对话框（调用方需要收尾时用，比如云浏览器清掉等待态）
 * @param onNotice 降级 / 空结果 / 跳过读不了的文件的提示（接到 snackbar 上；默认不显示，但提示与对话框一定会出来）
 */
@Composable
fun rememberPicker(
    imageOnly: Boolean,
    multiple: Boolean,
    mime: Array<String> = arrayOf("*/*"),
    onPicked: (List<Uri>) -> Unit,
    onCancel: () -> Unit = {},
    onNotice: (PickNotice) -> Unit = {},
): Picker {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val st = remember { PickFlowState() }
    // 过程证据：选择器盖过来时本 App 会 pause。真机上结果回调排在 onResume 之前（K20 logcat 实测），
    // 所以这里只记 pause —— 「确实离开过去选择器」这一条就够把「压根没起来」挡在外头；launch() 会清掉旧值。
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val obs = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_PAUSE) st.wentAway = true }
        owner.lifecycle.addObserver(obs)
        onDispose { owner.lifecycle.removeObserver(obs) }
    }
    val flow = PickFlow(ctx, st, scope, imageOnly, multiple, onPicked, onCancel, onNotice)
    // 文档选择器两档都用同一个契约（结果带三态），单选 / 多选只差 Intent 里的 EXTRA
    // ★ 两个 contract 都用 remember(multiple, st) 稳定住（formal/android FINDINGS P1-2）：
    //   rememberLauncherForActivityResult 以 contract 实例参与组合，每次重组新建实例就会去注册表重登记，
    //   结果回来时由**登记时那个** contract 的 parseResult 判三态。按 multiple / st 做键：参数真的变了才换实例，
    //   没用 remember(Unit) 把 multiple 之类锁死。
    val doc = rememberLauncherForActivityResult(remember(multiple, st) { DocPick(multiple) }) { ret ->
        flow.settle(PickRoute.DOC, ret)
    }
    // 相册档的过程证据（chooserRisk）在 st.launch 里，instance 换不换都读同一份
    val album = rememberLauncherForActivityResult(remember(multiple, st) { AlbumImages(multiple, st.launch) }) { ret ->
        flow.settle(PickRoute.ALBUM, ret)
    }
    // 每次重组都换一遍：mime / 多选这些跟着参数走，launcher 回调由 rememberLauncherForActivityResult 自己更新成最新的
    flow.start = { tier ->
        runCatching {
            when (tier) {
                PickRoute.ALBUM -> album.launch(Unit)
                else -> doc.launch(mime)
            }
        }.isSuccess
    }
    if (st.failed) PickFailDialog(
        imageOnly = imageOnly,
        onRetry = { flow.launch(st.failedTier) },
        onOther = {
            st.failed = false
            flow.launch(if (st.failedTier == PickRoute.ALBUM) PickRoute.DOC else PickRoute.ALBUM)
        },
        onClose = { st.failed = false; onCancel() },
    )
    return Picker(flow)
}

/** 三档：不再静默 —— 说清是系统选择器没响应，给出重试和另一个入口 */
@Composable
private fun PickFailDialog(imageOnly: Boolean, onRetry: () -> Unit, onOther: () -> Unit, onClose: () -> Unit) {
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.pick_fail_title), style = MuseType.cardTitle) },
        text = { Text(tr(if (imageOnly) R.string.pick_fail_body_photo else R.string.pick_fail_body_file), style = MuseType.body) },
        confirmButton = { TextButton(onClick = onRetry) { Text(tr(R.string.pick_fail_retry), color = Muse.accent) } },
        dismissButton = {
            Row {
                // 只有图片场景有「另一个入口」可换；文件场景只能重试，或从别的应用分享进来
                if (imageOnly) TextButton(onClick = onOther) { Text(tr(R.string.pick_fail_other), color = Muse.accent) }
                TextButton(onClick = onClose) { Text(tr(R.string.pick_fail_close), color = Muse.textSecondary) }
            }
        },
        containerColor = Muse.surface,
    )
}
