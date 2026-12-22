// 目标的持续推进与后台总览（ui/LoopLogic.kt）：loop 字段解析与缺字段容错、状态行选择、一圈结果 / 为什么醒的映射、
// schedule_key 拆解、内置后台作业名字、background.status 解析；外加两个渠道 strings_loop.xml 的键与占位符一致。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.BgBudget
import dev.yoli.pam.ui.JobAction
import dev.yoli.pam.ui.LoopLine
import dev.yoli.pam.ui.LoopNext
import dev.yoli.pam.ui.LoopLogic
import dev.yoli.pam.ui.LoopRunStatus
import dev.yoli.pam.ui.LoopStatus
import dev.yoli.pam.ui.LoopTrigger
import dev.yoli.pam.ui.Sched
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.time.ZonedDateTime

class LoopLogicTest {
    private fun j(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    /** Core 的 loop.display 对象（core/src/pam/tasking/loop_display.py 算好的）：测试里直接给，端上不再自己判 */
    private fun disp(state: String, next: Long? = null, finish: String? = null, waitingYou: Boolean = false): String {
        val on = state != "off"
        val resume = state in listOf("paused", "stalled", "failing")
        val tone = when (state) { "failing" -> "bad"; "stalled" -> "warn"; "off", "paused" -> "none"; else -> "ok" }
        val n = if (next == null) "null" else """{"at_ms":$next,"day":"later","local_date":"2026-01-01","local_time":"10:00","due":false}"""
        val f = if (finish == null) "null" else "\"$finish\""
        return """{"on":$on,"state":"$state","tone":"$tone","can_resume":$resume,"can_run_now":${on && !resume && state != "running"},"next":$n,"finish":$f,"waiting_you":$waitingYou}"""
    }

    private val full = j("""
        {"goal_id":"g1","title":"写完论文","source":"user_goal","preset":null,"momentum":"旧进展",
         "loop":{"status":"active","display":${disp("active")},"reason":null,"done_when":"初稿写完","until_at":1767225600000,"every":"interval@2h","on_new":["android.photos"],
                 "continuous":false,"progress":"写到第三章","next":"补参考文献","tried":["先写摘要",""],"segments":{},
                 "rounds":7,"running":false,"next_run_at":1767232800000,"waiting_for":null,
                 "last_run":{"run_id":"r7","trigger":"schedule","status":"succeeded","reason_code":"partial","at":1767220000000,"finished_at":1767220100000,"note":"写了 2 节","error":null,"tokens":1200},
                 "tokens_today":3400,"tokens_total":56000,"stall":0}}
    """)

    @Test fun parsesFullLoop() {
        val l = LoopLogic.of(full)!!
        assertEquals(LoopStatus.Active, l.status)
        assertEquals("初稿写完", l.doneWhen)
        assertEquals(1767225600000L, l.untilAt)
        assertEquals("interval@2h", l.every)
        assertEquals("写到第三章", l.progress)
        assertEquals("补参考文献", l.next)
        assertEquals(listOf("先写摘要"), l.tried) // 空串丢掉
        assertEquals(7, l.rounds)
        assertFalse(l.running)
        assertEquals(1767232800000L, l.nextRunAt)
        assertEquals(3400L, l.tokensToday)
        assertEquals(56000L, l.tokensTotal)
        val r = l.lastRun!!
        assertEquals(LoopTrigger.Schedule, r.trigger)
        assertEquals(LoopRunStatus.Partial, r.status)
        assertEquals(1767220000000L, r.at)
        assertEquals("写了 2 节", r.note)
        assertNull(r.error)
        assertEquals(1200L, r.tokens)
    }

    @Test fun oldCoreWithoutLoopFieldsIsNull() {
        val old = j("""{"goal_id":"g","title":"t","momentum":"m"}""")
        assertNull(LoopLogic.of(old))
        assertNull(LoopLogic.of(j("""{"goal_id":"g","loop":null}""")))
        assertNull(LoopLogic.of(j("""{"goal_id":"g","loop":"active"}""")))
        assertNull(LoopLogic.of(null))
        assertFalse(LoopLogic.isSystem(old))
        assertEquals("m", LoopLogic.listSubtitle(old))
    }

    @Test fun missingAndUnknownFieldsDoNotCrash() {
        val l = LoopLogic.parse(j("""{"status":"sleeping","last_run":{"trigger":"teleport","status":"exploded"},"rounds":"3","segments":[]}"""))!!
        assertEquals(LoopStatus.Unknown, l.status)
        assertEquals("", l.doneWhen)
        assertEquals(3, l.rounds)
        assertTrue(l.tried.isEmpty())
        assertTrue(l.segments.isEmpty())
        assertEquals(0L, l.tokensTotal)
        assertEquals(LoopTrigger.Unknown, l.lastRun!!.trigger)
        assertNull(l.lastRun!!.trigger.res)
        assertEquals(LoopRunStatus.Unknown, l.lastRun!!.status)
        assertEquals(LoopLine.None, LoopLogic.line(l))
    }

    @Test fun secondsAreReadAsMillis() {
        val l = LoopLogic.parse(j("""{"status":"active","next_run_at":1767232800}"""))!!
        assertEquals(1767232800000L, l.nextRunAt)
    }

    @Test fun statusLine() {
        fun line(state: String, next: Long? = null) = LoopLogic.line(LoopLogic.parse(j("""{"status":"active","display":${disp(state, next)}}"""))!!)
        assertEquals(LoopLine.Running, line("running", 1767232800000L))
        assertEquals(LoopLine.Next(LoopNext(1767232800000L, "2026-01-01", "10:00", "later", false)), line("scheduled", 1767232800000L))
        assertEquals(LoopLine.WaitingNew, line("waiting_new_data"))
        assertEquals(LoopLine.Held, line("spend_held", 1767232800000L))
        assertEquals(LoopLine.Active, line("active"))
        assertEquals(LoopLine.Active, line("bg_held"))
        assertEquals(LoopLine.Paused, line("paused"))
        assertEquals(LoopLine.Stalled, line("stalled"))
        assertEquals(LoopLine.Failing, line("failing"))
        assertEquals(LoopLine.None, line("off"))
    }

    @Test fun actionsByDisplay() {
        fun l(state: String) = LoopLogic.parse(j("""{"status":"active","display":${disp(state)}}"""))!!
        assertTrue(LoopLogic.canPause(l("active")))
        assertTrue(LoopLogic.canRunNow(l("active")))
        assertFalse(LoopLogic.canRunNow(l("running")))
        for (s in listOf("paused", "stalled", "failing")) {
            assertTrue(s, LoopLogic.canResume(l(s)))
            assertFalse(s, LoopLogic.canPause(l(s)))
            assertFalse(s, LoopLogic.canRunNow(l(s)))
        }
        assertFalse(LoopLogic.canResume(l("active")))
        assertTrue(LoopLogic.canStop(l("active"), system = false))
        assertFalse(LoopLogic.canStop(l("active"), system = true))
        assertFalse(LoopLogic.canStop(l("off"), system = false))
        assertTrue(LoopLogic.badge(l("paused")))
        assertFalse(LoopLogic.badge(l("off")))
        assertFalse(LoopLogic.badge(null))
        assertTrue(LoopLogic.switchOn(l("active")))
        assertFalse(LoopLogic.switchOn(l("stalled")))
        assertEquals("bad", LoopLogic.tone(l("failing")))
        // 旧 Core 没有 display：什么都不标
        assertFalse(LoopLogic.badge(LoopLogic.parse(j("""{"status":"active"}"""))))
    }

    @Test fun runStatusAndTriggerMapping() {
        assertEquals(R.string.lp_run_succeeded, LoopRunStatus.of("succeeded").res)
        assertEquals(R.string.lp_run_partial, LoopRunStatus.of("succeeded", "partial").res)
        assertEquals(R.string.lp_run_quiet, LoopRunStatus.of("succeeded", "quiet").res)
        assertEquals(R.string.lp_run_failed, LoopRunStatus.of("failed").res)
        assertEquals(R.string.lp_run_cancelled, LoopRunStatus.of("cancelled").res)
        assertEquals(R.string.lp_run_running, LoopRunStatus.of("running").res)
        assertEquals(R.string.lp_run_unknown, LoopRunStatus.of(null).res)
        val trig = mapOf(
            "start" to R.string.lp_trig_start, "schedule" to R.string.lp_trig_schedule, "wake" to R.string.lp_trig_wake,
            "continue" to R.string.lp_trig_continue, "retry" to R.string.lp_trig_retry, "resume" to R.string.lp_trig_resume, "manual" to R.string.lp_trig_manual,
        )
        trig.forEach { (k, v) -> assertEquals(k, v, LoopTrigger.of(k).res) }
        assertNull(LoopTrigger.of("dependency_probe").res)
    }

    @Test fun reasons() {
        assertEquals(R.string.lp_reason_user, LoopLogic.reasonRes("user"))
        assertEquals(R.string.lp_reason_done, LoopLogic.reasonRes("done"))
        assertEquals(R.string.lp_reason_deadline, LoopLogic.reasonRes("deadline"))
        assertEquals(R.string.lp_reason_stopped, LoopLogic.reasonRes("stopped"))
        assertEquals(R.string.lp_reason_goal_done, LoopLogic.reasonRes("goal_done"))
        assertNull(LoopLogic.reasonRes("no_progress"))
        assertNull(LoopLogic.reasonRes("Traceback: boom"))
    }

    @Test fun continueOnlyForUserGoalsThatFinished() {
        val done = LoopLogic.parse(j("""{"status":"finished","reason":"goal_done","display":${disp("off", finish = "goal_done")}}"""))!!
        assertTrue(LoopLogic.canContinue(done, system = false))
        assertFalse(LoopLogic.canContinue(done, system = true))
        assertFalse(LoopLogic.canContinue(LoopLogic.parse(j("""{"status":"finished","reason":"stopped","display":${disp("off", finish = "stopped")}}"""))!!, system = false))
    }

    @Test fun endedOnGoalUpdate() {
        val e = LoopLogic.ended(j("""{"loop":true,"tasks":[{"job_id":"t1","title":"日报"}],"plans":0,"sub_goals":[{"goal_id":"g2","title":"子"}]}"""))!!
        assertTrue(e.loop)
        assertEquals(listOf("日报"), e.tasks)
        assertEquals(listOf("子"), e.subGoals)
        assertNull(LoopLogic.ended(j("""{"loop":false,"tasks":[],"plans":0,"sub_goals":[]}""")))
        assertNull(LoopLogic.ended(null))
    }

    @Test fun runsParseStartedAtAndSegment() {
        val runs = LoopLogic.runs(j("""{"runs":[
            {"run_id":"r2","trigger":"wake","status":"succeeded","reason_code":"quiet","segment":"images","started_at":1767220000000,"finished_at":null,"note":"","error":null,"tokens":0},
            {"run_id":"r1","trigger":"start","status":"failed","segment":null,"started_at":1767210000000,"note":"x","error":"超时","tokens":5}]}"""))
        assertEquals(2, runs.size)
        assertEquals("images", runs[0].segment)
        assertEquals(1767220000000L, runs[0].at)
        assertEquals(LoopTrigger.Wake, runs[0].trigger)
        assertEquals(LoopRunStatus.Failed, runs[1].status)
        assertEquals("超时", runs[1].error)
        assertNull(runs[1].segment)
        assertTrue(LoopLogic.runs(j("{}")).isEmpty())
    }

    @Test fun systemGoalProgressFromSegments() {
        val g = j("""{"goal_id":"s1","title":"持续完善用户画像","source":"system","preset":"portrait","session_id":null,
            "loop":{"status":"active","display":${disp("active")},"progress":"","segments":{"images":{"progress":"看了 120 张照片","next":"继续","cursor":"c","updated_at":1767220000000},
                                                            "notes":{"progress":"读了 3 篇笔记"},"empty":{}}}}""")
        assertTrue(LoopLogic.isSystem(g))
        val l = LoopLogic.of(g)!!
        assertEquals(3, l.segments.size)
        assertEquals(1767220000000L, l.segments.first { it.name == "images" }.updatedAt)
        assertEquals("看了 120 张照片；读了 3 篇笔记", LoopLogic.shownProgress(l))
        assertEquals("看了 120 张照片；读了 3 篇笔记", LoopLogic.listSubtitle(g))
    }

    @Test fun listSubtitlePrefersLoopProgress() {
        assertEquals("写到第三章", LoopLogic.listSubtitle(full))
        val finished = j("""{"momentum":"旧进展","loop":{"status":"finished","progress":"写完了"}}""")
        assertEquals("旧进展", LoopLogic.listSubtitle(finished))
        val noProgress = j("""{"summary":"摘要","loop":{"status":"active","progress":""}}""")
        assertEquals("摘要", LoopLogic.listSubtitle(noProgress))
    }

    @Test fun sameDayDecidesDate() {
        val z = ZoneId.of("Asia/Shanghai")
        val now = ZonedDateTime.of(2026, 11, 11, 10, 0, 0, 0, z).toInstant().toEpochMilli()
        val later = ZonedDateTime.of(2026, 11, 11, 23, 59, 0, 0, z).toInstant().toEpochMilli()
        val tomorrow = ZonedDateTime.of(2026, 11, 12, 0, 1, 0, 0, z).toInstant().toEpochMilli()
        assertTrue(LoopLogic.sameDay(later, now, z))
        assertFalse(LoopLogic.sameDay(tomorrow, now, z))
    }

    @Test fun scheduleKeys() {
        assertEquals(Sched.Every(5, 'm'), LoopLogic.schedule("interval@5m"))
        assertEquals(Sched.Every(2, 'h'), LoopLogic.schedule("interval@2h"))
        assertEquals(Sched.Every(1, 'd'), LoopLogic.schedule("interval@1d"))
        assertEquals(Sched.Daily(3, 0), LoopLogic.schedule("daily@03:00"))
        assertEquals(Sched.Daily(9, 30), LoopLogic.schedule("daily@9:30"))
        assertEquals(Sched.Hourly(50), LoopLogic.schedule("hourly@50"))
        assertEquals(Sched.Hourly(null), LoopLogic.schedule("hourly"))
        assertEquals(Sched.Hourly(null), LoopLogic.schedule("hourly@0"))
        assertEquals(Sched.Other("weekly@mon-09:00"), LoopLogic.schedule("weekly@mon-09:00"))
        assertNull(LoopLogic.schedule(null))
        assertNull(LoopLogic.schedule(""))
    }

    @Test fun jobNames() {
        assertEquals(R.string.lp_seg_agent_sessions, LoopLogic.segRes("agent_sessions"))
        assertNull(LoopLogic.segRes("xyz"))
        assertEquals(R.string.lp_job_feed, LoopLogic.jobNameRes("feed", "feed"))
        assertEquals(R.string.lp_job_memory_portrait, LoopLogic.jobNameRes("memory_portrait", "x"))
        assertEquals(R.string.lp_job_goals_bookkeeping, LoopLogic.jobNameRes("goals_bookkeeping", null))
        assertEquals(R.string.lp_job_ingest_summarize, LoopLogic.jobNameRes("ingest", "ingest_summarize"))
        assertEquals(R.string.lp_job_ingest_ttl, LoopLogic.jobNameRes("ingest", "ingest_ttl_purge"))
        assertNull(LoopLogic.jobNameRes("ingest", "ingest_other"))
        assertNull(LoopLogic.jobNameRes("brand_new_kind", "j"))
        assertNull(LoopLogic.jobNameRes(null, null))
    }

    @Test fun backgroundStatus() {
        val st = LoopLogic.bgStatus(j("""{"paused":true,"foreground":false,"capacity":2,
            "running":[{"kind":"loop","key":"g1","name":"写完论文","started_at":1767220000000},{"kind":"proactive_work","key":"w","name":"","started_at":null}],
            "loops":[{"goal_id":"g1","title":"写完论文","system":false,"loop":{"status":"active"},"preset":null},
                     {"goal_id":"s1","title":"持续完善用户画像","system":true,"loop":{"status":"paused"},"preset":"portrait"},{"title":"缺 id"}],
            "jobs":[{"job_id":"feed","kind":"feed","name":"feed_refresh","schedule_key":"interval@30m","next_run_at":1767230000000,"enabled":true,"running":false,"last_run":{"status":"succeeded","at":1767220000000}},
                    {"job_id":"ingest_ttl","kind":"ingest","name":"ttl","schedule_key":"daily@03:00","next_run_at":null,"enabled":false,"running":false,"last_run":null}]}"""))
        assertTrue(st.paused)
        assertFalse(st.foreground)
        assertEquals(2, st.running.size)
        assertNull(st.running[1].name)
        assertEquals(2, st.loops.size)
        assertTrue(st.loops[1].system)
        assertEquals(LoopStatus.Paused, st.loops[1].loop!!.status)
        val feed = st.jobs[0]
        assertEquals("succeeded", feed.lastStatus)
        assertEquals(1767220000000L, feed.lastAt)
        assertTrue(feed.enabled)
        val ttl = st.jobs[1]
        assertFalse(ttl.enabled)
        assertNull(ttl.lastAt)
        assertNull(ttl.nextRunAt)
        val empty = LoopLogic.bgStatus(j("{}"))
        assertFalse(empty.paused)
        assertTrue(empty.jobs.isEmpty() && empty.loops.isEmpty() && empty.running.isEmpty())
        assertNull(empty.budget)
        val b = LoopLogic.bgStatus(j("""{"budget":{"billing":"cloud","cloud_daily_tokens":0,"cloud_default":2000000,"tokens_today":12345}}""")).budget!!
        assertEquals(BgBudget("cloud", 0L, 2_000_000L, 12_345L), b)
    }

    @Test fun handoffGoalsGroupAndCandidates() {
        val l = LoopLogic.parse(j("""{"status":"active","origin":"agent_history","next_run_at":1767232800000,"display":${disp("scheduled", 1767232800000L)}}"""))!!
        assertEquals("agent_history", l.origin)
        assertEquals(1767232800000L, (LoopLogic.line(l) as LoopLine.Next).next.atMs)
        fun g(id: String, origin: String?) = j("""{"goal_id":"$id","origin":${origin?.let { "\"$it\"" } ?: "null"},"loop":null}""")
        assertFalse(LoopLogic.isHandoff(g("mine", null)))
        assertTrue(LoopLogic.isHandoff(g("x", "agent_history")))
        val st = LoopLogic.bgStatus(j("""{"candidates":7,"loops":[{"goal_id":"a","title":"接过来的","system":false,"origin":"agent_history","loop":{"status":"active"}},
            {"goal_id":"b","title":"自己的","system":false,"origin":null,"loop":{"status":"active"}}]}"""))
        assertTrue(st.loops[0].familiar)
        assertFalse(st.loops[1].familiar)
        assertEquals(7, st.candidates)
        assertEquals(0, LoopLogic.bgStatus(j("""{"loops":[]}""")).candidates)
    }

    @Test fun bgStatusReadsHaltedScopeAndPausedRuns() {
        val st = LoopLogic.bgStatus(j("""{"paused":true,"halted":[{"kind":"browser","name":"查天气"},{"kind":"job","name":""}],
            "scope":{"stopped":["内置作业","主动消息"],"kept":["你建的定时任务"]},
            "jobs":[{"job_id":"j1","kind":"memory","name":"m","last_run":{"status":"cancelled","at":1700000000000,"error":"paused"},"bg_paused":true},
                    {"job_id":"j2","kind":"feed","name":"f","last_run":{"status":"cancelled","at":1700000000000}}]}"""))
        assertEquals(listOf("查天气"), st.halted)
        assertEquals(listOf("内置作业", "主动消息"), st.stopped)
        assertEquals(listOf("你建的定时任务"), st.kept)
        assertTrue(st.jobs[0].lastPaused)
        assertFalse(st.jobs[1].lastPaused)
        val old = LoopLogic.bgStatus(j("""{"paused":true}"""))
        assertTrue(old.halted.isEmpty() && old.stopped.isEmpty() && old.kept.isEmpty())
    }

    @Test fun capOptionsKeepCurrentAndNoLimitLast() {
        assertEquals(listOf(500_000L, 1_000_000L, 2_000_000L, 5_000_000L, 10_000_000L, 0L), LoopLogic.capOptions(2_000_000L))
        assertEquals(listOf(500_000L, 1_000_000L, 2_000_000L, 3_000_000L, 5_000_000L, 10_000_000L, 0L), LoopLogic.capOptions(3_000_000L))
        assertEquals(listOf(500_000L, 1_000_000L, 2_000_000L, 5_000_000L, 10_000_000L, 0L), LoopLogic.capOptions(0L))
    }

    // ---------- 两个渠道的 strings_loop.xml：键集合一致、非空、占位符一致 ----------
    private fun load(path: String): Map<String, String> {
        val f = File(path).takeIf { it.isFile } ?: File("app/$path")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return re.findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
    }

    private fun placeholders(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()

    @Test fun waitingYouGoalsAreSplitToTheFrontKeepingOrder() {
        fun g(id: String, state: String?): JsonObject {
            val ls = if (state != null) ""","last_step":{"step":"s","state":"$state"}""" else ""
            return j("""{"goal_id":"$id","origin":"agent_history","loop":{"status":"finished","reason":"last_step","display":${disp("off", waitingYou = state == "waiting")}$ls}}""")
        }
        val goals = listOf(g("a", null), g("b", "waiting"), g("c", "taken"), g("d", "waiting"), j("""{"goal_id":"e"}"""))
        val (waiting, rest) = LoopLogic.splitWaitingYou(goals)
        assertEquals(listOf("b", "d"), waiting.map { it.str("goal_id") })
        assertEquals(listOf("a", "c", "e"), rest.map { it.str("goal_id") })
        assertTrue(LoopLogic.splitWaitingYou(emptyList()).first.isEmpty())
    }

    @Test fun waitingYouGroupIsNewestFirstAndFoldIsBounded() {
        fun g(id: String, at: Long?, updated: Long?): JsonObject {
            val a = if (at != null) ""","at":$at""" else ""
            val u = if (updated != null) ""","updated_at":$updated""" else ""
            return j("""{"goal_id":"$id","origin":"agent_history"$u,"loop":{"status":"finished","reason":"last_step","display":${disp("off", waitingYou = true)},"last_step":{"step":"s","state":"waiting"$a}}}""")
        }
        // a：11-13 交出，之后没动；b：更早交出、但昨天被更新过；c：最新交出（秒也认）；d：什么时间都没带（排最后）
        val goals = listOf(g("a", 1_794_000_000_000, 1_794_000_000_000), g("b", 1_793_000_000_000, 1_794_500_000_000), g("c", 1_794_600_000, null), g("d", null, null))
        val (waiting, _) = LoopLogic.splitWaitingYou(goals)
        assertEquals(listOf("c", "b", "a", "d"), waiting.map { it.str("goal_id") })
        assertEquals(1_794_600_000_000L, LoopLogic.waitingSince(goals[2]))
        assertEquals(1_794_000_000_000L, LoopLogic.of(goals[0])!!.lastStep!!.at)
        // 75 项时默认只露 WAITING_FOLD 项，不是全摊开，也比每组 3 项宽：最新的几项一定在里面
        assertTrue(LoopLogic.WAITING_FOLD in 4..12)
        val many = (1..75).map { g("g$it", 1_794_000_000_000 + it * 1000L, null) }
        val (w75, _) = LoopLogic.splitWaitingYou(many)
        assertEquals((75 downTo 75 - LoopLogic.WAITING_FOLD + 1).map { "g$it" }, w75.take(LoopLogic.WAITING_FOLD).map { it.str("goal_id") })
    }

    @Test fun lastStepParsedAndRows() {
        val g = j("""{"goal_id":"g2","origin":"agent_history","loop":{"status":"finished","reason":"last_step","origin":"agent_history","display":${disp("off", finish = "last_step_waiting", waitingYou = true)},
            "handoff":{"tool":"Claude Code","project":"bookkeeping","path":"/x/bookkeeping","since":1762128000000},
            "last_step":{"did":"加好了导出","where":"","step":"合进主分支","effect":"主分支多一个导出","state":"waiting","item_id":"i1"}}}""")
        val l = LoopLogic.of(g)!!
        assertEquals("Claude Code", l.handoff!!.tool)
        assertEquals("bookkeeping", l.handoff!!.project)
        assertEquals(1762128000000L, l.handoff!!.since)
        assertTrue(LoopLogic.waitingYou(l))
        assertFalse(LoopLogic.badge(l)) // 结束了：不再挂「持续推进中」
        assertEquals(listOf(R.string.ls_did_fmt, R.string.ls_step_fmt, R.string.ls_effect_fmt), LoopLogic.lastStepRows(l.lastStep!!).map { it.first })
        val taken = LoopLogic.parse(j("""{"status":"finished","reason":"last_step","display":${disp("off", finish = "last_step_taken")},"last_step":{"step":"s","state":"taken","item_id":"i1","card_revision":2,"action_snapshot":{"instruction":"合进去"},"active_attempt_id":"att1","progress":{"state":"failed","label":"没办成"}}}"""))!!
        assertFalse(LoopLogic.waitingYou(taken))
        assertTrue(taken.lastStep!!.retry)
        assertTrue(taken.lastStep!!.executable)
        assertEquals(mapOf("goal_id" to "g1", "action" to "do", "item_id" to "i1", "card_revision" to 2L, "request_id" to "r1", "retry_of" to "att1"),
            taken.lastStep!!.doParams("g1", "r1"))
        val noAttempt = taken.lastStep!!.copy(activeAttemptId = null)
        assertFalse(noAttempt.retry) // 没有可引用的失败尝试：不给重试
        assertFalse(taken.lastStep!!.copy(cardRevision = 0, hasSnapshot = false).executable) // 历史卡：先看新版
        assertEquals("没办成", taken.lastStep!!.progressLabel)
        assertNull(LoopLogic.of(full)!!.lastStep)
        assertNull(LoopLogic.of(full)!!.handoff)
    }

    @Test fun loopStringsMatchAcrossChannels() {
        val cn = load("src/main/res/values/strings_loop.xml")
        val global = load("src/global/res/values/strings_loop.xml")
        assertNotNull(cn["lp_name"])
        assertEquals(cn.keys, global.keys)
        for (k in cn.keys) {
            assertTrue("cn 空 $k", cn[k]!!.isNotBlank())
            assertTrue("global 空 $k", global[k]!!.isNotBlank())
            assertEquals("占位符不一致：$k", placeholders(cn[k]!!), placeholders(global[k]!!))
        }
    }

    // ---- 运行中心统一行（runs.status.jobs_ui，步 10）：话都是 Core 写好的，这里只拼 ----
    @Test fun unifiedRows_parseAndFallBackWhenMissing() {
        assertNull(LoopLogic.jobsUi(j("""{"runs":[]}""")))
        val u = LoopLogic.jobsUi(j("""
            {"jobs_ui":{"paused":false,
              "rows":[{"job_id":"loop_round:q1","kind":"loop_round","key":"q1","stop":{"kind":"loop","key":"q1"},"title":"排着的目标","kind_label":"持续推进","stage_label":"",
                       "state":"queued","why":"排队中，前面还有 1 件","pin_text":"你把它提前了","parent":null,
                       "actions":[{"id":"front","label":"先做"},{"id":"cancel","label":"取消"}]},
                      {"job_id":"subagent:a1","kind":"subagent","key":"a1","stop":{"kind":"subagent","key":"a1"},"title":"查车次","kind_label":"子任务","stage_label":"",
                       "state":"running","why":"正在做","pin_text":"","parent":"delegated:cf:1","actions":[]}],
              "card_gen":{"label":"生成卡片","running":0,"queued":1,"waiting":0,"text":"在做 0 · 排队 1 · 等模型 0",
                          "items":[{"job_id":"card_gen:trg:1","kind":"card_gen","key":"trg:1","stop":{"kind":"card_gen","key":"trg:1"},"title":"王总的消息","kind_label":"生成卡片",
                                    "stage_label":"在判断要不要提醒你","state":"queued","why":"排队中，前面还有 0 件","pin_text":"","actions":[]}]}}}
        """))!!
        assertEquals(2, u.rows.size)
        assertEquals("持续推进 · 排着的目标", u.rows[0].name)
        assertEquals("你把它提前了 · 排队中，前面还有 1 件", u.rows[0].note)
        assertEquals("", u.rows[1].note)                                   // 正在做的不写小字
        assertEquals("delegated:cf:1", u.rows[1].parent)
        assertEquals("生成卡片 · 在判断要不要提醒你", u.cardGen!!.items[0].name)
        assertEquals("在做 0 · 排队 1 · 等模型 0", u.cardGen!!.text)
    }

    @Test fun unifiedRows_actionsGoToRunsReorderAndRunsStop() {
        val u = LoopLogic.jobsUi(j("""
            {"jobs_ui":{"rows":[{"job_id":"loop_round:q1","kind":"loop_round","key":"q1","stop":{"kind":"loop","key":"q1"},"title":"x","kind_label":"持续推进","state":"queued",
              "actions":[{"id":"front","label":"先做"},{"id":"cancel","label":"取消"}]}],"card_gen":null}}
        """))!!
        val r = u.rows[0]
        assertNull(u.cardGen)
        assertEquals("runs.reorder" to mapOf("pin" to "front", "job_id" to "loop_round:q1"), LoopLogic.actionRequest(r, r.actions[0]))
        assertEquals("runs.stop" to mapOf("kind" to "loop", "key" to "q1", "job_id" to "loop_round:q1"), LoopLogic.actionRequest(r, JobAction("cancel", "取消")))
    }

    @Test fun goalDetailReadsDiscoverListWithGoalId() { // M61：目标详情「Familiar 主动做的」不再调已删的旧接口，改读 proactive.discover.list + goal_id
        assertEquals(jsonOf("goal_id" to "g7"), dev.yoli.pam.ui.DiscoveryLogic.goalParams("g7"))
        assertEquals(R.string.pw_step_done, dev.yoli.pam.ui.PlanLogic.stepNoteRes("done"))
        assertEquals(R.string.pw_step_pending, dev.yoli.pam.ui.PlanLogic.stepNoteRes(null))
    }
}
