// A7：phone.use 的最后一屏截图（工作区 phone/<run_id>/last_screen.jpg）认得出来，读屏标签与加载文案走本地化字符串，不读英文「last screen」。
package dev.yoli.pam

import dev.yoli.pam.ui.ImageLabel
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneLastScreenLabelTest {
    @Test fun recognizedByAltFromModel() {
        assertTrue(ImageLabel.isPhoneLastScreen("last screen", "art_1", "/v1/artifacts/art_1/file"))
        assertTrue(ImageLabel.isPhoneLastScreen(" Last Screen ", "art_1", "/v1/artifacts/art_1/file"))
        assertTrue(ImageLabel.isPhoneLastScreen("last_screen", "art_1", "/v1/artifacts/art_1/file"))
        assertTrue(ImageLabel.isPhoneLastScreen("最后一屏", "art_1", "/v1/artifacts/art_1/file"))
    }

    @Test fun recognizedByFileNameOrWorkspacePath() {
        assertTrue(ImageLabel.isPhoneLastScreen("", "last_screen.jpg", "/v1/artifacts/art_1/file"))
        assertTrue(ImageLabel.isPhoneLastScreen("", "art_0123456789ab-last_screen.jpg", "/v1/artifacts/art_1/file"))
        assertTrue(ImageLabel.isPhoneLastScreen("截图", "x", "phone/run_42/last_screen.jpg"))
        assertTrue(ImageLabel.isPhoneLastScreen("", "x", "/v1/workspace/phone/run_42/last_screen.jpg?inline=1"))
    }

    @Test fun otherImagesKeepTheirOwnAlt() {
        assertFalse(ImageLabel.isPhoneLastScreen("猫", "cat.jpg", "/v1/artifacts/art_2/file"))
        assertFalse(ImageLabel.isPhoneLastScreen("", "screenshot.png", "/v1/files/f1?inline=1"))
        assertFalse(ImageLabel.isPhoneLastScreen("the last screenshot", "my_last_screen_notes.txt", "/v1/artifacts/art_3/file"))
    }
}
