package dev.yoli.pam

import dev.yoli.pam.ui.ComposerFocus
import dev.yoli.pam.ui.SharePrefill
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SharePrefillTest {
    @Test fun sharedTextIsFilledQuietlyOnce() {
        SharePrefill.arrived("把我拼多多上能领的好评返现都领了")
        assertTrue(SharePrefill.take("把我拼多多上能领的好评返现都领了")) // 分享的字：不聚焦、不弹键盘
        assertFalse(SharePrefill.take("把我拼多多上能领的好评返现都领了")) // 之后同样的字再预填（回复失败重填）照常聚焦
    }

    @Test fun otherPrefillsStillFocus() {
        SharePrefill.arrived("分享的字")
        assertFalse(SharePrefill.take("改一下这个定时任务：")) // 定时任务「编辑」之类：聚焦
        assertTrue(SharePrefill.take("分享的字"))
        SharePrefill.arrived(null) // 只分享了文件
        assertFalse(SharePrefill.take(""))
        SharePrefill.arrived("  ")
        assertFalse(SharePrefill.take("  "))
    }

    @Test fun notificationPrefillIsQuiet() {
        // 点通知进主聊天预填没发出去的字：MainScaffold 先 arrived 再填，Composer 取预填时按「不聚焦」处理
        SharePrefill.arrived("没发出去的那句话")
        assertTrue(SharePrefill.take("没发出去的那句话"))
    }

    @Test fun composerReleasesFocusWhenLeavingForeground() {
        assertTrue(ComposerFocus.releaseOnStop(autoFocus = false)) // 主聊天、旁聊：离开前台放焦点，回前台不弹键盘
        assertFalse(ComposerFocus.releaseOnStop(autoFocus = true)) // 新旁聊草稿页、快速对话浮层：自己就是要聚焦
    }
}
