// 更新判定（契约 OTA「更新判定」）：逐条跑三端共用的 proto/vectors/ota-decide.json，和 Windows update.ts decideUpdate、Mac UpdatePolicy.decide 同一份。
package dev.yoli.pam.ota

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

class OtaDecideTest {
    @Test fun sharedVectors() {
        val f = listOf("../../proto/vectors/ota-decide.json", "../proto/vectors/ota-decide.json", "proto/vectors/ota-decide.json").map(::File).first { it.isFile }
        val cases = Json.parseToJsonElement(f.readText()).jsonObject["cases"]!!.jsonArray
        for (c in cases) {
            val o = c.jsonObject
            val i = o["input"]!!.jsonObject
            val e = o["expect"]!!.jsonObject
            val (next, keep) = Updater.decide(i["manifest_build"]!!.jsonPrimitive.longOrNull, i["current_build"]!!.jsonPrimitive.longOrNull!!,
                i["ready_build"]!!.jsonPrimitive.longOrNull)
            val name = o["name"]!!.jsonPrimitive.content
            assertEquals(name, e["next"]!!.jsonPrimitive.content, next.wire)
            assertEquals(name, e["keep_ready"]!!.jsonPrimitive.boolean, keep)
        }
    }
}
