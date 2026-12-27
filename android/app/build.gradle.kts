import com.android.build.api.artifact.ArtifactTransformationRequest
import com.android.build.api.artifact.SingleArtifact
import java.net.URI
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// OTA 版本号：build 号由发版脚本传 -PpamBuild=<n>（与 macOS 同一个号）；本地直接构建时用“2026-01-01 起的分钟数”，单调递增。
// versionName = 显示版本号 + "+" + build 号；显示版本号 = -PpamDisplayVersion（发版序号脚本算的版本号）。
// 没给时是开发包：HEAD 正好在 v<x.y.z> tag 上（release.yml）用 tag 的版本号；否则最近发出去的版本加 -dev（发版计数器 .release_seq，
// 读不到用最近的 v* tag），都拿不到写 dev。不再回落到仓库 VERSION：分支包的 versionCode 比正式版大，显示成 0.3.0 会让人看不出它是开发版。
// -PpamNotes = 这一版的更新说明（按行的「- 」列表，旧的是「；」分隔），换行原样打进 BuildConfig.RELEASE_NOTES，设置 → 关于按条显示（Updater.noteItems）。
val pamBuild: Int = (findProperty("pamBuild") as String?)?.toInt()
    ?: ((System.currentTimeMillis() / 1000 - 1767225600L) / 60).toInt()
fun pamGit(vararg args: String): String? = runCatching {
    providers.exec { commandLine("git", *args); isIgnoreExitValue = true }.standardOutput.asText.get().trim()
}.getOrNull()?.takeIf { it.isNotEmpty() }
val pamVersion: String = (findProperty("pamDisplayVersion") as String?)?.takeIf { it.isNotBlank() }
    ?: pamGit("describe", "--tags", "--exact-match", "--match", "v[0-9]*", "HEAD")?.removePrefix("v")
    ?: run {
        val seqFile = System.getenv("PAM_RELEASE_SEQ")?.let { file(it) } // 发版计数器文件，只在环境变量指定时读
        val seq = seqFile?.takeIf { it.isFile }?.readText()?.trim()?.takeIf { Regex("""\d+(\.\d+){2,3}""").matches(it) }
        val last = seq ?: pamGit("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")?.removePrefix("v")?.substringBefore('+')
        last?.let { "$it-dev" } ?: "dev"
    }
val pamNotes: String = (findProperty("pamNotes") as String?) ?: ""
// 团队功能开关（变体契约，与 core / windows / web 共用）：-PpamGroup=false → 无 Group 构建，默认 true。
// 落成 BuildConfig.GROUP_ENABLED（**构建期常量**，不读运行期配置）；端上唯一分叉点是 ui/GroupFeature.enabled。
// 取值：false / 0 / no / off（不分大小写）为关，其余（含不传）为开。
val pamGroup: Boolean = (findProperty("pamGroup") as String?)?.trim()?.lowercase()
    ?.let { it !in setOf("false", "0", "no", "off") } ?: true
// ---- 签名（E1：Release 包禁止静默用 Android Debug 证书）----
// debug 包固定用本机 debug keystore（覆盖安装要求每次同一把）：默认 ~/.android/debug.keystore，PAM_KEYSTORE 可指定别的。
val pamKeystore = file(System.getenv("PAM_KEYSTORE") ?: "${System.getProperty("user.home")}/.android/debug.keystore")
// release 包必须用正式 keystore：材料只从这四个环境变量读（值在 ops/secrets/android-release.env，0600，绝不入库、绝不打印）。
// 缺任何一项时**不会**回落到 signingConfigs["debug"]：assemble*Release / bundle*Release 直接 fail-fast（见文件末尾的任务守卫）。
val pamReleaseStoreFile: String = System.getenv("PAM_RELEASE_STORE_FILE")?.trim().orEmpty()
val pamReleaseStorePassword: String = System.getenv("PAM_RELEASE_STORE_PASSWORD")?.orEmpty() ?: ""
val pamReleaseKeyAlias: String = System.getenv("PAM_RELEASE_KEY_ALIAS")?.trim().orEmpty()
val pamReleaseKeyPassword: String = System.getenv("PAM_RELEASE_KEY_PASSWORD")?.orEmpty() ?: ""
/** 缺哪些变量（只报变量名，绝不报值）：空 = 正式签名材料齐了 */
val pamReleaseMissing: List<String> = buildList {
    if (pamReleaseStoreFile.isEmpty()) add("PAM_RELEASE_STORE_FILE")
    if (pamReleaseStorePassword.isEmpty()) add("PAM_RELEASE_STORE_PASSWORD")
    if (pamReleaseKeyAlias.isEmpty()) add("PAM_RELEASE_KEY_ALIAS")
    if (pamReleaseKeyPassword.isEmpty()) add("PAM_RELEASE_KEY_PASSWORD")
}
val pamReleaseStore: java.io.File? = pamReleaseStoreFile.takeIf { it.isNotEmpty() }?.let { file(it) }
/** 材料齐全且 keystore 文件真的在（存在、可读、非空）才算就绪；否则 release 包一律不许打 */
val pamReleaseReady: Boolean = pamReleaseMissing.isEmpty() &&
    (pamReleaseStore?.let { it.isFile && it.canRead() && it.length() > 0L } == true)
