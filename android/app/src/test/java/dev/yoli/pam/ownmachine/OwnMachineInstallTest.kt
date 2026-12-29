// 「装到我的服务器」纯逻辑：STEP 行解析、错误码 → 文案、6 步名字与预计用时（对 Mac InstallProgressView）、命令拼装（密码只走 stdin）、
// 编排流程（假 ssh / 假中继）、TOFU 指纹判定与 ssh 错误分类、host_id 校验、中继 /wait 解析、claim 登录帧、就绪页检查项、两套文案键名一致。
package dev.yoli.pam.ownmachine

import dev.yoli.pam.R
import dev.yoli.pam.ui.displayStep
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.net.ConnectException
import java.net.UnknownHostException

class OwnMachineInstallTest {
    // 32 字节 0..31 的 core_pub 与它的 host_id（python: base32(sha256(pub)[:10]).lower()）
    private val pub = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    private val hostId = "mmg42klgyqzwneis"
    private fun b64(s: String) = java.util.Base64.getEncoder().encodeToString(s.toByteArray())

    // ---- 解析 ----

    @Test fun parserMapsIdsToSixSteps() {
        val p = InstallProgressParser()
        assertEquals(listOf(InstallEvent.Step(1, StepState.Running)), p.feed("STEP:start:preflight"))
        assertEquals(listOf(InstallEvent.Step(1, StepState.Done)), p.feed("STEP:done:preflight\r"))
        assertEquals(listOf(InstallEvent.Step(2, StepState.Running)), p.feed("STEP:start:download"))
        assertEquals(listOf(InstallEvent.Step(3, StepState.Running)), p.feed("STEP:start:install"))
        assertEquals(emptyList<InstallEvent>(), p.feed("STEP:done:install")) // 合并步骤：等 detect done
        assertEquals(listOf(InstallEvent.Step(3, StepState.Done)), p.feed("STEP:done:detect"))
        assertEquals(listOf(InstallEvent.Step(4, StepState.Running)), p.feed("STEP:start:register"))
        assertEquals(emptyList<InstallEvent>(), p.feed("STEP:done:register"))
        assertEquals(listOf(InstallEvent.Step(4, StepState.Done)), p.feed("  STEP:done:start  "))
    }

    @Test fun manualCommandCarriesClaim() {
        val claim = OwnMachineInstaller.makeClaim()
        assertEquals("PAM_CLAIM='$claim' bash -c \"\$(curl -fsSL https://x.test/install)\" -- --join J-0123abcd",
            OwnMachineInstaller.manualCommand("https://x.test/install", "J-0123abcd", claim))
        for ((code, c) in listOf("J-0123abcd" to "", "J-0123abcd" to "a'b; rm -rf ~ #xxxxxxxx", "J-zz" to claim))
            assertTrue(runCatching { OwnMachineInstaller.manualCommand("https://x.test/install", code, c) }.isFailure)
    }

    @Test fun parserFailKeepsReasonWithColons() {
        val p = InstallProgressParser()
        assertEquals(listOf(InstallEvent.Step(2, StepState.Error("下载失败：https://x 不通"))), p.feed("STEP:fail:download:下载失败：https://x 不通"))
        assertEquals(listOf(InstallEvent.Step(3, StepState.Error("a:b:c"))), p.feed("STEP:fail:install:a:b:c"))
        assertEquals(listOf(InstallEvent.Step(4, StepState.Error(""))), p.feed("STEP:fail:start"))
        assertEquals("a:b", InstallProgressParser.stepFailure("STEP:fail:install:a:b"))
        assertNull(InstallProgressParser.stepFailure("STEP:fail:install:  "))
        assertNull(InstallProgressParser.stepFailure("STEP:done:install"))
    }

    @Test fun parserUnknownLinesAreLogs() {
        val p = InstallProgressParser()
        assertTrue(p.feed("STEP:start:whatever").single() is InstallEvent.Log)
        assertTrue(p.feed("STEP:bogus:preflight").single() is InstallEvent.Log)
        assertTrue(p.feed("STEP:").single() is InstallEvent.Log)
        assertEquals(InstallEvent.Log("==> [preflight] 预检"), p.feed("==> [preflight] 预检").single())
    }

    @Test fun parserDetectNeedsBase64JsonObject() {
        val p = InstallProgressParser()
        val json = """{"engines":[{"kind":"ollama","base_url":"http://127.0.0.1:11434/v1","models":["qwen3"]}]}"""
        assertEquals(InstallEvent.Detect(json), p.feed("DETECT_RESULT:" + b64(json)).single())
        assertTrue(p.feed("DETECT_RESULT:!!!notbase64").single() is InstallEvent.Log)
        assertTrue(p.feed("DETECT_RESULT:" + b64("[1,2]")).single() is InstallEvent.Log)
        assertTrue(p.feed("DETECT_RESULT:" + b64("not json")).single() is InstallEvent.Log)
    }

    // ---- 步骤名字 / 预计用时 / 错误码 / 假进度 ----

    private fun strings(dir: String): Map<String, String> {
        val f = File("src/$dir/res/values/strings_own_machine_ssh.xml").takeIf { it.isFile } ?: File("app/src/$dir/res/values/strings_own_machine_ssh.xml")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return re.findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
    }

    @Test fun stepLabelsAndEstimatesMatchMac() {
        assertEquals(6, InstallSteps.LABELS.size)
        assertEquals(6, InstallSteps.ESTIMATES.size)
        val cn = strings("main")
        assertEquals(listOf("连接服务器", "检查系统", "下载 Familiar", "安装并启动", "连上 Familiar 通道", "检测模型引擎"), (0..5).map { cn["oms_step_$it"] })
        assertEquals(listOf("约 5 秒", "约 10 秒", "约 10 秒", "1–3 分钟", "约 5 秒", "约 10 秒"), (0..5).map { cn["oms_est_$it"] })
        assertEquals("服务器身份已变更。请核对后再继续。", cn["oms_err_fingerprint"])
    }

