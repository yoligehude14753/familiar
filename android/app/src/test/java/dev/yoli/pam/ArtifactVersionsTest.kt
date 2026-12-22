// 产物历史版本（ui/ArtifactVersions.kt）：一句话变化的规则（同 web lib/artifactVersions.ts）、cn / global 文案键一致。
package dev.yoli.pam

import dev.yoli.pam.ui.VK
import dev.yoli.pam.ui.VPart
import dev.yoli.pam.ui.VersionLine
import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ArtifactVersionsTest {
    private fun v(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    /** 中文 / 英文两套假文案，验证拼句（英文第二段起首字母小写） */
    private val zh = mapOf(VK.First to "最早的版本", VK.Reverted to "恢复为第 %s 版", VK.SlidesChanged to "改了第 %s 页", VK.SlideAddedOne to "加了 1 页",
        VK.SlidesRemoved to "删了 %s 页", VK.TextEdited to "改了正文", VK.FilesChanged to "改了 %s 等 %s 个文件", VK.FileAdded to "新增 %s",
        VK.FileChanged to "改了 %s", VK.Title to "改了标题", VK.Style to "改了版式", VK.Rebuilt to "重新生成", VK.Same to "内容没变")
    private val en = mapOf(VK.SlidesChanged to "Changed slide %s", VK.SlideAddedOne to "Added 1 slide", VK.Title to "Renamed")
    private fun say(parts: List<VPart>, m: Map<VK, String>, sep: String, listSep: String) =
        VersionLine.join(parts, sep, listSep) { k, a -> m.getValue(k).replace("%s", "{}").let { var s = it; a.forEach { x -> s = s.replaceFirst("{}", x.toString()) }; s } }

    @Test fun firstAndReverted() {
        assertEquals(listOf(VPart(VK.First)), VersionLine.parts(v("""{"version":1,"kind":"created","change":{}}""")))
        assertEquals(listOf(VPart(VK.Reverted, listOf(1))), VersionLine.parts(v("""{"version":5,"kind":"reverted","reverted_to":1,"change":{"files":[]}}""")))
    }

    @Test fun slidesAndTitle() {
        val p = VersionLine.parts(v("""{"version":3,"kind":"edited","change":{"pages":{"unit":"slides","changed":[2,3],"added":1,"removed":0},"title":true}}"""))
        assertEquals(listOf(VK.SlidesChanged, VK.SlideAddedOne, VK.Title), p.map { it.k })
        assertEquals("改了第 2、3 页，加了 1 页，改了标题", say(p, zh, "，", "、"))
        assertEquals("Changed slide 2, 3, added 1 slide, renamed", say(p, zh + en, ", ", ", "))
    }

    @Test fun pageListCapsAtFive() {
        val p = VersionLine.parts(v("""{"version":2,"kind":"edited","change":{"pages":{"unit":"slides","changed":[1,2,3,4,5,6,7],"added":0,"removed":2}}}"""))
        assertEquals("改了第 1、2、3、4、5… 页，删了 2 页", say(p, zh, "，", "、"))
    }

    @Test fun textAndFiles() {
        assertEquals("改了正文 (+3 −1)", say(VersionLine.parts(v("""{"version":2,"kind":"edited","change":{"lines":{"added":3,"removed":1}}}""")), zh, "，", "、"))
        assertEquals("改了 game.js (+1 −1)", say(VersionLine.parts(v("""{"version":2,"kind":"edited","change":{"files":[{"file":"game.js","change":"modified","added":1,"removed":1}],"files_total":1}}""")), zh, "，", "、"))
        assertEquals("新增 sound.js", say(VersionLine.parts(v("""{"version":4,"kind":"edited","change":{"files":[{"file":"sound.js","change":"added"}],"files_total":1}}""")), zh, "，", "、"))
        assertEquals("改了 a.js 等 7 个文件", say(VersionLine.parts(v("""{"version":4,"kind":"edited","change":{"files":[{"file":"a.js","change":"modified"}],"files_total":7}}""")), zh, "，", "、"))
    }

    @Test fun nothingChanged() {
        assertEquals(listOf(VPart(VK.Rebuilt)), VersionLine.parts(v("""{"version":2,"kind":"rebuilt","change":{}}""")))
        assertEquals(listOf(VPart(VK.Same)), VersionLine.parts(v("""{"version":2,"kind":"edited","change":{}}""")))
    }

    @Test fun cnAndGlobalHaveSameKeys() {
        fun keys(p: String) = Regex("<string name=\"([^\"]+)\"").findAll(File(p).readText()).map { it.groupValues[1] }.toSet()
        val cn = keys("src/main/res/values/strings_versions.xml")
        assertEquals(cn, keys("src/global/res/values/strings_versions.xml"))
        assertTrue(cn.isNotEmpty())
    }
}
