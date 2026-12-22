// 主聊天零模型硬闸门（P1-10，ui/ChatScreen.kt 的 ModelGate）：只在「主聊天 + 连着 + 模块开着 + models.list 明确 usable == false」时
// 用卡片替换发送栏。断线（连接遮罩负责）、旁聊 / 群聊、模块关着、状态还没读回来（null）都不拦——免得拦错或闪一下卡片。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ModelGateTest {
    @Test fun blocksOnlyWhenMainChatHasNoUsableModel() {
        assertTrue(ModelGate.block(isMain = true, isGroup = false, connected = true, modulesOn = true, usable = false))
    }

    @Test fun doesNotBlockBeforeTheAnswerArrives() {
        assertFalse(ModelGate.block(true, false, connected = true, modulesOn = true, usable = null))
        assertFalse(ModelGate.block(true, false, connected = true, modulesOn = true, usable = true))
    }

    @Test fun doesNotBlockOfflineOrSideChats() {
        assertFalse("断线由连接遮罩负责，不在发送栏拦", ModelGate.block(true, false, connected = false, modulesOn = true, usable = false))
        assertFalse("旁聊不拦", ModelGate.block(isMain = false, isGroup = false, connected = true, modulesOn = true, usable = false))
        assertFalse("群聊不拦", ModelGate.block(isMain = true, isGroup = true, connected = true, modulesOn = true, usable = false))
    }

    @Test fun doesNotBlockWhenModelSourcesModuleIsOff() {
        assertFalse(ModelGate.block(true, false, connected = true, modulesOn = false, usable = false))
    }

    /**
     * 首跑引导 vs 模型门的优先级（与 Web 同一口径）：引导进行中这张卡让位，引导走完 / 跳过后照旧出现。
     * 让位的只是**卡片**（谁先上屏），不是 [ModelGate.block]（发不发得出去）—— 那条硬闸门一个字没松。
     */
    @Test fun cardYieldsToTheFirstRunTourWithoutWeakeningTheGate() {
        assertFalse("引导进行中：卡片不画（整屏导览在上面）", ModelGate.cardVisible(gated = true, touring = true))
        assertTrue("引导收工后：没有可用模型就照旧出卡，门没被藏掉", ModelGate.cardVisible(gated = true, touring = false))
        assertFalse("没到该出卡的时候", ModelGate.cardVisible(gated = false, touring = true))
        assertFalse("没到该出卡的时候（引导已收工）", ModelGate.cardVisible(gated = false, touring = false))
        // 闸门本身不受引导影响：引导期间照样发不出去
        assertTrue("硬闸门不因引导放松", ModelGate.block(isMain = true, isGroup = false, connected = true, modulesOn = true, usable = false))
    }

    @Test fun cardPointsAtSettingsAndReplacesComposer() {
        // 静态守卫：卡片在 Composer 的位置上（不是额外叠加一行提示），并且能跳 设置 › 模型
        val f = java.io.File("src/main/java/dev/yoli/pam/ui/ChatScreen.kt").takeIf { it.exists() }
            ?: java.io.File("app/src/main/java/dev/yoli/pam/ui/ChatScreen.kt")
        val s = f.readText()
        assertTrue("用 ModelGate.block 判定", "ModelGate.block(" in s)
        assertTrue("读 models.list", "\"models.list\"" in s)
        assertTrue("模型来源变了要重读", "models.updated" in s)
        assertTrue("替换发送栏而不是叠加", "} else Composer(" in s)
        assertTrue("卡片能跳 设置 › 模型", "nav(\"settings\", \"model\", null)" in s)
        assertTrue("文案说清三条出路", "chat_gate_body" in s && "chat_gate_cta" in s)
    }
}
