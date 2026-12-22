// 设置 › 管理 › 功能详情页（FeatureDetailScreen.kt）的数据：哪些功能能放主栏、设置去处，同 web test/featureDetail.test.ts。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FeatureDetailTest {
    @Test fun featuresWithPagesMapToTabs() {
        assertEquals(Tab.Feed, FeatureDetail.tabOf("feed"))
        assertEquals(Tab.Workflows, FeatureDetail.tabOf("workflows"))
        assertEquals(Tab.Memory, FeatureDetail.tabOf("memory"))
        assertEquals(Tab.Artifacts, FeatureDetail.tabOf("artifacts"))
        assertNull(FeatureDetail.tabOf("proactive"))
        assertNull(FeatureDetail.tabOf("connectors"))
    }

    @Test fun inspirationDetailHasRunDemoRow() {
        assertEquals(listOf("inspiration_demo_run"), ModuleGroups.childrenOf("inspiration"))
        assertTrue("inspiration_demo_run" in ModuleGroups.PLAIN_CHILD)
        assertEquals(1, FeatureDetail.links("inspiration").size) // 「灵感库显示哪些」仍在，开关行排在它下面
    }

    @Test fun linksPointAtSettingsKeys() {
        assertEquals(listOf("proactive", "notifications"), FeatureDetail.links("proactive").map { it.second })
        assertEquals("inspiration-visibility", FeatureDetail.links("inspiration").single().second)
        for (c in ModuleGroups.CHILD_OF.keys) assertTrue(c, FeatureDetail.links(c).isEmpty())
    }
}
