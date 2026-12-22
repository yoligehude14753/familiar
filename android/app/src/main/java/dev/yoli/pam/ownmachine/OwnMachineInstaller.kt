// 「装到我的服务器」（Android）：手机代用户 ssh 到 Linux 主机装 Core，同 macOS OwnMachineInstaller.swift，语义一致。
// 流程：连上 ssh（密码错 / 不通 / 指纹变了在这里报）→ 生成 32 字节 claim → 中继 POST /join 拿接入码 → 上传 install_core.sh 到 /tmp/pam_install.sh →
//       `bash /tmp/pam_install.sh --join <code> --secrets-stdin --background`（stdin 两行：sudo 密码（root 留空）/ claim）把安装交给服务器后台跑 →
//       每几秒 `--poll <已看过的行数>` 取新输出，解析 STEP: / DETECT_RESULT:；ssh 断了安装照跑，这边重连后接着看（重连期间推 reconnecting）→
//       确认 127.0.0.1:18820 的 Core 起来 → GET /wait?code= 等 Core 在中继注册（host_id、core_pub，校验 host_id 由 core_pub 推出）→
//       第 5 步里跑 adopt（ClaimLogin：claim 首次登录、存会话、登记入口）→ 推 done。
// 安全：密码和 claim 只走 stdin，不进命令行（ps / 远端 shell 历史看不到）；接入码按 J-xxxxxxxx 校验后才拼进命令。
// 重试：页面回表单重新 start；同一台、[InFlightStore.TTL_MS] 内沿用上一次的接入码和 claim，脚本认出同一次安装就直接接上（BG:attached）；
//       否则换新接入码，脚本停掉旧的那次、按 <data-dir>/install.state 续装，已完成的步骤跳过。接入码和 claim 只在内存。
package dev.yoli.pam.ownmachine

import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.security.MessageDigest
import java.security.SecureRandom

/** ssh 这一层的错误（同 Mac SSHError） */
sealed class SshError(msg: String) : Exception(msg) {
    class HostUnreachable(detail: String = "") : SshError("hostUnreachable $detail")
    class AuthFailed : SshError("authFailed")
    class HostFingerprintMismatch : SshError("hostFingerprintMismatch")
    class PermissionDenied : SshError("permissionDenied")
    class CommandFailed(val exit: Int) : SshError("commandFailed $exit")
}

/** 编排层的错误（同 Mac InstallFailure）；文案用资源，构造时取好 */
sealed class InstallFailure(msg: String) : Exception(msg) {
    class Busy : InstallFailure("busy")
    class BadInput(val text: String) : InstallFailure(text)
    class Relay(val text: String) : InstallFailure(text)
    class Script(val text: String) : InstallFailure(text)
    class Timeout : InstallFailure("timeout")
    class Claim(val text: String) : InstallFailure(text)
    class ScriptFailed(val exit: Int, val detail: String?) : InstallFailure("script $exit")
    class HostIdMismatch : InstallFailure("hostIdMismatch")
}

/** 一条已连上的 ssh 会话；exec 非零退出抛 [SshError.CommandFailed] / [SshError.PermissionDenied] */
interface SshSession {
    suspend fun exec(command: String, stdinLines: List<String> = emptyList(), onOut: (String) -> Unit = {}, onErr: (String) -> Unit = {})
    suspend fun upload(data: ByteArray, remotePath: String)
    fun close()
}

fun interface SshConnector { suspend fun open(t: SshTarget): SshSession }

sealed interface RelayWait {
    data object Pending : RelayWait
    data class Ready(val hostId: String, val corePub: String) : RelayWait
    data object Expired : RelayWait
    data object NotFound : RelayWait
    data class Error(val reason: String) : RelayWait
}

/** 中继配对端点（relay/worker.js /join /wait） */
interface RelayApi {
    val baseUrl: String
    suspend fun join(): String
    /** 一次长轮询（中继最多挂 25 s） */
    suspend fun wait(code: String): RelayWait
}

data class Pairing(val hostId: String, val corePub: String, val relayUrl: String, val claim: String) {
    val entryUrl: String get() = relayUrl.trimEnd('/') + "/h/" + hostId
    override fun toString() = "Pairing($hostId)" // claim 不进日志
}