/** 人话版原因（给 fail-fast 用）：不出现口令、不出现 keystore 内容 */
fun pamReleaseWhy(): String {
    val f = pamReleaseStore
    return when {
        pamReleaseMissing.isNotEmpty() -> "缺少环境变量 ${pamReleaseMissing.joinToString(" / ")}（取值见 ops/secrets/android-release.env）"
        f == null || !f.isFile -> "PAM_RELEASE_STORE_FILE 指向的 keystore 不存在：$pamReleaseStoreFile"
        !f.canRead() -> "PAM_RELEASE_STORE_FILE 指向的 keystore 不可读：$pamReleaseStoreFile"
        f.length() == 0L -> "PAM_RELEASE_STORE_FILE 指向的 keystore 是空文件：$pamReleaseStoreFile"
        else -> "正式签名材料不可用"
    }
}
// 配置档（profiles/schema.md）：-PpamProfile=<档> > 环境变量 FAMILIAR_PROFILE > open。每次配置阶段调 profiles/compile.py 编译成 profiles/out/<档>.json / .env；
// 官方档与 internal 的 @inject 值取自 FAMILIAR_OVERLAY_DIR 覆盖层或 FAMILIAR_INJECT_<键> 环境变量，缺了编译失败、构建停止。
val pamRepoRoot: File = rootDir.parentFile
val pamProfile: String = (findProperty("pamProfile") as String?)?.takeIf { it.isNotBlank() } ?: System.getenv("FAMILIAR_PROFILE")?.takeIf { it.isNotBlank() } ?: "open"
@Suppress("UNCHECKED_CAST")
val pamProfileData: Map<String, Any?> = run {
    val proc = ProcessBuilder("python3", File(pamRepoRoot, "profiles/compile.py").path, "--profile", pamProfile, "--quiet")
        .directory(pamRepoRoot).redirectErrorStream(true).start()
    val log = proc.inputStream.bufferedReader().readText()
    require(proc.waitFor() == 0) { "配置档 $pamProfile 编译失败：\n$log" }
    groovy.json.JsonSlurper().parse(File(pamRepoRoot, "profiles/out/$pamProfile.json")) as Map<String, Any?>
}
// 新装默认值集（权限三档、数据源、读其他 AI 会话）：档的 defaults 段（编译器已展开成完整表）原样进 BuildConfig.PROFILE_DEFAULTS，端上 ProfileDefaults 解析；
// 取值只来自档，端上源码里不再有默认值字面量。
@Suppress("UNCHECKED_CAST")
val pamProfileDefaultsJson: String = groovy.json.JsonOutput.toJson(pamProfileData["defaults"] as Map<String, Any?>)
// 首次连接种子（没连过 Core 时依次试，之后以 Core 给的名册为准），同 macOS build_app.sh configure_bootstrap：
// 环境变量 PAM_BOOTSTRAP 优先（设了空值也算），其次 -PpamBootstrap（gradle.properties 默认空）；逗号或空白分隔、去尾斜杠、去重保序；
// 只收无凭据、查询参数和片段的 http(s) 入口，否则构建失败。-PpamPublic=true 或 open 档（公开包）恒为空；其余档在环境变量与 -PpamBootstrap 都没给时取档的 network.bootstrap。
val pamBootstrap: String = if (findProperty("pamPublic") == "true" || pamProfile == "open") "" else
    (providers.environmentVariable("PAM_BOOTSTRAP").orNull ?: (findProperty("pamBootstrap") as String?)?.takeIf { it.isNotBlank() }
        ?: ((pamProfileData["network"] as Map<String, String>)["bootstrap"]) ?: "")
        .trim().split(Regex("[,\\s]+")).map { it.trimEnd('/') }.filter { it.isNotEmpty() }
        .onEach { u ->
            val uri = runCatching { URI(u) }.getOrNull()
            require(uri != null && uri.scheme in setOf("http", "https") && !uri.host.isNullOrEmpty() &&
                uri.rawUserInfo == null && uri.rawQuery.isNullOrEmpty() && uri.rawFragment.isNullOrEmpty()) {
                "PAM_BOOTSTRAP 必须是无凭据、查询参数或片段的 HTTP(S) 入口：$u"
            }
        }.distinct().joinToString(",")

