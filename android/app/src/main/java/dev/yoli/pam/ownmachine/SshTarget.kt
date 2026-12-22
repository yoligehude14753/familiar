// 一行 SSH 目标（表单「服务器」一格）：`ssh user@host -p 2222`、`ssh -p 2222 user@host`、`user@host:2222`、`user@host`、`host`、`host:2222`、`[::1]:22`。
// 没写用户按 root，没写端口按 22；前后空白、开头的 `ssh ` 都容忍。认不出返回 null（单测 SshTargetTest）。
package dev.yoli.pam.ownmachine

/** ssh 连接目标。[parse] 只出 host / port / user；密码由安装器在连接时填（[OwnMachineInstaller]），不进 toString */
data class SshTarget(val host: String, val port: Int, val user: String, val password: String = "") {
    override fun toString() = "SshTarget($user@$host:$port)" // 不把密码带进日志

    companion object {
        private val USER = Regex("[A-Za-z0-9_][A-Za-z0-9._-]*\\$?")
        private val HOST = Regex("[A-Za-z0-9:][A-Za-z0-9._:%-]*")

        fun parse(text: String): SshTarget? {
            var words = text.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
            if (words.size > 1 && words[0].equals("ssh", ignoreCase = true)) words = words.drop(1)
            var dest: String? = null
            var portArg: String? = null
            var i = 0
            while (i < words.size) {
                val w = words[i]
                when {
                    w == "-p" -> { portArg = words.getOrNull(i + 1) ?: return null; i++ }
                    w.startsWith("-") -> return null // 别的 ssh 选项手机这边用不上，不猜
                    dest == null -> dest = w
                    else -> return null // 多出来的词（主机名里有空格）
                }
                i++
            }
            val d = dest ?: return null
            val at = d.lastIndexOf('@')
            val user = if (at < 0) "root" else d.substring(0, at)
            var host = d.substring(at + 1)
            var portText: String? = null
            if (host.startsWith("[")) { // [IPv6] 或 [IPv6]:端口
                val end = host.indexOf(']')
                if (end < 0) return null
                val rest = host.substring(end + 1)
                if (rest.isNotEmpty()) { if (!rest.startsWith(":")) return null; portText = rest.substring(1) }
                host = host.substring(1, end)
            } else if (host.count { it == ':' } == 1) { // host:端口；多个冒号是没带方括号的 IPv6，整段当主机
                portText = host.substringAfter(':'); host = host.substringBefore(':')
            }
            val p = portArg ?: portText
            val port = if (p == null) 22 else p.takeIf { it.length <= 5 && it.all(Char::isDigit) }?.toIntOrNull() ?: return null
            if (port !in 1..65535 || !USER.matches(user) || !HOST.matches(host)) return null
            return SshTarget(host, port, user)
        }
    }
}
