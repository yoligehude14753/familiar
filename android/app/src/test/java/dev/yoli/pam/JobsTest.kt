// 长任务进度按 job_id 存、按 workflow 取在跑的那条（S11-F3，net/Jobs.latestOf）。终态判定见 ui/RunEndTest。
package dev.yoli.pam

import dev.yoli.pam.net.JobProgress
import dev.yoli.pam.net.Jobs
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class JobsTest {
    private fun job(id: String, done: Int, status: String, at: Long, workflow: String = "feed") =
        JobProgress(jobId = id, workflow = workflow, stage = "draft", label = "撰写", done = done, total = 7, etaMs = null, status = status, error = null, at = at)

    @Test fun progressKeyedByJobId() {
        val store = mutableMapOf<String, JobProgress>()
        val seen = mutableMapOf("a" to mutableListOf<Int>(), "b" to mutableListOf())
        listOf(job("a", 1, "running", 1), job("b", 1, "running", 2), job("a", 3, "running", 3), job("b", 2, "running", 4)).forEach {
            store[it.jobId] = it
            seen.getValue(it.jobId).add(store.getValue(it.jobId).done)
        }
        seen.values.forEach { assertEquals(it.sorted(), it) }
        assertEquals(3, store.getValue("a").done)
        assertEquals(2, store.getValue("b").done)
    }

    @Test fun latestOfPrefersRunningThenNewest() {
        val all = mapOf("a" to job("a", 7, "done", 9), "b" to job("b", 2, "running", 4), "c" to job("c", 1, "running", 10, workflow = "ideas"))
        assertEquals("b", Jobs.latestOf(all, "feed")?.jobId)
        assertEquals("b", Jobs.latestOf(mapOf("a" to job("a", 7, "done", 9), "b" to job("b", 3, "failed", 12)), "feed")?.jobId)
        assertNull(Jobs.latestOf(all, "browser"))
    }
}
