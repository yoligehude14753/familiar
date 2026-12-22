// Familiar 替用户在系统设置里点到配对窗口的纯逻辑（hands/shell/PairingScreen.kt 的 PairingNav）。
package dev.yoli.pam.hands.shell

import org.junit.Assert.assertEquals
import org.junit.Test

class PairingNavTest {
    private fun next(vararg texts: String, checked: Set<String> = emptySet()) = PairingNav.next(texts.toList(), checked)

    @Test fun `developer options list taps into the wireless debugging row`() {
        assertEquals(PairingNav.Step.Tap("无线调试"), next("开发者选项", "USB 调试", "无线调试", "已连接到 Wi-Fi"))
    }

    @Test fun `wireless debugging page taps pair with code`() {
        assertEquals(PairingNav.Step.Tap("使用配对码配对设备"), next("无线调试", "使用无线调试", "设备名称", "IP 地址和端口", "192.168.1.5:41235", "使用配对码配对设备"))
        assertEquals(PairingNav.Step.Tap("Pair device with pairing code"), next("Wireless debugging", "Pair device with pairing code"))
    }

    @Test fun `pairing window with a code is left alone for the reader`() {
        assertEquals(PairingNav.Step.Nothing, next("与设备配对", "WLAN 配对码", "482 913", "IP 地址和端口", "192.168.1.5:37145", "取消"))
    }

    @Test fun `allow on this network checks always then allows`() {
        val dialog = arrayOf("要允许在此网络上进行无线调试吗？", "网络名称 (SSID)", "home", "始终允许在此网络上使用", "允许", "取消")
        assertEquals(PairingNav.Step.Tap("始终允许在此网络上使用", check = true), next(*dialog))
        assertEquals(PairingNav.Step.Tap("允许"), next(*dialog, checked = setOf("始终允许在此网络上使用")))
    }

    @Test fun `unknown screens are not touched`() {
        assertEquals(PairingNav.Step.Nothing, next("设置", "WLAN", "蓝牙", "允许"))
    }

    @Test fun `consent prompt is left to the user in either language`() {
        assertEquals(PairingNav.Step.Nothing, PairingNav.navigationOnly(listOf("要允许在此网络上进行无线调试吗？", "始终允许在此网络上使用", "允许")))
        assertEquals(PairingNav.Step.Nothing, PairingNav.navigationOnly(listOf("Allow wireless debugging on this network?", "Always allow on this network", "Allow")))
        assertEquals(PairingNav.Step.Tap("Pair device with pairing code"), PairingNav.navigationOnly(listOf("Pair device with pairing code")))
    }
}
