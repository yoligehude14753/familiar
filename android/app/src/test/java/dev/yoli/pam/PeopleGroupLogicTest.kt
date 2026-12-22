// 记忆页「圈子」「人物」两节的纯逻辑（ui/PeopleGroups.kt PeopleGroupLogic，与 web test/peopleGroups.test.ts 同一组情形）：
// 还收着几个、接着取回来的一页怎么拼、某个圈子的人接着取、旧 Core 整份名单在本机分组、顶上那一问最多一条且必带理由；
// 外加两个渠道 strings_people.xml 的键与占位符一致。
package dev.yoli.pam

import dev.yoli.pam.ui.PeopleGroupLogic
import dev.yoli.pam.ui.PeopleGroupLogic.Paged
import dev.yoli.pam.ui.RosterRow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class PeopleGroupLogicTest {
    private fun person(slug: String, name: String = slug, nickname: String = "", summary: String = "") = RosterRow("person", slug, name, nickname, "", summary)
    private fun group(slug: String, name: String = slug) = RosterRow("group", slug, name, "", "", "")
    private fun people(n: Int, from: Int = 0) = (from until from + n).map { person("p$it") }

    @Test fun restIsWhatIsStillFoldedAway() {
        assertEquals(27, PeopleGroupLogic.rest(Paged(people(3), 30)))
        assertEquals(0, PeopleGroupLogic.rest(Paged(people(3), 3)))
        assertEquals(0, PeopleGroupLogic.rest(Paged(people(3), 1)))  // 总数比手上的还少（名单刚变过）：不出负数
        assertEquals(0, PeopleGroupLogic.rest(null))
    }

    @Test fun nextPageIsAppendedWithoutRepeatsAndAnEmptyPageMeansTheEnd() {
        var have = Paged(people(6), 30)
        have = PeopleGroupLogic.append(have, Paged(people(20, from = 4), 31)) { it.slug }  // 中间名单变了：有两个重的
        assertEquals((0 until 24).map { "p$it" }, have.rows.map { it.slug })
        assertEquals(31, have.total); assertEquals(7, PeopleGroupLogic.rest(have))
        have = PeopleGroupLogic.append(have, Paged(emptyList(), 31)) { it.slug }  // 什么都没取回来：到头了，不再留着「更多」
        assertEquals(0, PeopleGroupLogic.rest(have))
    }

    @Test fun moreMembersGoIntoTheirOwnCircleOnly() {
        val home = PeopleGroupLogic.Home(Paged(listOf(PeopleGroupLogic.Circle(group("band"), Paged(people(3), 8)), PeopleGroupLogic.Circle(group("family"), Paged(people(2, from = 50), 2))), 2),
            Paged(people(1, from = 90), 1), folded = true)
        val next = PeopleGroupLogic.appendMembers(home, "band", Paged(people(5, from = 3), 8))
        assertEquals(8, next.circles.rows[0].members.rows.size); assertEquals(0, PeopleGroupLogic.rest(next.circles.rows[0].members))
        assertEquals(home.circles.rows[1], next.circles.rows[1]); assertEquals(home.loose, next.loose); assertTrue(next.folded)
    }

    @Test fun oldCoreRosterIsGroupedHereAndShownInFull() {
        val rows = listOf(person("ann", summary = "一起爬山"), person("bo", nickname = "老波"), person("cy"), person("dee", name = "Dee"), group("hike", "爬山小队"), group("work"))
        val members = mapOf("hike" to listOf("ann", "bo", "gone"), "work" to listOf("cy"))
        fun shape(h: PeopleGroupLogic.Home) = h.circles.rows.map { c -> c.row.slug to c.members.rows.map { it.slug } }
        val all = PeopleGroupLogic.fromRoster(rows, members)
        assertEquals(listOf("hike" to listOf("ann", "bo"), "work" to listOf("cy")), shape(all))  // 链到没有页的人不算
        assertEquals(listOf("dee"), all.loose.rows.map { it.slug })
        assertEquals(0, PeopleGroupLogic.rest(all.circles) + PeopleGroupLogic.rest(all.loose) + all.circles.rows.sumOf { PeopleGroupLogic.rest(it.members) })
        assertEquals(listOf("hike" to listOf("ann", "bo")), shape(PeopleGroupLogic.fromRoster(rows, members, "爬山")))  // 圈子自己命中：带上它所有的人
        assertEquals(listOf("hike" to listOf("bo")), shape(PeopleGroupLogic.fromRoster(rows, members, "老波")))
        val none = PeopleGroupLogic.fromRoster(rows, members, "不存在")
        assertEquals(0, none.circles.total + none.loose.total)
        assertEquals(listOf("dee"), PeopleGroupLogic.fromRoster(rows, members, "DEE").loose.rows.map { it.slug })
        assertFalse(PeopleGroupLogic.fromRoster(rows.take(1), members).folded)  // 只有一个：不用搜索框
    }

    @Test fun showsAtMostOneGroundedCandidate() {
        val grounded = PeopleGroupLogic.Ask("ps_1", person("zhou-qing", name = "周晴"), person("qing-work", name = "周晴"), "你在两处都写到全名「周晴」")
        val older = PeopleGroupLogic.Ask("ps_2", person("li"), person("li-copy"), "两页都记载姓名李明")
        val weak = PeopleGroupLogic.Ask("ps_3", person("wang"), person("lao-wang"), "同群出现")  // 旧 Core 留下的泛称行
        val three = listOf(grounded, older, weak)
        fun home(asks: List<PeopleGroupLogic.Ask>) = PeopleGroupLogic.Home(Paged(emptyList(), 0), Paged(emptyList(), 0), folded = false, ask = asks)

        // 多于一条：只认第一条，理由一起给出来（页上就这一条，第二条起不排队）
        assertEquals("ps_1", PeopleGroupLogic.askSlot(three)?.pairId)
        assertEquals("你在两处都写到全名「周晴」", PeopleGroupLogic.askSlot(three)?.why)
        assertEquals(listOf("ps_1"), listOfNotNull(PeopleGroupLogic.askSlot(three)?.pairId))
        // 没理由 / 没 id 的候选不展示（说不出依据就不问）
        assertNull(PeopleGroupLogic.askSlot(listOf(grounded.copy(why = "   "))))
        assertNull(PeopleGroupLogic.askSlot(listOf(grounded.copy(pairId = ""))))
        assertNull(PeopleGroupLogic.askSlot(emptyList()))

        // 点「不是」：数据里立刻拿掉，页上立刻没有；后面多出来的不顶上来
        assertEquals(emptyList<PeopleGroupLogic.Ask>(), PeopleGroupLogic.withoutAsk(home(three), "ps_1").ask)
        assertEquals(three, PeopleGroupLogic.withoutAsk(home(three), "ps_9").ask)   // 不是这条 id 就不动
        assertNull(PeopleGroupLogic.askSlot(three, setOf("ps_1")))                  // 本机已点掉：重拉回来的旧数据也不复活
        assertNull(PeopleGroupLogic.askSlot(three, setOf("ps_1", "ps_2")))          // 点掉之后不轮流展示后面的
        // people.updated 校正之后 Core 只给一条新的：照常显示
        assertEquals("ps_2", PeopleGroupLogic.askSlot(listOf(older), setOf("ps_1"))?.pairId)
    }

    @Test fun bothFlavorsHaveTheSameKeysAndPlaceholders() {
        fun load(path: String): Map<String, String> {
            val f = listOf(File(path), File("app/$path")).first { it.exists() }
            return Regex("<string name=\"([^\"]+)\">(.*?)</string>", RegexOption.DOT_MATCHES_ALL).findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
        }
        val cn = load("src/main/res/values/strings_people.xml")
        val global = load("src/global/res/values/strings_people.xml")
        assertEquals(cn.keys, global.keys)
        val ph = Regex("%\\d+\\$[sd]")
        listOf("pp_more_people_fmt", "pp_more_circles_fmt", "pp_find", "pp_same_q_fmt", "pp_split", "pp_merge_pick").forEach { k ->
            assertTrue(k, cn.containsKey(k))
            assertEquals(k, ph.findAll(cn.getValue(k)).map { it.value }.toList(), ph.findAll(global.getValue(k)).map { it.value }.toList())
        }
    }
}
