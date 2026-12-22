// 语音输入自带识别模型（voice/AsrModel）：清单校验（含握手里的 urls）、多来源下载、Range 续传、sha256 校验、暂停、404 换地址、请求不带令牌、坏文件自愈、状态判断。
package dev.yoli.pam

import dev.yoli.pam.voice.AsrModel
import dev.yoli.pam.voice.AsrModel.Outcome
import dev.yoli.pam.voice.VoiceInput
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.security.MessageDigest

class AsrModelTest {
    private val enc = ByteArray(300_000) { (it * 7 % 251).toByte() }
    private val tok = "<blk> 0\n你 1\n好 2\n".toByteArray()
    private val small = ByteArray(1000) { it.toByte() }
    private lateinit var server: MockWebServer
    private lateinit var dir: File
    private val http = OkHttpClient()
    private val requests = mutableListOf<RecordedRequest>()
    /** 服务端给的内容（可改成错的测校验） */
    private var serve = mutableMapOf<String, ByteArray>()
    private var honorRange = true

    private fun sha(b: ByteArray) = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

    private fun manifestJson(kind: String = "transducer", files: List<Triple<String, String, ByteArray>> = listOf(
        Triple("encoder", "zh-encoder.onnx", enc), Triple("decoder", "zh-decoder.onnx", small),
        Triple("joiner", "zh-joiner.onnx", small.reversedArray()), Triple("tokens", "zh-tokens.txt", tok),
    )) = """{"id":"zh","version":"1","kind":"$kind","files":[""" +
        files.joinToString(",") { (r, n, b) -> """{"role":"$r","name":"$n","size":${b.size},"sha256":"${sha(b)}"}""" } + "]}"

