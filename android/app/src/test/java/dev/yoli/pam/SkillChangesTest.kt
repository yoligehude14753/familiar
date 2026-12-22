// 技能页「最近变化」（T-418/T-420）：每种变化有说法、认不出的不显示，同 web test/skillChanges.test.ts；
// 技能页的分组与小标（T-411）：四种来源、Familiar 装的 / 已下架 / 灵感库关着，同 web test/skills.test.ts。
package dev.yoli.pam

import dev.yoli.pam.ui.SkillChanges
import dev.yoli.pam.ui.SkillRows
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SkillChangesTest {
    @Test fun knownKindsHaveLabels() {
        assertEquals(R.string.sk_ch_added, SkillChanges.labelRes("added"))
        assertEquals(R.string.sk_ch_rewritten, SkillChanges.labelRes("rewritten"))
        assertEquals(R.string.sk_ch_retired, SkillChanges.labelRes("retired"))
        assertEquals(R.string.sk_ch_kept_local, SkillChanges.labelRes("kept_local"))
        assertEquals(R.string.sk_ch_removed, SkillChanges.labelRes("removed"))
    }

    @Test fun unknownKindHidden() {
        assertNull(SkillChanges.labelRes("whatever"))
    }

    @Test fun groupsBySource() {
        assertEquals("inspiration", SkillRows.group("inspiration", false, false))
        assertEquals("builtin", SkillRows.group(null, true, false))
        assertEquals("learned", SkillRows.group(null, false, true))
        assertEquals("yours", SkillRows.group("whatever", false, false))
    }

    @Test fun inspirationMarks() {
        assertEquals(listOf(R.string.sk_by_familiar, R.string.sk_delisted), SkillRows.marks("inspiration", "agent", true, false))
        assertEquals(listOf(R.string.sk_module_off), SkillRows.marks("inspiration", "user", false, true))
        assertEquals(emptyList<Int>(), SkillRows.marks("yours", "agent", false, false))
    }
}
