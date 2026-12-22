// 「装到我的服务器」的 ssh 实现（com.github.mwiede:jsch，纯 Java）：密码 / keyboard-interactive 登录，一条会话里跑多条命令。
// 主机指纹 TOFU（同 Mac StrictHostKeyChecking=accept-new）：第一次连上记住「类型 + 公钥」，之后不一样就报 hostFingerprintMismatch、不发密码以外的任何东西
// （指纹比对在 KEX 里、认证之前）；记过的类型排在 server_host_key 最前，服务器换着给另一种类型的钥匙也会被当成变了。
// 指纹存在 SharedPreferences「pam_ssh_known_hosts」（不是秘密），键 <host>:<port>。密码只在这一次连接里用，不存。
package dev.yoli.pam.ownmachine

import android.content.Context
import com.jcraft.jsch.ChannelExec
import com.jcraft.jsch.HostKey
import com.jcraft.jsch.HostKeyRepository
import com.jcraft.jsch.JSch
import com.jcraft.jsch.JSchException
import com.jcraft.jsch.Session
import com.jcraft.jsch.UIKeyboardInteractive
import com.jcraft.jsch.UserInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import java.io.InputStream
import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import kotlin.concurrent.thread

/** 记住的主机指纹 */
interface KnownHosts {
    fun get(id: String): String?
    fun put(id: String, value: String)
    /** 用户确认「这是我重装的」后忘掉旧指纹，下次连上按新主机记 */
    fun remove(id: String)
}

class PrefsKnownHosts(ctx: Context) : KnownHosts {
    private val p = ctx.getSharedPreferences("pam_ssh_known_hosts", Context.MODE_PRIVATE)
    override fun get(id: String): String? = p.getString(id, null)
    override fun put(id: String, value: String) { p.edit().putString(id, value).apply() }
    override fun remove(id: String) { p.edit().remove(id).commit() }
}

/** TOFU 判定和 ssh 错误分类的纯逻辑（单测 OwnMachineInstallTest） */
object SshLogic {
    enum class Check { NEW, OK, CHANGED }

    fun hostId(host: String, port: Int) = "$host:$port"

    /** 公钥 blob 开头的类型串（4 字节长度 + 名字），解不开返回 null */
    fun keyType(blob: ByteArray): String? {
        if (blob.size < 4) return null
        val n = ((blob[0].toInt() and 0xff) shl 24) or ((blob[1].toInt() and 0xff) shl 16) or ((blob[2].toInt() and 0xff) shl 8) or (blob[3].toInt() and 0xff)
        if (n <= 0 || n > 64 || blob.size < 4 + n) return null
        return String(blob, 4, n, Charsets.US_ASCII)
    }

    fun record(type: String, blob: ByteArray) = type + " " + java.util.Base64.getEncoder().encodeToString(blob)

    fun check(stored: String?, type: String, blob: ByteArray): Check = when {
        stored.isNullOrBlank() -> Check.NEW
        stored == record(type, blob) -> Check.OK
        else -> Check.CHANGED
    }

    /** 记过的类型对应的签名算法排在最前（ssh-rsa 的钥匙对应 rsa-sha2-512 / rsa-sha2-256 / ssh-rsa） */
    fun preferHostKeyAlgs(defaults: String, stored: String?): String {
        val type = stored?.substringBefore(' ')?.takeIf { it.isNotBlank() } ?: return defaults
        val want = if (type == "ssh-rsa") listOf("rsa-sha2-512", "rsa-sha2-256", "ssh-rsa") else listOf(type)
        val all = defaults.split(',').map { it.trim() }.filter { it.isNotEmpty() }
        val first = want.filter { it in all }.ifEmpty { want }
        return (first + all.filterNot { it in first }).joinToString(",")
    }

    /** 连接 / 认证失败 → 错误类别（同 Mac SSHConnection.classify 的分法）。只看错误来源的结构化信号，不读 JSch 的报错文字：
     *  fingerprintChanged = 主机钥匙校验回调判了「变了」；hostKeyVerified = 钥匙校验回调走到过且没变（传输层已建好，之后失败只会出在认证）；
     *  cause = 底层网络异常类型。message 只当详情带进错误，不参与分类 */
    fun classifyConnect(message: String?, cause: Throwable?, fingerprintChanged: Boolean, hostKeyVerified: Boolean = false): SshError {
        if (fingerprintChanged) return SshError.HostFingerprintMismatch()
        val m = message ?: ""
        if (cause is UnknownHostException || cause is ConnectException || cause is NoRouteToHostException || cause is SocketTimeoutException || cause is SocketException) return SshError.HostUnreachable(m)
        if (hostKeyVerified) return SshError.AuthFailed()
        return SshError.HostUnreachable(m)
    }

    /** 命令非零退出 + stderr → 错误类别 */
    fun classifyExit(exit: Int, stderr: String): SshError {
        val s = stderr.lowercase()
        if ("sudo: " in s && ("incorrect password" in s || "not in the sudoers" in s || "a password is required" in s)) return SshError.PermissionDenied()
        return SshError.CommandFailed(exit)
    }
}

/** TOFU 的 HostKeyRepository：新主机先放行并记下（连接成功后才落盘），不一样就报 CHANGED（StrictHostKeyChecking=yes 时 jsch 直接断开） */
private class TofuRepo(private val store: KnownHosts, private val id: String) : HostKeyRepository {
    @Volatile var pending: String? = null
    @Volatile var changed = false
    /** 钥匙校验走到过且没变：传输层已建好，之后的失败只会出在认证 */
    @Volatile var verified = false

