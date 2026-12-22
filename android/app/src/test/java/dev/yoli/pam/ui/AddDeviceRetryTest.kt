// 「添加手机或电脑」自动重试的收尾（P2）：relay_connecting 自己最多重来两次，第 3 次仍回这个码时界面不能还写着
// 「几秒后自动重试」——那句话一旦不再成立，用户看到的就是一张永远不动的卡。纯逻辑在 AddDeviceLogic（见 AddDeviceLogicTest），
// 这里静态守 AddDeviceDialog 真的按那个结论走：用完换文案 + 按钮变「再试一次」，手动刷新把自动重试预算归零。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class AddDeviceRetryTest {
    private val src: String = (File("src/main/java/dev/yoli/pam/ui/AddDevice.kt").takeIf { it.exists() }
        ?: File("app/src/main/java/dev/yoli/pam/ui/AddDevice.kt")).readText()

    private fun block(start: String, end: String): String =
        src.substringAfter(start).substringBefore(end)

    @Test fun autoRetryBudgetComesFromTheSharedConstant() {
        // 预算只写在一处（AddDeviceLogic.RELAY_AUTO_RETRIES），界面上不再出现魔法数字 2
        assertTrue("重试次数按纯逻辑的结论走", "AddDeviceLogic.relayRetryAfter(autoRetries)" in src)
        assertFalse("不许再写死 autoRetries < 2", "autoRetries < 2" in src)
        assertFalse("不许再写死 autoRetries < 3", "autoRetries < 3" in src)
    }

    @Test fun retriesUsedUpSwitchesTheCopyAndTheButton() {
        val effect = block("LaunchedEffect(generation) {", "LaunchedEffect(pair) {")
        // 额度用完：换成 relay_unavailable 那条（不再是「几秒后自动重试」），并记下「用完了」让按钮跟着换
        assertTrue("用完换文案", "failRes = next.res" in effect)
        assertTrue("记下用完", "retryUsedUp = true" in effect)
        assertTrue("自己还会重试时才 delay + generation++",
            effect.indexOf("delay(3_000)") < effect.indexOf("failRes = next.res"))
        // 按钮：用完 → 「再试一次」；否则仍是「重新生成」
        assertTrue("用完的按钮文案是再试一次", "R.string.dev_add_retry" in src)
        assertTrue("默认仍是重新生成", "R.string.dev_add_refresh" in src)
        assertTrue("按状态选按钮文案",
            "if (retryUsedUp) R.string.dev_add_retry else R.string.dev_add_refresh" in src)
    }

    @Test fun manualRefreshResetsTheAutoRetryBudget() {
        // 手动刷新（「重新生成 / 再试一次」）必须把 autoRetries 归零：不归零的话下一轮一开始额度就是满的，
        // 界面又停在「几秒后自动重试」却不再动
        val button = src.substringAfter("dismissButton = {").substringBefore("onDismissRequest =")
        assertTrue("手动刷新重置 autoRetries", "autoRetries = 0" in button)
        assertTrue("仍然递增 generation 触发重新生成", "generation++" in button)
        assertTrue("刷新中不可点", "enabled = !loading" in button)
        assertTrue("刷新按钮在 AlertDialog 的 dismissButton 上", "TextButton({ autoRetries = 0" in src)
        // 新一轮开始也要先把「用完了」放下（否则文案还挂着上一轮的结论）
        assertTrue("新一轮重置 retryUsedUp", "retryUsedUp = false" in block("LaunchedEffect(generation) {", "LaunchedEffect(pair) {"))
    }
}
