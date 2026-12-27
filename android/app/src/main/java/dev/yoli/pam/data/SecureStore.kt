// 登录态与连接游标：EncryptedSharedPreferences（主密钥在 AndroidKeyStore，AES256-GCM）。
// node_id 照搬 Muse AuraDeviceId：先取 ANDROID_ID，取不到用随机 UUID，存一次永久不变。
package dev.yoli.pam.data

import android.annotation.SuppressLint
import android.content.Context
import android.content.SharedPreferences
import android.provider.Settings
import androidx.core.content.edit
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import dev.yoli.pam.net.AuthApi
import java.util.UUID

data class Session(
    val coreUrl: String,
    val accessToken: String,
    val refreshToken: String,
    val expiresAtMs: Long,
    val ownerId: String,
    /** 登录 / 刷新时 Core 给的可试地址（局域网在前、公网入口在后），连接前按顺序挑能通的。 */
    val roster: List<String> = emptyList(),
    /** Core 的 Noise 静态公钥（base64url），连 /v1/noise 时钉住；老 Core 没给就是空 */
    val corePub: String = "",
    /** 名册地址 → kind（lan/tailscale/public/relay/local，Core 配置给出）；hello.route 只看它，老 Core 没给就是空 */
    val rosterKinds: Map<String, String> = emptyMap(),
    /** 登录响应里这台 Familiar 的身份（host_id）；设备绑定用（[SecureStore.boundHost]），老 Core 没给就是空 */
    val hostId: String = "",
)

@Suppress("DEPRECATION")
class SecureStore(private val ctx: Context) {
    private val prefs: SharedPreferences = open()
    private val plain: SharedPreferences = ctx.getSharedPreferences("pam_plain", Context.MODE_PRIVATE)

