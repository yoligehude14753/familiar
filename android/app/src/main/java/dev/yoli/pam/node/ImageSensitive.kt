// 读图的敏感判断（docs/design/portrait.md A.4 最后一条）：端上取出的文字命中任一条，这张图不传、不上报内容，只计入 skipped。
// 用法：ImageSensitive.hit(text) 返回命中的类别（otp / payment_code / id_doc / bank_card / secret），没命中返回 null。
// 以 Core 入库把关（core/src/pam/ingest/images.py 的 sensitive）为准照抄，同一组类别名；两边测试读同一份正反例
// core/tests/data/image_sensitive_cases.json，改一边要同步另一边。成人内容词表只在 Core（端上照常传，Core 入库时拦）。
// Python 的 \d、\s 认全角和其他文字的数字、空白，JVM 的不认（设备上的 ICU 又认），所以这里写成 \p{Nd}、[\s\p{Z}]，三处判得一样。
// 纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/ImageSensitiveTest.kt
package dev.yoli.pam.node

object ImageSensitive {
    private val I = RegexOption.IGNORE_CASE
    private const val OTP_WORD = "验证码|校验码|动态码|动态密码"
    private const val D = "\\p{Nd}"
    private const val S = "[\\s\\p{Z}]"

    /** 验证码字样后面紧跟 4–8 位数字（中间最多 12 个标点 / 空白 / 汉字，可跨行；「code is 123456」、身份验证器的「123 456」写法也算），
     *  或数字在前：「482913 是你的验证码」「482913 is your verification code」 */
    private val OTP = Regex(
        "(?:$OTP_WORD|verification code|security code|one[- ]time (?:pass)?code|(?<![A-Za-z])OTP(?![A-Za-z]))(?:$S+is)?[^0-9a-zA-Z]{0,12}(?:$D{4,8}|$D{3} $D{3})(?!$D)" +
            "|(?<!$D)$D{4,8}$S*(?:是|为)?$S*(?:您|你)?的?(?:$OTP_WORD)" +
            "|(?<!$D)$D{4,8} is your [^\\n]{0,30}?(?:code|OTP)", I)
    private val PAY_CODE = Regex("付款码|收款码|收付款|向商家付款|扫一扫付款|出示付款|payment code|pay(?:ment)? qr", I)
    /** 证件页上才有的字样（聊天里提到「护照」「驾驶证」不算） */
    private val ID_WORDS = Regex("居民身份证|公民身份号码|签发机关|护照号|Passport No|机动车驾驶证|港澳居民来往内地通行证|往来港澳通行证", I)
    private val CN_ID = Regex("(?<![0-9A-Za-z])$D{17}[${D}Xx](?![0-9A-Za-z])")
    private val CARD_WORDS = Regex("卡号|银行卡|信用卡|储蓄卡|借记卡|有效期|card ?number|valid thru|cardholder", I)
    private val CARD_GROUPS = Regex("(?<!$D)$D{4}[ \\-]$D{4}[ \\-]$D{4}[ \\-]$D{4}(?:[ \\-]$D{1,3})?(?!$D)")
    private val DIGITS = Regex("(?<!$D)(?:$D[ \\-]?){12,18}$D(?!$D)")
    private val SECRET = Regex("助记词|私钥|恢复短语|recovery phrase|seed phrase|private key|(?<![A-Za-z])CVV2?(?![A-Za-z])|(?<![A-Za-z])CVC(?![A-Za-z])|安全码[^\\n]{0,6}$D{3}", I)

    /** 银行卡号：去掉空格和横线后 13–19 位，Luhn 校验通过 */
    fun luhn(num: String): Boolean {
        val ds = num.filter { it.isDigit() }.map { it.digitToInt() }
        if (ds.size !in 13..19) return false
        var total = 0
        for ((i, d0) in ds.asReversed().withIndex()) {
            var d = d0
            if (i % 2 == 1) { d *= 2; if (d > 9) d -= 9 }
            total += d
        }
        return total % 10 == 0
    }

    /** 18 位身份证号的校验位（GB 11643），末位可为 X */
    fun cnId(num: String): Boolean {
        if (num.length != 18 || !num.take(17).all { it.isDigit() }) return false
        val w = intArrayOf(7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
        val total = (0 until 17).sumOf { num[it].digitToInt() * w[it] }
        return "10X98765432"[total % 11] == num[17].uppercaseChar()
    }

    /** 这张图不该出设备：返回原因，否则 null。卡号要有「卡号 / 银行卡」这类字样或写成四位一组——光是一串过 Luhn 的数字（订单号十个里有一个）不算 */
    fun hit(text: String?): String? {
        val t = text.orEmpty()
        return when {
            OTP.containsMatchIn(t) -> "otp"
            PAY_CODE.containsMatchIn(t) -> "payment_code"
            ID_WORDS.containsMatchIn(t) || CN_ID.findAll(t).any { cnId(it.value) } -> "id_doc"
            CARD_GROUPS.findAll(t).any { luhn(it.value) } || (CARD_WORDS.containsMatchIn(t) && DIGITS.findAll(t).any { luhn(it.value) }) -> "bank_card"
            SECRET.containsMatchIn(t) -> "secret"
            else -> null
        }
    }
}
