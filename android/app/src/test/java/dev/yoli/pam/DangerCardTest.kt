package dev.yoli.pam

import dev.yoli.pam.service.Notifier
import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.DangerCard
import dev.yoli.pam.ui.Granted
import dev.yoli.pam.ui.Txt
import dev.yoli.pam.ui.approvalCardOf
import dev.yoli.pam.ui.dangerDetail
import dev.yoli.pam.ui.dangerLabel
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 危险命令卡（T-041）：和 web test/dangerCard.test.ts 同一组断言——「这一类 / 这几类以后不用问」、设备 · 目录、长命令折叠、结果行只写真实结果、
 *  通知上不能批、权限页「危险命令的类」一行。单测里读不到资源值：按 R.string 的名字去 src/main/res/values 取中文原文（cn 渠道就是这些字）。 */
class DangerCardTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main/res/values").exists() }
    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            for (i in 0 until nodes.length) nodes.item(i).let { out[it.attributes.getNamedItem("name").nodeValue] = it.textContent.replace("\\'", "'").replace("\\\"", "\"") }
        }
        out
    }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }
    private fun text(t: Txt?): String? = t?.let { it.raw ?: String.format(Locale.ROOT, strings.getValue(names.getValue(it.res!!)), *it.args.toTypedArray()) }

    private fun card(extra: String = "") = Json.parseToJsonElement("""{"kind":"danger","command":"rm -rf ~/Downloads/old","device_display":"书房的电脑","cwd":"~/Downloads",
        "device_id":"mac-1","classes":[{"key":"rm_rf","label":"递归强制删除","reason":"会直接删除文件夹和其中的文件，不进废纸篓，删了找不回来。"}$extra]}""").jsonObject
    private val SUDO = """,{"key":"sudo","label":"提权","reason":"使用管理员权限执行，能改动整台电脑。"}"""
    private fun a(status: String = "pending", c: JsonObject = card(), granted: Granted? = null, state: String? = null, label: String? = null, where: String? = null) =
        Approval("apr_1", approvalCardOf(c), status, null, false, "chat", "", null, null, 0L, granted = granted, decidedWhere = where, outcomeState = state, outcomeLabel = label)
    private fun st(x: Approval) = DangerCard.status(x, "Familiar", "、") { text(it)!! }

    @Test fun parsesTheDangerCard() {
        val c = a().card
        assertEquals("rm -rf ~/Downloads/old", c.command)
        assertEquals("mac-1", c.deviceId)
        assertEquals(listOf("rm_rf"), c.dangerClasses.map { it.key })
        assertEquals("递归强制删除：会直接删除文件夹和其中的文件，不进废纸篓，删了找不回来。", text(DangerCard.reason(c.dangerClasses[0])))
    }

    @Test fun whereLine() {
        assertEquals("设备：书房的电脑 · 在 ~/Downloads 中", text(DangerCard.where(a())))
        assertEquals("设备：书房的电脑", text(DangerCard.where(a(c = Json.parseToJsonElement("""{"kind":"danger","device_display":"书房的电脑"}""").jsonObject))))
    }

    @Test fun longCommandsFold() {
        assertFalse(DangerCard.isLong("rm -rf x"))
        assertTrue(DangerCard.isLong(List(8) { "echo x" }.joinToString("\n")))
    }

    @Test fun statusSaysOnlyWhatHappened() {
        assertNull(st(a()))
        assertEquals("已批准 · 正在执行", text(st(a("approved"))!!.text))
        assertEquals("已执行 · 在手机上批准", text(st(a("approved", state = "ran", label = "已执行", where = "在手机上批准"))!!.text))
        val g = st(a("approved", granted = Granted("allow", "danger_class", "rm_rf", listOf("递归强制删除")), state = "ran", label = "已执行"))!!
        assertEquals("已执行 · 以后递归强制删除不用问", text(g.text))
        assertEquals("所有设备生效，可在权限页撤掉。", text(g.sub))
        assertEquals("已执行，但命令报错：没有这个文件夹", text(st(a("approved", state = "ran_failed", label = "已执行，但命令报错：没有这个文件夹"))!!.text))
        assertEquals("设备离线，没有执行", text(st(a("approved", state = "offline", label = "设备离线，没有执行"))!!.text))
        assertEquals("已拒绝，没有执行", text(st(a("denied"))!!.text))
        assertEquals("已过期，没有执行。需要的话让 Familiar 再试一次。", text(st(a("timed_out"))!!.text))
        assertEquals("已作废：对话归档了，没有执行", text(st(a("timed_out", state = "voided", label = "已作废：对话归档了，没有执行"))!!.text))
        val two = DangerCard.granted(a("approved", granted = Granted("allow", "danger_class", "rm_rf,sudo", listOf("递归强制删除", "提权"))), "、")
        assertEquals("以后递归强制删除、提权不用问", text(two))
    }

    @Test fun offlineDeviceBlocksRun() {
        val dev = { online: Boolean -> Json.parseToJsonElement("""{"node_id":"mac-1","online":$online}""").jsonObject }
        assertTrue(DangerCard.deviceOffline(a(), listOf(dev(false))))
        assertFalse(DangerCard.deviceOffline(a(), listOf(dev(true))))
        assertFalse(DangerCard.deviceOffline(a(), null))
        assertFalse(DangerCard.deviceOffline(a(c = Json.parseToJsonElement("""{"kind":"danger","command":"x"}""").jsonObject), listOf(dev(false))))
    }

    @Test fun permissionsRow() {
        val g = Json.parseToJsonElement("""{"grant_id":"g1","danger":{"key":"rm_rf","label":"递归强制删除"},"created_at":1794000000000,"source_approval":{"approval_id":"a"}}""").jsonObject
        assertEquals("递归强制删除", dangerLabel(g))
        assertNull(dangerLabel(Json.parseToJsonElement("""{"grant_id":"g2","danger":null}""").jsonObject))
        // tr() 在单测里是空串：只验结构（哪天 · 来自哪里），文字由 res 对照
        assertEquals(" · ", dangerDetail(g) { "11月12日" }.let { it.substring(it.indexOf(" · "), it.indexOf(" · ") + 3) })
    }
}
