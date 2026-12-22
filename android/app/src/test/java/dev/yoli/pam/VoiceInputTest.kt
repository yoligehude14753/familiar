// 语音输入纯逻辑（docs/design/voice-input.md）：本机引擎选择、阶段（启动中 → 正在听）、通话打断、识别文字拼接。
package dev.yoli.pam

import dev.yoli.pam.ui.DictPhase
import dev.yoli.pam.voice.VoiceInput
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class VoiceInputTest {
    // 自带模型为主：就绪 → Sherpa；握手有清单、没下完 → Offer；还不知道 → Pending；没有「系统识别」「模型不存在」这两支
    @Test fun chooseBundledModel() {
        assertEquals(VoiceInput.Engine.Sherpa, VoiceInput.choose(VoiceInput.ModelAvail.Ready, sherpaOk = true))
        assertEquals(VoiceInput.Engine.Offer, VoiceInput.choose(VoiceInput.ModelAvail.Hosted, sherpaOk = true))
        assertEquals(VoiceInput.Engine.Pending, VoiceInput.choose(VoiceInput.ModelAvail.Unknown, sherpaOk = true))
        // 原生库在这台机器上用不了（32 位 / x86）：模型下没下都不用自带引擎，也不引导下载
        for (m in VoiceInput.ModelAvail.values()) assertEquals(VoiceInput.Engine.None, VoiceInput.choose(m, sherpaOk = false))
        assertEquals(setOf("Pending", "Sherpa", "Offer", "None"), VoiceInput.Engine.values().map { it.name }.toSet())
        assertEquals(setOf("Unknown", "Hosted", "Ready"), VoiceInput.ModelAvail.values().map { it.name }.toSet())
    }

    // 引擎没回报就绪时阶段是启动中，回报后才是正在听；其它阶段不受就绪回报影响
    @Test fun listeningOnlyAfterEngineReady() {
        assertEquals(DictPhase.Listening, DictPhase.Starting.ready())
        assertEquals(DictPhase.Idle, DictPhase.Idle.ready())
        assertEquals(DictPhase.Finishing, DictPhase.Finishing.ready())
        assertEquals(DictPhase.Listening, DictPhase.Listening.ready())
        assertEquals(listOf("Idle", "Starting", "Listening", "Finishing"), DictPhase.values().map { it.name })
    }

    @Test fun callStopsDictation() {
        assertTrue(!VoiceInput.callInterrupts(android.media.AudioManager.MODE_NORMAL))
        assertTrue(VoiceInput.callInterrupts(android.media.AudioManager.MODE_RINGTONE))
        assertTrue(VoiceInput.callInterrupts(android.media.AudioManager.MODE_IN_CALL))
        assertTrue(VoiceInput.callInterrupts(android.media.AudioManager.MODE_IN_COMMUNICATION))
        assertTrue(VoiceInput.callInterrupts(android.media.AudioManager.MODE_CALL_SCREENING))
        assertTrue(!VoiceInput.callInterrupts(android.media.AudioManager.MODE_INVALID))
    }

    @Test fun joinAfterExistingText() {
        assertEquals("你好", VoiceInput.join("", " 你好 "))
        assertEquals("帮我查一下明天天气", VoiceInput.join("帮我", "查一下明天天气"))
        assertEquals("open Chrome", VoiceInput.join("open", "Chrome"))
        assertEquals("open Chrome", VoiceInput.join("open ", "Chrome"))
        assertEquals("已有", VoiceInput.join("已有", "  "))
    }
}
