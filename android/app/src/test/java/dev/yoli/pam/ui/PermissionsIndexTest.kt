// 设置 › 权限底部「其他权限」和「配对后自动开启的」两段的纯逻辑（ui/PermissionsIndex.kt，同 web test/permissionsIndex.test.ts）：索引 → 行。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assume.assumeTrue
import org.junit.Test

class PermissionsIndexTest {
    private fun g(id: String, where: String, count: Int? = null) =
        if (count == null) jsonOf("id" to id, "title_key" to "perm_index.$id", "where" to where) else jsonOf("id" to id, "title_key" to "perm_index.$id", "where" to where, "count" to count)

    @Test fun oneRowPerKnownGroupTitledLikeThePage() {
        // admin 组已随「主栏与功能」页删掉（D7）：功能开关并进 settings，索引里不再有 admin
        val rows = indexRows(listOf(g("bg_paid", "model"), g("features", "admin"), g("proactive", "proactive"), g("devices", "devices", 3), g("share", "share", 0)))
        assertEquals(listOf("model", "proactive", "devices", "share"), rows.map { it.where })
        assertEquals(listOf(R.string.row_model, R.string.pro_title, R.string.devices, R.string.shr_title), rows.map { it.title })
    }

    @Test fun missingGroupMeansMissingRowAndNoDataMeansNoRows() {
        assertEquals(3, indexRows(listOf(g("bg_paid", "model"), g("features", "admin"), g("proactive", "proactive"), g("devices", "devices", 3))).size)
        assertEquals(0, indexRows(emptyList()).size)
    }

    @Test fun noCountMeansNoNumberZeroStillShows() {
        val rows = indexRows(listOf(g("bg_paid", "model"), g("devices", "devices", 3), g("share", "share", 0)))
        assertNull(rows[0].count)
        assertEquals(3, rows[1].count)
        assertEquals(0, rows[2].count)
    }

    @Test fun unknownWhereIsHidden() {
        // 密码页只在 Mac 壳里有，Android 不认识 vault；没见过的 where 同样不显示
        assertEquals(listOf("devices"), indexRows(listOf(g("vault", "vault"), g("x", "galaxy"), g("devices", "devices", 1))).map { it.id })
    }

    @Test fun knownWheresAreASubsetOfTheSharedList() {
        // 共享名单 proto/permission_wheres.json 只在完整检出里有（只同步 android/ 的构建环境里没有，跳过）
        val f = listOf("proto/permission_wheres.json", "../proto/permission_wheres.json", "../../proto/permission_wheres.json").map(::File).firstOrNull { it.exists() }
        assumeTrue("没有 proto/permission_wheres.json", f != null)
        val shared = Regex("\"([a-z_]+)\"").findAll(f!!.readText().substringAfter("\"wheres\"")).map { it.groupValues[1] }.toSet()
        assertEquals(emptySet<String>(), INDEX_TITLES.keys - shared)
    }

    @Test fun autoOpenedListsOnlyWhatIsStillOnInPageOrder() {
        val order = listOf("notifications", "location", "sms", "photos")
        val on = setOf("sms", "photos", "location")
        assertEquals(listOf("location", "sms", "photos"), autoOpenedKeys(setOf("photos", "sms", "location", "contacts"), order) { it in on })
        assertEquals(listOf("sms"), autoOpenedKeys(setOf("sms", "photos"), order) { it == "sms" }) // 用户已在系统里关掉的不再列
        assertEquals(emptyList<String>(), autoOpenedKeys(emptySet(), order) { true })
    }
}