// 官方站点 / 中继地址 / 登记口令换成自己的（开源后别人自建用）：只改构建配置文件里的 PAM_SITE_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN，没有别的来源（不读 -P）。
// 构建配置文件 = .env 写法（同安装后的 <数据目录>/familiar.env）：FAMILIAR_ENV_FILE 指定路径 > $FAMILIAR_OVERLAY_DIR/secrets/familiar.env（私有覆盖层）> profiles/out/<档>.env（配置档编译产物）；都没有就全用
// 配置表 core/src/pam/data/config_table.json 的默认值（规则同 scripts/lib/build_env.sh / build_env.mjs，docs/config-table.md）。手机上没法改文件，运行时没有这一层，要换得重新打包。
// 地址只收 https://域名（无凭据、路径、查询、片段），否则构建失败；配置表默认值里没填的 <占位符> 视为「没有官方入口」= 空。站点域名同时进 AndroidManifest 的口令链接过滤器（${siteHost}）。
val officialClient = pamProfile in setOf("official-cn", "official-global")
val compiledProfileEnv = File(pamRepoRoot, "profiles/out/$pamProfile.env")
val pamBuildEnvFile: File? = if (officialClient) compiledProfileEnv else listOfNotNull(
    providers.environmentVariable("FAMILIAR_ENV_FILE").orNull,
    providers.environmentVariable("FAMILIAR_OVERLAY_DIR").orNull?.let { "$it/secrets/familiar.env" },
    compiledProfileEnv.path,
).map { File(it) }.firstOrNull { it.isFile }
val pamBuildEnvWritten: Map<String, String> = pamBuildEnvFile?.readLines().orEmpty().mapNotNull { raw ->
    Regex("""^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$""").find(raw)?.let { m ->
        m.groupValues[1] to m.groupValues[2].trim().replace(Regex("""^(["'])(.*)\1$"""), "$2")
    }
}.toMap()
@Suppress("UNCHECKED_CAST")
val pamConfigVars: Map<String, Map<String, Any?>> =
    ((groovy.json.JsonSlurper().parse(File(pamRepoRoot, "core/src/pam/data/config_table.json")) as Map<String, Any?>)["groups"] as List<Map<String, Any?>>)
        .flatMap { it["vars"] as List<Map<String, Any?>> }.associateBy { it["name"] as String }
fun pamBuildGet(name: String): String {
    val v = pamConfigVars[name] ?: error("$name 不在配置表里")
    val w = pamBuildEnvWritten[name]
    val raw = if (w != null && (w.isNotBlank() || v["blank"] == "empty")) w else (v["default"] as String? ?: "")
    return raw.replace(Regex("""\$\{([A-Za-z_][A-Za-z0-9_]*)\}""")) { pamBuildGet(it.groupValues[1]).trimEnd('/') }.trim()
}
fun pamUnfilled(v: String): Boolean = Regex("<[A-Z_]+>").containsMatchIn(v) // 配置表默认值里的 <OFFICIAL_SITE> 之类，没人填
fun pamEndpoint(name: String): String =
    pamBuildGet(name).trimEnd('/').takeIf { !pamUnfilled(it) }.orEmpty().also { u ->
        if (u.isNotEmpty()) {
            val uri = runCatching { URI(u) }.getOrNull()
            require(uri != null && uri.scheme == "https" && !uri.host.isNullOrEmpty() && uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null && uri.rawPath.isNullOrEmpty()) {
                "$name 必须是 https://域名（无凭据、路径、查询或片段）：$u"
            }
        }
    }
require((pamBuildEnvWritten.keys - pamConfigVars.keys).isEmpty()) { "${pamBuildEnvFile} 里有不在配置表里的变量：${pamBuildEnvWritten.keys - pamConfigVars.keys}" }
val pamSiteUrl: String = pamEndpoint("PAM_SITE_URL")
val pamRelayUrl: String = pamEndpoint("PAM_RELAY_URL")
val pamRelayJoinToken: String = pamBuildGet("PAM_RELAY_JOIN_TOKEN").takeIf { !pamUnfilled(it) }.orEmpty().also { t -> require(t.all { it.isLetterOrDigit() || it in "-_." }) { "PAM_RELAY_JOIN_TOKEN 只能含字母、数字、. _ -" } }
val pamSiteHost: String = if (pamSiteUrl.isEmpty()) "" else URI(pamSiteUrl).host
// 渠道 / 变体参数（包名后缀、深链 scheme、站点深链域名、OTA 渠道）：唯一来源当前配置档的 android 段（profiles/<档>.toml）；桌面显示名由同一档的 label 生成
// 档里没有的渠道（如 open 档没有 gov）不能构建：碰到它的任务一开跑就报错。
@Suppress("UNCHECKED_CAST")
val pamAndroidTable: Map<String, Any?> = (pamProfileData["android"] ?: emptyMap<String, Any?>()) as Map<String, Any?>
val pamAndroidBaseId: String = (pamAndroidTable["base_app_id"] as String?) ?: "dev.yoli.pam"
@Suppress("UNCHECKED_CAST")
val pamAndroidVariants: Map<String, Map<String, String>> = pamAndroidTable.filterValues { it is Map<*, *> } as Map<String, Map<String, String>>
@Suppress("UNCHECKED_CAST")
val pamVersionBase: Map<String, String> = (pamProfileData["version_base"] ?: emptyMap<String, String>()) as Map<String, String>
@Suppress("UNCHECKED_CAST")
val pamVersionSuffix: Map<String, String> = (pamProfileData["version_suffix"] ?: emptyMap<String, String>()) as Map<String, String>
/** 渠道 ch 的参数表；档里没有这个渠道时给空表（只让配置阶段不崩，真去构建它会被下面的任务守卫拦住）。 */
fun pamCh(ch: String): Map<String, String> = pamAndroidVariants[ch] ?: emptyMap()
fun pamChField(ch: String, field: String, fallback: String): String = pamCh(ch)[field] ?: fallback
fun pamChSuffix(ch: String): String = pamCh(ch)["app_id"]?.also { require(it.startsWith(pamAndroidBaseId)) { "android.$ch.app_id（$it）必须以 base_app_id（$pamAndroidBaseId）开头" } }?.removePrefix(pamAndroidBaseId) ?: ""

