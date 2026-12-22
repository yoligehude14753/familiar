package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GoalsPageTest {
    @Test fun backActsOnTheTopmostPage() {
        val detailOverSection = GoalsPage.of("discovery", detailOpen = true)
        assertEquals(GoalsPage.Detail(GoalsPage.Section("discovery")), detailOverSection)
        assertFalse(detailOverSection.pageHandlesBack) // 详情开着：底下的二级页不接返回
        assertEquals(GoalsPage.Section("discovery"), detailOverSection.back())

        val section = GoalsPage.of("discovery", detailOpen = false)
        assertTrue(section.pageHandlesBack)
        assertEquals(GoalsPage.Home, section.back())

        val home = GoalsPage.of(null, detailOpen = false)
        assertFalse(home.pageHandlesBack)
        assertEquals(GoalsPage.Home, GoalsPage.of(null, detailOpen = true).back())
    }
}
