package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** 短信草稿附件的临时文件：超过一天的清掉，新的留着（短信应用可能还在读）。 */
class SmsDraftFilesTest {
    private fun dir() = Files.createTempDirectory("smsdraft").toFile()

    @Test fun oldFilesAreSweptFreshOnesStay() {
        val d = dir()
        val now = 10_000_000_000L
        val old = File(d, "old.jpg").apply { writeText("x"); setLastModified(now - SmsDraftFiles.KEEP_MS - 1) }
        val fresh = File(d, "fresh.jpg").apply { writeText("x"); setLastModified(now - 1_000) }
        assertEquals(1, SmsDraftFiles.sweep(d, now))
        assertFalse(old.exists())
        assertTrue(fresh.exists())
    }

    @Test fun missingDirAndSubdirsAreHarmless() {
        assertEquals(0, SmsDraftFiles.sweep(File(dir(), "nope"), 1L))
        val d = dir()
        val sub = File(d, "sub").apply { mkdirs() }
        sub.setLastModified(0)
        assertEquals(0, SmsDraftFiles.sweep(d, Long.MAX_VALUE / 2))
        assertTrue(sub.exists())
    }

}
