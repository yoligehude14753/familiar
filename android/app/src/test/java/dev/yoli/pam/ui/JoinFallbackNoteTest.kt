// 退路页那一行提示取哪一句（P1）：状态提示（相册读不出 / 图里没码 / 粘贴的不是我们的链接 / 粘贴板空了）优先，
// 「打不开相机」只做兜底。以前把相机那句排在前：相机一失败，用户接着从相册选、粘贴链接得到的结果全被遮住，
// 页面一直挂着「打不开相机」，看起来像刚发生的事。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class JoinFallbackNoteTest {
    @Test fun statusWinsOverCameraFailure() {
        assertEquals("相册 / 粘贴的结论要先说", "图里没码", joinFallbackNote("图里没码", "相机打不开"))
    }

    @Test fun cameraFailureIsOnlyTheFallback() {
        assertEquals("没有别的提示时才说相机", "相机打不开", joinFallbackNote(null, "相机打不开"))
    }

    @Test fun nothingToSayStaysNull() {
        assertNull(joinFallbackNote(null, null))
    }

    @Test fun dialogPassesTheNoteInThatOrder() {
        val s = (File("src/main/java/dev/yoli/pam/ui/JoinScan.kt").takeIf { it.exists() }
            ?: File("app/src/main/java/dev/yoli/pam/ui/JoinScan.kt")).readText()
        // 退路页那一个调用点：第 4 个实参必须是「状态优先、相机兜底」
        val call = s.substringAfter("else -> JoinFallback(").substringBefore("onRescan =")
        assertTrue("退路页要按 joinFallbackNote(status, camError) 传", "joinFallbackNote(status, camError)" in call)
        assertTrue("不能反过来传（相机那句会遮住相册 / 粘贴的结果）", "joinFallbackNote(camError" !in s)
        assertTrue("取法只有一处定义", "internal fun joinFallbackNote(status: String?, camError: String?): String? = status ?: camError" in s)
        // 上层结论变了要跟着换（JoinFallback 里 LaunchedEffect(note)）
        assertTrue("上层结论变了退路页要跟着换", "LaunchedEffect(note)" in s)
        assertTrue("兜底那一句仍是同一个资源", "R.string.join_cam_failed" in s)
    }
}
