// 输入框里像是写了密码 / 验证码时，发送前在框上方提醒一句（不拦发送）。判法与 Core credentials.py、web lib/credentialHint.ts 同，
// 三边测试读同一份正反例 core/tests/data/credential_cases.json：
// 「密码 / 支付密码 / 验证码 / 口令 / PIN / password …」或「你可以输 / 帮我输」（这条里另提到密码、验证码、支付）后面紧跟 4–8 位数字或带数字的口令串；
// 订单号、金额、件数、带单位的数字不算。发出去 Core 也会把值换成「（已隐去的密码）」，这里只是让他先知道。
package dev.yoli.pam.ui

object CredentialHint {
    // 英文词边界写成 ASCII 前后断言：JVM 单测和设备上（ICU）的 \b 对中文的处理不一样，写死了两边判得一样
    private const val W = "(?<![A-Za-z0-9_])"
    private const val E = "(?![A-Za-z0-9_])"
    private const val CODE_KEY = "(?:短信|手机|登录|动态)?(?:验证码|校验码|动态码|安全码)|$W(?:otp|verification code|security code|one[- ]time code)$E"
    private const val PW_KEY = "(?:支付|银行卡|信用卡|储蓄卡|交易|登录|登陆|开机|锁屏|解锁|取款|账户|账号|网银|微信|支付宝|钱包|App|app|手机|电脑|wifi|WiFi|WIFI|Wi-Fi)?" +
        "(?:密码|口令)|PIN码?|$W(?:password|passwd|passcode|pwd|pin)$E"
    private const val WEAK_KEY = "(?:(?:你|您)(?:可以|就|直接|帮我|替我|给我|先)?|帮我|替我)(?:输入?|填(?:入|上)?)"
    private const val GAP = "(?:\\s*(?:is|was|:)\\s*|[\\s:：=，,、是为就也成用的了]{0,6})[\"'“‘「『（(\\[]?\\s*"
    private const val UNIT = "(?!\\s*(?:年|月|日|号|位|元|块|毛|角|次|个|分钟|分|秒|岁|%|％|天|小时|件|斤|公斤|克|kg|g$E|ml|米|km|楼|层|室|栋|单元|折|人|台|张|条|家))"
    private const val DIGITS = "(?<![\\d.¥\$￥])\\d{4,8}(?![\\d.,，]\\d|\\d)$UNIT"
    private const val CH = "A-Za-z0-9!@#\$%^&*_\\-+=."
    private const val MIXED = "(?=[$CH]*\\d)(?=[$CH]*[A-Za-z])[$CH]{6,32}(?![$CH])"
    private val STRONG = Regex("(?:$CODE_KEY|$PW_KEY)$GAP(?:$DIGITS|$MIXED)", RegexOption.IGNORE_CASE)
    private val WEAK = Regex("$WEAK_KEY$GAP$DIGITS", RegexOption.IGNORE_CASE)
    private val CONTEXT = Regex("密码|口令|验证码|校验码|动态码|支付|付款|指纹|$W(?:password|passcode|pin|otp)$E", RegexOption.IGNORE_CASE)

    fun looksLike(text: String?): Boolean {
        val t = text.orEmpty()
        if (t.isBlank()) return false
        return STRONG.containsMatchIn(t) || (CONTEXT.containsMatchIn(t) && WEAK.containsMatchIn(t))
    }
}