/** 推给页面的一次进度：step 0…5；state running / done / error */
data class InstallProgress(val step: Int, val state: String = "running", val error: String? = null, val code: String? = null, val detect: String? = null,
                           /** 和服务器的连接断了、正在重连；安装还在服务器上跑 */
                           val reconnecting: Boolean = false)

/** 后台安装 `--poll` 的结果：新日志行 + 最后一行状态 */
sealed interface BgStatus {
    data object Running : BgStatus
    data class Exit(val code: Int) : BgStatus
    /** 进程没了也没写退出码 */
    data object Dead : BgStatus
    /** 服务器上没有后台安装 */
    data object None : BgStatus
}
/** next：脚本给的下次起点（--poll2）；旧脚本（--poll）不给，为 null */
data class BgPoll(val lines: List<String>, val status: BgStatus, val next: Int? = null)

/** 正在服务器上跑的那一次安装（进程内存，不落盘）：重试时同一台沿用接入码和 claim，脚本就接上原来那次而不是重装 */
class InFlightStore {
    data class Entry(val host: String, val port: Int, val user: String, val code: String, val claim: String, val at: Long) {
        override fun toString() = "Entry($user@$host:$port $code)" // claim 不进日志
    }
    @Volatile private var e: Entry? = null
    fun reuse(host: String, port: Int, user: String, now: Long): Entry? =
        e?.takeIf { it.host == host && it.port == port && it.user == user && now - it.at in 0 until TTL_MS }
    fun set(v: Entry) { e = v }
    fun clear() { e = null }
    companion object {
        /** 比中继接入码的有效期（30 分钟）短一点 */
        const val TTL_MS = 25 * 60_000L
        val shared = InFlightStore()
    }
}

