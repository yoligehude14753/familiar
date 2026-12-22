// 出处：nanoMuse android/src/android/app/src/main/java/io/github/nanomuse/guard/TapWords.kt（GPL-3.0-or-later，commit f86708a）
// M62：按钮文字的风险词表（付款 / 删除 / 发送 / 注册）已删，点击的风险只来自模型报的 risk 字段（PhoneGuard.checkWithRisk，缺字段一律审批）。
// 这里只剩看输入框属性的脱敏判断（secretField / identityField / entersSend），它们认的是控件，不是按钮上的字。
package dev.yoli.pam.node.hands

/** 一下点按落在哪类风险里（模型在 tap 上报的 risk）。顺序即严重度：越靠前越严。 */
enum class RiskClass(val wire: String) { MONEY("money"), DESTRUCTIVE("destructive"), OUTBOUND("outbound") }

/** 输入框属性的脱敏判断；不看按钮文字，不判点击的风险。 */
object TapWords {
    val secretField = Regex(
        "passw|pwd|密码|口令|verif|otp|一次性|验证码|校验码|动态码|短信码|sms.?code|auth.?code|security.?code|\\bpin\\b|captcha|图形码|cvv|cvc|安全码",
        RegexOption.IGNORE_CASE,
    )
    /** 实名 / 证件号 / 银行卡号输入框：注册时也由用户本人填。 */
    val identityField = Regex(
        "身份证|证件号|实名|真实姓名|银行卡|卡号|id.?card|id.?number|card.?number|cc-number|national.?id|passport",
        RegexOption.IGNORE_CASE,
    )
    /** 在输入框里按回车就等于发消息的 App。 */
    private val chatApps = setOf(
        "com.tencent.mm", "com.tencent.mobileqq", "com.tencent.tim", "com.tencent.wework", "com.alibaba.android.rimet",
        "com.ss.android.lark", "com.larksuite.suite", "org.telegram.messenger", "com.whatsapp", "com.whatsapp.w4b",
        "org.thoughtcrime.securesms", "com.facebook.orca", "com.discord", "com.Slack", "com.microsoft.teams",
        "com.skype.raider", "jp.naver.line.android", "com.google.android.apps.messaging", "com.android.mms",
        "com.sina.weibo", "com.instagram.android", "com.twitter.android", "com.zhiliaoapp.musically", "com.ss.android.ugc.aweme",
    )
    private val sendField = Regex(
        "发送|发消息|消息|说点什么|输入消息|评论|回复|留言|\\bmessage\\b|\\bsend\\b|\\bchat\\b|\\breply\\b|\\bcomment\\b|say something|write a message|type a message",
        RegexOption.IGNORE_CASE,
    )

    /** 当前输入框里按回车是否等于发送：App 是聊天软件，或输入框提示写着消息/发送/回复。搜索框的回车只是搜索。 */
    fun entersSend(packageName: String?, fieldHint: String?): Boolean =
        (packageName != null && packageName in chatApps) || (!fieldHint.isNullOrBlank() && sendField.containsMatchIn(fieldHint))

    fun looksSecret(text: String): Boolean = secretField.containsMatchIn(text)

    fun looksIdentity(text: String): Boolean = identityField.containsMatchIn(text)
}