// ---- 改名前的历史深链 scheme 别名（P1-2）：唯一真源 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes（档 id → [scheme…]）----
// 旧包在系统里注册过的那几个 scheme 只存在这张数据表里（表本身在 check_brand 白名单内）。本文件与任何 Kotlin 源码都不写历史字面量：
// 一个是 ops/ci/check_brand.py 的 fail-closed 全仓扫描（含大小写 / 分隔符 / 编码写法），另一个是 ops/ci/ratchet_scheme.py 的深链 scheme 硬编码基线 0。
// 注入两处，用途不同，互不替代：
//   buildConfigField("String", "LEGACY_URL_SCHEMES", "\"a,b\"") → net/JoinLink.LEGACY_SCHEMES（**认链接**那一层：粘贴 / 扫码的文字里认历史 scheme，逗号分隔，表里没有就给空串）
//   manifestPlaceholders["legacyUrlScheme"]                      → AndroidManifest 里 join / share 各一条 <data android:scheme>（**系统注册**那一层，见清单注释）
// 表里还没有 profile_url_schemes（gate-cleanup 正在加这一段）时读成空表：BuildConfig 是空串、系统注册落到 pamLegacyNone，行为与改前一致。
@Suppress("UNCHECKED_CAST")
val pamLegacySchemeTable: Map<String, List<String>> = run {
    val file = File(pamRepoRoot, "core/src/pam/data/pre_rename_identity.json")
    val schemeRe = Regex("[A-Za-z][A-Za-z0-9+.-]{1,31}") // 同 RFC 3986 的 scheme 文法；JoinLink 也用这条形状过滤注入值
    val table = runCatching { groovy.json.JsonSlurper().parse(file) as Map<String, Any?> }.getOrNull() ?: emptyMap()
    ((table["profile_url_schemes"] as? Map<String, Any?>) ?: emptyMap()).mapValues { (profile, raw) ->
        (raw as? List<*>)?.mapNotNull { (it as? String)?.trim() }?.filter { it.isNotEmpty() }
            ?.onEach { require(schemeRe.matches(it)) { "pre_rename_identity.json 的 profile_url_schemes.$profile 里有一条不是合法 scheme：$it" } }
            ?: emptyList()
    }
}
/** 没有历史别名时清单里占位用的 scheme：<data android:scheme> 不能是空串（合并 / aapt 都不接受，空 scheme 的 intent-filter 也不该存在）。
 *  这个值不会被任何真实链接命中，也不会进 JoinLink.ACCEPTED_SCHEMES（那一层读 BuildConfig，空就是空），所以不会让人点开一个空 scheme 的链接就被当成加入。 */
val pamLegacyNone: String = "pam-legacy-none"
/** 某个渠道要注册 / 要认的历史别名：拿本档 id（配置档 identity.profile，就是表里的键）查 profile_url_schemes。
 *  渠道的 url_scheme 与本档 identity.url_scheme 不一致时不给（同一档里的另一个渠道属于别的档，把它的历史别名注册进来会跟真正那一档的包抢占深链）。 */
fun pamLegacySchemes(ch: String): List<String> {
    val own = pamCh(ch)["url_scheme"] ?: ""
    val identityScheme = ((pamProfileData["identity"] as? Map<*, *>)?.get("url_scheme") as? String) ?: ""
    if (own.isEmpty() || own != identityScheme) return emptyList()
    return pamLegacySchemeTable[(pamProfileData["id"] as? String) ?: pamProfile] ?: emptyList()
}

