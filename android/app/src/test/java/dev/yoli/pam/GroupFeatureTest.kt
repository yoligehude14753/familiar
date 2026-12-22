// 团队功能的构建期分叉（ui/GroupFeature.kt）与固定屏文案：
//   ③ 设置/导航入口表在 false 档为空、团队页路由落 NoGroupScreen（不是 TeamProjectsPage）；
//   ④ group_disabled_title / group_disabled_body / group_disabled_back 在 cn（main）与 global 两个渠道都有。
package dev.yoli.pam

import dev.yoli.pam.ui.GroupFeature
import dev.yoli.pam.ui.GroupPage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class GroupFeatureTest {
    private val teamKey = "team-projects"

    @Test fun noGroupBuildHasNoTeamEntryAndNoTeamRoute() {
        assertEquals(emptyList<String>(), GroupFeature.entries(enabled = false))
        assertEquals(GroupPage.NoGroup, GroupFeature.page(teamKey, enabled = false))
    }

    @Test fun groupBuildKeepsTeamEntryAndRoute() {
        assertEquals(listOf(teamKey), GroupFeature.entries(enabled = true))
        assertEquals(GroupPage.Team, GroupFeature.page(teamKey, enabled = true))
    }

    @Test fun noGroupScreenRouteIsAlwaysNoGroup() {
        assertEquals(GroupPage.NoGroup, GroupFeature.page("no-group", enabled = true))
        assertEquals(GroupPage.NoGroup, GroupFeature.page("no-group", enabled = false))
    }

    @Test fun otherPagesAreUntouched() {
        listOf(true, false).forEach { on ->
            listOf("naming", "devices", "model", "about", "permissions").forEach { k ->
                assertEquals("「$k」不该被团队开关影响", GroupPage.NotGroup, GroupFeature.page(k, enabled = on))
            }
        }
    }

    /** 单测工作目录是 android/app（Gradle 默认），同 StringsParityAllTest 直接读源码里的 XML */
    private fun strings(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<string\s+name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList() }
            .toMap()
    }

    @Test fun groupDisabledStringsExistInBothChannels() {
        val keys = listOf("group_disabled_title", "group_disabled_body", "group_disabled_back")
        val cn = strings("src/main/res/values")
        val global = strings("src/global/res/values")
        keys.forEach { k ->
            assertNotNull("cn 缺文案 key：$k", cn[k])
            assertTrue("cn 文案是空的：$k", !cn[k].isNullOrBlank())
            assertNotNull("global 缺英文文案 key：$k", global[k])
            assertTrue("global 英文是空的：$k", !global[k].isNullOrBlank())
        }
        // 三端共用同一组 key：正文不许带占位符，免得各端格式对不上
        keys.forEach { k -> assertTrue("$k 不要带占位符", cn[k]!!.none { it == '%' } && global[k]!!.none { it == '%' }) }
    }

    /**
     * 逐字比对：三端（web `lib/groupDisabled.ts`、windows `features.ts shellPage`、android 这两个 XML）共用同一句话。
     * 只校 key 存在不够——上一轮就是英文 body 各写各的（web/windows 与 android 不一致）而测试没红。
     * 这里把**契约原文**钉在测试里：改文案必须三端一起改，改一处这里立刻红。
     */
    @Test fun groupDisabledCopyMatchesTheSharedContract() {
        val cn = strings("src/main/res/values")
        val global = strings("src/global/res/values")
        assertEquals("这个 Familiar 版本没有团队功能", cn["group_disabled_title"])
        assertEquals("当前版本只做个人使用；如需团队协作，请安装团队版", cn["group_disabled_body"])
        assertEquals("返回首页", cn["group_disabled_back"])
        assertEquals("This Familiar build has no team features", global["group_disabled_title"])
        assertEquals("This build is for personal use only. To work with a team, install the Team edition.", global["group_disabled_body"])
        assertEquals("Back to home", global["group_disabled_back"])
    }
}
