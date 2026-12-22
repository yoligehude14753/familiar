package dev.yoli.pam

import dev.yoli.pam.ui.PayStage
import dev.yoli.pam.ui.approvalCardOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 手机付款卡的卡名和批后状态按这一下实际做的事（card.stage）：进结算页核对不说下单、批完不说已批准付款；商品只读到一部分时注明 */
class PayStageTest {
    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject

    @Test fun reviewIsNotOrderOrPayment() {
        val s = PayStage.of("review")
        assertEquals(R.string.apr_t_review, s.cat)
        assertEquals(R.string.apr_h_review_fmt, s.head)
        assertEquals(R.string.apr_allowed_review, s.allowed)
        assertEquals(R.string.apr_denied_review, s.denied)
        assertEquals(R.string.apr_expired_review, s.expired)
    }

    @Test fun orderAndPaySayWhatTheyDo() {
        assertEquals(R.string.apr_t_order, PayStage.of("order").cat)
        assertEquals(R.string.apr_allowed_order, PayStage.of("order").allowed)
        assertEquals(R.string.apr_t_pay, PayStage.of("pay").cat)
        assertEquals(R.string.apr_allowed_pay, PayStage.of("pay").allowed)
        assertEquals(R.string.apr_denied_paid, PayStage.of("pay").denied)
    }

    @Test fun noStageKeepsTheOldWording() {
        val s = PayStage.of(null)
        assertEquals(R.string.apr_t_checkout, s.cat)
        assertEquals(R.string.apr_h_checkout_fmt, s.head)
        assertEquals(R.string.apr_allowed_pay, s.allowed)
        assertEquals(R.string.apr_denied_pay, s.denied)
    }

    @Test fun cardParsesStageAndPartialItems() {
        val c = approvalCardOf(obj("""{"kind":"payment","merchant":"某外卖 App","stage":"review","items_partial":true,"items":["商品甲 ×1"]}"""))
        assertEquals("review", c.stage)
        assertTrue(c.itemsPartial)
        val old = approvalCardOf(obj("""{"kind":"payment","merchant":"m","stage":"bogus"}"""))
        assertNull(old.stage)
        assertFalse(old.itemsPartial)
    }
}
