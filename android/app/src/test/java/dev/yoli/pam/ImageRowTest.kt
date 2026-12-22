// 数据源页「读图交给谁」那一行（ui/DataSources.kt imageRow，docs/design/portrait.md §A.1）：三种用户各一种说法；云端默认放行，不问同意。
package dev.yoli.pam

import dev.yoli.pam.ui.DataSourcesLogic
import dev.yoli.pam.ui.ImageRow
import dev.yoli.pam.ui.ImageSettings
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ImageRowTest {
    private fun row(compute: String, cloud: String = "allow", vision: Boolean? = true) = DataSourcesLogic.imageRow(ImageSettings(compute, cloud, vision))

    @Test fun noModelNoRow() {
        assertNull(DataSourcesLogic.imageRow(null))
        assertNull(row("none"))
    }
    @Test fun ownComputeJustReads() {
        assertNull(row("own")) // 自己的模型正常读图：不显示这张卡
        assertNull(row("own", vision = null))
        assertEquals(ImageRow(R.string.ds_img_own_blind, null), row("own", vision = false))
    }
    @Test fun cloudReadsByDefaultWithOneToggle() {
        assertEquals(ImageRow(R.string.ds_img_cloud_on, true), row("cloud"))
        assertEquals(ImageRow(R.string.ds_img_cloud_on, true), row("cloud", "allow"))
        assertEquals(ImageRow(R.string.ds_img_cloud_off, false), row("cloud", "deny"))
        assertEquals(ImageRow(R.string.ds_img_cloud_blind, null), row("cloud", vision = false))
    }
    @Test fun sharedNeverSends() {
        assertEquals(ImageRow(R.string.ds_img_shared, null), row("shared", "allow"))
    }
    @Test fun parsesImages() {
        val r = Json.parseToJsonElement("""{"sources":[],"images":{"compute":"cloud","cloud":"allow","vision":null,"waiting":null}}""").jsonObject
        assertEquals(ImageSettings("cloud", "allow", null), DataSourcesLogic.parseImages(r))
        assertNull(DataSourcesLogic.parseImages(Json.parseToJsonElement("""{"sources":[]}""").jsonObject))
    }
}