    /** 加密本地存储（pam_secure）：AES256-GCM，和 pam_plain 那份明文偏好分开。 */
    private fun open(): SharedPreferences {
        fun create(): SharedPreferences {
            val key = MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build()
            return EncryptedSharedPreferences.create(
                ctx, "pam_secure", key,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        }
        // 不再「任何异常都删文件」：见 SecureOpen.kt。瞬时错误重试，永久失效才清，仍不行用内存兜底（文件留着，下次启动自己回来）
        return SecureOpenPolicy.open(
            create = ::create,
            wipe = { ctx.deleteSharedPreferences("pam_secure") },
            onFailure = { e, failures -> dev.yoli.pam.diag.AppLog.w("SecureStore", "加密存储打不开（第 $failures 次）：${e.javaClass.simpleName}") },
        )
    }

    fun session(): Session? {
        val url = prefs.getString("core_url", null) ?: return null
        val at = prefs.getString("access_token", null) ?: return null
        return Session(
            url, at,
            prefs.getString("refresh_token", "") ?: "",
            prefs.getLong("expires_at_ms", 0),
            prefs.getString("owner_id", "") ?: "",
            (prefs.getString("roster", "") ?: "").split('\n').filter { it.isNotBlank() },
            prefs.getString("core_pub", "") ?: "",
            (prefs.getString("roster_kinds", "") ?: "").split('\n').mapNotNull { l -> l.split('\t').takeIf { it.size == 2 }?.let { it[0] to it[1] } }.toMap(),
            prefs.getString("host_id", "") ?: "",
        )
    }

    /** 这台设备加入的那台 Familiar（host_id）：第一次登录成功时记下，之后登录 / 刷新 / 握手都带上（bound），对不上就停下问用户，不悄悄换过去
     *  （docs/design/one-core-per-user.md）。普通重新登录（[clearSession] 默认 keepBinding = true）不清它，继续按同主机防串台校验；
     *  主动退出 / 切换主机 / 回首开重置走 [clearBindingAndSession]（或 clearSession(keepBinding = false)）把它一起清掉；
     *  只有明确加入（[saveSession] rebind / 用户在选择页点「换到这个 Familiar」/ 扫码加入）才重新绑定 */
    var boundHost: String
        get() = prefs.getString("bound_host", "") ?: ""
        set(v) = prefs.edit { if (v.isBlank()) remove("bound_host") else putString("bound_host", v.lowercase()) }

    /** rebind：用户明确加入这台 Familiar（扫码加入 / 首开页填入口并登录）：覆盖绑定；其余保存（刷新令牌、自动登录）只在还没绑定时记下 */
    fun saveSession(s: Session, rebind: Boolean = false) {
        prefs.edit {
            putString("host_id", s.hostId)
            putString("core_url", s.coreUrl)
            putString("access_token", s.accessToken)
            putString("refresh_token", s.refreshToken)
            putLong("expires_at_ms", s.expiresAtMs)
            putString("owner_id", s.ownerId)
            putString("roster", s.roster.joinToString("\n"))
            putString("core_pub", s.corePub)
            putString("roster_kinds", s.rosterKinds.entries.joinToString("\n") { "${it.key}\t${it.value}" })
        }
        if (s.hostId.isNotBlank() && (rebind || boundHost.isBlank())) boundHost = s.hostId
        refreshSeedTrust()
        onSessionChanged?.invoke(s)
    }

    /** 种子只对连过种子那台 Core 的设备生效（AuthApi.BOOTSTRAP） */
    fun refreshSeedTrust() {
        val s = session()
        AuthApi.trustSeed(listOfNotNull(s?.coreUrl, lastCoreUrl(), customEntry()?.url) + (s?.roster ?: emptyList()))
    }

    /**
     * 这台设备的长期凭据 device_secret（pds_…，契约 2 的 4401 回退用）：Core 只在登录 / 加入 / 换凭据时发一次，
     * 刷新令牌也过期时用它换一对新令牌。生命周期与 refresh_token 一致——[clearSession] 一起清，
     * 网络错误、响应里没给都不动它（[AuthApi.noteTicket] 拿到新的才覆盖）。
     */
    var deviceSecret: String
        get() = prefs.getString("device_secret", "") ?: ""
        set(v) = prefs.edit { putString("device_secret", v) }

    /** 会话变化通知（原生传输桥推送 transport.session 用）：登录 / 刷新 / 清空会话后触发；参数为最新会话或 null。 */
    @Volatile var onSessionChanged: ((Session?) -> Unit)? = null

    /** 契约 2 的 device_secret 落盘口交给 [AuthApi]：那张手边票在 AuthApi 的 companion 里（CoreClient 的连接循环拿不到
     *  本实例），所以由这里注册——Graph 里 store 先于 auth 建，注册时顺手把上次存着的凭据装回手边票。
     *  手机冷重启后直连 HTTP 被掐、只剩 Noise WS 时，靠它换令牌，不用重新登记设备（D12）。
     *  **放在 deviceSecret 声明之后**：InitOrderTest 锁死「init 不许读它之后才声明的属性」。 */
    init {
        AuthApi.attachDeviceSecret(deviceSecret) { deviceSecret = it }
    }

    /**
     * 重新登录 / 清理会话：清地址、令牌、设备凭据、名册、Core 公钥，并把 [AuthApi] 手边票（refresh_token / device_secret）一起清掉。
     * [keepBinding] 默认 true：普通重新登录（令牌失效后重新登录）只清会话，保留 [boundHost] 让同主机防串台校验继续生效；
     * 用户主动退出、切换主机、回首开重置传 false（或直接用 [clearBindingAndSession]），绑定一起清零——
     * 避免切到新主机时撞上旧 boundHost 陷入 WrongCoreScreen 死循环，也避免旧票经 nextNoiseToken 继续发出。
     * last_seq、自选入口、其他本机数据都留着。
     */
    fun clearSession(keepBinding: Boolean = true) {
        prefs.edit {
            for (k in listOf("core_url", "access_token", "refresh_token", "device_secret", "expires_at_ms", "owner_id", "roster", "core_pub", "roster_kinds", "host_id")) remove(k)
            if (!keepBinding) remove("bound_host")
        }
        AuthApi.clearTicket()
        refreshSeedTrust()
        onSessionChanged?.invoke(null)
    }

    /** 主动退出 / 切换主机 / 回首开重置：会话、手边票和设备绑定一起清零 */
    fun clearBindingAndSession() = clearSession(keepBinding = false)

    /** 上次连过的 Core 地址；自动登录用它，没有就用首开分流填的入口（Graph.savedCoreUrl）。 */
    fun lastCoreUrl(): String? = prefs.getString("core_url", null)

    /** 扫码加入（CONTRACT「扫码加入」）待用的链接 `familiar://join#…`：里面带一次性配对令牌，存加密 prefs；连上拿到令牌或失败后清掉 */
    var pendingJoin: String?
        get() = prefs.getString("pending_join", null)
        set(v) = prefs.edit { if (v == null) remove("pending_join") else putString("pending_join", v) }

    var lastSeq: Long
        get() = prefs.getLong("last_seq", 0)
        set(v) = prefs.edit { putLong("last_seq", v) }

    /** Core 的数据纪元（hello_ok.epoch）：hello 带上，别的设备重置 / 导入后对不上，Core 让这端全量重拉 */
    var dataEpoch: String?
        get() = prefs.getString("data_epoch", null)
        set(v) = prefs.edit { putString("data_epoch", v) }

    /** 首启能力告知页看过（onboarding-empty §4，disclosure_v1） */
    var disclosed: Boolean
        get() = plain.getBoolean("disclosure_v1", false)
        set(v) = plain.edit { putBoolean("disclosure_v1", v) }

    var onboarded: Boolean
        get() = plain.getBoolean("onboarded", false)
        set(v) = plain.edit { putBoolean("onboarded", v) }

    /** 用我自己的机器（OwnMachineScreen）：自选入口，存明文 pam_plain，对应 web bridge.ts customEntry。 */
    data class CustomEntry(val url: String, val hostId: String, val corePub: String)

    fun customEntry(): CustomEntry? {
        val url = plain.getString("own_machine_url", null)?.takeIf { it.isNotBlank() } ?: return null
        return CustomEntry(url, plain.getString("own_machine_host_id", "") ?: "", plain.getString("own_machine_core_pub", "") ?: "")
    }

    fun saveCustomEntry(url: String, hostId: String, corePub: String) = plain.edit {
        putString("own_machine_url", url); putString("own_machine_host_id", hostId); putString("own_machine_core_pub", corePub)
    }

    fun clearCustomEntry() = plain.edit { remove("own_machine_url"); remove("own_machine_host_id"); remove("own_machine_core_pub") }

    /** 剪贴板里读到的 FAMILIAR-xxx 共享算力链接，等 Core 就绪后由上层兑换（first-open §乙）。 */
    var pendingShareCode: String?
        get() = plain.getString("pending_share_code", null)?.takeIf { it.isNotBlank() }
        set(v) = plain.edit { if (v != null) putString("pending_share_code", v) else remove("pending_share_code") }

    @SuppressLint("HardwareIds")
    fun nodeId(): String {
        plain.getString("node_device_id", null)?.let { return it }
        val aid = Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID)
        val id = if (aid.isNullOrBlank() || aid == "9774d56d682e549c") UUID.randomUUID().toString() else "android-$aid"
        plain.edit { putString("node_device_id", id) }
        return id
    }
}
