package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

/** 旧 Core / 旧数据里目标链和出处还带着本机路径时，界面只显示项目名。 */
class ShownPathTest {
    @Test fun pathBecomesProjectName() {
        assertEquals("personal-ai-muse", ShownPath.label("/Users/yoligehude/Documents/personal-ai-muse"))
        assertEquals("personal-ai-muse", ShownPath.label("/Users/yoligehude/Documents/personal-ai-muse/"))
        assertEquals("proj", ShownPath.label("C:\\Users\\a\\Documents\\proj"))
        assertEquals("proj", ShownPath.label("~/code/proj"))
    }

    @Test fun cursorSlugBecomesProjectName() {
        assertEquals("pam-muse-ref", ShownPath.label("Users-yoligehude-Documents-pam-muse-ref"))
    }

    @Test fun plainNamesAreUntouched() {
        assertEquals("Familiar 发版", ShownPath.label("Familiar 发版"))
        assertEquals("", ShownPath.label("  "))
        assertEquals("my-app", ShownPath.label("my-app"))
    }

    @Test fun meaninglessLastDirFallsBackToParent() {
        assertEquals("familiar", ShownPath.label("/Users/x/familiar/9f8e7d6c5b4a"))
    }

    @Test fun chainShowsNoPath() {
        val chain = listOf("/Users/yoligehude/Documents/personal-ai-muse", "目标").map { ShownPath.label(it) }
        assertEquals("personal-ai-muse ›\u00A0目标", GoalGroupLogic.chainText(chain))
    }
}