// 两端复用同一批图集，只将 mili 目录打进 APK。
val syncMiliAssets = tasks.register<Sync>("syncMiliAssets") {
    from(File(pamRepoRoot, "web/public")) { include("mili/**") }
    into(layout.buildDirectory.dir("generated/miliAssets"))
}

// Option A：把统一 React 页面（web/dist，Vite 产物）按渠道 stage 进 Android assets，WebView 经 WebViewAssetLoader
// 从 https://appassets.androidplatform.net/index.html 加载。cn/gov 用中文 dist，global 用 dist-en；-PpamGroup=false 时
// 用 Vite 的 *-nogroup 产物。CI 里若未构建 web（目录不存在）则跳过（不拦纯 Kotlin 单测）；目录存在但缺
// index.html / version.json 视为构建错误，避免把半截 Web 产物打进包。
fun webDistName(channel: String): String {
    val base = if (channel == "global") "web/dist-en" else "web/dist"
    return if (pamGroup) base else "$base-nogroup"
}
fun registerWebAssetSync(channel: String): TaskProvider<Sync> {
    val distDir = File(pamRepoRoot, webDistName(channel))
    val outDir = layout.buildDirectory.dir("generated/webAssets/${if (channel == "global") "global" else "cn"}")
    return tasks.register<Sync>("syncWebAssets${channel.replaceFirstChar { it.uppercase() }}") {
        group = "build"
        description = "Stage ${webDistName(channel)} into Android WebView assets (${if (channel == "global") "global" else "cn"})"
        onlyIf {
            if (!distDir.isDirectory) {
                outDir.get().asFile.deleteRecursively()
                logger.lifecycle("syncWebAssets: ${distDir.path} 不存在，跳过（CI 未构建 web 时允许；WebShell 将无内置页面）")
                false
            } else {
                require(File(distDir, "index.html").isFile) { "web 产物缺少 index.html：${distDir.path}" }
                require(File(distDir, "version.json").isFile) { "web 产物缺少 version.json：${distDir.path}" }
                true
            }
        }
        from(distDir) {
            exclude("**/.DS_Store")
            exclude("**/*.map")
        }
        into(outDir)
    }
}
val syncWebAssetsCn = registerWebAssetSync("cn")
val syncWebAssetsGlobal = registerWebAssetSync("global")
val syncWebAssetsGov = tasks.register("syncWebAssetsGov") {
    group = "build"
    description = "Alias for staging web/dist (gov shares cn assets)"
    dependsOn(syncWebAssetsCn)
}
val syncWebAssets = tasks.register("syncWebAssets") {
    group = "build"
    description = "Stage web/dist (cn/gov) and web/dist-en (global) into Android WebView assets"
    dependsOn(syncWebAssetsCn, syncWebAssetsGlobal)
}