    @Test fun installCopyExcludesTechnicalDetails() {
        for (lang in listOf("main", "global")) {
            val copy = strings(lang)
            for (key in listOf("oms_msg_core_down", "oms_msg_cmd", "oms_msg_script", "oms_msg_join_fail",
                    "oms_msg_wait_fail", "oms_msg_failed", "oms_claim_unauthorized", "oms_err_fingerprint")) {
                val text = copy.getValue(key)
                assertTrue(key, text.isNotBlank())
                for (fragment in listOf("%", "~/", "127.0.0.1", "HTTP", "退出码", "exit code", "冒充", "impostor"))
                    assertFalse(key, text.contains(fragment))
            }
        }
    }

    @Test fun errorCodesMapToShortText() {
        assertEquals(R.string.oms_err_unreachable, InstallSteps.errorTextRes("hostUnreachable"))
        assertEquals(R.string.oms_err_auth, InstallSteps.errorTextRes("authFailed"))
        assertEquals(R.string.oms_err_fingerprint, InstallSteps.errorTextRes("hostFingerprintMismatch"))
        assertEquals(R.string.oms_err_sudo, InstallSteps.errorTextRes("permissionDenied"))
        assertEquals(R.string.oms_err_pairing, InstallSteps.errorTextRes("pairingExpired"))
        assertEquals(R.string.oms_err_claim, InstallSteps.errorTextRes("claimFailed"))
        assertNull(InstallSteps.errorTextRes("commandFailed")) // 安装器已生成本地化说明
        assertNull(InstallSteps.errorTextRes(null))
    }

    @Test fun exceptionsMapToCodes() {
        assertEquals("hostUnreachable", OwnMachineInstaller.code(SshError.HostUnreachable()))
        assertEquals("authFailed", OwnMachineInstaller.code(SshError.AuthFailed()))
        assertEquals("hostFingerprintMismatch", OwnMachineInstaller.code(SshError.HostFingerprintMismatch()))
        assertEquals("hostFingerprintMismatch", OwnMachineInstaller.code(InstallFailure.HostIdMismatch()))
        assertEquals("permissionDenied", OwnMachineInstaller.code(SshError.PermissionDenied()))
        assertEquals("commandFailed", OwnMachineInstaller.code(InstallFailure.ScriptFailed(1, "x")))
        assertEquals("relayFailed", OwnMachineInstaller.code(InstallFailure.Timeout()))
        assertEquals("relayFailed", OwnMachineInstaller.code(InstallFailure.Relay("x")))
        assertEquals(null, InstallSteps.errorTextRes("relayFailed")) // 安装器区分具体失败原因
        assertEquals("claimFailed", OwnMachineInstaller.code(InstallFailure.Claim("x")))
        assertEquals("badInput", OwnMachineInstaller.code(InstallFailure.BadInput("x")))
        assertEquals("commandFailed", OwnMachineInstaller.code(IllegalStateException()))
        // 编排层明确生成的本地化文案可以带具体数值
        assertEquals("磁盘不足 5120 MB", OwnMachineInstaller.message(InstallFailure.Script("磁盘不足 5120 MB")))
    }

    @Test fun fakeProgressShape() {
        assertEquals(0.0, InstallSteps.fakeProgress(0.0, false), 1e-9)
        assertEquals(0.3, InstallSteps.fakeProgress(0.6, false), 1e-9)
        assertTrue(InstallSteps.fakeProgress(30.0, false) in 0.85..0.9)
        assertTrue(InstallSteps.fakeProgress(1e6, false) <= 0.9)
        assertTrue(InstallSteps.fakeProgress(5.0, false) < InstallSteps.fakeProgress(10.0, false))
        assertEquals(1.0, InstallSteps.fakeProgress(1.0, true), 0.0)
    }

    @Test fun displayStepAdvancesAfterDone() {
        assertEquals(0, displayStep(null))
        assertEquals(0, displayStep(InstallProgress(0)))
        assertEquals(1, displayStep(InstallProgress(0, "done")))
        assertEquals(4, displayStep(InstallProgress(4, "error")))
        assertEquals(5, displayStep(InstallProgress(5, "done")))
    }

    // ---- 命令拼装 ----

    @Test fun installCommandHasNoSecrets() {
        assertEquals("bash /tmp/pam_install.sh --join J-0123abcd --secrets-stdin --background", OwnMachineInstaller.installCommand("J-0123abcd"))
        for (bad in listOf("J-0123abc", "J-0123abcde", "J-0123ABCD", "J-0123abc;", "x")) {
            assertFalse(bad, OwnMachineInstaller.validCode(bad))
            try { OwnMachineInstaller.installCommand(bad); fail(bad) } catch (_: IllegalArgumentException) {}
        }
        assertEquals(listOf("", "C"), OwnMachineInstaller.secretLines("root", "pw", "C"))
        assertEquals(listOf("pw", "C"), OwnMachineInstaller.secretLines("ubuntu", "pw", "C"))
        assertEquals("umask 077 && cat > '/tmp/pam_install.sh'", OwnMachineInstaller.uploadCommand("/tmp/pam_install.sh"))
        assertEquals("'it'\\''s'", OwnMachineInstaller.shellQuote("it's"))
        assertFalse(OwnMachineInstaller.CORE_HEALTH_COMMAND.contains("pw"))
    }