class OwnMachineInstaller(
    private val ssh: SshConnector,
    private val relay: RelayApi,
    private val script: suspend () -> ByteArray,
    /** 第 5 步里做：claim 首次登录、登记入口（ClaimLogin.adopt）；抛错按 claimFailed 报 */
    private val adopt: suspend (Pairing) -> Unit,
    private val onProgress: (InstallProgress) -> Unit,
    private val claimGen: () -> String = ::makeClaim,
    private val waitDeadlineMs: Long = 600_000,
    private val retryDelayMs: Long = 2_000,
    private val healthPollMs: Long = 3_000,
    private val pollMs: Long = 3_000,
    /** 连接断了最多重连这么久（安装照跑，超时才报连不上；再点重试会接上） */
    private val reconnectDeadlineMs: Long = 600_000,
    private val inFlight: InFlightStore = InFlightStore.shared,
    private val now: () -> Long = System::currentTimeMillis,
) {
    @Volatile private var sess: SshSession? = null
    @Volatile private var step = 0
    @Volatile private var coreStarted = false
    @Volatile private var scriptError: String? = null
    @Volatile private var detect: String? = null

    /** 跑完整个流程。出错时在当前步推 error + code 并抛出 */
    suspend fun run(host: String, port: Int, user: String, password: String): Pairing {
        step = 0; coreStarted = false; scriptError = null; detect = null
        return try {
            doRun(host, port, user, password)
        } catch (e: Throwable) {
            if (e is CancellationException) throw e
            // 只有连不上时留着这次的接入码：安装多半还在服务器上跑，重试直接接上
            if (e !is SshError.HostUnreachable) inFlight.clear()
            onProgress(InstallProgress(step, "error", message(e), code(e)))
            throw e
        }
    }

    private fun push(n: Int, state: String = "running", detect: String? = null) {
        step = n
        onProgress(InstallProgress(n, state, detect = detect))
    }

    private suspend fun doRun(h: String, port: Int, u: String, password: String): Pairing {
        val host = h.trim(); val user = u.trim()
        push(0)
        val bad = validate(host, port, user, password)
        if (bad != null) throw InstallFailure.BadInput(bad)
        val target = SshTarget(host, port, user, password)
        sess = ssh.open(target)
        try {
            // 0. 连接服务器：试连、claim、接入码、上传脚本，都好了推 done
            sess!!.exec("true")
            val reuse = inFlight.reuse(host, port, user, now())
            val claim = reuse?.claim ?: claimGen()
            val code = reuse?.code ?: relay.join()
            if (!validCode(code)) throw InstallFailure.Relay(tr(R.string.oms_msg_join_fail_fmt, 200))
            sess!!.upload(script(), REMOTE_PATH)
            inFlight.set(InFlightStore.Entry(host, port, user, code, claim, reuse?.at ?: now()))
            push(0, "done")

            // 1–4：交给服务器后台跑，轮询新输出逐行交给 parser；最后几行普通输出留着报错用
            val tail = TailBuffer()
            val parser = InstallProgressParser()
            val started = remote(target) { s ->
                val out = mutableListOf<String>()
                try {
                    s.exec(installCommand(code), secretLines(user, password, claim), onOut = { synchronized(out) { out.add(it) } }, onErr = tail::add)
                } catch (e: SshError.CommandFailed) {
                    throw InstallFailure.ScriptFailed(e.exit, synchronized(out) { out.lastOrNull { it.startsWith("BG:fail:") }?.removePrefix("BG:fail:") } ?: tail.last)
                }
                synchronized(out) { out.toList() }
            }
            if (started.none { it.startsWith("BG:started") || it == "BG:attached" }) throw InstallFailure.Script(tr(R.string.oms_msg_bg_start_fail))
            var seen = 0
            val pollStart = now()
            while (true) {
                if (now() - pollStart > POLL_DEADLINE_MS) throw InstallFailure.Script(tr(R.string.oms_msg_bg_dead))
                val r = parsePoll(remote(target) { s ->
                    val out = mutableListOf<String>()
                    s.exec(pollCommand(seen), onOut = { synchronized(out) { out.add(it) } })
                    synchronized(out) { out.toList() }
                })
                for (l in r.lines) { tail.add(l); parser.feed(l).forEach(::handle) }
                seen = r.next ?: (seen + r.lines.size) // 新脚本给起点，客户端不自己数行
                when (val st = r.status) {
                    is BgStatus.Exit -> if (st.code == 0) break else throw InstallFailure.ScriptFailed(st.code, scriptError ?: tail.last)
                    BgStatus.Running -> delay(pollMs)
                    BgStatus.Dead, BgStatus.None -> throw InstallFailure.Script(tr(R.string.oms_msg_bg_dead))
                }
            }

            // 4（续）：在那台机器上确认 Core 起来了，再等它在中继注册
            if (step < 4) push(4)
            if (!coreStarted) waitCoreHealthy(target)
            val (hostId, corePub) = waitReady(code)
            if (!verifyHostId(hostId, corePub)) throw InstallFailure.HostIdMismatch()
            val pairing = Pairing(hostId, corePub, relay.baseUrl, claim)

            // 5. 检测模型引擎：DETECT_RESULT 到了、首次登录和登记入口做完才推 done
            push(5)
            val d = detect ?: throw InstallFailure.Script(tr(R.string.oms_msg_no_detect))
            adopt(pairing)
            inFlight.clear()
            push(5, "done", detect = d)
            return pairing
        } finally { sess?.close(); sess = null }
    }

    /** 在服务器上跑一段；连接断了（[SshError.HostUnreachable]）重开 ssh 再跑，推 reconnecting，[reconnectDeadlineMs] 内连不回来才抛。
     *  密码错、指纹变了照常抛 */
    private suspend fun <T> remote(t: SshTarget, block: suspend (SshSession) -> T): T {
        var lostAt = 0L
        while (true) {
            val s = sess ?: try { ssh.open(t).also { sess = it } } catch (e: SshError.HostUnreachable) { lostAt = lost(lostAt, e); delay(pollMs); continue }
            try {
                return block(s).also { if (lostAt != 0L) onProgress(InstallProgress(step)) }
            } catch (e: SshError.HostUnreachable) {
                runCatching { s.close() }; sess = null
                lostAt = lost(lostAt, e); delay(pollMs)
            }
        }
    }

    private fun lost(since: Long, e: SshError.HostUnreachable): Long {
        val t = if (since == 0L) now() else since
        if (now() - t >= reconnectDeadlineMs) throw e
        if (since == 0L) onProgress(InstallProgress(step, reconnecting = true))
        return t
    }

    /** parser 事件 → 进度：只往前走（合并步骤会重复推 running）；fail 的说明留着，脚本退出后报错用 */
    private fun handle(e: InstallEvent) {
        when (e) {
            is InstallEvent.Step -> {
                if (e.index !in 1..4) return
                when (val st = e.state) {
                    StepState.Running -> if (e.index > step) push(e.index)
                    StepState.Done -> { if (e.index == 4) coreStarted = true; if (e.index >= step) push(e.index, "done") }
                    is StepState.Error -> { step = maxOf(step, e.index); if (st.message.isNotEmpty()) scriptError = st.message }
                }
            }
            is InstallEvent.Detect -> detect = e.json
            is InstallEvent.Log -> Unit
        }
    }

    private suspend fun waitReady(code: String): Pair<String, String> {
        val end = System.currentTimeMillis() + waitDeadlineMs
        while (System.currentTimeMillis() < end) {
            val r = try { relay.wait(code) } catch (e: CancellationException) { throw e } catch (_: Exception) { delay(retryDelayMs); continue }
            when (r) {
                is RelayWait.Ready -> return r.hostId to r.corePub
                RelayWait.Pending -> Unit
                RelayWait.Expired -> throw InstallFailure.Relay(tr(R.string.oms_msg_code_expired))
                RelayWait.NotFound -> throw InstallFailure.Relay(tr(R.string.oms_msg_code_not_found))
                is RelayWait.Error -> throw InstallFailure.Relay(r.reason)
            }
        }
        throw InstallFailure.Timeout()
    }

    /** 脚本自己有 health 步，这里再从外面确认一次：最多 HEALTH_TRIES 次 */
    private suspend fun waitCoreHealthy(t: SshTarget) {
        var port = CORE_PORT
        repeat(HEALTH_TRIES) { i ->
            val out = mutableListOf<String>(); val err = mutableListOf<String>()
            try { remote(t) { it.exec(CORE_HEALTH_COMMAND, onOut = { synchronized(out) { out.add(it) } }, onErr = { synchronized(err) { err.add(it) } }) } }
            catch (e: CancellationException) { throw e } catch (e: SshError.HostUnreachable) { throw e } catch (_: Exception) {}
            if (parseProbe(synchronized(out) { out.toList() }) != null) return
            port = probedPort(synchronized(err) { err.toList() }) ?: port
            if (i < HEALTH_TRIES - 1) delay(healthPollMs)
        }
        throw InstallFailure.Script(tr(R.string.oms_msg_core_down_fmt, port))
    }

    companion object {
        const val REMOTE_PATH = "/tmp/pam_install.sh"
        val INSTALL_URL: String get() = dev.yoli.pam.Endpoints.siteUrl("/install")
        val RELAY_URL: String get() = dev.yoli.pam.Endpoints.relayUrl()
        /** 读不到配置时的网关端口（install_core.sh 的 auto 从这里起找第一个空闲的） */
        const val CORE_PORT = 18820
        const val HEALTH_TRIES = 10
        /** 在那台机器上探 Core：端口从 ~/.pam-own/config.toml 的 [gateway] port 读（同 install_core.sh config_port，同 Mac coreHealthCommand），
         *  读不到用 CORE_PORT；端口写到 stderr「port=N」，报错时说真实端口 */
        val CORE_HEALTH_COMMAND = "p=$(awk '/^\\[gateway\\]/{g=1;next} /^\\[/{g=0} g&&/^port *=/{gsub(/[^0-9]/,\"\");print;exit}' ~/.pam-own/config.toml 2>/dev/null); " +
            "p=${'$'}{p:-$CORE_PORT}; echo \"port=${'$'}p\" >&2; curl -s --max-time 5 -w '\\n%{http_code}' \"http://127.0.0.1:${'$'}p/v1/health\" || true"
        fun probedPort(err: List<String>): Int? = err.firstNotNullOfOrNull { if (it.startsWith("port=")) it.removePrefix("port=").trim().toIntOrNull() else null }

        fun validCode(s: String) = Regex("^J-[0-9a-f]{8}$").matches(s)

        /** 表单校验；返回 null 表示没问题 */
        fun validate(host: String, port: Int, user: String, password: String): String? = when {
            host.isEmpty() || host.startsWith("-") || host.any { it.isWhitespace() } || port !in 1..65535 -> tr(R.string.oms_msg_bad_input)
            user.isEmpty() || user.startsWith("-") -> tr(R.string.oms_msg_user_empty)
            password.isEmpty() || password.contains('\n') || password.contains('\r') -> tr(R.string.oms_msg_pw_empty)
            else -> null
        }

        /** 接入码已校验；claim 和密码不在这里，经 --secrets-stdin 从 stdin 读。--background：交给服务器后台跑，马上返回 BG:started / BG:attached */
        fun installCommand(code: String): String {
            require(validCode(code)) { "bad join code" }
            return "bash $REMOTE_PATH --join $code --secrets-stdin --background"
        }

        /** 后台安装把自己拷到 ~/.pam-own/install-run/（/tmp 被清掉也不影响）；看进度就跑那一份的 --poll */
        fun pollCommand(seen: Int): String {
            require(seen >= 0)
            // 先用 --poll2（状态行带下次起点）；接上的是不认它的旧脚本（参数错退出）时退回 --poll
            return "f=~/.pam-own/install-run/install_core.sh; if [ -f \"${'$'}f\" ]; then bash \"${'$'}f\" --poll2 $seen 2>/dev/null || bash \"${'$'}f\" --poll $seen; else echo BG:none; fi"
        }

        /** 后台安装最多等这么久（和脚本里最长一步对齐）：判活出错时也不会一直转圈 */
        const val POLL_DEADLINE_MS = 60 * 60_000L

        /** --poll2 / --poll 输出 → 新行 + 状态 + 下次起点（next；旧格式没有，调用方按行数加）。
         *  没有状态行（输出被截断）当还在跑、这次的行不算（下次从同一处重取） */
        fun parsePoll(out: List<String>): BgPoll {
            val i = out.indexOfLast { it.startsWith("BG:") }
            if (i < 0) return BgPoll(emptyList(), BgStatus.Running)
            val st = out[i].trim()
            val m = Regex("^BG:(running|exit:(-?\\d+))(?::(\\d+))?$").matchEntire(st)
            val status = when {
                m != null && m.groupValues[1] == "running" -> BgStatus.Running
                m != null -> BgStatus.Exit(m.groupValues[2].toInt())
                st == "BG:dead" -> BgStatus.Dead
                st == "BG:none" -> BgStatus.None
                else -> return BgPoll(emptyList(), BgStatus.Running)
            }
            return BgPoll(out.subList(0, i).toList(), status, m?.groupValues?.get(3)?.toIntOrNull())
        }

        /** 「自己在服务器上运行」的命令（同 web installCommand）：一次性 claim 经环境变量 PAM_CLAIM 给脚本，装好后用它第一次登录 */
        fun manualCommand(installUrl: String, code: String, claim: String): String {
            require(validCode(code) && claim.matches(Regex("[A-Za-z0-9_-]{16,}"))) { "bad join code" }
            return "PAM_CLAIM='$claim' bash -c \"\$(curl -fsSL $installUrl)\" -- --join $code"
        }

        /** stdin 两行：sudo 密码（root 留空 = 不用 sudo）、claim */
        fun secretLines(user: String, password: String, claim: String) = listOf(if (user == "root") "" else password, claim)

        fun shellQuote(s: String) = "'" + s.replace("'", "'\\''") + "'"

        /** 上传：stdin 写进远端文件（只给自己读写） */
        fun uploadCommand(remotePath: String) = "umask 077 && cat > ${shellQuote(remotePath)}"

        /** 探测输出：最后一行 200 → 模型 id 列表（OpenAI 格式 data[].id，解不开就空）；其他 → null */
        fun parseProbe(lines: List<String>): List<String>? {
            val ls = lines.map { it.trim() }.filter { it.isNotEmpty() }
            if (ls.lastOrNull() != "200") return null
            val o = runCatching { Json.parseToJsonElement(ls.dropLast(1).joinToString("\n")) as JsonObject }.getOrNull()
            return (o?.get("data") as? JsonArray)?.mapNotNull { ((it as? JsonObject)?.get("id") as? JsonPrimitive)?.content } ?: emptyList()
        }

        /** 32 字节随机数，base64url 无填充（43 字符） */
        fun makeClaim(): String {
            val b = ByteArray(32).also { SecureRandom().nextBytes(it) }
            return java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(b)
        }

        private const val B32 = "abcdefghijklmnopqrstuvwxyz234567"
        /** RFC 4648 base32，小写、不补 = */
        fun base32(b: ByteArray): String {
            val out = StringBuilder(); var bits = 0; var v = 0
            for (x in b) { v = (v shl 8) or (x.toInt() and 0xff); bits += 8; while (bits >= 5) { out.append(B32[(v ushr (bits - 5)) and 31]); bits -= 5 } }
            if (bits > 0) out.append(B32[(v shl (5 - bits)) and 31])
            return out.toString()
        }

        fun decodeB64u(s: String): ByteArray? = runCatching { java.util.Base64.getUrlDecoder().decode(s.trim().trimEnd('=')) }.getOrNull()

        /** host_id = base32(sha256(core_pub)[:10])（同 core keys.py、web ownMachine.ts hostIdOf） */
        fun hostIdOf(corePub: String): String? {
            val pub = decodeB64u(corePub)?.takeIf { it.size == 32 } ?: return null
            return base32(MessageDigest.getInstance("SHA-256").digest(pub).copyOfRange(0, 10))
        }

        fun verifyHostId(hostId: String, corePub: String) = hostIdOf(corePub)?.let { it == hostId } ?: false

        /** 错误码（同 Mac OwnMachineInstaller.code） */
        fun code(e: Throwable): String = when (e) {
            is SshError.HostUnreachable -> "hostUnreachable"
            is SshError.AuthFailed -> "authFailed"
            is SshError.HostFingerprintMismatch, is InstallFailure.HostIdMismatch -> "hostFingerprintMismatch"
            is SshError.PermissionDenied -> "permissionDenied"
            is SshError.CommandFailed, is InstallFailure.ScriptFailed, is InstallFailure.Script -> "commandFailed"
            // 中继这一段的失败照实说（接入码过期、找不到、申请太频繁、机器一直没上线各有说明），不统一说成「接入码过期」
            is InstallFailure.Relay, is InstallFailure.Timeout -> "relayFailed"
            is InstallFailure.Claim -> "claimFailed"
            is InstallFailure.Busy -> "busy"
            is InstallFailure.BadInput -> "badInput"
            else -> "commandFailed"
        }

        /** 给用户看的说明（同 Mac OwnMachineInstaller.message） */
        fun message(e: Throwable): String = when (e) {
            is SshError.HostUnreachable -> tr(R.string.oms_msg_unreachable)
            is SshError.AuthFailed -> tr(R.string.oms_msg_auth)
            is SshError.HostFingerprintMismatch -> tr(R.string.oms_msg_fingerprint)
            is SshError.PermissionDenied -> tr(R.string.oms_msg_sudo)
            is SshError.CommandFailed -> tr(R.string.oms_msg_cmd_fmt, e.exit)
            is InstallFailure.ScriptFailed -> e.detail?.let { tr(R.string.oms_msg_script_detail_fmt, e.exit, it) } ?: tr(R.string.oms_msg_script_fmt, e.exit)
            is InstallFailure.HostIdMismatch -> tr(R.string.oms_msg_host_id)
            is InstallFailure.Busy -> tr(R.string.oms_msg_busy)
            is InstallFailure.BadInput -> e.text
            is InstallFailure.Relay -> e.text
            is InstallFailure.Script -> e.text
            is InstallFailure.Claim -> e.text
            is InstallFailure.Timeout -> tr(R.string.oms_msg_timeout)
            else -> tr(R.string.oms_msg_failed_fmt, e.message ?: e.javaClass.simpleName)
        }
    }
}

/** 留最后几行 stderr（报错带上），多线程回调安全；进度行不算 */
class TailBuffer {
    private val lines = ArrayDeque<String>()
    @Synchronized fun add(s: String) {
        val t = s.trim()
        if (t.isEmpty() || t.startsWith("STEP:") || t.startsWith("DETECT_RESULT:")) return
        lines.addLast(t.take(300)); if (lines.size > 5) lines.removeFirst()
    }
    val last: String? @Synchronized get() = lines.lastOrNull()
}
