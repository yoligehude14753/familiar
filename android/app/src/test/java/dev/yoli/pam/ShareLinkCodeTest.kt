// 算力链接解析（ui/ShareScreens.kt ShareCode.fromLink）：familiar://share?code=… 与 https://familiar.yoliyoli.uk/s#… 里认 FAMILIAR-XXXX-XXXX-XXXX-XXXX；
// 位数不够（0.3.7 冒烟 A1 的 FAMILIAR-TEST-0000）要返回 null，MainActivity 据此给提示而不是静默。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ShareCode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareLinkCodeTest {
    private val code = "FAMILIAR-ABCD-EFGH-JKMN-PQRS"

    @Test fun schemeLinkYieldsCode() {
        assertEquals(code, ShareCode.fromLink("familiar://share?code=$code"))
    }

    @Test fun httpsFragmentLinkYieldsCode() {
        assertEquals(code, ShareCode.fromLink("https://familiar.yoliyoli.uk/s#$code"))
    }

    @Test fun percentEncodedAndLowercaseNormalized() {
        assertEquals(code, ShareCode.fromLink("familiar://share?code=FAMILIAR%2Dabcd%2Defgh%2Djkmn%2Dpqrs"))
        assertEquals("FAMILIAR-0000-1111-ABCD-EFGH", ShareCode.fromLink("familiar://share?code=FAMILIAR-OOOO-IILL-ABCD-EFGH"))
    }

    @Test fun shortOrMalformedCodeIsNull() {
        assertNull(ShareCode.fromLink("familiar://share?code=FAMILIAR-TEST-0000"))
        assertNull(ShareCode.fromLink("familiar://share?code=FAMILIAR-TEST0000"))
        assertNull(ShareCode.fromLink("familiar://share?code="))
        assertNull(ShareCode.fromLink("familiar://share"))
        assertNull(ShareCode.fromLink(""))
        assertNull(ShareCode.fromLink(null))
    }

    /** 0.3.9 冒烟 A4：链接框里有内容但格式不对时要在框下提示（兑换键这时是灰的）；空着不提示 */
    @Test fun badFormatOnlyWhenTypedAndUnrecognized() {
        assertTrue(ShareCode.badFormat("abc123"))
        assertTrue(ShareCode.badFormat("FAMILIAR-AB12"))
        assertTrue(ShareCode.badFormat("FAMILIAR-UUUU-UUUU-UUUU-UUUU"))
        assertFalse(ShareCode.badFormat(""))
        assertFalse(ShareCode.badFormat("   "))
        assertFalse(ShareCode.badFormat(null))
        assertFalse(ShareCode.badFormat(code))
        assertFalse(ShareCode.badFormat("familiar abcd efgh jkmn pqrs")) // 小写、空格分隔也认得出，不提示
    }

    /** 屏幕 / 转发文本里的连字符常常不是 ASCII（7 端同一份字符类，见 ops/ci/gen_codes.py 的 SEP_CLASS）：
     *  U+2011（旧版网页 keepCodeText 的产物，实际踩坑的就是它）、U+2012、U+2013、U+2212 与全角 U+FF0D 都要认；
     *  历史前缀（ShareCode.HISTORIC_PREFIXES）也认，出口一律规范化成 FAMILIAR-…；em dash（U+2014）与全角斜杠（U+FF0F）不是连字符，不折。 */
    @Test fun hyphenVariantsAndHistoricPrefix() {
        // 历史前缀不在这里写死：本端要认的那几个前缀由 ShareCode.HISTORIC_PREFIXES 给出（唯一真源是身份表）
        val old = ShareCode.HISTORIC_PREFIXES[0]
        assertEquals(code, ShareCode.fromLink("老王送了你 10M 的算力：FAMILIAR\u2011ABCD\u2011EFGH\u2011JKMN\u2011PQRS ，打开 Familiar 粘贴就行"))
        assertEquals(code, ShareCode.fromLink("FAMILIAR\uFF0DABCD\uFF0DEFGH\uFF0DJKMN\uFF0DPQRS"))
        assertEquals(code, ShareCode.fromLink("FAMILIAR\u2010ABCD\u2012EFGH\u2013JKMN\u2212PQRS"))
        assertEquals(code, ShareCode.fromLink("$old-ABCD-EFGH-JKMN-PQRS"))
        assertEquals(code, ShareCode.fromLink("${old.lowercase()}\u2011abcd\u2011efgh\u2011jkmn\u2011pqrs"))
        assertEquals(code, ShareCode.fromLink("Hi，我送了你 10M 的额度：$old\u2011ABCD\u2011EFGH\u2011JKMN\u2011PQRS 快点在 Familiar 里用吧"))
        // 前缀宽容不等于本体宽容
        assertNull(ShareCode.fromLink("$old-ABCD-EFGH"))
        // 不折的两条
        assertNull(ShareCode.fromLink("FAMILIAR\u2014ABCD\u2014EFGH\u2014JKMN\u2014PQRS"))
        assertNull(ShareCode.fromLink("FAMILIAR\uFF0FABCD\uFF0FEFGH\uFF0FJKMN\uFF0FPQRS"))
        // 输入框提示：旧前缀 / 连字符变体都算「格式对」，不再误报
        assertFalse(ShareCode.badFormat("$old\u2011ABCD\u2011EFGH\u2011JKMN\u2011PQRS"))
    }

    @Test fun codeWithUIsNotCrockford() {
        assertNull(ShareCode.fromLink("familiar://share?code=FAMILIAR-UUUU-UUUU-UUUU-UUUU"))
    }

    @Test fun tokenCountsNeverUseWanOrYi() {
        assertEquals(listOf("10B", "100M", "10M", "41K", "5"), listOf(10_000_000_000L, 100_000_000L, 10_000_000L, 41_000L, 5L).map { ShareCode.tokens(it) })
    }

    @Test fun remainingCreditsUseBothDailyLimitsAndNeverInventUsage() {
        val limits = jsonOf("daily_tokens" to 100L, "per_device_daily_tokens" to 60L)
        fun quota(shared: Long?, device: Long?) = ShareCode.dailyQuota(
            jsonOf("limits" to limits, "usage" to jsonOf("today" to shared), "device_usage" to jsonOf("today" to device))
        )
        assertEquals(ShareCode.DailyQuota(60L, 20L), quota(80L, 10L))
        assertEquals(ShareCode.DailyQuota(60L, 5L), quota(10L, 55L))
        assertEquals(ShareCode.DailyQuota(60L, null), quota(null, 55L))
        assertEquals(ShareCode.DailyQuota(60L, 0L), quota(103L, null))
        assertEquals(ShareCode.DailyQuota(90L, 60L),
            ShareCode.dailyQuota(jsonOf("today_cap" to 90L, "today_tokens" to 30L)))
        assertEquals(ShareCode.DailyQuota(90L, null), ShareCode.dailyQuota(jsonOf("today_cap" to 90L)))
        assertEquals(ShareCode.DailyQuota(90L, 0L), ShareCode.dailyQuota(jsonOf("today_cap" to 90L, "today_left" to 0L)))
        assertEquals(ShareCode.DailyQuota(100L, 40L),
            ShareCode.dailyQuota(jsonOf("limits" to jsonOf("daily_tokens" to 100L), "usage" to jsonOf("today" to 60L))))
        assertEquals(ShareCode.DailyQuota(null, null), ShareCode.dailyQuota(jsonOf()))
    }

    @Test fun inviteLinkCarriesAmount() {
        assertEquals("10M", ShareCode.amt("quota", dev.yoli.pam.proto.jsonOf("total_tokens" to 10_000_000L, "daily_tokens" to 1_000_000L)))
        assertEquals("d10M", ShareCode.amt("quota", dev.yoli.pam.proto.jsonOf("daily_tokens" to 10_000_000L)))
        assertEquals("u", ShareCode.amt("unlimited", null))
        assertNull(ShareCode.amt("quota", null))
        assertTrue(ShareCode.link(code, null, "10B").endsWith("#$code&amt=10B"))
        assertTrue(ShareCode.link(code, null).endsWith("#$code"))
    }

    @Test fun shareAmountsUseMAndB() {
        assertEquals("10M", ShareCode.mb(10_000_000L))
        assertEquals("100M", ShareCode.mb(100_000_000L))
        assertEquals("10B", ShareCode.mb(10_000_000_000L))
        assertEquals("1.5B", ShareCode.mb(1_500_000_000L))
        assertEquals(50_000_000L, ShareCode.parseMB("50M"))
        assertEquals(2_000_000_000L, ShareCode.parseMB(" 2b "))
        assertEquals(1_500_000L, ShareCode.parseMB("1.5"))
        assertNull(ShareCode.parseMB("0M"))
        assertNull(ShareCode.parseMB("10K"))
        assertNull(ShareCode.parseMB("ten"))
    }

    /** 裸口令折叠（D12）：O→0 / I→1 / L→1 必须在「判纯数字」之前——折完是 16 位纯数字的串是伪装成口令的数字串，不是口令 */
    @Test fun bareCodeFoldsBeforeTheDigitsCheck() {
        assertNull("全 O 折完是纯数字", ShareCode.bare("OOOO-OOOO-OOOO-OOOO"))
        assertNull("全 I 折完是纯数字", ShareCode.bare("IIII-IIII-IIII-IIII"))
        assertNull("末位 o 折成 0", ShareCode.bare("123456789012345o"))
        assertEquals("抄成 O/I/L 的真口令仍能归一", "FAMILIAR-7KQ2-X9M3-4N8P-A2B0", ShareCode.bare("7KQ2X9M34N8PA2BO"))
    }
}
