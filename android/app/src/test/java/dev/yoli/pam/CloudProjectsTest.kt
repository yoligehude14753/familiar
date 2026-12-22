// 云电脑页「项目与网页」（ui/CloudProjects.kt，MVP T7-8）：给出去的链接（open_url 优先、否则本端地址拼）、每行第二行、
// cn / global 文案键与占位符一致。
package dev.yoli.pam

import dev.yoli.pam.ui.CloudProject
import dev.yoli.pam.ui.CloudProjectsLogic
import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CloudProjectsTest {
    private fun j(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    @Test fun linkPrefersOpenUrlThenBuildsFromBase() {
        val site = j("""{"url":"/v1/sites/T/index.html","open_url":"https://familiar.example.org/v1/sites/T/index.html"}""")
        assertEquals("https://familiar.example.org/v1/sites/T/index.html", CloudProjectsLogic.link(site, "http://192.168.1.2:8787"))
        assertEquals("http://192.168.1.2:8787/v1/sites/T/@2/index.html", CloudProjectsLogic.link(j("""{"url":"/v1/sites/T/@2/index.html"}"""), "http://192.168.1.2:8787/"))
        assertNull(CloudProjectsLogic.link(j("""{"url":"/v1/sites/T/index.html"}"""), null))
        assertNull(CloudProjectsLogic.link(j("""{"id":"project:x"}"""), "http://h"))
    }

    @Test fun captionHasKindVersionsTimeAndDirForProjects() {
        val vers = { n: Int -> if (n == 1) "1 个版本" else "$n 个版本" }
        val site = CloudProject(j("""{"id":"site:a","type":"site","kind":"web_app","name":"打地鼠","project_dir":"sites/T/","updated_at":5,"versions_total":3}"""))
        assertEquals("网页应用 · 3 个版本 · 14:20 修改", CloudProjectsLogic.caption(site, "网页应用", vers, { "$it 修改" }, { "14:20" }))
        val repo = CloudProject(j("""{"id":"project:cli","type":"project","name":"cli","project_dir":"projects/cli/","updated_at":0,"versions_total":0}"""))
        assertEquals("项目 · projects/cli/", CloudProjectsLogic.caption(repo, "项目", vers, { "$it 修改" }, { "" }))
    }


    @Test fun stringsMatchAcrossChannels() {
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        fun load(dir: String) = (File("$dir/strings_cloud_projects.xml").takeIf { it.isFile } ?: File("app/$dir/strings_cloud_projects.xml")).readText()
            .let { t -> re.findAll(t).associate { it.groupValues[1] to it.groupValues[2] } }
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        assertTrue("没有读到云项目文案", cn.isNotEmpty())
        assertEquals(cn.keys, global.keys)
        val ph = { s: String -> Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList() }
        for (k in cn.keys) {
            assertTrue(k, cn.getValue(k).isNotBlank() && global.getValue(k).isNotBlank())
            assertEquals(k, ph(cn.getValue(k)), ph(global.getValue(k)))
        }
    }
}