    override fun check(host: String?, key: ByteArray?): Int {
        val blob = key ?: return HostKeyRepository.NOT_INCLUDED
        val type = SshLogic.keyType(blob) ?: return HostKeyRepository.NOT_INCLUDED
        return when (SshLogic.check(store.get(id), type, blob)) {
            SshLogic.Check.OK -> { verified = true; HostKeyRepository.OK }
            SshLogic.Check.NEW -> { pending = SshLogic.record(type, blob); verified = true; HostKeyRepository.OK }
            SshLogic.Check.CHANGED -> { changed = true; HostKeyRepository.CHANGED }
        }
    }

    fun commit() { pending?.let { store.put(id, it) }; pending = null }
    override fun add(hostkey: HostKey?, ui: UserInfo?) {}
    override fun remove(host: String?, type: String?) {}
    override fun remove(host: String?, type: String?, key: ByteArray?) {}
    override fun getKnownHostsRepositoryID(): String = "familiar-tofu"
    override fun getHostKey(): Array<HostKey> = emptyArray()
    override fun getHostKey(host: String?, type: String?): Array<HostKey> = emptyArray()
}

/** 密码登录：password 和 keyboard-interactive 都回同一个密码；不弹任何确认 */
private class PasswordUser(private val pw: String) : UserInfo, UIKeyboardInteractive {
    override fun getPassphrase(): String? = null
    override fun getPassword(): String = pw
    override fun promptPassword(message: String?) = true
    override fun promptPassphrase(message: String?) = false
    override fun promptYesNo(message: String?) = false
    override fun showMessage(message: String?) {}
    override fun promptKeyboardInteractive(destination: String?, name: String?, instruction: String?, prompt: Array<out String>?, echo: BooleanArray?): Array<String> =
        Array(prompt?.size ?: 0) { pw }
}

class JschConnector(private val known: KnownHosts, private val connectTimeoutMs: Int = 15_000) : SshConnector {
    override suspend fun open(t: SshTarget): SshSession = withContext(Dispatchers.IO) {
        val id = SshLogic.hostId(t.host, t.port)
        val repo = TofuRepo(known, id)
        val jsch = JSch().apply { hostKeyRepository = repo }
        val s = jsch.getSession(t.user, t.host, t.port)
        s.setPassword(t.password)
        s.userInfo = PasswordUser(t.password)
        s.setConfig("StrictHostKeyChecking", "yes")
        s.setConfig("PreferredAuthentications", "password,keyboard-interactive")
        s.setConfig("server_host_key", SshLogic.preferHostKeyAlgs(JSch.getConfig("server_host_key") ?: "", known.get(id)))
        s.serverAliveInterval = 15_000
        try {
            s.connect(connectTimeoutMs)
        } catch (e: JSchException) {
            s.disconnect()
            throw SshLogic.classifyConnect(e.message, e.cause, repo.changed, repo.verified)
        }
        repo.commit()
        JschSession(s)
    }
}

private class JschSession(private val s: Session) : SshSession {
    override suspend fun exec(command: String, stdinLines: List<String>, onOut: (String) -> Unit, onErr: (String) -> Unit) {
        val bytes = if (stdinLines.isEmpty()) ByteArray(0) else stdinLines.joinToString("") { it + "\n" }.toByteArray(Charsets.UTF_8)
        run(command, bytes, onOut, onErr)
    }

    override suspend fun upload(data: ByteArray, remotePath: String) = run(OwnMachineInstaller.uploadCommand(remotePath), data, {}, {})

    /** 协程取消时中断读线程（jsch 的管道流 wait 可中断），finally 断开通道；远端进程随通道关闭收到 SIGHUP */
    private suspend fun run(command: String, stdin: ByteArray, onOut: (String) -> Unit, onErr: (String) -> Unit) = runInterruptible(Dispatchers.IO) {
        val ch = try { s.openChannel("exec") as ChannelExec } catch (e: JSchException) { throw SshError.HostUnreachable(e.message ?: "") }
        try {
            ch.setCommand(command)
            val out = ch.inputStream; val err = ch.extInputStream; val inp = ch.outputStream
            ch.connect(15_000)
            inp.write(stdin); inp.flush(); inp.close() // 关掉 = 发 EOF：脚本读完两行密钥就不再读 stdin
            val errBuf = StringBuilder()
            val tErr = thread(name = "ssh-stderr", isDaemon = true) {
                runCatching { lines(err) { l -> synchronized(errBuf) { if (errBuf.length < 8_000) errBuf.append(l).append('\n') }; onErr(l) } }
            }
            lines(out, onOut)
            tErr.join()
            while (!ch.isClosed) Thread.sleep(30)
            val rc = ch.exitStatus
            if (rc != 0) throw SshLogic.classifyExit(rc, synchronized(errBuf) { errBuf.toString() })
        } catch (e: JSchException) {
            throw SshError.HostUnreachable(e.message ?: "")
        } finally {
            ch.disconnect()
        }
    }

    /** 逐行读到流结束；被中断（取消）往外抛，其他读错当流结束 */
    private fun lines(i: InputStream, on: (String) -> Unit) {
        try { i.bufferedReader(Charsets.UTF_8).useLines { seq -> seq.forEach(on) } }
        catch (e: java.io.InterruptedIOException) { throw e }
        catch (_: java.io.IOException) {}
    }

    override fun close() = s.disconnect()
}
