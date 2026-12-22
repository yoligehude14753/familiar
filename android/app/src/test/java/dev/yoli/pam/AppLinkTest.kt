// 聊天正文里的端内链接（T-154：恢复归档时「你归档期间有 N 个结果回来了」每条的「查看」）：认得出才可点，点了按目标打开。
package dev.yoli.pam

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.LinkAnnotation
import dev.yoli.pam.ui.AppLink
import dev.yoli.pam.ui.Md
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AppLinkTest {
    @Test fun parsesTheThreeTargets() {
        assertEquals(AppLink.Chat("ses_1", null), AppLink.parse("#/chat?s=ses_1"))
        assertEquals(AppLink.Chat("side_2", "msg_3"), AppLink.parse("#/chat?s=side_2&m=msg_3"))
        assertEquals(AppLink.WorkflowRun("wf1"), AppLink.parse("#/workflow_run?r=wf1"))
        assertEquals(AppLink.Artifact("art_9"), AppLink.parse("#/artifacts?a=art_9"))
    }

    @Test fun unknownOrIncompleteIsNotALink() {
        assertNull(AppLink.parse("#/chat"))
        assertNull(AppLink.parse("#/settings?x=1"))
        assertNull(AppLink.parse("https://example.com/#/chat?s=a"))
        assertNull(AppLink.parse("javascript:alert(1)"))
    }

    @Test fun clickableOnlyWhenHandlerGiven() {
        val src = "1. 子任务「查机票」完成了：找到 3 个航班 [查看](#/chat?s=ses_1&m=msg_2)"
        val opened = mutableListOf<AppLink>()
        val on = Md.inline(src, Color.Black, Color.White, onApp = { opened += it })
        assertEquals("1. 子任务「查机票」完成了：找到 3 个航班 查看", on.text)
        val links = on.getLinkAnnotations(0, on.length)
        assertEquals(1, links.size)
        val click = links.single().item as LinkAnnotation.Clickable
        click.linkInteractionListener!!.onClick(click)
        assertEquals(listOf<AppLink>(AppLink.Chat("ses_1", "msg_2")), opened)

        val off = Md.inline(src, Color.Black, Color.White)
        assertEquals(on.text, off.text)
        assertTrue(off.getLinkAnnotations(0, off.length).isEmpty())
    }
}
