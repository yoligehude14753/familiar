// 相册媒体（A15）：视频容器里的 ISO 6709 坐标解析、media 参数对应的查询条件。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaRowsTest {
    @Test fun parsesIso6709() {
        assertEquals(31.2304 to 121.4737, MediaRows.parseIso6709("+31.2304+121.4737/"))
        assertEquals(31.2304 to 121.4737, MediaRows.parseIso6709("+31.2304+121.4737+012.300/")) // 带海拔
        assertEquals(-33.8688 to -151.2093, MediaRows.parseIso6709("-33.8688-151.2093/"))
        assertEquals(40.0 to 116.0, MediaRows.parseIso6709("+40+116/"))
    }

    @Test fun rejectsMissingZeroAndOutOfRange() {
        assertNull(MediaRows.parseIso6709(null))
        assertNull(MediaRows.parseIso6709(""))
        assertNull(MediaRows.parseIso6709("+0.0000+0.0000/"))
        assertNull(MediaRows.parseIso6709("+91.0+10.0/"))
        assertNull(MediaRows.parseIso6709("garbage"))
    }

    @Test fun saveDirByMimeAndOwnSavedSkipped() {
        assertEquals("Movies/Familiar/", MediaRows.saveDir("video/mp4"))
        assertEquals("Pictures/Familiar/", MediaRows.saveDir("image/jpeg"))
        assertEquals("Download/Familiar/", MediaRows.saveDir("application/pdf"))
        assertTrue(MediaRows.ownSaved("Movies/Familiar/"))
        assertTrue(MediaRows.ownSaved("Pictures/Familiar"))
        assertTrue(MediaRows.ownSaved("movies/familiar/sub/"))
        assertFalse(MediaRows.ownSaved("DCIM/Camera/"))
        assertFalse(MediaRows.ownSaved("Movies/FamiliarFan/"))
        assertFalse(MediaRows.ownSaved(null))
    }

    @Test fun mediaClause() {
        assertEquals("media_type = 1", MediaRows.mediaClause("image"))
        assertEquals("media_type = 3", MediaRows.mediaClause("video"))
        assertEquals("media_type IN (1, 3)", MediaRows.mediaClause("all"))
        assertEquals("media_type IN (1, 3)", MediaRows.mediaClause(null))
    }
}
