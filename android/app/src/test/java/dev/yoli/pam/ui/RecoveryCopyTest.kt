package dev.yoli.pam

import dev.yoli.pam.ui.RecoveryCopy
import dev.yoli.pam.ui.RecoveryPending
import dev.yoli.pam.ui.RecoveryState
import dev.yoli.pam.ui.Txt
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 换库待决恢复（CONTRACT data.recovery.status / data.recovery.decide，同 web pages/DataControls.tsx RecoveryPanel）：
 *  认 pending、说清为什么停下、能回到哪份备份；两条路（保留现在的数据 / 用这份备份恢复）都要明确二选一 + 二次确认 + 系统验证。
 *  文案与 web 逐句一致；中文口径按 CONTRACT（保留现在的数据 / 用这份备份恢复）。 */
class RecoveryCopyTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main/res/values").exists() }
    private fun load(dir: String): Map<String, String> {
        val out = mutableMapOf<String, String>()
        File(root, dir).listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            for (i in 0 until nodes.length) {
                val n = nodes.item(i)
                out[n.attributes.getNamedItem("name").nodeValue] = n.textContent.replace("\\'", "'").replace("\\\"", "\"")
            }
        }
        return out
    }
    private val zh by lazy { load("android/app/src/main/res/values") }
    private val en by lazy { load("android/app/src/global/res/values") }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }
    private fun text(t: Txt?): String? = t?.let { it.raw ?: String.format(Locale.ROOT, zh.getValue(name(it.res!!)), *it.args.toTypedArray()) }
    private fun name(res: Int): String = names.getValue(res)

    private val status = """{"pending":{"legacy":true,"op":"import","phase":"applying","why":"legacy_ambiguous","backup_id":"bak_ab12"},
        "held":{"db":"dop_1","workspace":"dop_1"},
        "backup":{"backup_id":"bak_ab12","name":"Familiar 2026-11-30.zip","size":123456,"created_at":1764500000000}}"""

    private fun state(json: String) = RecoveryCopy.of(Json.parseToJsonElement(json).jsonObject)

    @Test fun parsesThePendingLeftover() {
        val st = state(status)
        val p = st.pending!!
        assertTrue(p.legacy)
        assertEquals("import", p.op)
        assertEquals("applying", p.phase)
        assertEquals("legacy_ambiguous", p.why)
        assertEquals("bak_ab12", p.backupId)
        assertEquals(listOf("db" to "dop_1", "workspace" to "dop_1"), st.held)
        assertEquals("Familiar 2026-11-30.zip", st.backup!!.name)
        assertEquals(123456L, st.backup!!.size)
        assertEquals(1764500000000L, st.backup!!.createdAt)
    }

    @Test fun noPendingIsNothingToShow() {
        val st = state("""{"pending":null,"held":{},"backup":null}""")
        assertNull(st.pending)
        assertNull(RecoveryCopy.heldLine(st))
    }

    /** 顶上那句：资源 id 定分支，阶段名按界面语言填（单测里没有 Context，自己按 res/values 拼） */
    private fun whatText(p: RecoveryPending): String {
        val w = RecoveryCopy.what(p)
        val fmt = zh.getValue(name(w.res))
        return w.phaseRes?.let { String.format(Locale.ROOT, fmt, zh.getValue(name(it))) } ?: fmt
    }

    @Test fun explainsWhyCoreDidNotDecideOnItsOwn() {
        // 旧版本留下的记录：Core 不自动回退，说明为什么
        val legacy = RecoveryCopy.what(RecoveryPending(true, "import", "applying", "legacy_ambiguous", "bak_ab12"))
        assertEquals(R.string.rcv_what_legacy, legacy.res)
        assertNull(legacy.phaseRes)
        assertEquals("上次换库没做完，留下一条旧版本的记录。当时有没有换过库、有没有取消之后又收下的新内容，都没法确认，所以 Familiar 不会自己回退。",
            whatText(RecoveryPending(true, "import", "applying", "legacy_ambiguous", "bak_ab12")))
        // 回退也失败：带阶段名
        assertEquals(R.string.rcv_what_rollback_phase_fmt, RecoveryCopy.what(RecoveryPending(false, "restore", "applying", "rollback_failed", "bak_ab12")).res)
        assertEquals(R.string.rcv_phase_applying, RecoveryCopy.what(RecoveryPending(false, "restore", "applying", "rollback_failed", "bak_ab12")).phaseRes)
        assertEquals("上次换库（正在换库）失败，回退也没做成。现在的数据和开始前的备份都还在，要你选一条。",
            whatText(RecoveryPending(false, "restore", "applying", "rollback_failed", "bak_ab12")))
        // 认不出阶段也要给一句完整的
        assertEquals("上次换库失败，回退也没做成。现在的数据和开始前的备份都还在，要你选一条。",
            whatText(RecoveryPending(false, "restore", "weird", "rollback_failed", "bak_ab12")))
        assertEquals("上次换库没有得出结论。要你选一条。", whatText(RecoveryPending(false, "import", "", "", "")))
        assertEquals("上次换库停在「换完了、还没收尾」，没有得出结论。要你选一条。",
            whatText(RecoveryPending(false, "import", "committed", "", "")))
    }

    @Test fun saysWhatIsClosedAndWhichBackupItCanGoBackTo() {
        val st = state(status)
        assertEquals("在选好之前，写数据的入口是关着的：聊天、记忆、文件现在只能读。", text(RecoveryCopy.heldLine(st)))
        assertNull(RecoveryCopy.heldLine(state("""{"pending":{"op":"import"},"held":{},"backup":null}""")))
        // 备份那一句：什么时候打的 · 多大
        val line = text(RecoveryCopy.backupLine(st))!!
        assertTrue(line, line.startsWith("可以回到的备份：") && line.endsWith(" · 121 KB"))
        assertEquals("这条残留里没有能用的备份，只能选保留现在的数据。",
            text(RecoveryCopy.backupLine(state("""{"pending":{"op":"import"},"held":{},"backup":null}"""))))
    }

    @Test fun bothPathsOnlyWhenABackupExists() {
        // 备份还在：两条路都摆出来，顺序先「保留现在的数据」
        assertEquals(listOf(RecoveryCopy.KEEP, RecoveryCopy.RESTORE), RecoveryCopy.actions(state(status)))
        // 残留没记下备份（或备份已被保留策略清掉）：只能保留现在的数据
        assertEquals(listOf(RecoveryCopy.KEEP), RecoveryCopy.actions(state("""{"pending":{"op":"reset","backup_id":""},"held":{},"backup":null}""")))
        assertEquals("保留现在的数据", text(RecoveryCopy.choiceLabel(RecoveryCopy.KEEP)))
        assertEquals("用这份备份恢复", text(RecoveryCopy.choiceLabel(RecoveryCopy.RESTORE)))
    }

    @Test fun secondConfirmationStatesTheConsequence() {
        val st = state(status)
        val keep = RecoveryCopy.confirm(st, RecoveryCopy.KEEP)
        assertEquals("保留现在的数据？", text(keep.title))
        assertEquals("保留现在的数据", text(keep.ok))
        assertEquals(2, keep.body.size)
        assertTrue(text(keep.body[0])!!.contains("数据库里的任何一行都不动"))
        assertTrue(text(keep.body[1])!!.contains("取消之后又收下的聊天和记录都会留着"))

        val restore = RecoveryCopy.confirm(st, RecoveryCopy.RESTORE)
        assertEquals("用这份备份恢复？", text(restore.title))
        assertEquals("用这份备份恢复", text(restore.ok))
        // 恢复这条路必须说清「备份之后的变化会丢掉」，并且说清覆盖前会先自动备份
        assertTrue(text(restore.body[0])!!.endsWith("备份之后的变化会丢掉。"))
        assertTrue(text(restore.body[1])!!.contains("自动备份当前状态"))
        // 没有备份 createdAt 时也要有一句
        val restoreNoBackup = RecoveryCopy.confirm(state("""{"pending":{"op":"import","backup_id":"bak_ab12"},"held":{},"backup":null}"""), RecoveryCopy.RESTORE)
        assertEquals("用残留里记下的那份旧备份覆盖现在的数据，备份之后的变化会丢掉。", text(restoreNoBackup.body[0]))
    }

    @Test fun decidesWithConfirmAndDeviceVerification() {
        val keep = RecoveryCopy.decidePayload(RecoveryCopy.KEEP)
        assertEquals("keep_current", keep["choice"]!!.jsonPrimitive.content)
        assertEquals("true", keep["confirm"]!!.jsonPrimitive.content)
        assertEquals("true", keep["verify"]!!.jsonObject["device"]!!.jsonPrimitive.content)
        val restore = RecoveryCopy.decidePayload(RecoveryCopy.RESTORE)
        assertEquals("restore_backup", restore["choice"]!!.jsonPrimitive.content)
        assertEquals("true", restore["confirm"]!!.jsonPrimitive.content)
    }

    @Test fun englishCopyIsThereToo() {
        // ignoreCase：StringsParityAllTest 管全量与占位符，这里只看这两句的口径
        assertEquals("Keep current data", en.getValue("rcv_keep"))
        assertEquals("Restore from this backup", en.getValue("rcv_restore"))
        assertTrue(en.getValue("rcv_confirm_restore_fmt").contains("changes made after that backup are lost"))
        assertFalse(en.getValue("rcv_done_keep").isBlank())
    }
}
