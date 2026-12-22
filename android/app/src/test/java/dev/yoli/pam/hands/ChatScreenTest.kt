package dev.yoli.pam.hands

import dev.yoli.pam.hands.observe.ChatDiff
import dev.yoli.pam.hands.observe.ChatRow
import dev.yoli.pam.hands.observe.ChatScreen
import dev.yoli.pam.hands.observe.ChatView
import dev.yoli.pam.hands.observe.ObsBox
import dev.yoli.pam.hands.observe.ObsNode
import dev.yoli.pam.hands.observe.Side
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 列表页的节点树按 1080×2400 的屏摆：只给位置和类型，不给任何 App 的控件 id。人名和话都是编的。 */
class ChatScreenTest {
    private fun b(l: Int, t: Int, r: Int, bt: Int) = ObsBox(l, t, r, bt)
    private fun text(s: String, box: ObsBox) = ObsNode("android.widget.TextView", text = s, box = box)
    private fun avatar(box: ObsBox, desc: String? = null) = ObsNode("android.widget.ImageView", desc = desc, clickable = true, box = box)
    private fun item(box: ObsBox, vararg kids: ObsNode) = ObsNode("android.widget.LinearLayout", children = kids.toList(), box = box)

    private fun incoming(top: Int, body: String, sender: String? = null): ObsNode {
        val kids = mutableListOf(avatar(b(30, top + 5, 150, top + 125), "占位头像"))
        var y = top + 10
        if (sender != null) { kids += text(sender, b(170, y, 320, y + 40)); y += 45 }
        kids += text(body, b(170, y, 620, y + 90))
        return item(b(0, top, 1080, y + 100), *kids.toTypedArray())
    }

    private fun outgoing(top: Int, body: String) =
        item(b(0, top, 1080, top + 150), avatar(b(930, top + 5, 1050, top + 125)), text(body, b(520, top + 15, 910, top + 115)))

    private fun timeRow(top: Int) = item(b(0, top, 1080, top + 70), text("下午 3:20", b(450, top + 10, 630, top + 60)))

    private fun screen(title: String, items: List<ObsNode>, input: Boolean = true, canScrollDown: Boolean = false): ObsNode {
        val kids = mutableListOf(
            avatar(b(0, 100, 120, 220), "返回"),
            text(title, b(400, 120, 680, 200)),
            ObsNode("androidx.recyclerview.widget.RecyclerView", scrollable = true, canScrollDown = canScrollDown, children = items, box = b(0, 240, 1080, 2150)),
        )
        if (input) kids += ObsNode("android.widget.EditText", editable = true, box = b(100, 2180, 900, 2280))
        return ObsNode("android.widget.FrameLayout", children = kids, box = b(0, 0, 1080, 2400))
    }

    @Test fun readsSidesTitleAndMarksTimeRowsCenter() {
        val v = ChatScreen.read(screen("小周", listOf(timeRow(250), incoming(340, "周六去爬山吗"), outgoing(560, "好啊"))))
        assertNotNull(v)
        v!!
        assertEquals("小周", v.title)
        assertFalse(v.group)
        assertTrue(v.bothSides)
        assertTrue(v.atBottom)
        assertFalse(v.sideBySide)
        assertFalse(v.textless)
        assertEquals(listOf(ChatRow(Side.CENTER, null, "下午 3:20"), ChatRow(Side.IN, null, "周六去爬山吗"), ChatRow(Side.OUT, null, "好啊")), v.rows)
    }

    @Test fun groupSenderAboveBubbleAndCountSuffixStripped() {
        val v = ChatScreen.read(screen("周末读书会(12)", listOf(incoming(300, "我带投影仪", sender = "阿林"), outgoing(560, "收到"))))!!
        assertEquals("周末读书会", v.title)
        assertTrue(v.group)
        assertEquals(ChatRow(Side.IN, "阿林", "我带投影仪"), v.rows[0])
    }

    @Test fun wideBubbleWithoutAvatarIsUnknown() {
        val wide = item(b(0, 700, 1080, 820), text("这一条很长的消息铺满了整行", b(60, 710, 1020, 810)))
        val v = ChatScreen.read(screen("小周", listOf(incoming(300, "在吗"), wide)))!!
        assertEquals(Side.UNKNOWN, v.rows.last().side)
    }

    @Test fun imageUnderSenderNameIsAMediaRow() {
        val pic = item(b(0, 300, 1080, 800), avatar(b(30, 305, 150, 425)), text("阿林", b(170, 310, 320, 350)),
            ObsNode("android.widget.ImageView", box = b(170, 360, 600, 780)))
        val v = ChatScreen.read(screen("周末读书会", listOf(pic, incoming(820, "看这张"))))!!
        assertEquals(listOf(ChatRow(Side.IN, "阿林", "", media = true), ChatRow(Side.IN, null, "看这张")), v.rows)
    }

