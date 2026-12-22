// 文件卡打开结果归属及预览生命周期。由 testCnDebugUnitTest 执行，只依赖 JUnit。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class FileOpenReceiptTest {
    private val reports = mutableListOf<Triple<String, String, Boolean>>()
    private fun open(card: String) = FileOpenReceipt(card, "art") { pid, aid, ok -> reports.add(Triple(pid, aid, ok)) }

    @Test fun openingAndLeavingWithoutRenderingDoesNotSendSuccess() {
        open("a")
        assertEquals(0, reports.size)
    }

    @Test fun previewRetryCanSucceedWithoutCountingEveryRedrawOrSubsequentDeletion() {
        val preview = open("a")
        listOf(false, false, true, true, false).forEach(preview::record)
        assertEquals(listOf(Triple("a", "art", false), Triple("a", "art", true)), reports)
    }

    @Test fun previewsOfTheSameArtifactKeepTheirOwnCardAndAttempt() {
        val first = open("a")
        val second = open("b")
        second.record(true)
        first.record(false)
        open("b").record(false)
        assertEquals(listOf(Triple("b", "art", true), Triple("a", "art", false), Triple("b", "art", false)), reports)
    }
}
