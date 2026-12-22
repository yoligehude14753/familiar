// 「Familiar 替用户开了哪些授权」的账：按系统里实际变化的那个授权单元记（一条运行时权限、一个 appop、通知使用权、电池白名单、自授的两项），
// 不按权限页的行记。例如 photos 一行有图片、视频等几条权限：用户原来只给了图片、无限制模式补上视频，账上只记视频那一条，关模式时只收视频。
// 开之前读不到状态的单元记成「不确定」（certain=false）：关模式时不替用户收，列给他自己关；旧版按行记的账升级上来，多条权限的行也一律按不确定处理。
// 纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/hands/shell/GrantLedgerTest.kt
package dev.yoli.pam.hands.shell

/** 一个实际的系统授权单元：权限页一行（[item]）里的一条开启命令（[grant]），如 photos 行的 `pm grant <包> android.permission.READ_MEDIA_VIDEO` */
data class GrantUnit(val item: String, val grant: String) {
    /** 收回这一个单元的命令；没有对应反向命令为 null */
    val revoke: String? get() = GrantLedger.reverseCommand(grant)
}

/** 账上的一条。[certain] = 开之前读到确实关着、开之后开着；false = 开之前读不到，没法确定是不是 Familiar 开的 */
data class LedgerEntry(val unit: GrantUnit, val certain: Boolean)

/** 一条开启命令这一轮的情况：[before] / [after] 是命令前后读到的状态（读不到为 null），[ran] = 真的跑了，[commandOk] = 命令返回成功 */
data class UnitOutcome(val grant: String, val before: Boolean?, val after: Boolean?, val ran: Boolean, val commandOk: Boolean)

object GrantLedger {
    /** 自授无障碍不是一条固定命令（要读系统列表再写回），账上用这两个记号表示开 / 收 */
    const val A11Y_ENABLE = "a11y:enable"
    const val A11Y_DROP = "a11y:drop"

    /** 一条开启命令的反向命令：pm grant→pm revoke、allow_listener→disallow_listener、appops allow→default、白名单 +→-；其余（如小米冻结豁免名单）为 null */
    fun reverseCommand(grant: String): String? = when {
        grant.startsWith("pm grant ") -> grant.replaceFirst("pm grant ", "pm revoke ")
        grant.startsWith("cmd notification allow_listener ") -> grant.replaceFirst("allow_listener", "disallow_listener")
        grant.startsWith("appops set ") && grant.endsWith(" allow") -> grant.removeSuffix(" allow") + " default"
        grant.startsWith("cmd deviceidle whitelist +") -> grant.replaceFirst("whitelist +", "whitelist -")
        grant == A11Y_ENABLE -> A11Y_DROP
        else -> null
    }

    /** 这条命令跑完后算不算 Familiar 开的：true = 确定是（之前关、之后开；之后读不到但命令成了也算）；false = 之前读不到、命令成了、之后没读到关，不确定；
     *  null = 不是 Familiar 开的（之前就开着、没开成） */
    fun familiarOpened(before: Boolean?, after: Boolean?, commandOk: Boolean): Boolean? = when {
        before == false && (after == true || (after == null && commandOk)) -> true
        before == null && commandOk && after != false -> false
        else -> null
    }

    /**
     * 一行跑完后的账。[auto] = false 是用户在权限页自己点开这一行：这一行整行都算他自己的，账上这一行的单元全去掉。
     * 自动那一轮：确定是 Familiar 开的单元记成确定；不确定的只在账上还没有这一条时记成不确定；其余单元账上原样不动。
     */
    fun ledgerAfter(prev: Set<LedgerEntry>, item: String, outcomes: List<UnitOutcome>, auto: Boolean): Set<LedgerEntry> {
        if (!auto) return prev.filterNot { it.unit.item == item }.toSet()
        var next = prev
        for (outcome in outcomes.filter { it.ran }) {
            val unit = GrantUnit(item, outcome.grant)
            when (familiarOpened(outcome.before, outcome.after, outcome.commandOk)) {
                true -> next = next.filterNot { it.unit == unit }.toSet() + LedgerEntry(unit, certain = true)
                false -> if (next.none { it.unit == unit }) next = next + LedgerEntry(unit, certain = false)
                null -> Unit
            }
        }
        return next
    }

    /** 旧账里当前清单已经没有的行：记成这个前缀的单元，没有反向命令、读不到状态，关模式时只列给用户 */
    const val LEGACY_PREFIX = "legacy:"

    /** `pm grant <包> <权限>` 里的权限名；不是 pm grant 为 null */
    fun runtimePermission(grant: String): String? = grant.takeIf { it.startsWith("pm grant ") }?.substringAfterLast(' ')

    /**
     * 旧版的账只记了行名（auto_opened）。只有一条命令的行，行就是单元，照旧记成确定；
     * 多条命令的行（photos、location、sms、contacts、health…）分不出当时补的是哪几条，每条都记成不确定：关模式时不收，还开着的列给用户自己关。
     * 行名在当前清单（[plan]）里找不到的，记一条 [LEGACY_PREFIX] 单元，同样只列给用户。
     */
    fun migrateLegacy(legacyItems: Set<String>, plan: List<ShellGrants.Item>): Set<LedgerEntry> {
        val known = plan.filter { it.key in legacyItems }.flatMap { item ->
            val certain = item.commands.size == 1
            item.commands.map { LedgerEntry(GrantUnit(item.key, it), certain) }
        }
        val unknown = (legacyItems - plan.map { it.key }.toSet()).map { LedgerEntry(GrantUnit(it, LEGACY_PREFIX + it), certain = false) }
        return (known + unknown).toSet()
    }

    /** 账上的行名（权限页「配对后自动开启的」按行列），保持出现顺序 */
    fun items(entries: Collection<LedgerEntry>): List<String> = entries.map { it.unit.item }.distinct()

    private const val SEP = "|"

    fun encode(entry: LedgerEntry): String = (if (entry.certain) "c" else "u") + SEP + entry.unit.item + SEP + entry.unit.grant

    fun decode(raw: String): LedgerEntry? {
        val parts = raw.split(SEP, limit = 3)
        if (parts.size != 3 || parts[1].isEmpty() || parts[2].isEmpty()) return null
        val certain = when (parts[0]) { "c" -> true; "u" -> false; else -> return null }
        return LedgerEntry(GrantUnit(parts[1], parts[2]), certain)
    }
}
