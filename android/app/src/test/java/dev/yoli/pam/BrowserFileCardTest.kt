// 云浏览器选文件卡（N11，ui/BrowserFileCard.kt 的 FileCardView）：卡上的字与记录里的 card 一致、没有 label 的选项不画、
// 请求参数形状（browser.set_upload_files / browser_task.file_candidates）、候选解析。
package dev.yoli.pam

import dev.yoli.pam.ui.FileCardView
import dev.yoli.pam.ui.FileOption
import dev.yoli.pam.ui.PickedFile
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BrowserFileCardTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject
    private val full = obj("""{"multiple":true,"accept":".pdf","agent_initiated":true,"card":{"text":"Which one?","options":[
        {"source":"artifact","label":"Made"},{"source":"upload","label":"Sent"},{"source":"device","label":"Here"}],"cancel":{"label":"Skip"}}}""")

    @Test fun textAndLabelsAreVerbatim() {
        val v = FileCardView.of(full)!!
        assertEquals("Which one?", v.text)
        assertEquals(listOf(FileOption("artifact", "Made"), FileOption("upload", "Sent"), FileOption("device", "Here")), v.options)
        assertEquals("Skip", v.cancel)
        assertTrue(v.multiple); assertEquals(".pdf", v.accept)
    }

    @Test fun dropsOptionsWithoutLabelOrUnknownSource() {
        val v = FileCardView.of(obj("""{"agent_initiated":true,"card":{"text":"x","options":[{"source":"artifact","label":""},{"source":"upload"},{"source":"weird","label":"w"},{"source":"device","label":"Mine"}],"cancel":{"label":" "}}}"""))!!
        assertEquals(listOf(FileOption("device", "Mine")), v.options)
        assertNull(v.cancel)
    }

    @Test fun noCardNoView() {
        assertNull(FileCardView.of(null))
        assertNull(FileCardView.of(obj("""{"multiple":false,"accept":""}""")))                           // 接管时：没有 card
        assertNull(FileCardView.of(obj("""{"agent_initiated":false,"card":{"text":"x","options":[]}}""")))
        assertNull(FileCardView.of(obj("""{"agent_initiated":true,"card":{"text":"  ","options":[]}}""")))
    }

    @Test fun requestShapes() {
        assertEquals(obj("""{"browser_task_id":"t","files":[],"x":0}""").let { obj("""{"browser_task_id":"t","files":[]}""") }, FileCardView.pickArgs("t", "device", emptyList()))
        assertEquals(obj("""{"browser_task_id":"t","files":[{"kind":"artifact","artifact_id":"a1"}],"source":"artifact"}"""),
            FileCardView.pickArgs("t", "artifact", listOf(PickedFile("artifact", "a1"))))
        assertEquals(obj("""{"browser_task_id":"t","files":[{"kind":"upload","file_id":"u1"}],"source":"device"}"""),
            FileCardView.pickArgs("t", "device", listOf(PickedFile("upload", "u1"))))
        assertEquals(obj("""{"browser_task_id":"t","source":"upload","limit":30}"""), FileCardView.candidateArgs("t", "upload", null))
        assertEquals(obj("""{"browser_task_id":"t","source":"upload","limit":30,"cursor":"30"}"""), FileCardView.candidateArgs("t", "upload", "30"))
    }

    @Test fun parsesCandidates() {
        val r = obj("""{"items":[{"kind":"upload","id":"u","name":"a.pdf","size":3},{"kind":"bad","id":"x","name":"n"},{"kind":"artifact","id":"r","name":"r.md"}],"next_cursor":"30"}""")
        assertEquals(listOf("u", "r"), FileCardView.candidates(r).map { it.id })
        assertEquals("30", FileCardView.nextCursor(r))
        assertNull(FileCardView.nextCursor(obj("""{"items":[],"next_cursor":null}""")))
    }

}
