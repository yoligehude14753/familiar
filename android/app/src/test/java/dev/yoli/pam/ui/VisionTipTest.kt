// 选了图时输入框上方「只送文字」那句（ui/ChatComposer.kt visionBlocked，同 web lib/modelSource visionTip）：
// 只在先用的模型明确看不了图、也没有别的来源能转述时提示；来源没说（sees=null）、旧 Core 没回都不提示
package dev.yoli.pam.ui

import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class VisionTipTest {
    @Test fun onlyWhenNoOneCanSee() {
        assertTrue(visionBlocked(jsonOf("sees" to false, "describer" to null)))
        assertFalse(visionBlocked(jsonOf("sees" to false, "describer" to "gpt-5.5")))
        assertFalse(visionBlocked(jsonOf("sees" to null, "describer" to null)))
        assertFalse(visionBlocked(jsonOf("sees" to true, "describer" to null)))
        assertFalse(visionBlocked(null))
    }
}
