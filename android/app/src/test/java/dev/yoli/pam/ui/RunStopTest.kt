package dev.yoli.pam

import dev.yoli.pam.ui.JobRow
import dev.yoli.pam.ui.RunStop
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/** 运行中心的「正在停止」（runs.stop 的 executing=true）：取消已提交、执行体还在退出 → 那一行写「正在停止」，
 *  收到 run_finished（带 job_id / run_id）或者下次拉取时行已经不在 / 已是终态才收掉。executing=false、老 Core 没这个字段 = 已经停了。 */
class RunStopTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main/res/values").exists() }
    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            for (i in 0 until nodes.length) nodes.item(i).let { out[it.attributes.getNamedItem("name").nodeValue] = it.textContent.replace("\\'", "'").replace("\\\"", "\"") }
        }
        out
    }
    private fun name(res: Int): String = R.string::class.java.fields.first { it.getInt(null) == res }.name

    private fun resp(json: String) = Json.parseToJsonElement(json).jsonObject

    private fun row(jobId: String = "job_sched_1", state: String = "running", stateLabel: String = "正在做", why: String = "正在做") =
        JobRow(jobId = jobId, kind = "scheduled_run", key = "sched:task_1", stopKind = "scheduled", stopKey = "run_abc", title = "盯订单",
            kindLabel = "定时任务", stageLabel = "", state = state, why = why, pinText = "", parent = null, actions = emptyList(), stateLabel = stateLabel)

    @Test fun executingMeansCancelCommittedButStillExiting() {
        assertEquals("run_abc", RunStop.executing(resp("""{"status":"cancelled","run_id":"run_abc","executing":true}""")))
        // 执行体已经退出 / 排着的当场取消：直接收掉，不留「正在停止」
        assertNull(RunStop.executing(resp("""{"status":"cancelled","run_id":"run_abc","executing":false}""")))
        // 老 Core 没带 executing：留着等 run_finished / 下次拉取（同 web lib/jobs stopStillRunning）
        assertEquals("run_abc", RunStop.executing(resp("""{"status":"cancelled","run_id":"run_abc"}""")))
        // 没有 run_id（排队中当场取消 / 别的 kind）：这一行不留
        assertNull(RunStop.executing(resp("""{"status":"cancelled"}""")))
        assertNull(RunStop.executing(resp("""{"status":"cancelled","run_id":""}""")))
        assertNull(RunStop.executing(resp("""{"status":"queued","run_id":"run_abc","executing":true}""")))
    }

    @Test fun keepsTheRowUntilRunFinished() {
        val m = RunStop.mark(emptyMap(), "job_sched_1", "run_abc")
        assertEquals(mapOf("job_sched_1" to "run_abc"), m)
        // 别的事结束了不收这一行
        assertEquals(m, RunStop.finished(m, "job_other", "run_other"))
        // 这一行的这次运行结束（run_id 或它自己的 job_id 对得上）→ 收掉
        assertTrue(RunStop.finished(m, "job_sched_1", "run_abc").isEmpty())
        assertTrue(RunStop.finished(m, null, "run_abc").isEmpty())
        assertTrue(RunStop.finished(m, "job_sched_1", null).isEmpty())
        // 没有 run_id 的旧 Core 回执：mark 不改状态
        assertEquals(m, RunStop.mark(m, "job_sched_1", null))
    }

    @Test fun nextFetchClearsFinishedRows() {
        val m = RunStop.mark(emptyMap(), "job_sched_1", "run_abc")
        // 还在退出的那一次：行还在、还在做的状态 → 留着
        assertEquals(m, RunStop.prune(m, listOf(row())))
        // 行没了（执行体退出、登记表收工）→ 收掉
        assertTrue(RunStop.prune(m, emptyList()).isEmpty())
        // 行已经是终态 → 收掉
        assertTrue(RunStop.prune(m, listOf(row(state = "succeeded"))).isEmpty())
        // 别的行在不在，不影响这一条：只有它自己不在了才收
        assertTrue(RunStop.prune(m, listOf(row(jobId = "job_other"))).isEmpty())
    }

    @Test fun rowSaysStoppingInsteadOfItsState() {
        val r = row()
        val (res, text) = RunStop.note(r, stopping = true)
        assertNull(text)
        assertEquals("正在停止", strings.getValue(name(res!!)))
        // 没有在停止：照旧用 Core 写好的状态那一句（why 只在不在做的时候拼进去）
        val (res2, text2) = RunStop.note(r, stopping = false)
        assertNull(res2)
        assertEquals("正在做", text2)
    }
}
