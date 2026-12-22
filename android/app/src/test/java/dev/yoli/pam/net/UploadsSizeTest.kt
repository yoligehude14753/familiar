// Uploads：大小查不到（-1）的文件必须走复制路径数出真实大小，不能把 size=-1 当草稿直接发给 Core（会被 413 当超限）。
package dev.yoli.pam.net

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UploadsSizeTest {
    @Test fun negativeSizeIsUnknown() {
        assertTrue(Uploads.sizeUnknown(-1L))
        assertTrue(Uploads.sizeUnknown(-42L))
    }

    @Test fun zeroAndPositiveAreKnown() {
        assertFalse(Uploads.sizeUnknown(0L))
        assertFalse(Uploads.sizeUnknown(20_048L))
        assertFalse(Uploads.sizeUnknown(Uploads.MAX_BYTES + 1))
    }
}
