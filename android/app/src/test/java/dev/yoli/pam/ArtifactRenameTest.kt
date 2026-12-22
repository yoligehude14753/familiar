// 产物「重命名」（T-414）：标题整理与「保存」能不能点，同 web test/artifactRename.test.ts。
package dev.yoli.pam

import dev.yoli.pam.ui.ArtifactRename
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ArtifactRenameTest {
    @Test fun cleansWhitespaceLikeCore() {
        assertEquals("第 46 周 周报", ArtifactRename.clean("  第 46 周   周报 "))
    }

    @Test fun emptyOrUnchangedCannotSave() {
        assertFalse(ArtifactRename.canSave("   ", "周报"))
        assertFalse(ArtifactRename.canSave(" 周报 ", "周报"))
        assertTrue(ArtifactRename.canSave("第 46 周周报", "周报"))
    }
}
