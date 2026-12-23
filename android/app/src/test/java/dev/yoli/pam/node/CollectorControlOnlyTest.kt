// 采集轮次（图片 / 录音视频 / 回填 / 立即同步）的 sources.register / sources.list 都带 control_only:true：
// 新 Core 只回控制字段（sources.list 另带轻量 media_text），旧 Core 忽略未知键仍回完整形状。
// 不碰 Android，纯 JVM 扫源码；Gradle 单测里和 node 其它测试一起跑。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class CollectorControlOnlyTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/java/dev/yoli/pam/node").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    private fun assertCallsUseControlOnly(file: String, method: String, count: Int) {
        val lines = src(file).lines().filter { it.contains("\"$method\"") }
        assertEquals("$file $method 调用点数", count, lines.size)
        for (line in lines) {
            assertTrue("$file $method 必须带 control_only:true：$line", line.contains("\"control_only\" to true"))
        }
    }

    @Test fun collectionRoundsUseLightweightControlView() {
        assertCallsUseControlOnly("java/dev/yoli/pam/node/ImageReader.kt", "sources.register", 1)
        assertCallsUseControlOnly("java/dev/yoli/pam/node/ImageReader.kt", "sources.list", 1)
        assertCallsUseControlOnly("java/dev/yoli/pam/node/MediaTextReader.kt", "sources.register", 2)
        assertCallsUseControlOnly("java/dev/yoli/pam/node/MediaTextReader.kt", "sources.list", 1)
        assertCallsUseControlOnly("java/dev/yoli/pam/node/DataBackfill.kt", "sources.list", 1)
        assertCallsUseControlOnly("java/dev/yoli/pam/node/SyncKick.kt", "sources.list", 1)
    }

    @Test fun mediaRoundStillReadsLightweightMediaTextSettings() {
        val s = src("java/dev/yoli/pam/node/MediaTextReader.kt")
        for (key in listOf("media_text", "on", "max_seconds", "frames", "backfill")) {
            assertTrue("MediaTextReader 仍读取 media_text.$key", s.contains("\"$key\""))
        }
    }
}