android {
    namespace = "dev.yoli.pam"
    compileSdk = 36
    sourceSets.getByName("main").assets.srcDir(syncMiliAssets)
    // 只给对应渠道的 pre*Build 挂自己的 dist（global 用 dist-en，cn/gov 用 dist），不互相校验/污染
    tasks.matching { it.name.startsWith("pre") && it.name.endsWith("Build") }.configureEach {
        val n = name
        if (n != "preBuild") {
            if (n.contains("Global", ignoreCase = true)) dependsOn(syncMiliAssets, syncWebAssetsGlobal)
            else dependsOn(syncMiliAssets, syncWebAssetsCn)
        }
    }

    defaultConfig {
        applicationId = pamAndroidBaseId
        minSdk = 29
        targetSdk = 36
        versionCode = pamBuild
        versionName = "$pamVersion+$pamBuild"
        buildConfigField("String", "BOOTSTRAP_URLS", "\"$pamBootstrap\"")
        buildConfigField("String", "SITE_URL", "\"$pamSiteUrl\"")
        buildConfigField("String", "RELAY_URL", "\"$pamRelayUrl\"")
        buildConfigField("String", "RELAY_JOIN_TOKEN", "\"$pamRelayJoinToken\"")
        manifestPlaceholders["siteHost"] = pamSiteHost
        // 深链 scheme 唯一来源配置档（清单 intent-filter 与 JoinLink / MainActivity 的 BuildConfig.URL_SCHEME 同源）
        manifestPlaceholders["urlScheme"] = pamChField("cn", "url_scheme", "familiar")
        // 历史 scheme 的占位（兜底）：每个渠道在 productFlavors 里按表覆盖成真值；这里保证清单里的 ${legacyUrlScheme} 任何变体都能解析出
        // 一个合法但不会被命中的 scheme，而不是留成字面量（清单里的 <data android:scheme> 不能是空串）
        manifestPlaceholders["legacyUrlScheme"] = pamLegacyNone
        buildConfigField("String", "URL_SCHEME", "\"${pamChField("cn", "url_scheme", "familiar")}\"")
        buildConfigField("String", "OTA_CHANNEL", "\"${pamChField("cn", "ota_channel", "cn")}\"")
        buildConfigField("String", "PROFILE_DEFAULTS", "\"" + pamProfileDefaultsJson.replace("\\", "\\\\").replace("\"", "\\\"") + "\"")
        buildConfigField("String", "GIT_SHA", "\"\"")
        buildConfigField("String", "RELEASE_NOTES", "\"" + pamNotes.replace("\\", "\\\\").replace("\"", "\\\"").replace("\r", "").replace("\n", "\\n") + "\"")
        // 团队功能（Group）构建期开关：-PpamGroup=false 的无 Group 版为 false。所有渠道同值，端上只经 ui/GroupFeature.enabled 读。
        buildConfigField("boolean", "GROUP_ENABLED", "$pamGroup")
        // 只打 arm64-v8a：mlkit 文字识别 / 图像标签每种 ABI 各带一份原生库（多出约 21.6 MB），sherpa-onnx 本来就只有 arm64；x86 模拟器装不上
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    signingConfigs {
        getByName("debug") {
            storeFile = pamKeystore
            storePassword = System.getenv("PAM_KEYSTORE_PASSWORD") ?: "android"
            keyAlias = System.getenv("PAM_KEY_ALIAS") ?: "androiddebugkey"
            keyPassword = System.getenv("PAM_KEY_PASSWORD") ?: "android"
        }
        // 正式签名（E1）：只从 PAM_RELEASE_* 环境变量读。材料不齐时**不创建**这个 signingConfig，
        // release buildType 也就不会是 debug 证书（未签名 + 任务守卫 fail-fast），绝不静默回落。
        if (pamReleaseReady) {
            create("release") {
                storeFile = pamReleaseStore
                storePassword = pamReleaseStorePassword
                keyAlias = pamReleaseKeyAlias
                keyPassword = pamReleaseKeyPassword
                // 系统按 minSdk 29 走 V2+，V1 只为老工具链验签。
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    // 发布渠道：cn = 中文版（原包名），global = 英文版（包名加 .global，可与 cn 同装），gov = 治理版（包名加 .gov，与前两者并存、互不共用任何数据）；每个包只含一种语言
    flavorDimensions += "channel"
    productFlavors {
        configureEach {
            pamCh(name)["label"]?.let { resValue("string", "app_name", it) }
            // 显示版本：档里给了 version_base / version_suffix 就用「基础号 + 后缀」（正式版基线跟随日常版，如 0.4.0.5-ser.1），
            // 没给就沿用 -PpamDisplayVersion / tag / dev 的推导。gov 有自己的段，见下面。
            val vBase = pamVersionBase[name] ?: pamVersionBase[if (name == "cn") "zh" else if (name == "global") "en" else name]
            val vSuffix = pamVersionSuffix[name] ?: pamVersionSuffix[if (name == "cn") "zh" else if (name == "global") "en" else name]
            if (name != "gov" && vBase != null) versionName = "$vBase${vSuffix ?: ""}+$pamBuild"
            // 历史深链 scheme 别名（改名前的旧包注册过的协议）：按渠道从 pre_rename_identity.json 的 profile_url_schemes 取本档那一份，
            // 每个变体自己一份。表里没有这一档 → BuildConfig 空串、placeholder 落 pamLegacyNone（清单里不会出现空 scheme）。
            val legacy = pamLegacySchemes(name)
            buildConfigField("String", "LEGACY_URL_SCHEMES", "\"${legacy.joinToString(",")}\"")
            manifestPlaceholders["legacyUrlScheme"] = legacy.firstOrNull() ?: pamLegacyNone
        }
        create("cn") {
            dimension = "channel"
            resourceConfigurations += listOf("zh") // 依赖库翻译只留中文；应用文案在 main/res/values
        }
        create("global") {
            dimension = "channel"
            applicationIdSuffix = pamChSuffix("global").ifEmpty { ".global" }
            resourceConfigurations += listOf("en") // 应用文案在 global/res/values 整份覆盖为英文
            manifestPlaceholders["urlScheme"] = pamChField("global", "url_scheme", "familiar")
            buildConfigField("String", "URL_SCHEME", "\"${pamChField("global", "url_scheme", "familiar")}\"")
            buildConfigField("String", "OTA_CHANNEL", "\"${pamChField("global", "ota_channel", "global")}\"")
        }
        create("gov") {
            dimension = "channel"
            val v = pamCh("gov")
            applicationIdSuffix = pamChSuffix("gov").ifEmpty { ".gov" }
            resourceConfigurations += listOf("zh")
            val govBase = (findProperty("pamDisplayVersion") as String?)?.takeIf { it.isNotBlank() } ?: pamVersionBase["gov"] ?: pamVersion
            versionName = "$govBase${pamVersionSuffix["gov"] ?: ""}+$pamBuild"
            buildConfigField("String", "GIT_SHA", "\"${(findProperty("pamGitSha") as String?)?.takeIf { it.isNotBlank() } ?: pamGit("rev-parse", "--short=8", "HEAD") ?: ""}\"")
            manifestPlaceholders["urlScheme"] = v["url_scheme"] ?: "familiar-gov"
            buildConfigField("String", "URL_SCHEME", "\"${v["url_scheme"] ?: "familiar-gov"}\"")
            manifestPlaceholders["siteHost"] = v["site_host"] ?: "gov.invalid"
            buildConfigField("String", "OTA_CHANNEL", "\"${v["ota_channel"] ?: "gov"}\"")
        }
    }

    // 渠道各自的 WebView 资源根（syncWebAssets* 产物）；cn/gov 共用中文 dist，global 用英文 dist
    sourceSets {
        getByName("cn").assets.srcDir(layout.buildDirectory.dir("generated/webAssets/cn"))
        getByName("global").assets.srcDir(layout.buildDirectory.dir("generated/webAssets/global"))
        getByName("gov").assets.srcDir(layout.buildDirectory.dir("generated/webAssets/cn"))
    }

    // 正式版 / 日常版已合并为同一个包：WRITE_SECURE_SETTINGS 在 main 清单里始终声明，两套授权引导文案都在 main / global 的 res 里，
    // 用哪套由运行时的无限制模式开关决定（SystemGrantPolicy.kt），构建期不再按配置档分叉。

    buildTypes {
        debug {
            signingConfig = signingConfigs.getByName("debug")
            // 本机测试用：./gradlew -PpamCoreUrl=http://10.0.2.2:18810 只连这一个 Core（模拟器连 Mac 上的本地 Core），不碰 heyi
            buildConfigField("String", "CORE_URL_OVERRIDE", "\"${project.findProperty("pamCoreUrl") ?: ""}\"")
        }
        // 发出去的包是 release（android/APK_BUILD_TYPE）：不可调试，ART 用预编译机器码和库自带的 baseline profile。
        // Release 仅接受显式配置的签名材料，最终按成品签名指纹验收。
        // R8 只删用不到的代码、做优化，不混淆（proguard-rules.pro）；资源只有几百 KB，不开资源压缩
        release {
            signingConfig = signingConfigs.findByName("release")
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            buildConfigField("String", "CORE_URL_OVERRIDE", "\"\"")
        }
    }
    lint {
        checkReleaseBuilds = false // assembleRelease 不再多跑 lintVitalAnalyze*
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        resValues = true
        compose = true
        buildConfig = true
        aidl = true // hands/shell 的 IPamShell（shell 助手的 Binder 接口）
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
        // 全量单测（约 380 个测试类、2562 条）如果共用同一个测试 JVM，前面用例遗留的线程 / 连接 /
        // 定时任务会累积，net.LoginFlowTest 的 5 秒握手超时在全量尾部会偶发饿死（单独跑通过）。
        // 按 50 个测试类分叉一次测试 JVM，单个用例与全量都稳定。
        unitTests.all { test -> test.forkEvery = 50 }
    }
    // 原生库压缩进 APK、安装时解出（sherpa-onnx 24 MB 原生库压缩后约 9 MB；mlkit 的库也随之压缩），OTA 下载的安装包更小
    packaging {
        jniLibs.useLegacyPackaging = true
    }
}

dependencies {
    // 语音输入的自带流式识别（app/libs/README.md）：系统本机识别认不了中文时才用，模型首次使用时下载。只含 arm64-v8a
    implementation(files("libs/sherpa-onnx-2.0.1-arm64.aar"))
    val composeBom = platform("androidx.compose:compose-bom:2025.10.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.compose.ui:ui-tooling-preview")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.activity:activity-compose:1.11.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.4")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.9.4")
    implementation("androidx.lifecycle:lifecycle-process:2.9.4")
    implementation("androidx.work:work-runtime-ktx:2.10.5")
    implementation("androidx.security:security-crypto:1.1.0")
    implementation("com.google.crypto.tink:tink-android:1.8.0") // X25519（Noise 通道 net/Noise.kt）；security-crypto 本来就带这个版本

    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.health.connect:connect-client:1.1.0") // health.read（node/HealthCommands）
    implementation("com.google.mlkit:image-labeling:17.0.9") // photos.search 的 labels（端上图像标签，模型随包，不走 Play 服务）
    // 读图（node/ImageReader）：端上取截图 / 照片里的文字，中文、拉丁两套模型都随包，不走 Play 服务（同 Mika PhoneOcr）
    implementation("com.google.mlkit:text-recognition:16.0.1")
    implementation("com.google.mlkit:text-recognition-chinese:16.0.1")
    implementation("androidx.webkit:webkit:1.14.0") // 手机本地浏览器（node/LocalBrowserCommands）
    implementation("com.google.zxing:core:3.5.3") // 消息频道连接的二维码（只用编码）
    // 「装到我的服务器」手机经 SSH 代跑安装脚本（ownmachine/SshJsch.kt）。纯 Java；系统缺的算法（老系统的 ed25519 / curve25519）协商时自动剔除，不带 bouncycastle
    implementation("com.github.mwiede:jsch:2.28.8")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.9.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    testImplementation("com.squareup.okhttp3:okhttp-tls:4.12.0")
}

// 档里没有的渠道不能构建（如 open 档没有 gov）：任何名字带该渠道的任务一开跑就报错
val pamAbsentChannels = listOf("cn", "global", "gov").filter { it !in pamAndroidVariants }
tasks.configureEach {
    val n = name
    pamAbsentChannels.forEach { ch ->
        if (Regex("(assemble|bundle|compile|install|lint|test|generate|process|merge|package)${ch.replaceFirstChar { it.uppercase() }}").containsMatchIn(n)) {
            doFirst { error("配置档 $pamProfile 没有 android.$ch 渠道，不能构建 $n（可选渠道：${pamAndroidVariants.keys.joinToString("/")}）") }
        }
    }
}

// android/scripts/test_bootstrap_config.sh 用：只打印这次构建会打进 BuildConfig.BOOTSTRAP_URLS 的值，不编译
tasks.register("printBootstrapUrls") {
    val value = pamBootstrap
    doLast { println("PAM_BOOTSTRAP_URLS=$value") }
}

// Release 不允许回落到本机调试密钥。只检查本次变体产出的 APK，避免扫到其他档的旧文件。
val pamReleaseGuardRe = Regex("^(assemble|bundle|pre)[A-Za-z]*Release[A-Za-z]*$")
tasks.configureEach {
    if (pamReleaseGuardRe.matches(name)) {
        doFirst {
            if (!pamReleaseReady) error("$name 需要发布签名材料：${pamReleaseWhy()}")
        }
    }
}
// AGP 将原包保留在 intermediates，只有带轮换证明且校验通过的 APK 进入 outputs/apk。
abstract class SignReleaseApk : DefaultTask() {
    @get:InputDirectory abstract val inputApks: DirectoryProperty
    @get:OutputDirectory abstract val outputApks: DirectoryProperty
    @get:Internal lateinit var request: ArtifactTransformationRequest<SignReleaseApk>
}

val pamSdkDir = androidComponents.sdkComponents.sdkDirectory
androidComponents.onVariants(androidComponents.selector().withBuildType("release")) { variant ->
    val suffix = variant.name.replaceFirstChar { it.uppercaseChar() }
    val buildTools = android.buildToolsVersion
    val appId = variant.applicationId
    val sign = tasks.register<SignReleaseApk>("pam${suffix}ApkCertCheck") {
        group = "verification"
        description = "为 $suffix 写入签名轮换证明并校验发布 APK"
        // 签名材料来自本次进程，不作为 Gradle 可缓存输入。上游编译、打包仍使用增量缓存。
        outputs.upToDateWhen { false }
        val signingTask = this
        doLast {
            fun runScript(script: String, vararg args: String) {
                val process = ProcessBuilder("bash", File(pamRepoRoot, "ops/$script").path, *args)
                    .directory(pamRepoRoot).inheritIO()
                process.environment()["APK_BUILD_TOOLS"] = pamSdkDir.get().dir("build-tools/$buildTools").asFile.path
                process.environment()["JAVA_HOME"] = System.getProperty("java.home")
                process.environment()["PAM_RELEASE_STORE_FILE"] = requireNotNull(pamReleaseStore).absolutePath
                require(process.start().waitFor() == 0) { "$suffix 执行 $script 失败" }
            }
            var count = 0
            signingTask.request.submit(signingTask) { artifact ->
                val source = File(artifact.outputFile)
                val staged = source.copyTo(temporaryDir.resolve(source.name), overwrite = true)
                val target = signingTask.outputApks.get().file(source.name).asFile
                try {
                    runScript("sign_android_release.sh", staged.path)
                    runScript("apk_check.sh", staged.path, appId.get(), pamBuild.toString(), pamProfile)
                    Files.move(staged.toPath(), target.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
                } finally {
                    staged.delete()
                }
                count++
                target
            }
            require(count > 0) { "$suffix 缺少 APK" }
        }
    }
    val transform = variant.artifacts.use(sign)
        .wiredWithDirectories(SignReleaseApk::inputApks, SignReleaseApk::outputApks)
        .toTransformMany(SingleArtifact.APK)
    sign.configure { request = transform }
    tasks.matching { it.name == "assemble$suffix" }.configureEach { dependsOn(sign) }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
