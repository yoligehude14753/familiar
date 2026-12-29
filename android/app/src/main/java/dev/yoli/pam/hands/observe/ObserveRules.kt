// 被动观察读不读、发不发（契约「手机无障碍服务」§4）：密码管理器与银行/支付/券商类 App 黑名单、安全窗口（FLAG_SECURE）跳过表、
// 系统界面与 Familiar 自己不读（读多勤由 ScreenPacing 管）。纯 Kotlin。
package dev.yoli.pam.hands.observe

import dev.yoli.pam.R
import dev.yoli.pam.hands.phoneText
import java.util.concurrent.ConcurrentHashMap

object ObserveRules {
    private val PASSWORD_MANAGERS = setOf(
        "com.agilebits.onepassword", "com.onepassword.android", "com.x8bit.bitwarden", "com.lastpass.lpandroid", "keepass2android.keepass2android",
        "keepass2android.keepass2android_nonet", "com.kunzisoft.keepass.free", "com.kunzisoft.keepass.libre", "com.dashlane", "com.callpod.android_apps.keeper",
        "io.enpass.app", "com.google.android.apps.authenticator2", "com.azure.authenticator", "com.authy.authy", "proton.android.pass",
    )
    private val MONEY_APPS = setOf(
        "cmb.pb", "com.icbc", "com.chinamworld.main", "com.android.bankabc", "com.chinamworld.bocmbci", "com.bankcomm.Bankcomm",
        "com.ecitic.bank.mobile", "cn.com.spdb.mobilebank.per", "com.cib.cibmb", "com.yitong.mbank.psbc", "com.pingan.paces.ccms",
        "com.cebbank.mobile.cemb", "com.cmbc.cc.mbank", "com.hxb.mobile.client", "com.unionpay", "com.webank.wemoney",
        "com.hexin.plat.android", "com.eastmoney.android.berlin", "com.htsc.android.zhangle", "com.paypal.android.p2pmobile",
    )
    private val SYSTEM_UI = setOf("com.android.systemui", "com.android.keyguard")
    private val MONEY_SCREENS = Regex("cashier|Cashier|msp\\.ui|PayActivity|WalletActivity")

    private val secure = ConcurrentHashMap.newKeySet<String>()

    /** 截图回 ERROR_TAKE_SCREENSHOT_SECURE_WINDOW 时记下这个包：本进程内不再被动观察它。 */
    fun markSecure(pkg: String) { secure.add(pkg) }

    fun blocked(pkg: String?, activity: String?, ownPackage: String): Boolean {
        if (pkg.isNullOrBlank() || pkg == ownPackage || pkg in SYSTEM_UI || pkg in secure) return true
        if (pkg in PASSWORD_MANAGERS || pkg in MONEY_APPS) return true
        val p = pkg.lowercase()
        if ("bank" in p || "wallet" in p || "password" in p || "keepass" in p) return true
        return activity != null && MONEY_SCREENS.containsMatchIn(activity)
    }

    /** 手机任务碰不碰（T-350）：密码管理器、验证器、银行 / 券商类 App 用同一份名单，不看页面名（收银台照常走付款审批）。 */
    fun credentialApp(pkg: String?): Boolean {
        if (pkg.isNullOrBlank()) return false
        if (pkg in PASSWORD_MANAGERS || pkg in MONEY_APPS) return true
        val p = pkg.lowercase()
        return "bank" in p || "password" in p || "keepass" in p || "authenticator" in p
    }

    val CREDENTIAL_NOTE get() = phoneText(R.string.phone_step_credential_app)
}