    @Test fun coreHealthPortFromConfig() {
        // T-329：兜底健康检查不写死 18820——从 ~/.pam-own/config.toml 的 [gateway] port 读，读不到才用 18820，端口经 stderr 报回来
        assertFalse(OwnMachineInstaller.CORE_HEALTH_COMMAND.contains("127.0.0.1:18820"))
        assertEquals(18833, OwnMachineInstaller.probedPort(listOf("x", "port=18833")))
        assertNull(OwnMachineInstaller.probedPort(listOf("curl: (7)")))
        val home = kotlin.io.path.createTempDirectory("pam-own-home").toFile()
        fun run(): String {
            val p = ProcessBuilder("bash", "-c", OwnMachineInstaller.CORE_HEALTH_COMMAND.replace("curl ", "true ")).apply { environment()["HOME"] = home.path }.start()
            return p.errorStream.bufferedReader().readText().also { p.waitFor() }
        }
        assertEquals("port=18820", run().trim())
        File(home, ".pam-own").mkdirs()
        File(home, ".pam-own/config.toml").writeText("[auth]\nport = 1\n[gateway]\nhosts = [\"127.0.0.1\"]\nport = 18833\n")
        assertEquals("port=18833", run().trim())
        home.deleteRecursively()
    }

    @Test fun formValidation() {
        assertNull(OwnMachineInstaller.validate("1.2.3.4", 22, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("", 22, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("-oProxyCommand=x", 22, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("a b", 22, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("h", 0, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("h", 70000, "root", "pw"))
        assertNotNull(OwnMachineInstaller.validate("h", 22, "", "pw"))
        assertNotNull(OwnMachineInstaller.validate("h", 22, "-l", "pw"))
        assertNotNull(OwnMachineInstaller.validate("h", 22, "root", ""))
        assertNotNull(OwnMachineInstaller.validate("h", 22, "root", "a\nb"))
    }

    @Test fun claimIs43CharBase64Url() {
        val c = OwnMachineInstaller.makeClaim()
        assertEquals(43, c.length)
        assertTrue(Regex("^[A-Za-z0-9_-]{43}$").matches(c))
    }

    @Test fun hostIdFromCorePub() {
        assertEquals(hostId, OwnMachineInstaller.hostIdOf(pub))
        assertTrue(OwnMachineInstaller.verifyHostId(hostId, pub))
        assertFalse(OwnMachineInstaller.verifyHostId("aaaaaaaaaaaaaaaa", pub))
        assertNull(OwnMachineInstaller.hostIdOf("short"))
        assertEquals("mzxw6", OwnMachineInstaller.base32("foo".toByteArray()))
    }

    @Test fun probeParsing() {
        assertEquals(listOf("a", "b"), OwnMachineInstaller.parseProbe(listOf("""{"data":[{"id":"a"},{"id":"b"}]}""", "200")))
        assertEquals(emptyList<String>(), OwnMachineInstaller.parseProbe(listOf("""{"ok":true}""", "200", "")))
        assertNull(OwnMachineInstaller.parseProbe(listOf("", "000")))
        assertNull(OwnMachineInstaller.parseProbe(emptyList()))
    }

    // ---- 编排（假 ssh / 假中继） ----

    /** 假服务器：安装命令只回 BG:started（后台跑），--poll 每次给 chunk 行新输出 + 状态；drops / dropAtPoll 模拟 ssh 断开 */
    private class FakeServer(val script: List<String>, val exit: Int = 0, val healthy: Boolean = true, val chunk: Int = 100) {
        val commands = mutableListOf<String>()
        val stdins = mutableListOf<List<String>>()
        var uploaded: ByteArray? = null
        /** 接下来这么多次 exec 当连接断了 */
        var drops = 0
        /** 第几次 poll 时断开（之后再断两次才连回来） */
        var dropAtPoll = -1
        var bg = "BG:started:nohup"
        /** 输出给完后报 BG:dead（进程没了也没写退出码） */
        var dead = false
        var launches = 0
        var polls = 0
    }

    private class FakeSession(val srv: FakeServer) : SshSession {
        constructor(script: List<String>, exit: Int = 0, healthy: Boolean = true) : this(FakeServer(script, exit, healthy))
        val commands get() = srv.commands
        val stdins get() = srv.stdins
        var closed = false
        override suspend fun exec(command: String, stdinLines: List<String>, onOut: (String) -> Unit, onErr: (String) -> Unit) {
            if (srv.drops > 0) { srv.drops--; throw SshError.HostUnreachable("drop") }
            commands += command; stdins += stdinLines
            when {
                command.startsWith("bash /tmp/pam_install.sh") -> { srv.launches++; onOut(srv.bg) }
                command.contains("--poll") -> {
                    if (++srv.polls == srv.dropAtPoll) { srv.drops = 2; throw SshError.HostUnreachable("drop") }
                    val seen = Regex("--poll (\\d+)").find(command)!!.groupValues[1].toInt()
                    val chunk = srv.script.drop(seen).take(srv.chunk)
                    chunk.forEach(onOut)
                    val end = seen + chunk.size >= srv.script.size
                    onOut(if (!end) "BG:running" else if (srv.dead) "BG:dead" else "BG:exit:${srv.exit}")
                }
                command.startsWith("curl") -> if (srv.healthy) { onOut("{}"); onOut("200") } else onOut("000")
            }
        }
        override suspend fun upload(data: ByteArray, remotePath: String) { commands += "upload $remotePath"; stdins += emptyList<String>(); srv.uploaded = data } // 和 commands 下标对齐
        override fun close() { closed = true }
    }

    private class FakeRelay(val waits: MutableList<RelayWait>) : RelayApi {
        override val baseUrl = "https://relay.example"
        var joined = 0
        override suspend fun join(): String { joined++; return "J-0123abcd" }
        override suspend fun wait(code: String): RelayWait = if (waits.size > 1) waits.removeAt(0) else waits.first()
    }

    private val detectJson = """{"engines":[]}"""
    private val okScript get() = listOf(
        "STEP:start:preflight", "STEP:done:preflight", "STEP:start:download", "STEP:done:download",
        "STEP:start:install", "STEP:done:install", "STEP:start:detect", "DETECT_RESULT:" + b64(detectJson), "STEP:done:detect",
        "STEP:start:register", "STEP:done:register", "STEP:start:start", "STEP:done:start",
    )

    @Test fun happyPathPushesStepsAndAdopts() = runBlocking {
        val s = FakeSession(okScript)
        val relay = FakeRelay(mutableListOf(RelayWait.Pending, RelayWait.Ready(hostId, pub)))
        val progress = mutableListOf<InstallProgress>()
        var adopted: Pairing? = null
        val inst = OwnMachineInstaller({ s }, relay, { "#!/bin/bash\n".toByteArray() }, { adopted = it }, { synchronized(progress) { progress += it } },
            claimGen = { "C".repeat(43) }, retryDelayMs = 1, healthPollMs = 1, pollMs = 1, inFlight = InFlightStore())
        val p = inst.run(" 1.2.3.4 ", 22, "ubuntu", "s3cret pw")
        assertEquals(Pairing(hostId, pub, "https://relay.example", "C".repeat(43)), p)
        assertEquals(p, adopted)
        assertEquals("https://relay.example/h/$hostId", p.entryUrl)
        // 密码 / claim 不进任何命令行，只在安装命令的 stdin 里
        assertTrue(s.commands.none { it.contains("s3cret") || it.contains("CCCC") })
        assertEquals(listOf("s3cret pw", "C".repeat(43)), s.stdins[s.commands.indexOf("bash /tmp/pam_install.sh --join J-0123abcd --secrets-stdin --background")])
        // 只有交给后台那一下带密钥，看进度不带
        assertTrue(s.commands.withIndex().filter { it.value.contains("--poll") }.all { s.stdins[it.index].isEmpty() })
        assertTrue("upload /tmp/pam_install.sh" in s.commands)
        assertTrue(s.closed)
        // 每步都 done 过，最后一条是第 5 步 done 且带检测结果；步号只往前走
        val doneSteps = progress.filter { it.state == "done" }.map { it.step }
        assertEquals(listOf(0, 1, 2, 3, 4, 5), doneSteps)
        assertEquals(InstallProgress(5, "done", detect = detectJson), progress.last())
        assertEquals(progress.map { it.step }, progress.map { it.step }.sorted())
        assertTrue(progress.none { it.state == "error" })
    }

    @Test fun scriptFailureKeepsScriptReason() = runBlocking {
        val s = FakeSession(listOf("STEP:start:preflight", "STEP:done:preflight", "STEP:start:download", "STEP:fail:download:下载 Core 安装包失败（退出码 22），点重试会接着下"), exit = 1)
        val progress = mutableListOf<InstallProgress>()
        val inst = OwnMachineInstaller({ s }, FakeRelay(mutableListOf(RelayWait.Pending)), { ByteArray(2) }, { fail("不该 adopt") }, { synchronized(progress) { progress += it } })
        try { inst.run("h", 22, "root", "pw"); fail() } catch (e: InstallFailure.ScriptFailed) {
            assertEquals(1, e.exit); assertEquals("下载 Core 安装包失败（退出码 22），点重试会接着下", e.detail)
        }
        assertEquals(2, progress.last().step)
        assertEquals("error", progress.last().state)
        assertEquals("commandFailed", progress.last().code)
        assertFalse(progress.last().error.orEmpty().contains("退出码 22"))
        assertEquals("", s.stdins[s.commands.indexOfFirst { it.startsWith("bash ") }].first()) // root：sudo 行留空
    }

    @Test fun connectErrorsStopAtStepZero() = runBlocking {
        for ((err, code) in listOf(SshError.AuthFailed() to "authFailed", SshError.HostFingerprintMismatch() to "hostFingerprintMismatch", SshError.HostUnreachable() to "hostUnreachable")) {
            val progress = mutableListOf<InstallProgress>()
            val relay = FakeRelay(mutableListOf(RelayWait.Pending))
            val inst = OwnMachineInstaller({ throw err }, relay, { ByteArray(0) }, {}, { progress += it })
            try { inst.run("h", 22, "root", "pw"); fail() } catch (e: SshError) { assertEquals(code, OwnMachineInstaller.code(e)) }
            assertEquals(InstallProgress(0, "error", progress.last().error, code), progress.last())
            assertEquals(0, relay.joined) // 没连上就不去申请接入码
        }
    }

    @Test fun relayMismatchAndExpiry() = runBlocking {
        val bad = OwnMachineInstaller({ FakeSession(okScript) }, FakeRelay(mutableListOf(RelayWait.Ready("aaaaaaaaaaaaaaaa", pub))), { ByteArray(2) }, { fail() }, {})
        try { bad.run("h", 22, "root", "pw"); fail() } catch (_: InstallFailure.HostIdMismatch) {}
        val progress = mutableListOf<InstallProgress>()
        val exp = OwnMachineInstaller({ FakeSession(okScript) }, FakeRelay(mutableListOf(RelayWait.Expired)), { ByteArray(2) }, { fail() }, { progress += it })
        try { exp.run("h", 22, "root", "pw"); fail() } catch (_: InstallFailure.Relay) {}
        assertEquals("relayFailed", progress.last().code)
        assertEquals(4, progress.last().step)
    }

    // ---- 后台安装：轮询、断线重连、重试接上 ----

    @Test fun pollOutputParsing() {
        assertEquals(BgPoll(listOf("a", "b"), BgStatus.Running), OwnMachineInstaller.parsePoll(listOf("a", "b", "BG:running")))
        assertEquals(BgPoll(listOf("STEP:done:start"), BgStatus.Exit(0)), OwnMachineInstaller.parsePoll(listOf("STEP:done:start", "BG:exit:0")))
        assertEquals(BgPoll(emptyList(), BgStatus.Exit(3)), OwnMachineInstaller.parsePoll(listOf("BG:exit:3")))
        assertEquals(BgPoll(emptyList(), BgStatus.Dead), OwnMachineInstaller.parsePoll(listOf("BG:dead")))
        assertEquals(BgPoll(emptyList(), BgStatus.None), OwnMachineInstaller.parsePoll(listOf("BG:none")))
        // 没有状态行（输出被截断）：这次的行不算，下次从同一处重取
        assertEquals(BgPoll(emptyList(), BgStatus.Running), OwnMachineInstaller.parsePoll(listOf("a", "b")))
        assertEquals(BgPoll(emptyList(), BgStatus.Running), OwnMachineInstaller.parsePoll(emptyList()))
        // --poll2：下次起点由脚本给，客户端不自己数行（日志里有单独 \r 时两边数法不同会跳行）
        assertEquals(BgPoll(listOf("a"), BgStatus.Running, 7), OwnMachineInstaller.parsePoll(listOf("a", "BG:running:7")))
        assertEquals(BgPoll(emptyList(), BgStatus.Exit(3), 12), OwnMachineInstaller.parsePoll(listOf("BG:exit:3:12")))
    }

    @Test fun pollCommandWithoutBackgroundRunSaysNone() {
        val home = kotlin.io.path.createTempDirectory("pam-own-home").toFile()
        val p = ProcessBuilder("bash", "-c", OwnMachineInstaller.pollCommand(0)).apply { environment()["HOME"] = home.path }.start()
        assertEquals("BG:none", p.inputStream.bufferedReader().readText().trim())
        p.waitFor()
        home.deleteRecursively()
        try { OwnMachineInstaller.pollCommand(-1); fail() } catch (_: IllegalArgumentException) {}
    }

    @Test fun droppedConnectionReconnectsAndKeepsPolling() = runBlocking {
        val srv = FakeServer(okScript, chunk = 4).apply { dropAtPoll = 2 }
        val opened = mutableListOf<FakeSession>()
        val progress = mutableListOf<InstallProgress>()
        val inst = OwnMachineInstaller({ FakeSession(srv).also { opened += it } }, FakeRelay(mutableListOf(RelayWait.Ready(hostId, pub))), { ByteArray(2) }, {},
            { synchronized(progress) { progress += it } }, claimGen = { "C".repeat(43) }, retryDelayMs = 1, healthPollMs = 1, pollMs = 1, inFlight = InFlightStore())
        inst.run("h", 22, "root", "pw")
        assertEquals(1, srv.launches) // 安装只交出去一次，断线期间服务器照装
        assertEquals(4, opened.size) // 第一次 + 断开后重开三次（前两次又断）
        assertTrue(opened.all { it.closed })
        // 断开时推一次 reconnecting，连回来再推一次不带它的；步骤没重复、只往前走
        assertEquals(1, progress.count { it.reconnecting })
        val i = progress.indexOfFirst { it.reconnecting }
        assertFalse(progress[i + 1].reconnecting)
        assertEquals(listOf(0, 1, 2, 3, 4, 5), progress.filter { it.state == "done" }.map { it.step })
        assertEquals(progress.map { it.step }, progress.map { it.step }.sorted())
    }

    @Test fun retryAfterLostConnectionReattachesSameRun() = runBlocking {
        val store = InFlightStore()
        val srv = FakeServer(okScript).apply { dropAtPoll = 1 }
        val relay = FakeRelay(mutableListOf(RelayWait.Ready(hostId, pub)))
        val progress = mutableListOf<InstallProgress>()
        val first = OwnMachineInstaller({ FakeSession(srv) }, relay, { ByteArray(2) }, {}, { progress += it },
            claimGen = { "C".repeat(43) }, pollMs = 1, reconnectDeadlineMs = 0, inFlight = store)
        try { first.run("h", 22, "ubuntu", "pw"); fail() } catch (_: SshError.HostUnreachable) {}
        assertEquals("hostUnreachable", progress.last().code)
        assertNotNull(store.reuse("h", 22, "ubuntu", System.currentTimeMillis()))
        // 连回来点重试：沿用同一个接入码和 claim，脚本认出同一次安装（BG:attached），不重新申请接入码
        srv.drops = 0; srv.dropAtPoll = -1; srv.bg = "BG:attached"
        val second = OwnMachineInstaller({ FakeSession(srv) }, relay, { ByteArray(2) }, {}, {},
            claimGen = { "D".repeat(43) }, retryDelayMs = 1, healthPollMs = 1, pollMs = 1, inFlight = store)
        val p = second.run("h", 22, "ubuntu", "pw2")
        assertEquals("C".repeat(43), p.claim)
        assertEquals(1, relay.joined)
        assertEquals(2, srv.launches)
        assertEquals(listOf("pw2", "C".repeat(43)), srv.stdins[srv.commands.lastIndexOf("bash /tmp/pam_install.sh --join J-0123abcd --secrets-stdin --background")])
        assertNull(store.reuse("h", 22, "ubuntu", System.currentTimeMillis())) // 装好了就清掉
    }

    @Test fun inFlightOnlyForSameServerWithinTtl() {
        val store = InFlightStore()
        store.set(InFlightStore.Entry("h", 22, "u", "J-0123abcd", "C".repeat(43), 1_000))
        assertNotNull(store.reuse("h", 22, "u", 1_000 + InFlightStore.TTL_MS - 1))
        assertNull(store.reuse("h", 22, "u", 1_000 + InFlightStore.TTL_MS))
        assertNull(store.reuse("h2", 22, "u", 1_000))
        assertNull(store.reuse("h", 2222, "u", 1_000))
        assertNull(store.reuse("h", 22, "root", 1_000))
        assertFalse(store.reuse("h", 22, "u", 1_000).toString().contains("CCCC"))
    }

    @Test fun deadBackgroundRunFailsAndForgetsCode() = runBlocking {
        val store = InFlightStore()
        val srv = FakeServer(okScript.take(5)).apply { dead = true }
        val progress = mutableListOf<InstallProgress>()
        val inst = OwnMachineInstaller({ FakeSession(srv) }, FakeRelay(mutableListOf(RelayWait.Pending)), { ByteArray(2) }, { fail() }, { progress += it },
            pollMs = 1, inFlight = store)
        try { inst.run("h", 22, "root", "pw"); fail() } catch (_: InstallFailure.Script) {}
        assertEquals("commandFailed", progress.last().code)
        assertFalse(progress.last().error.orEmpty().contains("退出码 22"))
        assertEquals(3, progress.last().step)
        assertNull(store.reuse("h", 22, "root", System.currentTimeMillis()))
    }

    @Test fun backgroundLaunchRefusedFails() = runBlocking {
        val srv = FakeServer(okScript).apply { bg = "something else" }
        val inst = OwnMachineInstaller({ FakeSession(srv) }, FakeRelay(mutableListOf(RelayWait.Pending)), { ByteArray(2) }, { fail() }, {},
            pollMs = 1, inFlight = InFlightStore())
        try { inst.run("h", 22, "root", "pw"); fail() } catch (_: InstallFailure.Script) {}
        assertEquals(0, srv.polls)
    }

    @Test fun coreNotHealthyFailsAtStepFour() = runBlocking {
        val noStart = okScript.dropLast(1) // 没有 STEP:done:start：要从外面探 health
        val inst = OwnMachineInstaller({ FakeSession(noStart, healthy = false) }, FakeRelay(mutableListOf(RelayWait.Ready(hostId, pub))), { ByteArray(2) }, { fail() }, {},
            healthPollMs = 1)
        try { inst.run("h", 22, "root", "pw"); fail() } catch (e: InstallFailure.Script) {
            assertEquals(OwnMachineInstaller.CORE_PORT, e.port)
            assertFalse(e.text.contains(OwnMachineInstaller.CORE_PORT.toString()))
        }
    }

    @Test fun claimFailureReportedAtStepFive() = runBlocking {
        val progress = mutableListOf<InstallProgress>()
        val inst = OwnMachineInstaller({ FakeSession(okScript) }, FakeRelay(mutableListOf(RelayWait.Ready(hostId, pub))), { ByteArray(2) },
            { throw InstallFailure.Claim("x") }, { progress += it })
        try { inst.run("h", 22, "root", "pw"); fail() } catch (_: InstallFailure.Claim) {}
        assertEquals(InstallProgress(5, "error", "x", "claimFailed"), progress.last())
    }

    // ---- ssh：TOFU 与错误分类 ----

    private fun blob(type: String, body: ByteArray = byteArrayOf(1, 2, 3)): ByteArray {
        val t = type.toByteArray()
        return byteArrayOf(0, 0, 0, t.size.toByte()) + t + body
    }

    @Test fun tofuFingerprint() {
        val k = blob("ssh-ed25519")
        assertEquals("ssh-ed25519", SshLogic.keyType(k))
        assertNull(SshLogic.keyType(byteArrayOf(0, 0, 0, 9, 1)))
        assertEquals(SshLogic.Check.NEW, SshLogic.check(null, "ssh-ed25519", k))
        val rec = SshLogic.record("ssh-ed25519", k)
        assertEquals(SshLogic.Check.OK, SshLogic.check(rec, "ssh-ed25519", k))
        assertEquals(SshLogic.Check.CHANGED, SshLogic.check(rec, "ssh-ed25519", blob("ssh-ed25519", byteArrayOf(9))))
        assertEquals(SshLogic.Check.CHANGED, SshLogic.check(rec, "ecdsa-sha2-nistp256", blob("ecdsa-sha2-nistp256"))) // 换了类型也算变了
        assertEquals("1.2.3.4:2222", SshLogic.hostId("1.2.3.4", 2222))
    }

    @Test fun reinstalledServerTrustedAfterUserConfirms() {
        // T-328：指纹变了先停、说明风险；用户点「已核对，继续安装」后忘掉旧指纹，新指纹按新主机记下接着装
        val mem = mutableMapOf<String, String>()
        val store = object : KnownHosts {
            override fun get(id: String) = mem[id]
            override fun put(id: String, value: String) { mem[id] = value }
            override fun remove(id: String) { mem.remove(id) }
        }
        val id = SshLogic.hostId("1.2.3.4", 22)
        store.put(id, SshLogic.record("ssh-ed25519", blob("ssh-ed25519")))
        val fresh = blob("ssh-ed25519", byteArrayOf(7))
        assertEquals(SshLogic.Check.CHANGED, SshLogic.check(store.get(id), "ssh-ed25519", fresh))
        store.remove(id)
        assertEquals(SshLogic.Check.NEW, SshLogic.check(store.get(id), "ssh-ed25519", fresh))
        val cn = strings("main"); val en = strings("global")
        assertEquals("已核对，继续安装", cn["oms_fp_continue"])
        assertTrue(listOf("oms_err_fingerprint", "oms_fp_continue", "oms_fp_back").all { !en[it].isNullOrBlank() })
    }

    @Test fun interruptedInstallRemembersWhereButNotThePassword() {
        // T-324：App 中途被关掉，下次打开表单预填地址并提示接着装；密码不存
        val mem = mutableMapOf<String, String>()
        val kv = object : dev.yoli.pam.ui.PlainKv {
            override fun get(key: String) = mem[key]
            override fun put(key: String, value: String) { mem[key] = value }
        }
        assertNull(OwnMachineSetup.Pending.load(kv))
        OwnMachineSetup.Pending.save(kv, OwnMachineSetup.Pending("203.0.113.10", 2222, "ubuntu", 3))
        val p = OwnMachineSetup.Pending.load(kv)!!
        assertEquals(3, p.step)
        assertEquals("ubuntu@203.0.113.10:2222", OwnMachineSetup.serverText(p))
        assertEquals("root@h", OwnMachineSetup.serverText(OwnMachineSetup.Pending("h", 22, "root", 0)))
        assertTrue(mem.values.none { "pw" in it })
        OwnMachineSetup.Pending.clear(kv)
        assertNull(OwnMachineSetup.Pending.load(kv))
        val cn = strings("main"); val en = strings("global")
        assertTrue(listOf("oms_resume_fmt", "oms_resume_forget", "oms_notify_failed").all { !cn[it].isNullOrBlank() && !en[it].isNullOrBlank() })
    }

    @Test fun knownKeyTypeNegotiatedFirst() {
        val d = "ssh-ed25519,ecdsa-sha2-nistp256,rsa-sha2-512,rsa-sha2-256"
        assertEquals(d, SshLogic.preferHostKeyAlgs(d, null))
        assertEquals("ecdsa-sha2-nistp256,ssh-ed25519,rsa-sha2-512,rsa-sha2-256", SshLogic.preferHostKeyAlgs(d, "ecdsa-sha2-nistp256 AAAA"))
        assertEquals("rsa-sha2-512,rsa-sha2-256,ssh-ed25519,ecdsa-sha2-nistp256", SshLogic.preferHostKeyAlgs(d, "ssh-rsa AAAA"))
    }

    @Test fun sshErrorClassification() {
        // 只认结构化信号：异常类型 / 钥匙校验回调的标志；报错文字不参与分类
        assertTrue(SshLogic.classifyConnect("x", UnknownHostException("x"), false) is SshError.HostUnreachable)
        assertTrue(SshLogic.classifyConnect("x", ConnectException(), false) is SshError.HostUnreachable)
        assertTrue(SshLogic.classifyConnect("timeout: socket is not established", null, false) is SshError.HostUnreachable)
        assertTrue(SshLogic.classifyConnect("Auth fail", null, false, hostKeyVerified = true) is SshError.AuthFailed)
        assertTrue(SshLogic.classifyConnect("任意文字", null, false, hostKeyVerified = true) is SshError.AuthFailed)
        assertTrue(SshLogic.classifyConnect("Auth fail", null, false, hostKeyVerified = false) is SshError.HostUnreachable) // 没走到认证，文字像认证失败也不算
        assertTrue(SshLogic.classifyConnect("HostKey has been changed", null, true, hostKeyVerified = false) is SshError.HostFingerprintMismatch)
        assertTrue(SshLogic.classifyConnect("anything", null, true) is SshError.HostFingerprintMismatch)
        assertTrue(SshLogic.classifyConnect("reset", java.net.SocketException("reset"), false, hostKeyVerified = true) is SshError.HostUnreachable) // 认证中途网络断了不是密码错
        assertTrue(SshLogic.classifyExit(1, "sudo: 3 incorrect password attempts") is SshError.PermissionDenied)
        assertTrue(SshLogic.classifyExit(1, "ubuntu is not in the sudoers file") is SshError.CommandFailed)
        assertEquals(7, (SshLogic.classifyExit(7, "x") as SshError.CommandFailed).exit)
        assertFalse(SshTarget("h", 22, "u", "s3cret").toString().contains("s3cret"))
    }

    // ---- 中继 / claim 登录 ----

    @Test fun relayWaitParsing() {
        assertEquals(RelayWait.Ready(hostId, pub), HttpRelayApi.parseWait(200, """{"status":"ready","host_id":"$hostId","core_pub":"$pub"}"""))
        assertEquals(RelayWait.Pending, HttpRelayApi.parseWait(200, """{"status":"pending"}"""))
        assertEquals(RelayWait.Expired, HttpRelayApi.parseWait(410, ""))
        assertEquals(RelayWait.NotFound, HttpRelayApi.parseWait(404, """{"status":"not_found"}"""))
        assertEquals(RelayWait.NotFound, HttpRelayApi.parseWait(404, ""))
        assertEquals(RelayWait.Error("磁盘不足"), HttpRelayApi.parseWait(200, """{"status":"error","reason":"磁盘不足"}"""))
        try { HttpRelayApi.parseWait(200, """{"status":"ready","host_id":"BAD"}"""); fail() } catch (_: InstallFailure.Relay) {}
        try { HttpRelayApi.parseWait(500, "oops"); fail() } catch (_: InstallFailure.Relay) {}
    }

    @Test fun claimHelloAndReply() {
        val h = Json.parseToJsonElement(ClaimLogin.hello("CLAIM", "android-1", "Pixel")).jsonObject
        assertEquals("hello", h["type"]!!.jsonPrimitive.content)
        assertEquals("CLAIM", h["claim"]!!.jsonPrimitive.content)
        assertEquals("relay", h["route"]!!.jsonPrimitive.content)
        assertNull(h["access_token"])
        val ok = ClaimLogin.parseFrame("""{"type":"hello_ok","auth":{"access_token":"a","refresh_token":"r","host_id":"$hostId","core_pub":"$pub"}}""", hostId, pub)
        assertEquals("a", ok!!.getOrThrow()["access_token"]!!.jsonPrimitive.content)
        fun err(t: String) = (ClaimLogin.parseFrame(t, hostId, pub)!!.exceptionOrNull() as ClaimLogin.ClaimError).code
        assertEquals("host_mismatch", err("""{"type":"hello_ok","auth":{"access_token":"a","refresh_token":"r","core_pub":"other"}}"""))
        assertEquals("bad_reply", err("""{"type":"hello_ok","auth":{"access_token":"a"}}"""))
        assertEquals("unauthorized", err("""{"type":"error","error":{"code":"unauthorized"}}"""))
        assertEquals("bad_input", err("""{"type":"error","error":{"code":"bad_request"}}"""))
        assertNull(ClaimLogin.parseFrame("""{"type":"event"}""", hostId, pub))
        assertNull(ClaimLogin.parseFrame("garbage", hostId, pub))
    }

    // ---- 就绪页 ----

    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject

    @Test fun readyModelRow() {
        assertEquals(true to true, ReadyChecks.models(obj("""{"usable":true,"share":{"available":true}}""")))
        assertEquals(false to false, ReadyChecks.models(obj("""{"usable":false}""")))
        // 旧 Core 没给 usable：按来源行算
        assertEquals(false, ReadyChecks.models(obj("""{"sources":[{"kind":"platform","enabled":true,"providers":[]},{"kind":"share","enabled":true,"state":"revoked"},{"kind":"api","enabled":true,"unreadable":true}]}""")).first)
        assertEquals(true, ReadyChecks.models(obj("""{"sources":[{"kind":"api","enabled":true}]}""")).first)
    }

    @Test fun autosetupResult() {
        // 刚接上 / 本来就有：没有候选
        val ok = ReadyChecks.autosetup(obj("""{"status":"ok","adopted":{"id":"s1","name":"Ollama","model":"qwen3","base_url":"http://127.0.0.1:11434/v1"},"candidates":[],"reason":""}"""))!!
        assertTrue(ok.connected); assertEquals(emptyList<EngineChoice>(), ok.candidates)
        assertTrue(ReadyChecks.autosetup(obj("""{"status":"already","candidates":[],"reason":""}"""))!!.connected)
        // choose：候选按原顺序；默认模型没给取 models 第一个；name 没给用 kind；没有 base_url 的、停着的丢掉
        val ch = ReadyChecks.autosetup(obj("""{"status":"choose","reason":"局域网里找到 2 个引擎","candidates":[
            {"kind":"ollama","name":"Ollama","base_url":"http://192.168.1.9:11434/v1","where":"lan","host":"192.168.1.9","state":"running","models":["qwen3","bge-m3"],"model":"qwen3","registered":false,"source_id":null,"n_ctx":8192,"note":""},
            {"kind":"vllm","name":"","base_url":"http://192.168.1.7:8000/v1","host":"192.168.1.7","models":["Qwen/Qwen3-32B"],"model":null},
            {"kind":"lmstudio","name":"LM Studio","host":"192.168.1.5","models":[]},
            {"kind":"strata","name":"Strata","base_url":"http://127.0.0.1:18099/v1","where":"local","host":"127.0.0.1","state":"stopped","models":[],"model":null},
            "junk"]}"""))!!
        assertFalse(ch.connected)
        assertEquals("局域网里找到 2 个引擎", ch.reason)
        assertEquals(listOf(
            EngineChoice("Ollama", "192.168.1.9", "http://192.168.1.9:11434/v1", "qwen3"),
            EngineChoice("vllm", "192.168.1.7", "http://192.168.1.7:8000/v1", "Qwen/Qwen3-32B"),
        ), ch.candidates)
        assertEquals("Ollama · 192.168.1.9", ch.candidates[0].label)
        assertEquals("Ollama", EngineChoice("Ollama", "", "u", null).label)
        assertEquals("Ollama", EngineChoice("Ollama", "127.0.0.1", "http://127.0.0.1:11434/v1", null).label)
        // none / failed：原因原样；候选字段缺了也行
        val none = ReadyChecks.autosetup(obj("""{"status":"none","reason":" 本机和局域网里都没找到在跑的引擎 "}"""))!!
        assertEquals(AutoSetup("none", "本机和局域网里都没找到在跑的引擎", emptyList()), none)
        assertEquals("自检没过：工具调用失败", ReadyChecks.autosetup(obj("""{"status":"failed","candidates":null,"reason":"自检没过：工具调用失败"}"""))!!.reason)
        // 不认识的回包：当作没有这个能力
        assertNull(ReadyChecks.autosetup(obj("""{"status":"weird"}""")))
        assertNull(ReadyChecks.autosetup(obj("""{}""")))
    }

    @Test fun adoptResult() {
        assertNull(ReadyChecks.adoptError(obj("""{"saved":true,"id":"s1","name":"Ollama","model":"qwen3","checks":[],"usable":true}""")))
        assertEquals("工具调用没通过", ReadyChecks.adoptError(obj("""{"saved":false,"checks":[],"error":"工具调用没通过"}""")))
        assertEquals("", ReadyChecks.adoptError(obj("""{"saved":false}""")))
        assertEquals("", ReadyChecks.adoptError(obj("""{}""")))
    }

    @Test fun readyBrowserRow() {
        assertEquals(ReadyLine.Ok, ReadyChecks.browser(200, """{"status":"ok"}""", "U", "F"))
        assertEquals(ReadyLine.Failed("F"), ReadyChecks.browser(200, """{"status":"failed","reason":"没有桌面"}""", "U", "F"))
        assertEquals(ReadyLine.Failed("F"), ReadyChecks.browser(200, """{"status":"failed"}""", "U", "F"))
        assertEquals(ReadyLine.Unverified("U"), ReadyChecks.browser(200, "x", "U", "F"))
        assertEquals(ReadyLine.Unverified("U"), ReadyChecks.browser(200, """{"status":"unverified","reason":"HTTP 500 /tmp/log"}""", "U", "F"))
        assertEquals(ReadyLine.Unverified("U"), ReadyChecks.browser(401, "", "U", "F"))
    }

    // ---- 文案：cn / global 两套键名一致、占位符一致；整个目录里不重名（global 重复键会让 mergeGlobalDebugResources 失败） ----

    private fun keysIn(dir: String): List<String> {
        val root = File("src/$dir/res/values").takeIf { it.isDirectory } ?: File("app/src/$dir/res/values")
        val re = Regex("""<string name="([^"]+)"""")
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty().flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] }.toList() }
    }

    @Test fun stringsParity() {
        val cn = strings("main"); val en = strings("global")
        assertTrue(cn.size > 50)
        assertEquals(cn.keys, en.keys)
        val ph = { s: String -> Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList() }
        for (k in cn.keys) {
            assertTrue("空：$k", cn[k]!!.isNotBlank() && en[k]!!.isNotBlank())
            assertEquals("占位符不一致：$k", ph(cn[k]!!), ph(en[k]!!))
        }
        for (dir in listOf("main", "global")) {
            val all = keysIn(dir)
            assertEquals("$dir 有重复键：" + all.groupBy { it }.filter { it.value.size > 1 }.keys, all.size, all.toSet().size)
        }
    }
}
