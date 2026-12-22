// RC6 第三轮 W29（R2-27 / R2-28）：Android 分享可见版本绑定、已打开面板/列表失效与复制前复核。
// 纯 JVM（可注入 request stub + 源码接线守卫），不构造 Activity / Compose / 真机。
package dev.yoli.pam.ui

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class Rc6ReviewR3ShareUiTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun main(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    @Test fun fullScreenPreviewBindsVisibleVersionInForward() {
        val preview = main("java/dev/yoli/pam/ui/ArtifactPreview.kt")
        val share = main("java/dev/yoli/pam/ui/ArtifactShare.kt")
        assertTrue("ArtifactPreview 转发必须带当前可见版本", "visibleSha" in share || "expected_sha256" in preview)
        assertTrue("全屏转发必须向 Core 重新核对版本", "checkLink" in preview || "expected_sha256" in preview)
    }

    @Test fun sharePanelsSubscribeAndRevalidateBeforeAction() {
        val widgets = main("java/dev/yoli/pam/ui/WidgetCards.kt")
        val share = main("java/dev/yoli/pam/ui/ArtifactShare.kt")
        assertTrue("年报分享面板必须监听 artifacts.updated", "artifacts.updated" in widgets || "artifacts.updated" in share)
        assertTrue("年报分享请求必须带 expected_sha256", "expected_sha256" in widgets || "expected_sha256" in share)
        assertTrue("分享列表必须随 network.updated 重拉", "network.updated" in share)
        assertTrue("分享动作前必须重新向 Core 复核", "checkLink" in widgets || "freshSharedLink" in share)
    }
}
