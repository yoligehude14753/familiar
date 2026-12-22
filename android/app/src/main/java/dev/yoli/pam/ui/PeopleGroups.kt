// 记忆页「圈子」「人物」两节的数据形状和「接着往后取」的拼接（纯逻辑，PeopleGroupLogicTest；与 web lib/peopleGroups.ts 同一套）：
//   名单由 Core 排好序、一页页给（people.page，几百个人也不一次取回）：第一屏 = 前几个圈子（各带前几个人）+ 前几个不在圈子里的人，每一处都带总数；
//   点「更多」带 offset 接着取，拼到已有的后面。分组、排序、搜索都在 Core 做。
//   旧 Core 没有 people.page 时退回整份名单（people.index），在这里分组、全部露出（fromRoster）。
//   顶上那一问「是不是同一个人」：最多一条、必须带理由（askSlot），点掉就本地拿掉（withoutAsk），多出来的忽略不排队。
package dev.yoli.pam.ui

object PeopleGroupLogic {
    data class Paged<T>(val rows: List<T>, val total: Int)
    /** 圈子：members 它的人（先给前几个） */
    data class Circle(val row: RosterRow, val members: Paged<RosterRow>)
    /** 等你确认是不是同一个人的一对 */
    data class Ask(val pairId: String, val a: RosterRow, val b: RosterRow, val why: String = "")
    /** folded：默认状态下有没有东西收在「更多」里（有才显示节里的搜索框） */
    data class Home(val circles: Paged<Circle>, val loose: Paged<RosterRow>, val folded: Boolean, val ask: List<Ask> = emptyList())

    /** 还收着几个 */
    fun rest(p: Paged<*>?): Int = if (p == null) 0 else maxOf(0, p.total - p.rows.size)

    /** 把接着取回来的一页拼到后面：已经有的不重复放；总数用新取回来的；什么都没取回来就当到头了 */
    fun <T> append(have: Paged<T>, more: Paged<T>, key: (T) -> String): Paged<T> {
        val seen = have.rows.map(key).toSet()
        val fresh = more.rows.filter { key(it) !in seen }
        val rows = have.rows + fresh
        return Paged(rows, if (fresh.isEmpty()) rows.size else maxOf(more.total, rows.size))
    }

    /** 第一屏上某个圈子的人接着取回来一页之后的样子 */
    fun appendMembers(home: Home, slug: String, more: Paged<RosterRow>): Home =
        home.copy(circles = home.circles.copy(rows = home.circles.rows.map { c -> if (c.row.slug == slug) c.copy(members = append(c.members, more) { it.slug }) else c }))

    /** 旧 Core：整份名单在这里分组（圈子页成员链到谁，谁就在这个圈子里），按名单原来的顺序全部露出；q 非空只留命中的（圈子自己命中带上它所有的人） */
    fun fromRoster(rows: List<RosterRow>, members: Map<String, List<String>>, q: String = ""): Home {
        val k = q.trim().lowercase()
        fun hit(r: RosterRow) = k.isEmpty() || r.searchText.lowercase().contains(k)
        val people = rows.filter { it.kind == "person" }.associateBy { it.slug }
        val inside = HashSet<String>()
        val circles = rows.filter { it.kind == "group" }.mapNotNull { g ->
            val all = members[g.slug].orEmpty().mapNotNull { people[it] }
            inside += all.map { it.slug }
            val mine = if (hit(g)) all else all.filter(::hit)
            if (k.isNotEmpty() && !hit(g) && mine.isEmpty()) null else Circle(g, Paged(mine, mine.size))
        }
        val loose = people.values.filter { it.slug !in inside && hit(it) }
        return Home(Paged(circles, circles.size), Paged(loose, loose.size), folded = rows.size > 1)
    }

    /** 首页顶上那一条候选：只认 Core 给的第一条，且要有 pairId、非空理由——理由说不清就不问（不出没有依据的问句）。
     *  多出来的直接忽略，不排队、不轮流展示：第一条点掉了就空着，等 people.updated 校正。
     *  dismissed：本机已经点掉的那些 pairId——点了「不是」立刻从页上消失，重拉回来的旧数据也不能把它顶回来。 */
    fun askSlot(asks: List<Ask>, dismissed: Set<String> = emptySet()): Ask? {
        val first = asks.firstOrNull() ?: return null
        if (first.pairId in dismissed) return null
        if (first.pairId.isBlank() || first.why.isBlank()) return null
        return first
    }

    /** 点掉这一条之后的首页：只关掉第一条，后面多出来的那些不顶上来 */
    fun withoutAsk(home: Home, pairId: String): Home =
        if (home.ask.firstOrNull()?.pairId == pairId) home.copy(ask = emptyList()) else home
}