    @Before fun setUp() {
        dir = Files.createTempDirectory("asr").toFile()
        serve = mutableMapOf("zh-encoder.onnx" to enc, "zh-decoder.onnx" to small, "zh-joiner.onnx" to small.reversedArray(), "zh-tokens.txt" to tok)
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                synchronized(requests) { requests += request }
                if (request.path!!.startsWith("/bad/")) return MockResponse().setResponseCode(404) // 镜像坏了
                val name = request.path!!.substringAfterLast('/')
                val body = serve[name] ?: return MockResponse().setResponseCode(404)
                val range = request.getHeader("Range")?.removePrefix("bytes=")?.removeSuffix("-")?.toIntOrNull()
                if (range != null && honorRange) {
                    return MockResponse().setResponseCode(206).setHeader("Content-Range", "bytes $range-${body.size - 1}/${body.size}")
                        .setBody(Buffer().write(body, range, body.size - range))
                }
                return MockResponse().setBody(Buffer().write(body))
            }
        }
        server.start()
    }

    @After fun tearDown() { server.shutdown(); dir.deleteRecursively() }

    private fun urls() = { n: String -> listOf(server.url("/v1/app/asr-models/$n").toString()) }

    @Test fun parseAcceptsTransducerAndCtc() {
        val m = AsrModel.parse(manifestJson())!!
        assertEquals("transducer", m.kind)
        assertEquals(enc.size.toLong() + small.size * 2 + tok.size, m.size)
        assertEquals("zh-encoder.onnx", m.file("encoder").name)
        val ctc = AsrModel.parse(manifestJson("ctc", listOf(Triple("model", "m.onnx", small), Triple("tokens", "t.txt", tok))))
        assertNotNull(ctc)
        // sha256 大写也认，统一成小写
        assertNotNull(AsrModel.parse(manifestJson().replace(sha(enc), sha(enc).uppercase())))
    }

    @Test fun parseRejectsBadManifests() {
        assertNull(AsrModel.parse("not json"))
        assertNull(AsrModel.parse(manifestJson("whisper")))
        assertNull(AsrModel.parse(manifestJson(files = listOf(Triple("encoder", "e.onnx", enc), Triple("tokens", "t.txt", tok))))) // 缺角色
        assertNull(AsrModel.parse(manifestJson().replace("zh-joiner.onnx", "../joiner.onnx"))) // 文件名带路径
        assertNull(AsrModel.parse(manifestJson().replace("zh-joiner.onnx", "manifest.json")))
        assertNull(AsrModel.parse(manifestJson().replace("zh-joiner.onnx", "zh-decoder.onnx"))) // 重名
        assertNull(AsrModel.parse(manifestJson().replace(sha(tok), "abc")))
        assertNull(AsrModel.parse(manifestJson().replace("\"size\":${tok.size}", "\"size\":0")))
    }

    @Test fun downloadVerifiesAndMarksReady() {
        val m = AsrModel.parse(manifestJson())!!
        var last = 0L
        assertNull(AsrModel.local(dir))
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m) { last = it })
        assertArrayEquals(enc, File(dir, "zh-encoder.onnx").readBytes())
        assertEquals(m, AsrModel.local(dir))
        assertEquals(m.size, AsrModel.have(dir, m))
        assertEquals(enc.size.toLong() + small.size * 2 + tok.size, last)
        assertTrue(requests.none { it.getHeader("Authorization") != null }) // 请求不带令牌
        assertFalse(dir.listFiles()!!.any { it.name.endsWith(".part") })
        // 再下一次：都在了，不再请求
        val n = requests.size
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertEquals(n, requests.size)
    }

    @Test fun resumesFromPartWithRange() {
        val m = AsrModel.parse(manifestJson())!!
        File(dir, "zh-encoder.onnx.part").writeBytes(enc.copyOf(120_000))
        assertEquals(120_000L + 0, AsrModel.have(dir, m))
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        val r = requests.first { it.path!!.endsWith("zh-encoder.onnx") }
        assertEquals("bytes=120000-", r.getHeader("Range"))
        assertArrayEquals(enc, File(dir, "zh-encoder.onnx").readBytes())
    }

    @Test fun serverIgnoringRangeRestartsFromZero() {
        honorRange = false
        val m = AsrModel.parse(manifestJson())!!
        File(dir, "zh-encoder.onnx.part").writeBytes(enc.copyOf(50_000))
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertArrayEquals(enc, File(dir, "zh-encoder.onnx").readBytes())
    }

    @Test fun hashMismatchDeletesPartAndNotReady() {
        serve["zh-tokens.txt"] = "<blk> 0\n你 1\n坏 2\n".toByteArray() // 同长度、内容不对
        val m = AsrModel.parse(manifestJson())!!
        assertEquals(Outcome.Hash, AsrModel.download(http, urls(), dir, m))
        assertFalse(File(dir, "zh-tokens.txt").exists())
        assertFalse(File(dir, "zh-tokens.txt.part").exists())
        assertNull(AsrModel.local(dir))
        // 修好之后重试：已下好的文件不再请求
        serve["zh-tokens.txt"] = tok
        val before = requests.size
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertEquals(before + 1, requests.size)
    }

    @Test fun longerThanManifestIsRejected() {
        serve["zh-decoder.onnx"] = small + byteArrayOf(1, 2, 3)
        val m = AsrModel.parse(manifestJson())!!
        assertEquals(Outcome.Hash, AsrModel.download(http, urls(), dir, m))
        assertNull(AsrModel.local(dir))
    }

    @Test fun missingOnServerIsGone() {
        serve.remove("zh-joiner.onnx")
        assertEquals(Outcome.Gone, AsrModel.download(http, urls(), dir, AsrModel.parse(manifestJson())!!))
        assertNull(AsrModel.local(dir))
    }

    @Test fun pauseKeepsPart() {
        val m = AsrModel.parse(manifestJson())!!
        var reads = 0
        assertEquals(Outcome.Paused, AsrModel.download(http, urls(), dir, m, paused = { ++reads > 2 }))
        val part = File(dir, "zh-encoder.onnx.part")
        assertTrue(part.isFile && part.length() in 1 until enc.size)
        assertNull(AsrModel.local(dir))
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertArrayEquals(enc, File(dir, "zh-encoder.onnx").readBytes())
    }

    @Test fun unreachableAddressFallsBackToNext() {
        val dead = MockWebServer().apply { start() }.let { val u = it.url("/").toString(); it.shutdown(); u }
        val m = AsrModel.parse(manifestJson())!!
        val out = AsrModel.download(http, { n -> listOf(dead + "v1/app/asr-models/$n", server.url("/v1/app/asr-models/$n").toString()) }, dir, m)
        assertEquals(Outcome.Done, out)
    }

    @Test fun allAddressesDownIsNetwork() {
        val dead = MockWebServer().apply { start() }.let { val u = it.url("/").toString(); it.shutdown(); u }
        val out = AsrModel.download(http, { n -> listOf(dead + n) }, dir, AsrModel.parse(manifestJson())!!)
        assertEquals(Outcome.Network, out)
    }

    // G-D23-06：下到一半 Core 换了模型（文件名带哈希，旧名 404），重取清单按新的下完
    @Test fun coreSwapsModelMidDownloadRefetchesManifest() {
        val old = AsrModel.parse(manifestJson())!!
        assertEquals(Outcome.Paused, AsrModel.download(http, urls(), dir, old, paused = { true }))
        val enc2 = enc.reversedArray()
        serve.remove("zh-encoder.onnx"); serve["zh-encoder2.onnx"] = enc2
        val fresh = AsrModel.parse(manifestJson(files = listOf(
            Triple("encoder", "zh-encoder2.onnx", enc2), Triple("decoder", "zh-decoder.onnx", small),
            Triple("joiner", "zh-joiner.onnx", small.reversedArray()), Triple("tokens", "zh-tokens.txt", tok))).replace("\"version\":\"1\"", "\"version\":\"2\""))!!
        var asked = 0
        val (out, used) = AsrModel.downloadFresh(http, urls(), dir, old, { asked++; fresh })
        assertEquals(Outcome.Done, out)
        assertEquals(1, asked)
        assertEquals(fresh, used)
        assertEquals(fresh, AsrModel.local(dir))
        assertArrayEquals(enc2, File(dir, "zh-encoder2.onnx").readBytes())
        assertFalse(File(dir, "zh-encoder.onnx").exists())
        assertFalse(File(dir, "zh-encoder.onnx.part").exists())
    }

    // 同名文件内容换了（校验不对）也重取；清单没变就照实报校验失败，不死循环
    @Test fun hashMismatchRefetchesOnceThenReports() {
        val m = AsrModel.parse(manifestJson())!!
        serve["zh-tokens.txt"] = "<blk> 0\n你 1\n坏 2\n".toByteArray() // 同长度、内容不对
        var asked = 0
        val (out, used) = AsrModel.downloadFresh(http, urls(), dir, m, { asked++; AsrModel.parse(manifestJson()) })
        assertEquals(Outcome.Hash, out)
        assertEquals(1, asked)
        assertEquals(m, used)
        // 取不到清单（断网）也照实报
        assertEquals(Outcome.Hash, AsrModel.downloadFresh(http, urls(), dir, m, { null }).first)
    }

    // ---- 握手清单里的 urls ----
    private fun withUrls(name: String, urls: List<String>) = urls.joinToString(",", "[", "]") { "\"$it\"" }

    @Test fun parseKeepsUrlsOutsideEqualityAndRawHasNone() {
        val json = manifestJson().replace(""""name":"zh-tokens.txt",""", """"name":"zh-tokens.txt","urls":["/v1/app/asr-models/zh-tokens.txt","https://mirror.example/zh-tokens.txt"],""")
        val m = AsrModel.parse(json)!!
        assertEquals(listOf("/v1/app/asr-models/zh-tokens.txt", "https://mirror.example/zh-tokens.txt"), m.urls["zh-tokens.txt"])
        assertEquals(AsrModel.parse(manifestJson())!!, m) // 有没有地址不影响是不是同一份清单
        assertFalse(m.raw.contains("urls")) // 落盘的 manifest.json 不带地址
        assertTrue(AsrModel.same(m, AsrModel.parse(m.raw)!!))
    }

    @Test fun resolveJoinsCorePathsAndKeepsAbsoluteUrls() {
        val u = listOf("/v1/app/asr-models/a.onnx", "https://mirror.example/a.onnx", "not-a-url")
        assertEquals(listOf("https://core1/v1/app/asr-models/a.onnx", "https://core2/v1/app/asr-models/a.onnx", "https://mirror.example/a.onnx"),
            AsrModel.resolve(u, listOf("https://core1/", "https://core2")))
        assertEquals(listOf("https://mirror.example/a.onnx"), AsrModel.resolve(u, emptyList())) // 没有 Core 入口：只剩镜像
    }

    // 第一个地址 404 时换第二个，并从 .part 已有的字节续传
    @Test fun firstAddressGoneSwitchesToSecondAndResumes() {
        val m = AsrModel.parse(manifestJson())!!
        File(dir, "zh-encoder.onnx.part").writeBytes(enc.copyOf(120_000))
        val two = { n: String -> listOf(server.url("/bad/$n").toString(), server.url("/good/$n").toString()) }
        assertEquals(Outcome.Done, AsrModel.download(http, two, dir, m))
        val enc404 = requests.first { it.path == "/bad/zh-encoder.onnx" }
        assertEquals("bytes=120000-", enc404.getHeader("Range"))
        val ok = requests.first { it.path == "/good/zh-encoder.onnx" }
        assertEquals("bytes=120000-", ok.getHeader("Range")) // 换地址后接着续，不从头
        assertArrayEquals(enc, File(dir, "zh-encoder.onnx").readBytes())
        assertEquals(m, AsrModel.local(dir))
    }

    @Test fun everyAddressGoneIsGone() {
        val m = AsrModel.parse(manifestJson())!!
        val bad = { n: String -> listOf(server.url("/bad/$n").toString(), server.url("/bad/x/$n").toString()) }
        assertEquals(Outcome.Gone, AsrModel.download(http, bad, dir, m))
    }

    // 下载请求头里没有 Authorization（任何一个请求）
    @Test fun requestsCarryNoAuthorization() {
        AsrModel.download(http, urls(), dir, AsrModel.parse(manifestJson())!!)
        assertTrue(requests.isNotEmpty())
        assertTrue(requests.all { it.getHeader("Authorization") == null })
    }

    // 清单里没有 Core 地址（只有镜像）、也没有 Core 入口时能下完
    @Test fun mirrorOnlyManifestDownloads() {
        val mirror = { n: String -> server.url("/mirror/$n").toString() }
        val files = listOf(Triple("encoder", "zh-encoder.onnx", enc), Triple("decoder", "zh-decoder.onnx", small),
            Triple("joiner", "zh-joiner.onnx", small.reversedArray()), Triple("tokens", "zh-tokens.txt", tok))
        val json = """{"id":"zh","version":"1","kind":"transducer","files":[""" + files.joinToString(",") { (r, n, b) ->
            """{"role":"$r","name":"$n","size":${b.size},"sha256":"${sha(b)}","urls":${withUrls(n, listOf(mirror(n)))}}""" } + "]}"
        val m = AsrModel.parse(json)!!
        val out = AsrModel.download(http, { n -> AsrModel.resolve(m.urls[n].orEmpty(), emptyList()) }, dir, m)
        assertEquals(Outcome.Done, out)
        assertEquals(m, AsrModel.local(dir))
    }

    // 模型文件被改一个字节：校验函数判为不一致 → 删掉模型目录、状态回到未下载（Available，按清单重下）
    @Test fun corruptFileIsDetectedAndDiscarded() {
        val m = AsrModel.parse(manifestJson())!!
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertFalse(AsrModel.corrupt(dir, m))
        val f = File(dir, "zh-encoder.onnx")
        f.writeBytes(f.readBytes().also { it[1000] = (it[1000] + 1).toByte() }) // 同长度、改一个字节：按大小查不出来
        assertEquals(m, AsrModel.local(dir)) // 只看大小的 local 还认它
        assertTrue(AsrModel.corrupt(dir, m))
        AsrModel.discard(dir, m)
        assertFalse(dir.exists())
        assertEquals(AsrModel.State.Available(m, 0), AsrModel.state.value)
        assertNull(AsrModel.local(dir))
        // 缺文件也算坏
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        File(dir, "zh-joiner.onnx").delete()
        assertTrue(AsrModel.corrupt(dir, m))
    }

    // 本机目录和握手清单怎么判状态：下好且一致 → Ready；握手清单变了 / 本机没有 → Available；离线 → 用本机的；都没有 → Unknown
    @Test fun stateFollowsLocalAndHostedManifest() {
        val m = AsrModel.parse(manifestJson())!!
        assertEquals(AsrModel.State.Unknown, AsrModel.stateFor(dir, null))
        assertEquals(AsrModel.State.Available(m, 0), AsrModel.stateFor(dir, m))
        assertEquals(Outcome.Done, AsrModel.download(http, urls(), dir, m))
        assertEquals(AsrModel.State.Ready(dir, m), AsrModel.stateFor(dir, m))
        assertEquals(AsrModel.State.Ready(dir, m), AsrModel.stateFor(dir, null)) // 还没握手 / voice_input 关着：本机的照常用
        val newer = AsrModel.parse(manifestJson().replace("\"version\":\"1\"", "\"version\":\"2\""))!!
        val st = AsrModel.stateFor(dir, newer) // 握手清单变了：当作没下过，按新清单重下
        assertTrue(st is AsrModel.State.Available && st.manifest == newer)
        assertEquals(VoiceInput.ModelAvail.Hosted, AsrModel.avail(st))
        assertEquals(VoiceInput.ModelAvail.Ready, AsrModel.avail(AsrModel.stateFor(dir, m)))
        assertEquals(VoiceInput.ModelAvail.Unknown, AsrModel.avail(AsrModel.State.Unknown))
    }

    @Test fun mbRoundsForDisplay() {
        assertEquals("69", AsrModel.mb(72_766_000))
        assertEquals("0", AsrModel.mb(1000))
        assertEquals("1", AsrModel.mb(600_000))
    }
}
