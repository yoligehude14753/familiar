// 0.3.9.1 Android 冒烟 A13：系统分享进来的文字 / 文件，前台正开着旁聊就进那个旁聊，否则进主聊天，不弹选会话。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatViewModel
import dev.yoli.pam.ui.ShareTarget
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareTargetTest {
    @After fun reset() { ShareTarget.publish(this, ShareTarget.MAIN); ShareTarget.release(this) }

    @Test fun openSideChatGetsTheShare() {
        assertEquals("s1", ShareTarget.of(onChatTab = true, overlayOpen = false, isMain = false, kind = "chat", sessionId = "s1"))
        // 新旁聊草稿页：键和草稿页的输入框 / 附件条一致
        assertEquals(ChatViewModel.DRAFT_KEY, ShareTarget.of(true, false, false, "chat", null))
    }

    @Test fun everythingElseGoesToMain() {
        assertEquals(ShareTarget.MAIN, ShareTarget.of(true, false, true, "chat", "m1")) // 主聊天
        assertEquals(ShareTarget.MAIN, ShareTarget.of(false, false, false, "chat", "s1")) // 在动态 / 灵感等别的 tab
        assertEquals(ShareTarget.MAIN, ShareTarget.of(true, true, false, "chat", "s1")) // 聊天上面开着覆盖页（设置、搜索…）
        assertEquals(ShareTarget.MAIN, ShareTarget.of(true, false, false, "group", "g1")) // 群聊不是旁聊
        assertEquals(ShareTarget.MAIN, ShareTarget.of(true, false, false, "bot", "b1")) // Bot 单聊不是旁聊
    }

    @Test fun isHereAvoidsReopening() {
        assertTrue(ShareTarget.isHere("s1", isMain = false, kind = "chat", sessionId = "s1"))
        assertFalse(ShareTarget.isHere("s1", false, "chat", "s2"))
        assertFalse(ShareTarget.isHere("s1", true, "chat", "s1"))
        assertFalse(ShareTarget.isHere("s1", false, "group", "s1"))
        assertTrue(ShareTarget.isHere(ShareTarget.MAIN, true, "chat", null))
        assertTrue(ShareTarget.isHere(ShareTarget.MAIN, true, "chat", "m1"))
        assertFalse(ShareTarget.isHere(ShareTarget.MAIN, false, "chat", "s1"))
        assertTrue(ShareTarget.isHere(ChatViewModel.DRAFT_KEY, false, "chat", null))
        assertFalse(ShareTarget.isHere(ChatViewModel.DRAFT_KEY, false, "chat", "s1"))
        assertFalse(ShareTarget.isHere(ChatViewModel.DRAFT_KEY, true, "chat", null))
    }

    @Test fun defaultsToMainBeforeAnyScreenRegisters() {
        assertEquals(ShareTarget.MAIN, ShareTarget.current)
    }

    // 分享在发起方任务里另起一个实例：旧实例登记的旁聊不会被新实例的 release 冲掉；登记者自己离开才回主聊天
    @Test fun onlyTheOwnerClearsTheTarget() {
        val familiarTask = Any(); val shareTask = Any()
        ShareTarget.publish(familiarTask, "s1")
        ShareTarget.release(shareTask)
        assertEquals("s1", ShareTarget.current)
        ShareTarget.publish(shareTask, "s1")
        ShareTarget.release(familiarTask)
        assertEquals("s1", ShareTarget.current)
        ShareTarget.release(shareTask)
        assertEquals(ShareTarget.MAIN, ShareTarget.current)
    }
}