    @Test fun otherListsAreFactsNotRejections() {
        // 两列并排的格子（商品流、相册）：照读，标上并排
        val grid = listOf(item(b(20, 300, 530, 700), text("左边一格", b(40, 600, 500, 680))), item(b(550, 300, 1060, 700), text("右边一格", b(570, 600, 1040, 680))))
        assertTrue(ChatScreen.read(screen("推荐", grid))!!.sideBySide)
        // 没输入框、只有一边：照读，只是没有两边
        val list = ChatScreen.read(screen("消息", listOf(incoming(300, "一条预览"), incoming(500, "另一条预览")), input = false))!!
        assertFalse(list.bothSides)
        assertEquals(2, list.rows.size)
        // 没有标题栏：标题空着
        val noTitle = ObsNode("android.widget.FrameLayout", box = b(0, 0, 1080, 2400), children = listOf(
            ObsNode("android.widget.ListView", scrollable = true, children = listOf(incoming(300, "在吗"), outgoing(500, "在")), box = b(0, 0, 1080, 2150)),
            ObsNode("android.widget.EditText", editable = true, box = b(100, 2180, 900, 2280)),
        ))
        val v = ChatScreen.read(noTitle)!!
        assertNull(v.title)
        assertEquals(2, v.rows.size)
        // 没有能滚的大列表
        assertNull(ChatScreen.read(ObsNode("android.widget.FrameLayout", box = b(0, 0, 1080, 2400), children = listOf(text("关于", b(400, 120, 680, 200))))))
    }

    @Test fun textlessListIsFilledFromOcrLines() {
        val blank = { top: Int -> item(b(0, top, 1080, top + 150), ObsNode("android.view.View", box = b(100, top + 10, 300, top + 60))) }
        val base = ChatScreen.read(screen("小周", listOf(blank(300), blank(500))))!!
        assertTrue(base.textless)
        val lines = listOf(
            "小周" to b(400, 120, 680, 200),            // 标题栏，不在列表里
            "周六去爬山吗" to b(170, 350, 620, 400),
            "要带水吗" to b(170, 405, 600, 450),        // 紧挨着、左边对齐：同一条
            "下午 3:20" to b(450, 520, 630, 560),
            "好啊" to b(800, 600, 910, 650),
        )
        val v = ChatScreen.fromOcr(base, lines, b(0, 0, 1080, 2400))
        assertEquals("小周", v.title)
        assertTrue(v.bothSides)
        assertEquals(listOf(ChatRow(Side.IN, null, "周六去爬山吗要带水吗"), ChatRow(Side.CENTER, null, "下午 3:20"), ChatRow(Side.OUT, null, "好啊")), v.rows)
    }

    private fun view(vararg texts: String, atBottom: Boolean = true) =
        ChatView("小周", false, true, atBottom, texts.map { ChatRow(if (it.startsWith(">")) Side.OUT else Side.IN, null, it.removePrefix(">")) })

    @Test fun diffReportsOnlyRowsAddedAtTheEnd() {
        val d = ChatDiff()
        assertEquals(emptyList<Int>(), d.fresh("k", view("a", ">b", "c")))       // 第一次看到：只记不报
        assertEquals(emptyList<Int>(), d.fresh("k", view("a", ">b", "c")))       // 没变化
        assertEquals(listOf(3, 4), d.fresh("k", view("a", ">b", "c", "好", "好"))) // 同一句连着来两次也都算
        assertEquals(listOf(4), d.fresh("k", view(">b", "c", "好", "好", "d"))) // 最上面一行滚出屏了：只多最后一行
    }

    @Test fun diffIgnoresScrollingUpAndRebasesAtBottom() {
        val d = ChatDiff()
        d.fresh("k", view("a", "b", "c"))
        assertEquals(emptyList<Int>(), d.fresh("k", view("x", "y", atBottom = false))) // 往上翻旧消息：不报、不动记录
        assertEquals(listOf(3), d.fresh("k", view("a", "b", "c", "d")))                // 翻回来又来了一句
        assertEquals(emptyList<Int>(), d.fresh("k", view("p", "q")))                    // 到底了还对不上：重新记
        assertEquals(listOf(2), d.fresh("k", view("p", "q", "r")))
        assertEquals(emptyList<Int>(), d.fresh("other", view("p", "q", "r", "s")))      // 别的会话分开记
    }
}
