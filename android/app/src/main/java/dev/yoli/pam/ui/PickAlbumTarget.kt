// 相册档「点名哪个 Activity」的偏好规则（pick-resilience，K20 P1-2 修复）。
//
// 症状（beta28/K20-REPORT.md「f0dee251 终验」2d）：点「照片」没进 MIUI 图库，进的是
// `com.android.fileexplorer/.activity.FileActivity`（文件管理器的「选择文件」），并顺带弹了
// 「这台手机的相册入口一次只能选一张」。
//
// 为什么会选到它（K20 实测，2026-12-14，设备 192.0.2.5:41193 / raphael / Android 11）：
//   `cmd package query-activities --brief -a android.intent.action.PICK -t image/*` 的答复顺序是
//     Activity #0  priority=0 preferredOrder=0 match=0x608000 isDefault=true  com.android.fileexplorer/.activity.FileActivity
//     Activity #1  priority=0 preferredOrder=0 match=0x608000 isDefault=true  com.miui.gallery/.picker.PickGalleryActivity
//   两者优先级完全相同，PackageManager 只能退回自己的固定顺序（按包名一棵一棵列，`com.android.*` 在 `com.miui.*` 前面），
//   所以 fileexplorer **永远排第一**。旧实现两条分支都只看这个顺序：
//     · `pm.resolveActivity(pick, 0)`（flags=0，不是 MATCH_DEFAULT_ONLY）→ 无歧义时直接给排序里的第一个 = fileexplorer；
//       （带 MATCH_DEFAULT_ONLY 时两个 isDefault 都是 true → 给 ResolverActivity，也就是 beta28 之前那个「系统 chooser」。）
//     · `queryIntentActivities(...).firstOrNull { packageName != "android" }` → 同样第一个 = fileexplorer。
//   即：系统顺序里没有「谁更像相册」这层信息，代码却把它当成「用户的相册」。
//
// 新规则：**先认图库**，顺序来自候选里谁像图库，而不是谁排在前面。
//   1) 候选里第一个「图库类」（包名或类名含 gallery / photos / photopicker / mediapicker / album）；
//   2) 没有图库 → 第一个「非文件管理器」的应答者（第三方附图入口之类）；
//   3) 再没有 → 第一个文件管理器（fileexplorer / documentsui / files…）：能选图，只是进的是文件树；
//   4) 一个都没有 → null，调用方退回隐式 Intent（系统 chooser）并置 chooserRisk=true。
//
// 为什么 fileexplorer 不算相册：它的入口是「选择文件」——列出的是**目录树**（内部存储/下载/图片…），不是看图界面；
// 它同时能选 pdf、zip，选中后也不给缩略图网格/多选体验，用户点「照片」的期望是「进相册挑一张图」，不是「在文件系统里找图」。
// 所以只要这台机上有图库应答者，就没有理由把 fileexplorer 写进 component；它只在「这台机压根没有图库应答 PICK」
// 时才拿来兜底（总比把用户丢回会 NPE 的 chooser 好）。
//
// 本文件不碰 Android：候选是 (包名, 类名) 两个 String，单测（PickAlbumTargetTest）直接在 JVM 上跑真代码。
// Activity 解析（ResolveInfo → ComponentName）在 ui/PickResilience.kt 的 albumTarget() 里，只是这层的薄壳。
package dev.yoli.pam.ui

/** 一个能应答 ACTION_PICK 的 Activity。用两个 String 而不是 ComponentName：后者是 Android 类，纯 JVM 单测里构造就抛。 */
internal data class PickResponder(val packageName: String, val className: String) {
    /** 日志 / 断言里用的可读写法（和 `dumpsys package`、ActivityTaskManager 的 `START … cmp=` 同一个形式） */
    val full: String get() = "$packageName/$className"
}

/** 候选的类别。只按包名 / 类名里的字判，不看应用显示名（显示名会跟语言、版本、主题变，测不稳）。 */
internal enum class PickResponderKind {
    /** 图库 / 相册 / 照片选择器：用户点「照片」想进的就是它 */
    GALLERY,

    /** 文件管理器 / 文档界面：能应答 PICK，但给的是文件树，不是看图 */
    FILE_BROWSER,

    /** 系统自己（`android` 包）：不该被点名，点名等于把用户丢回 chooser 的内部实现 */
    SYSTEM,

    /** 其它应答者（第三方 App 的「附图」入口、网盘之类） */
    OTHER,
}

/**
 * 判成「文件管理器」的字（小写比对，匹配 `包名/类名` 整串）：
 *   fileexplorer（MIUI 文件管理器的包名）、documentsui / documents（AOSP 与 Google 的文档界面）、
 *   filemanager、filepicker、fileactivity（只按包名判文件管理器不会误伤图库：图库包名里不会有 file 字样）。
 */
private val FILE_BROWSER_HINTS = listOf("fileexplorer", "documentsui", "documents", "filemanager", "filepicker", "fileactivity")

/**
 * 判成「图库」的字：gallery（MIUI 图库 `com.miui.gallery`）、photos（Google 相册 `com.google.android.apps.photos`）、
 * photopicker / mediapicker（系统照片选择器模块、厂商相册选择器）、album（部分厂商的相册入口）。
 * 这些字看图界面才会用；文件管理器不会把自己叫 gallery / photos。
 */
private val GALLERY_HINTS = listOf("gallery", "photos", "photopicker", "mediapicker", "album")

/**
 * 一个候选是哪一类。判定顺序（写在代码里就是真值表，单测逐条钉住）：
 *   1. 包名是 `android` → [PickResponderKind.SYSTEM]（系统 chooser 自己的 ResolverActivity 也在这条路上）；
 *   2. 命中文件管理器字样 → [PickResponderKind.FILE_BROWSER]（先判这条：一个包同时带 file 与 album 字样时，
 *      它是「文件管理器里顺带一个相册目录页」，不是相册）；
 *   3. 命中图库字样 → [PickResponderKind.GALLERY]；
 *   4. 其余 → [PickResponderKind.OTHER]。
 */
internal fun pickResponderKind(r: PickResponder): PickResponderKind {
    if (r.packageName == "android") return PickResponderKind.SYSTEM
    val s = (r.packageName + "/" + r.className).lowercase()
    if (FILE_BROWSER_HINTS.any { s.contains(it) }) return PickResponderKind.FILE_BROWSER
    if (GALLERY_HINTS.any { s.contains(it) }) return PickResponderKind.GALLERY
    return PickResponderKind.OTHER
}

/**
 * 候选 → 该点名哪一个；null = 一个能用的都没有（调用方退回隐式 Intent，并置 chooserRisk=true）。
 *
 * [candidates] 按 PackageManager 给的顺序传入（`queryIntentActivities` 原序，同一台机上稳定）；
 * 每一类里取**系统顺序的第一个**（不另造排序，免得多一套「谁更优先」的猜测）。
 * 优先级固定为 图库 > 其它 > 文件管理器 > 没有 —— 真值表见文件头，单测 PickAlbumTargetTest 四例覆盖。
 */
internal fun chooseAlbumResponder(candidates: List<PickResponder>): PickResponder? {
    val kinded = candidates.map { it to pickResponderKind(it) }
    return kinded.firstOrNull { it.second == PickResponderKind.GALLERY }?.first
        ?: kinded.firstOrNull { it.second == PickResponderKind.OTHER }?.first
        ?: kinded.firstOrNull { it.second == PickResponderKind.FILE_BROWSER }?.first
}
