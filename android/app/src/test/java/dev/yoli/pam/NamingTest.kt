package dev.yoli.pam

import dev.yoli.pam.ui.Naming
import dev.yoli.pam.ui.NamingLogic
import dev.yoli.pam.ui.ShareCode
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

class NamingTest {
    @Test fun parsesNamingGet() {
        val o = Json.parseToJsonElement("""{"asked":false,"user_name":"","assistant_name":"mili","defaults":{"user":"","assistant":"mili"},"suggestions":{"user":["老板","船长"],"assistant":["mili","团子"]}}""").jsonObject
        val n = Naming.of(o)
        assertFalse(n.asked)
        assertEquals("mili", n.defAssistant)
        val renamed = Naming.of(Json.parseToJsonElement("""{"assistant_name":"星星"}""").jsonObject)
        assertEquals("星星", renamed.assistantName)
        assertEquals("mili", renamed.defAssistant)
        assertEquals(listOf("老板", "船长"), n.sugUser)
        assertEquals("mili", Naming.of(Json.parseToJsonElement("""{"asked":true}""").jsonObject).assistantName)
    }

    @Test fun randomNeverRepeatsCurrentOrRecent() {
        val list = listOf("a", "b", "c")
        repeat(50) { i ->
            val v = NamingLogic.nextPick(list, "a", listOf("b"), Random(i))
            assertEquals("c", v)
        }
        assertTrue(NamingLogic.nextPick(list, "a", listOf("b", "c"), Random(1)) in listOf("b", "c"))
        assertEquals("x", NamingLogic.nextPick(listOf("x"), "x", emptyList()))
    }

    @Test fun cleanKeepsOneShortLine() {
        val c = NamingLogic.clean("<b>阿宝</b>\n" + "长".repeat(30))
        assertFalse(c.contains('<') || c.contains('\n'))
        assertEquals(NamingLogic.MAX, c.length)
    }

    @Test fun deviceModelDropsRepeatedMaker() {
        assertEquals("Xiaomi 14", NamingLogic.deviceModel("Xiaomi", "Xiaomi 14"))
        assertEquals("Xiaomi 23127PN0CC", NamingLogic.deviceModel("Xiaomi", "23127PN0CC"))
        assertEquals("samsung SM-S9210", NamingLogic.deviceModel("samsung", " SM-S9210 "))
        assertEquals("HUAWEI Mate 60", NamingLogic.deviceModel("huawei", "HUAWEI Mate 60"))
        assertEquals("Pixel 8", NamingLogic.deviceModel("", "Pixel 8")); assertEquals("Google", NamingLogic.deviceModel("Google", null))
        assertEquals("", NamingLogic.deviceModel(null, null))
    }

    @Test fun deviceParam() {
        val d = NamingLogic.device("Asia/Shanghai", "zh-CN", "Xiaomi 14")
        assertEquals("""{"timezone":"Asia/Shanghai","locale":"zh-CN","platform":"android","model":"Xiaomi 14"}""", d.toString())
    }

    @Test fun sharerFromInviteLink() {
        val code = "FAMILIAR-AB12-CD34-EF56-GH78"
        val link = ShareCode.link(code, "阿宝 Bao")
        assertTrue(link.startsWith(ShareCode.SHARE_PAGE_URL + code + "&from="))
        assertEquals(code, ShareCode.fromLink(link))
        assertEquals("阿宝 Bao", ShareCode.findFrom(link))
        assertEquals("a+b", ShareCode.findFrom("…#$code&from=a%2Bb"))
        assertEquals(ShareCode.SHARE_PAGE_URL + code, ShareCode.link(code, "  "))
        assertNull(ShareCode.findFrom(ShareCode.SHARE_PAGE_URL + code))
        assertNull(ShareCode.findFrom("#$code&from=%3C%3E"))
    }
}
