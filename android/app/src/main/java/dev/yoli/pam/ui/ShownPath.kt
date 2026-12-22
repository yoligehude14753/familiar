// 目标页、项目链、接过来的出处这些地方只显示项目名，不露本机目录（K20 冒烟：目标卡标题里是 /Users/... 整条路径）。
// 新版 Core 已经在源头换成项目名（core shown_path.py）；这里是旧 Core、旧数据的兜底，两边规则一致。纯函数，见 ShownPathTest。
package dev.yoli.pam.ui

object ShownPath {
    private val SEP = Regex("[/\\\\]+")
    private val SLUG_HOME = Regex("^(?:Users|home)-[^-]+-")
    private val SLUG_CONTAINER = Regex("^(?:Documents|Desktop|Downloads|Projects|projects|code|src|dev|work)-", RegexOption.IGNORE_CASE)
    private val MEANINGLESS = Regex("^(?:[0-9a-f]{8,}|\\d{4}-\\d{2}-\\d{2}.*|tmp|temp|\\d+)$", RegexOption.IGNORE_CASE)

    fun label(name: String): String {
        val s = name.trim()
        if (s.isEmpty()) return s
        if (s.contains('/') || s.contains('\\') || s.startsWith("~")) {
            val parts = s.split(SEP).filter { it.isNotEmpty() && it != "~" && !Regex("[A-Za-z]:").matches(it) }
            val pick = parts.takeLast(2).reversed().firstOrNull { !MEANINGLESS.matches(it) } ?: parts.lastOrNull().orEmpty()
            return pick.take(60)
        }
        val noHome = SLUG_HOME.replaceFirst(s, "")
        if (noHome == s) return s
        return (SLUG_CONTAINER.replaceFirst(noHome, "").ifEmpty { noHome }).take(60)
    }
}
