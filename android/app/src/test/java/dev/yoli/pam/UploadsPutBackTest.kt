package dev.yoli.pam

import dev.yoli.pam.net.Uploads
import org.junit.Assert.assertEquals
import org.junit.Test

/** 报告提交失败：已取走的附件放回草稿，重试时还在 */
class UploadsPutBackTest {
    private fun ids(l: List<String>) = Uploads.mergeBack(emptyList(), l) { it }

    @Test fun backGoesInFrontAndKeepsWhatIsAlreadyThere() {
        assertEquals(listOf("a", "b", "x"), Uploads.mergeBack(listOf("x"), listOf("a", "b")) { it })
    }

    @Test fun sameIdIsNotDuplicated() {
        assertEquals(listOf("a", "b"), Uploads.mergeBack(listOf("b"), listOf("a", "b")) { it })
        assertEquals(listOf("a"), ids(listOf("a")))
    }
}
