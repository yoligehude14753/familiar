// 3 步 Spotlight 导览（ui/FirstRunGuide.kt、ui/TourPreview.kt）的 Android 侧证据，四组断言：
//   ① 文案与数字：逐条与「计划第三节 WP-3 表格（= CONTRACT-1plusn §3.3）+ Web FIX-TOUR 的新文案」比对，
//      中文一份、英文键一一对应；分组名还要与数据源页真实分组 ds_pf_core 逐字相等，正文引用的状态词要与真实标签相等；
//   ② 门禁与步序：与 Web stepList 同一张表 —— 已连上本机/主机 + 非访客页 + 未完成才挂（**模型不是前置**，与 Web 同修），
//      严格 3 步（data_sources → goals → chat），chat 不写 answered，返回键 = 完成且 answered 保留；
//   ③ 预制数据零脏写：示例只活在 TourPreview（内存），页面代码除了第 1 步读 sources.list 不发任何写请求、也不再读 models.list；
//   ④ 落点：覆盖层挂在主脚手架上（不是新路由、不是新 Activity），收尾走 onboarding.complete 并交还阶段。
package dev.yoli.pam.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class FirstRunGuideTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    /** 资源文件里的 name → 文本（zh 在 main/res/values，en 在 global/res/values） */
    private fun strings(rel: String): Map<String, String> {
        val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(File(root, rel))
        val nodes = doc.getElementsByTagName("string")
        return (0 until nodes.length).associate { i ->
            val n = nodes.item(i)
            n.attributes.getNamedItem("name").nodeValue to n.textContent
        }
    }

    private val zh = strings("android/app/src/main/res/values/strings_guide.xml")
    private val en = strings("android/app/src/global/res/values/strings_guide.xml")

    /** 数据源页的真实平台分组（导览第 1 步那个分组名的真相源：DataSources.kt 的 PLATFORMS "core" → ds_pf_core） */
    private val zhDs = strings("android/app/src/main/res/values/strings_data_sources.xml")
    private val enDs = strings("android/app/src/global/res/values/strings_data_sources.xml")

    private fun zh1(key: String) = zh[key] ?: error("中文缺 $key")
    private fun en1(key: String) = en[key] ?: error("英文缺 $key")

    // ── ① 文案与数字：逐条与计划原文比对（照设计文档手写期望值，不由实现反推） ──

    @Test fun dataSourcesStepCopyIsVerbatimFromThePlan() {
        assertEquals("数据源", zh1("guide_ds_title"))
        assertFalse("guide_ds_intro" in zh || "guide_ds_intro" in en)
        // 手机可以连接远端的 Familiar。
        // 这一句必须与数据源页真实分组 ds_pf_core 逐字相等 —— 详见 guideGroupIsTheSameStringAsTheRealDataSourcesPageGroup
        assertEquals("你连接的 Familiar", zh1("guide_ds_group"))
        assertEquals("Connected Familiar", en1("guide_ds_group"))
        // 4 行 Agent 会话：名字 / 进度格式 / 更新时间 / 开关
        assertEquals("Claude Code 会话", zh1("guide_src_claude"))
        assertEquals("DSH 会话", zh1("guide_src_dsh"))
        assertEquals("Antigravity 会话", zh1("guide_src_antigravity"))
        assertEquals("Codex 会话", zh1("guide_src_codex"))
        assertEquals("已读 %1\$s 个会话，最早到 %2\$s", zh1("guide_src_progress_fmt"))
        assertEquals("更新于 %1\$s", zh1("guide_src_updated_fmt"))
        assertEquals("开", zh1("guide_src_on"))
        assertEquals("刚刚", zh1("guide_src_now"))
        assertEquals("3 分钟前", zh1("guide_src_3m"))
        assertEquals("12 分钟前", zh1("guide_src_12m"))
        assertEquals("今天 09:20", zh1("guide_src_today"))
        // 计划里的四组数字，一位不差
        assertEquals(
            listOf("1,280" to "2026-06", "690" to "2026-08", "310" to "2026-10", "240" to "2026-09"),
            TourPreview.SOURCES.map { it.sessions to it.since },
        )
        assertEquals(
            listOf("Claude Code 会话", "DSH 会话", "Antigravity 会话", "Codex 会话"),
            TourPreview.SOURCES.map { zh1(resName(it.name)) },
        )
        assertEquals("AI 工具会话", zh1("guide_heading_ds"))
        assertEquals("AI tool sessions", en1("guide_heading_ds"))
        assertEquals("常用 AI 工具的对话自动汇总", zh1("guide_body_ds"))
        assertEquals("Familiar automatically gathers conversations from the AI tools you use.", en1("guide_body_ds"))
    }

    @Test fun goalsStepCopyIsVerbatimFromThePlan() {
        assertEquals("从别的 AI 工具发现的", zh1("guide_goals_title"))
        assertEquals("正在做…", zh1("guide_goal_doing"))
        assertEquals("等你定", zh1("guide_goal_waiting"))
        assertEquals("从 %1\$s 发现 · %2\$s · %3\$s", zh1("guide_goal_handoff_fmt"))
        // 3 行 GoalRow：1 游戏 + 1 生活旅游 + 1 投资，tool / project / 月日照计划
        assertEquals(
            listOf("像素肉鸽数值与存档", "春节关西 6 天行程", "美股定投仓位复盘"),
            TourPreview.GOALS.map { zh1(resName(it.title)) },
        )
        assertEquals(
            listOf("Claude Code" to "pixel-rogue", "Antigravity" to "kansai-trip", "DSH" to "portfolio-2026"),
            TourPreview.GOALS.map { it.tool to it.project },
        )
        assertEquals(
            listOf("11月28日", "12月2日", "11月19日"),
            TourPreview.GOALS.map { zh1(resName(it.day)) },
        )
        // 状态：第 1、3 行「正在做…」，第 2 行「等你定」
        assertEquals(listOf(true, false, true), TourPreview.GOALS.map { it.doing })
        assertEquals("没做完接着做", zh1("guide_heading_goals"))
        assertEquals("Pick up where you left off", en1("guide_heading_goals"))
        assertEquals("上次停下的事会自动继续，需要确认时标「等你定」", zh1("guide_body_goals"))
        assertEquals("Work resumes automatically until a task is marked “Your call”.", en1("guide_body_goals"))
        // 正文引用的状态词须与真实目标页一致。
        val loopZh = strings("android/app/src/main/res/values/strings_loop.xml")
        val loopEn = strings("android/app/src/global/res/values/strings_loop.xml")
        assertTrue(
            "第 2 步正文要点到真实状态词「${loopZh["ls_waiting"]}」",
            zh1("guide_body_goals").contains(loopZh.getValue("ls_waiting")),
        )
        assertTrue(
            "en 正文要点到真实状态词「${loopEn["ls_waiting"]}」",
            en1("guide_body_goals").contains(loopEn.getValue("ls_waiting")),
        )
    }

    @Test fun chatStepCopyIsVerbatimFromThePlan() {
        assertEquals("mili", zh1("guide_chat_title"))
        assertEquals("mili", en1("guide_chat_title"))
        assertEquals("帮我整理一下我最近没做完的想法", zh1(resName(TourPreview.USER_BUBBLE)))
        assertEquals("Which tasks are still open?", en1(resName(TourPreview.USER_BUBBLE)))
        assertEquals("有 3 件事还没做完，关西行程等你确认。", zh1(resName(TourPreview.ASSISTANT_REPLY)))
        assertEquals("Two are underway and one needs your OK.", en1(resName(TourPreview.ASSISTANT_REPLY)))
        assertEquals(listOf("json", "html", "xlsx"), TourPreview.GOALS.map { it.ext })
        assertEquals(listOf(false, true, false), TourPreview.GOALS.map { it.ready })
        assertEquals(TourPreview.GOALS.filterNot { it.doing }, TourPreview.GOALS.filter { it.ready })
        assertEquals(
            listOf("第 11 轮数值模拟和存档测试进行中", "行程表已备好，等你确认", "正在拉取近 3 年的回测数据"),
            TourPreview.GOALS.map { zh1(resName(it.progress)) },
        )
        assertEquals(
            listOf("Round 11 of balance and save tests underway", "Itinerary ready for your approval", "Fetching 3 years of backtest data"),
            TourPreview.GOALS.map { en1(resName(it.progress)) },
        )
        assertEquals("消息", zh1("guide_chat_placeholder"))
        assertEquals("直接说就行", zh1("guide_heading_chat"))
        assertEquals("Just ask", en1("guide_heading_chat"))
        assertEquals("想查进度、改方向或派新任务，直接发消息", zh1("guide_body_chat"))
        assertEquals("Message me to check progress, change plans or start a task.", en1("guide_body_chat"))
        assertFalse((zh.keys + en.keys).any { it.matches(Regex("guide_chat_a[0-9]+")) })
        for (copy in zh.values + en.values) {
            assertFalse(Regex("示例|演示|仅用于展示|Sample|preview|这台电脑|这台机器|this computer|this machine|额度|unlimited", RegexOption.IGNORE_CASE).containsMatchIn(copy))
        }
    }

    @Test fun tourChromeCopyMatchesTheContract() {
        assertFalse("guide_done_note" in zh || "guide_done_note" in en)
        assertFalse("guide_sample" in zh || "guide_sample" in en)
        assertEquals("%1\$d/3", zh1("guide_step_fmt"))
        assertEquals("上一步", zh1("guide_back"))
        assertEquals("跳过", zh1("guide_skip"))
        assertEquals("下一步", zh1("guide_next"))
        assertEquals("开始使用", zh1("guide_start"))
        // 进度分母恒为 3（1/3、2/3、3/3）
        assertEquals(3, TourPreview.TOTAL)
        assertEquals("1/3", formatted(zh1("guide_step_fmt"), 1))
        assertEquals("2/3", formatted(zh1("guide_step_fmt"), 2))
        assertEquals("3/3", formatted(zh1("guide_step_fmt"), 3))
        assertEquals("%1\$d/3", en1("guide_step_fmt"))
    }

    private fun formatted(fmt: String, n: Int) = fmt.replace("%1\$d", n.toString())

    /**
     * 导览第 1 步那个分组名不是导览自带的词：Android 真相源是 ui/DataSources.kt 的 PLATFORMS
     * （`"core" to R.string.ds_pf_core`），导览只是另抄了一份 `guide_ds_group`。
     * 两份必须逐字相等，否则同一屏上第 1 步说一句、它指向的数据源页说另一句
     * （Web 侧是同一条断言：`TOUR_SOURCE_GROUP === groupSources([{platform:'core'}])[0].label`）。
     */
    @Test fun guideGroupIsTheSameStringAsTheRealDataSourcesPageGroup() {
        assertEquals("导览分组名必须等于数据源页真实分组（zh）", zhDs["ds_pf_core"], zh1("guide_ds_group"))
        assertEquals("导览分组名必须等于数据源页真实分组（en）", enDs["ds_pf_core"], en1("guide_ds_group"))
        assertEquals("你连接的 Familiar", zh1("guide_ds_group"))
        assertEquals("Connected Familiar", en1("guide_ds_group"))
        assertEquals("你连接的 Familiar", zhDs["ds_pf_core"])
        assertEquals("Connected Familiar", enDs["ds_pf_core"])
        // 真源头也接上：数据源页的分组表里 "core" 指着 ds_pf_core
        assertTrue(
            "DataSources.kt 的 PLATFORMS 要把 \"core\" 指向 ds_pf_core",
            "\"core\" to R.string.ds_pf_core" in src("java/dev/yoli/pam/ui/DataSources.kt"),
        )
    }

    /**
     * 用户可见文案的术语纪律（与 Web 的 firstRunGuide.test.ts / dataSources.test.ts 同一张表）：
     * 不出现「主机 / Core / 中继 / 本机核 / 配对码 / token」，要分设备就写「你连接的 Familiar」「其他设备」。
     * 导览三步是用户第一次看到的字，这里是最后一道闸。
     */
    @Test fun guideCopyHasNoInternalTerms() {
        val bannedZh = listOf("这台电脑", "主机", "中继", "本机核", "配对码", "接入码", "服务端", "数据空间", "Core", "token", "Token", "relay", "Relay")
        val zhUserFacing = zh.filterKeys { it.startsWith("guide_") } + mapOf("ds_pf_core" to zhDs.getValue("ds_pf_core"))
        for ((k, v) in zhUserFacing) {
            for (w in bannedZh) assertFalse("$k = 「$v」里出现了内部词「$w」", w in v)
        }
        val bannedEn = listOf("this computer", "host", "Host", "Core", "relay", "Relay", "token", "Token", "pairing code")
        val enUserFacing = en.filterKeys { it.startsWith("guide_") } + mapOf("ds_pf_core" to enDs.getValue("ds_pf_core"))
        for ((k, v) in enUserFacing) {
            for (w in bannedEn) assertFalse("$k = 「$v」里出现了内部词「$w」", w in v)
        }
        // 分组名单独再钉一次：它是这次用户点名的那个词的落点
        assertFalse("分组名里不许有「主机」", "主机" in zh1("guide_ds_group"))
        assertFalse("分组名 en 不许是 Familiar host", "host" in en1("guide_ds_group"))
    }

    /** 资源 id → 资源名（反射拿不到就报出来，避免比对悄悄跳过） */
    private fun resName(id: Int): String {
        val f = Class.forName("dev.yoli.pam.R\$string").getFields().firstOrNull { it.getInt(null) == id }
            ?: error("R.string 里没有 id=$id")
        return f.name
    }

    // ── ② 门禁与步序：与 Web stepList 同一张表 ──

    /**
     * 门禁只问三件事：已连上 && 非访客页 && 没完成过。
     *
     * **模型不是输入**（与 Web `gateOpen` 同一修，根因同一条）：旧表里那条 `modelsUsable === true` 让新装完、
     * 刚连上、还没配模型的人永远等不到引导 —— 只能看到模型门。这里钉住「模型没了也照样开」，
     * 模型门那侧由 ModelGateTest 守（它没被删，只是排在引导之后）。
     */
    @Test fun gatedOnlyWhenConnectedAndNotDoneOnAGuestPage() {
        val all = Guide.State(bound = true, guest = false, completed = false)
        assertTrue("门禁满足才挂", Guide.gated(all))
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(all))
        // 三条门，缺一条都不挂
        assertFalse("没连上本机/主机不出", Guide.gated(all.copy(bound = false)))
        assertFalse("访客页不出", Guide.gated(all.copy(guest = true)))
        assertFalse("完成过不再出", Guide.gated(all.copy(completed = true)))
        for (s in listOf(all.copy(bound = false), all.copy(guest = true), all.copy(completed = true))) {
            assertEquals("门禁没过时一步都不走：$s", emptyList<String>(), Guide.steps(s))
        }
        // 默认 State（聊天记录里最容易误用的写法）是「全都不满足」：不出导览
        assertEquals(emptyList<String>(), Guide.steps(Guide.State()))
    }

    @Test fun tourIsAlwaysTheFullThreeStepsBecauseV2HasNoMidWayResume() {
        // v2 不做中途续播（与 Web WP-3 同一口径）：answered 只给 Core 记账，不缩短这一轮 —— 中途关掉再从第 1 步来
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(setOf(Guide.DATA_SOURCES), completed = false))
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(setOf(Guide.DATA_SOURCES, Guide.GOALS), completed = false))
        // 别端将来加的步名不影响判定
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(setOf("future_step"), completed = false))
        // completed 之后一步都不出
        assertTrue(Guide.steps(Guide.ORDER.toSet(), completed = true).isEmpty())
        // 严格 3 步，上限也是 3
        assertEquals(3, Guide.MAX_STEPS)
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.ORDER)
        assertEquals("chat 不写 answered", listOf("data_sources", "goals"), Guide.ANSWERED)
    }

    @Test fun chatIsNotWrittenIntoAnswered() {
        val s = Guide.State(answered = setOf(Guide.DATA_SOURCES), completed = false, bound = true)
        val afterGoals = Guide.afterAnswer(s, Guide.GOALS)
        assertEquals(setOf("data_sources", "goals"), afterGoals.answered)
        // 第 3 步（chat）走完只调 onboarding.complete，不往 answered 里塞
        assertEquals("chat 不许写进 answered", afterGoals.answered, Guide.afterAnswer(afterGoals, Guide.CHAT).answered)
    }

    @Test fun stepNumbersFollowTheRoundList() {
        val steps = Guide.steps(Guide.State(bound = true))
        assertEquals(1, Guide.stepNo(steps, Guide.DATA_SOURCES))
        assertEquals(2, Guide.stepNo(steps, Guide.GOALS))
        assertEquals(3, Guide.stepNo(steps, Guide.CHAT))
        assertEquals("不在这一轮里返回 0", 0, Guide.stepNo(listOf(Guide.CHAT), Guide.DATA_SOURCES))
        // 看过第 1 步也还是 3 步：goals 仍是 2/3（不做中途续播，序号不缩水）
        assertEquals(2, Guide.stepNo(Guide.steps(setOf(Guide.DATA_SOURCES), completed = false), Guide.GOALS))
    }

    @Test fun backIsCompleteAndKeepsAnswered() {
        val s = Guide.State(answered = setOf(Guide.DATA_SOURCES), completed = false, bound = true)
        val after = Guide.afterBack(s)
        assertTrue("返回键 / 跳过 = 完成（completed=true）", after.completed)
        assertEquals("answered 一条不少", listOf(Guide.DATA_SOURCES), after.answered)
        assertTrue("之后再读一次不出导览", Guide.steps(s.copy(completed = true)).isEmpty())
        // 重新看一遍：completed 置回 false、answered 保留 → 又是完整 3 步（从第 1 步重来）
        val reopened = Guide.reopen(Guide.State(answered = setOf(Guide.DATA_SOURCES), completed = true, bound = true))
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(reopened))
    }

    @Test fun echoJudgeIsMonotonic() {
        val local = setOf(Guide.DATA_SOURCES, Guide.GOALS)
        for (incoming in listOf(setOf(Guide.DATA_SOURCES), local, emptySet<String>())) {
            assertEquals("$incoming 只是自己那几笔的回声", Guide.Update.ECHO, Guide.update(local, incoming, completed = false, replay = false))
        }
        assertEquals("别处冒出新步：重读对齐", Guide.Update.REALIGN, Guide.update(local, setOf(Guide.CHAT), completed = false, replay = false))
        assertEquals("别处已完成：立刻收起", Guide.Update.CLOSE, Guide.update(local, local, completed = true, replay = false))
        assertEquals("重看这一趟不因为别处 completed 收起", Guide.Update.ECHO, Guide.update(local, local, completed = true, replay = true))
    }

    @Test fun roundKeepsTheStepTheUserIsOn() {
        val round = GuideRound(Guide.steps(Guide.State(bound = true)))
        assertEquals(Guide.DATA_SOURCES, round.current)
        assertFalse("后面还有两步", round.next())
        assertEquals(Guide.GOALS, round.current)
        round.realign(listOf(Guide.GOALS, Guide.CHAT))
        assertEquals("当前这一步还在新列表里 → 对齐到它的新位置", Guide.GOALS, round.current)
        round.back()
        assertEquals(Guide.GOALS, round.current)
        round.clear()
        assertNull("收工之后迟到的推进不算", round.current)
        assertFalse(round.next())
    }

    // ── ③ 预制数据零脏写：示例只活在内存里 ──

    @Test fun previewDataNeverWritesToCore() {
        val preview = src("java/dev/yoli/pam/ui/TourPreview.kt")
        assertFalse("TourPreview 不许发任何 RPC", "client.request" in preview || "request(" in preview)
        assertFalse("TourPreview 不许碰存储（零脏写）", "SharedPreferences" in preview || ".store" in preview)
        val guide = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        // 页面代码里只剩一条读：第 1 步真实源优先的 sources.list。写请求（models.set / home.* / sources.set…）一条都不许有。
        // 门禁那条 models.list 随「模型不是前置」一起删了 —— 引导不再为了判定去问模型。
        val requests = Regex("""client\.request\("([^"]+)"""").findAll(guide).map { it.groupValues[1] }.toSet()
        assertEquals("导览只读这一条，没有任何写请求", setOf("sources.list"), requests)
        // 收尾只发 onboarding.complete（OnboardingApi 内部），示例数据随覆盖层卸载消失
        assertTrue("收尾调 onboarding.complete", "api.complete()" in guide)
        assertTrue("预制数据是内存态（remember/data class），不是落盘", "internal object TourPreview" in preview)
    }

    // ── ④ 落点与接线 ──

    @Test fun isAnOverlayOnTheShellNotARoute() {
        val s = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("返回键 / 手势要走 complete", "BackHandler" in s)
        assertTrue("@Composable 覆盖层", "fun FirstRunGuide(" in s)
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("主脚手架挂宿主（带整页回主聊天的回调）", "StartupOverlayHost(vm, onGoChat = { openChat(null) })" in m)
        assertTrue("宿主在引导阶段画这一层", "StartupOverlayLayer.Guide -> FirstRunGuide(" in src("java/dev/yoli/pam/ui/StartupOverlayHost.kt"))
        assertFalse("不新开 Activity", Regex("""class \w+\s*:\s*(Component)?Activity""").containsMatchIn(s))
        assertFalse("不自造路由", "NavHost" in s || "navController" in s)
        assertTrue("走既有 client，不新造调用栈", "OnboardingApi(g.client)" in s)
        // 三步各自的落点：顶栏页面名；收尾回到真实主聊天
        assertTrue("数据源页顶栏", "R.string.guide_ds_title" in s)
        assertTrue("目标页顶栏", "R.string.guide_goals_title" in s)
        assertTrue("聊天页顶栏", "R.string.guide_chat_title" in s)
        assertFalse("不显示轻标或读取说明", "guide_sample" in s || "guide_ds_intro" in s)
        assertTrue("收尾回到干净的主聊天（整页导航）", "onGoChat()" in s)
    }

    @Test fun everyStringShipsInBothLanguages() {
        assertEquals("中英两份键必须一一对应", zh.keys, en.keys)
        for (k in listOf(
            "guide_step_fmt", "guide_back", "guide_skip", "guide_next", "guide_start",
            "guide_ds_title", "guide_heading_ds", "guide_ds_group", "guide_body_ds",
            "guide_goals_title", "guide_heading_goals", "guide_goal_handoff_fmt", "guide_body_goals",
            "guide_card_pixel", "guide_card_kansai", "guide_card_portfolio",
            "guide_chat_title", "guide_chat_user", "guide_chat_reply", "guide_heading_chat", "guide_chat_placeholder", "guide_body_chat",
        )) {
            assertTrue("缺中文 $k", k in zh)
            assertTrue("缺英文 $k", k in en)
            assertTrue("$k 不该是空串", zh1(k).isNotBlank() && en1(k).isNotBlank())
        }
        // 源文件里引用的每个 R.string 都必须有键
        val used = Regex("R\\.string\\.(guide_[a-z_0-9]+)").findAll(src("java/dev/yoli/pam/ui/FirstRunGuide.kt"))
            .map { it.groupValues[1] }.toSet()
        assertEquals("有 R.string 没进资源文件", emptySet<String>(), used - zh.keys)
    }

    @Test fun fiveScreenGuideIsGone() {
        // 旧五屏（naming / connect / model / permissions / try）的屏与文案必须已经物理删除（修 D4：不再有二次确认弹窗）
        for (gone in listOf("guide_naming_title", "guide_connect_title", "guide_model_title", "guide_perm_title", "guide_try_title")) {
            assertFalse("旧五屏的 $gone 还在", gone in zh.keys)
        }
        val s = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        for (gone in listOf("NamingStep(", "ConnectStep(", "ModelStep(", "PermissionsStep(", "TryStep(")) {
            assertFalse("旧屏 $gone 还在", gone in s)
        }
        assertEquals("ONBOARDING 版本必须是 v2", 2, dev.yoli.pam.net.OnboardingState.VERSION)
        assertEquals(
            "v2 的 3 步与 Guide.ORDER 同一份",
            listOf("data_sources", "goals", "chat"),
            dev.yoli.pam.net.OnboardingState.KNOWN,
        )
    }

    // ── 锚点（lead 裁决 §7.2）：Android 的 testTag 与 Web 的 data-tour 同名 ──

    @Test fun anchorsUseTheSameStringsAsTheWebDataTourAttributes() {
        assertEquals("ds-agents", Guide.ANCHOR_DATA_SOURCES)
        assertEquals("goals-handoff", Guide.ANCHOR_GOALS)
        assertEquals("chat-aha", Guide.ANCHOR_CHAT)
        assertEquals("ds-agents", Guide.anchor(Guide.DATA_SOURCES))
        assertEquals("goals-handoff", Guide.anchor(Guide.GOALS))
        assertEquals("chat-aha", Guide.anchor(Guide.CHAT))
        assertEquals("没有锚点的步给空串", "", Guide.anchor("unknown"))
        // 三个锚点真的挂在页面对应位置上（Modifier.testTag(Guide.ANCHOR_*)）
        val s = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        for (a in listOf("ANCHOR_DATA_SOURCES", "ANCHOR_GOALS", "ANCHOR_CHAT")) {
            assertTrue("$a 没挂到页面上", "testTag(Guide.$a)" in s)
        }
    }

    @Test fun realSourcesWinOverThePreviewByTheSameRuleAsTheWeb() {
        val s = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        // 判定同一口径（WP-3 §8.1）：preview = 演示态 && sources 为空；有真实源就渲染真实列表（只读）
        assertTrue("第 1 步读 sources.list", "client.request(\"sources.list\")" in s)
        assertTrue("真实源优先", "if (real.isEmpty())" in s)
        assertTrue("真实行也走同一个真实 SourceRow（只读）", "SourceRow(row, onRead = {}, onForget = {}, locked = true)" in s)
        assertTrue("真实列表也看 platform=core", "it.platform == \"core\"" in s)
        // 真实行里不写回（没有 sources.set / forget）
        assertFalse("演示期间不许改用户的真实设置", "sources.set" in s || "sources.forget" in s)
    }

    // ── 跨端对照夹具（app/src/test/resources/guide_states_from_web.json，v2 3 步版） ──
    // 原来的 37 行 5 屏夹具随旧判定表一起删除（v2 下没有对应物）；这份是 3 步 + 三条门禁的矩阵，
    // 期望值手写在夹具里（照契约 §3.2 / §3.3），不由实现反推。旧夹具里的 `modelsUsable` 一列随
    // 「模型不是引导前置」这一修一起删掉（两端同改）；「没模型也照样开」由 modelsAreNotAPrecondition 单独钉。

    @Test fun matchesTheCrossEndFixtureOnTheSameStates() {
        val text = javaClass.getResourceAsStream("/guide_states_from_web.json")!!.bufferedReader().readText()
        val root = Json.parseToJsonElement(text).jsonObject
        assertEquals("夹具是 v2 的", 2, root["version"]!!.jsonPrimitive.int)
        val rows = root["rows"]!!.jsonArray
        assertEquals("9 行：三条门禁各一条 + 全过 + completed + answered 两种 + 别端步名 + 重看", 9, rows.size)
        for (el in rows) {
            val r = el.jsonObject
            val s = Guide.State(
                answered = r["answered"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet(),
                completed = r["completed"]!!.jsonPrimitive.boolean,
                bound = r["connected"]!!.jsonPrimitive.boolean,
                guest = r["guest"]!!.jsonPrimitive.boolean,
            )
            val expect = r["expect"]!!.jsonArray.map { it.jsonPrimitive.content }
            val why = r["why"]?.jsonPrimitive?.content ?: ""
            assertEquals("夹具这一行要一样（$why）", expect, Guide.steps(s))
        }
    }

    /**
     * 「没有可用模型也照样出引导」—— 这次与 Web 同修的正面证据（不是「删掉一条断言」，是新增一条行为断言）：
     * 门禁的三个输入（已连上 / 非访客页 / 未完成）齐了就出 3 步，模型在不在跟判定无关；
     * 模型门自己的判据（ModelGate.block）在不同文件里另测，一条都没松。
     */
    @Test fun modelsAreNotAPrecondition() {
        // 已连上 + 没完成 + 非访客页：这就是「装完连上、还没配模型」的那一刻
        val freshInstall = Guide.State(bound = true, guest = false, completed = false)
        assertTrue("这种状态必须挂引导", Guide.gated(freshInstall))
        assertEquals("而且是完整 3 步", listOf("data_sources", "goals", "chat"), Guide.steps(freshInstall))
        // 门禁判据里没有模型这一维：源码级钉住判据表达式，谁把 models.list 塞回前置这条立刻红
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("gated 只看已连上 / 非访客 / 未完成", "fun gated(s: State): Boolean = s.bound && !s.guest && !s.completed" in g)
        assertFalse("门禁这条路上不再读 models.list", "\"models.list\"" in g)
        // 反面对照：同一份状态里把三条门各破一条，仍然关门（说明删的是模型那一条，不是把门全拆了）
        assertFalse(Guide.gated(freshInstall.copy(bound = false)))
        assertFalse(Guide.gated(freshInstall.copy(guest = true)))
        assertFalse(Guide.gated(freshInstall.copy(completed = true)))
    }

    // ── lead 硬条件：三屏必须复用真实 Compose 组件（不许另画一套长得像的假行） ──

    @Test fun threeStepsReuseTheRealComponents() {
        val s = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        // 数据源行：真实 ui/DataSources.kt::SourceRow（locked = true + updatedText 覆盖更新文案，与 Web 给 SourceRow 加 locked 同口径）
        assertTrue("第 1 步复用真实 SourceRow", "SourceRow(row.dataSource(), onRead = {}, onForget = {}, updatedText = row.updatedText(), locked = true)" in s)
        assertTrue("真实源优先时也走同一个 SourceRow", "SourceRow(row, onRead = {}, onForget = {}, locked = true)" in s)
        // 目标行：真实 ui/GoalsScreen.kt::GoalRow（状态词/图标由真实 GoalStateLine 出）
        assertTrue("第 2 步复用真实 GoalRow（演示态再开 wrapState）", "GoalRow(row.goal(), subs = false, drag = null, onOpen = {}, meta = row.handoffLine(), locked = true, wrapState = true)" in s)
        // 聊天：真实 ui/ChatMessage.kt::MessageItem（interactive = false 关掉长按菜单 / 滑动回复 / 双击心情 / 选中）
        assertTrue("第 3 步复用真实 MessageItem（用户气泡）", "m = TourPreview.userMsg()" in s)
        assertTrue("第 3 步复用真实 MessageItem（Familiar 气泡）", "m = TourPreview.assistantMsg()" in s)
        val chat = s.substringAfter("private fun ChatTourStep(").substringBefore("private fun ")
        val anchor = chat.substringAfter("testTag(Guide.ANCHOR_CHAT)").substringBefore("    }\n    Spacer")
        assertTrue("用户提问和回复都在高光内", "TourPreview.userMsg()" in anchor && "TourPreview.assistantMsg()" in anchor)
        assertEquals(2, Regex("interactive = false").findAll(anchor).count())
        assertTrue("卡片复用相同目标与文件图标", "TourPreview.GOALS.forEach" in anchor && "FileBadge(row.ext)" in anchor)
        assertTrue("卡片显示目标标题、状态和网页类型", "tr(row.title)" in anchor && "tr(row.progress)" in anchor && "R.string.fc_type_site" in anchor)
        assertFalse("只读卡不挂载交互与请求", ".clickable" in anchor || "FileCard(" in anchor || ".request(" in anchor)
        // 以前手画的那几套「长得像」的行必须已经不在了
        for (gone in listOf("SourceRowPreview", "GoalRowPreview", "SourceRowLive")) {
            assertFalse("手画的行组件 $gone 还在", "private fun $gone(" in s)
        }
        // 真实组件确实提供 locked / interactive 这两个演示开关（源码级钉住，别被谁删掉）
        assertTrue("SourceRow 有 locked", "locked: Boolean = false" in src("java/dev/yoli/pam/ui/DataSources.kt"))
        assertTrue("SourceRow 有 updatedText", "updatedText: String? = null" in src("java/dev/yoli/pam/ui/DataSources.kt"))
        assertTrue("GoalRow 有 locked", "locked: Boolean = false" in src("java/dev/yoli/pam/ui/GoalsScreen.kt"))
        assertTrue("MessageItem 有 interactive", "interactive: Boolean = true" in src("java/dev/yoli/pam/ui/ChatMessage.kt"))
    }

    @Test fun statusWordsComeFromTheRealGoalStateLine() {
        // 计划表格里的「正在做…」「等你定」就是产品自己的状态词（真实组件取这两条资源），
        // 导览只承诺「和数据源/目标页说的是同一句话」，所以两边逐字相等。
        val loop = strings("android/app/src/main/res/values/strings_loop.xml")
        assertEquals("导览的「正在做…」必须等于真实状态词", loop["lp_running"], zh1("guide_goal_doing"))
        assertEquals("导览的「等你定」必须等于真实状态词", loop["ls_waiting"], zh1("guide_goal_waiting"))
        val loopEn = strings("android/app/src/global/res/values/strings_loop.xml")
        assertEquals("Working on it…", loopEn["lp_running"])
        assertEquals("Your call", loopEn["ls_waiting"])
        // 分组名是名词（其他 AI 工具 / Other AI tools），导览标题是句子（从别的 AI 工具发现的 / Found in other AI tools）：
        // 两边各自与 en 侧同一句对齐，不再要求「同一句」（那条断言与 global 文案本来就矛盾）
        assertEquals("其他 AI 工具", loop["lp_handoff_group"])
        assertEquals("Other AI tools", strings("android/app/src/global/res/values/strings_loop.xml")["lp_handoff_group"])
        assertEquals("从别的 AI 工具发现的", zh1("guide_goals_title"))
        // 出处那句的格式与真实格式化资源同一句（从 X 发现），后面接 project · 月日
        assertEquals(loop["ls_from_fmt"], "从 %1\$s 发现")
        assertEquals("从 %1\$s 发现 · %2\$s · %3\$s", zh1("guide_goal_handoff_fmt"))
    }

    @Test fun previewFixturesTakeTheRealShapes() {
        // 预制数据只产出真实组件要的形状：DataSource / Goal（JsonObject） / ChatMsg
        val p = src("java/dev/yoli/pam/ui/TourPreview.kt")
        assertTrue("数据源预制装成 DataSource", "fun dataSource(): DataSource" in p)
        assertTrue("目标预制装成 Goal JsonObject", "fun goal(): kotlinx.serialization.json.JsonObject" in p)
        assertTrue("聊天预制装成 ChatMsg", "fun userMsg(): ChatMsg" in p && "fun assistantMsg(): ChatMsg" in p)
        assertTrue("目标带真实 loop.display / handoff 形状", "\"loop\"" in p && "\"handoff\"" in p)
        assertTrue("等你定那行走 waiting_you", "waiting_you" in p)
        // 真实行靠它出状态：doing 走 running，停下走 done + waiting_you
        assertTrue("doing → running", "if (doing) \"running\" else \"done\"" in p)
    }

    // ── 复审必修（codex 逐行看合并 diff 抓到的那几条）────────────────────────

    @Test fun finishNavigatesToTheRealMainChatPage() {
        // #1：收尾不能只切会话 —— 从「设置 › 关于」点重看的人，撤掉快照后要真的回到主聊天 tab（清掉覆盖页）
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("导览吃一个「整页回主聊天」的回调", "onGoChat: () -> Unit" in g)
        assertTrue("收尾走整页导航，不是只切会话", "onGoChat()" in g)
        assertFalse("不许再只调 vm.openMain() 冒充整页导航", "runCatching { vm.openMain() }" in g)
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("宿主把回调透传给导览", "FirstRunGuide(vm, guide, replay, onGoChat = onGoChat)" in h)
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("主框架给的是完整主聊天导航（切 tab + 清覆盖页）", "StartupOverlayHost(vm, onGoChat = { openChat(null) })" in m)
    }

    @Test fun replayWithTheGateClosedDoesNotOpenAnEmptyTour() {
        // #2：重看请求 + 门禁没满足（没连上 / 访客页）时不许进 ShowingGuide —— 那样这一轮立刻 return，
        // 既不 onClosed 也不消费重看标记，之后条件齐了也永远不出。标记留着，等条件齐了那一次重读再开。
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("门禁空表时不推阶段", "isReplay && steps.isEmpty()" in h)
        assertTrue("那一次要留一行日志（不是静默死掉）", "等条件齐了再开" in h)
        // 空表的来源是 Guide.steps：门禁不满足（没连上 / 访客页）就是空
        assertEquals(emptyList<String>(), Guide.steps(Guide.State(answered = setOf(), completed = false, bound = false)))
        assertEquals(emptyList<String>(), Guide.steps(Guide.State(answered = setOf(), completed = false, bound = true, guest = true)))
    }

    @Test fun guideDoesNotWaitForModelsAnyMore() {
        // 与 Web 同一修：模型不再是引导的前置。三条证据：
        // ① 读状态的那一趟不再顺带读 models.list（少一个往返，新装完的人不用先等模型就绪）；
        // ② 探针不再订阅 models.updated（模型变化与引导判定无关，不该触发重读）；
        // ③ 真正需要重读的时机一个不少：换连接、首读失败重试、设置里点「重新看一遍」。
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertFalse("读引导状态不再读 models.list", "\"models.list\"" in g)
        assertFalse("不再借 ReadyChecks 判模型", "ReadyChecks" in g)
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertFalse("探针不再订阅 models.updated", "\"models.updated\"" in h)
        assertTrue("换连接会重读", "LaunchedEffect(conn, attempt, replays, soft)" in h)
        assertTrue("重看请求会重读", "val replays by GuideReplay.pending" in h)
        // 状态机那条「补起来」的路还在：比如重看请求撞上还没连上，连上之后重读要能把导览叫回来
        assertEquals(
            StartupOverlayPhase.ShowingGuide,
            StartupOverlay.next(StartupOverlayPhase.Ready, StartupOverlayEvent.GuideResolved(true), keepAliveNeeded = false),
        )
        assertEquals(
            "没有步要看时不允许被重读拉进导览",
            StartupOverlayPhase.Ready,
            StartupOverlay.next(StartupOverlayPhase.Ready, StartupOverlayEvent.GuideResolved(false), keepAliveNeeded = false),
        )
        assertEquals(
            StartupOverlayPhase.ShowingGuide,
            StartupOverlay.next(StartupOverlayPhase.ShowingPermGuide, StartupOverlayEvent.GuideResolved(true), keepAliveNeeded = false),
        )
        // 走完一次之后不许被自己的重读重新弹一遍
        assertTrue("收工过就不再自开", "!isReplay && closedOnce" in h)
    }

    @Test fun overlayIsInertAndTheRealChatIsNotMarkedSeen() {
        // P1-c：导览挂着时真实聊天不能被操作，也不能写已读（那会被标成「已读」的是用户没看过的会话）
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        // 拦在 Main pass 且只吃「没被别人处理掉」的手势：真机实测用 Initial pass 全量 consume 会把导览
        // 自己的「跳过 / 上一步 / 下一步」一起吃掉（气泡点不动、导览卡在第 1 步），所以这里钉住修好后的写法。
        assertTrue("全屏拦指针（Main pass + 只吃未消费的）", "PointerEventPass.Main" in g && "it.isConsumed" in g && "it.consume()" in g)
        assertTrue("别退回 Initial pass（会吃掉导览自己的按钮）", "PointerEventPass.Initial" !in g)
        assertTrue("导览期间按拍清焦点（外接键盘聚焦不到底部输入框）", "focus.clearFocus()" in g)
        assertTrue("挂载时进入导览态", "TourActive.enter()" in g)
        assertTrue("卸下时把挂起的已读补上", "TourActive.exit()" in g && "vm.markSeen()" in g)
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("真实页面在导览期间退出无障碍语义树", "if (tourOn) Modifier.clearAndSetSemantics {}" in m)
        val vm = src("java/dev/yoli/pam/ui/ChatViewModel.kt")
        assertTrue("markSeen 在导览期间不写 Core", "if (TourActive.on.value) { TourActive.pendingSeen = true; return }" in vm)
        // 纯逻辑：进入 / 退出与补写语义
        TourActive.enter()
        assertTrue("挂着时是导览态", TourActive.on.value)
        TourActive.pendingSeen = true
        assertTrue("卸下时告诉调用方要补一次已读", TourActive.exit())
        assertFalse("退出后不再是导览态", TourActive.on.value)
        assertFalse("补过一次就清掉", TourActive.pendingSeen)
        assertFalse("没挂起过就不用补", run { TourActive.enter(); TourActive.exit() })
    }

    // ── P1（K20 真机）：Activity 重建（插拔硬件键盘 / 旋屏 / 分屏 / 切输入法）不能把导览打回 1/3 ──

    @Test fun roundRestoresTheStepAfterRecreation() {
        // 重建 = 同一个 saveable 状态里重新构造一轮：步号从 [start] 恢复，进度 / 上一步位置都不变
        val order = Guide.ORDER
        val live = GuideRound(order)
        live.next(); live.next() // 走到 3/3
        assertEquals(Guide.CHAT, live.current)
        val savedOrder = live.steps.joinToString(",")
        val savedIdx = live.idx

        val restored = GuideRound(tourOrderOf(savedOrder), savedIdx) // Activity 重建后的那一轮
        assertEquals("重建后还是同一屏", Guide.CHAT, restored.current)
        assertEquals("进度还是 3/3，不是又回到 1/3", 3, Guide.stepNo(restored.steps, restored.current!!))
        assertEquals("「上一步」还在（idx 没归零）", 2, restored.idx)

        // 第 2 步重建也一样
        val mid = GuideRound(order)
        mid.next()
        val back = GuideRound(tourOrderOf(mid.steps.joinToString(",")), mid.idx)
        assertEquals(Guide.GOALS, back.current)
        assertEquals(2, Guide.stepNo(back.steps, back.current!!))

        // 步序解析：空串 = 进程被杀（没有实例状态）→ 一轮空表，调用方立刻 return，下次按 Core 重新算
        assertEquals(emptyList<String>(), tourOrderOf(""))
        assertEquals(Guide.ORDER, tourOrderOf("data_sources,goals,chat"))
        // 越界的 idx 被夹在最后一屏（步序变短 / savedIdx 比列表长时也不会崩）
        val clamped = GuideRound(order, 99)
        assertEquals(order.size - 1, clamped.idx)
        assertEquals(Guide.CHAT, clamped.current)
        assertEquals("空步序时 idx 归 0，current 为 null（调用方立刻 return）", null, GuideRound(emptyList(), 5).current)
    }

    @Test fun stepNumberIsKeptInRememberSaveableNotInRemember() {
        // K20 真机实测：硬件键盘接入 / 移除 → Activity 重建 → 以前只剩 remember 里的一份步号，直接回到 1/3
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("步序跨重建保存", "var savedOrder by rememberSaveable { mutableStateOf(Guide.steps(initial).joinToString(\",\")) }" in g)
        assertTrue("步号跨重建保存", "var savedIdx by rememberSaveable { mutableStateOf(0) }" in g)
        assertTrue("round 按 saveable 的两格恢复", "GuideRound(tourOrderOf(savedOrder), savedIdx)" in g)
        assertTrue("游标一动就写回 saveable", "LaunchedEffect(round.idx, round.steps)" in g)
        assertFalse("不许再只从 remember 起一轮（那会打回第 1 步）", "remember { GuideRound(Guide.steps(initial)) }" in g)
        // 重建 ≠ 续播：进程被杀时没有实例状态，仍按 Core 重新算（v2 口径不变）
        assertTrue("边界写在代码里", "进程被杀仍从第 1 步" in g)
    }

    // ── P3（K20 真机 1080×2340 + 大字号）：第 2 步的出处三段都要看得见，不许被单行省略号截掉 ──

    @Test fun tourGoalStateLineWrapsInsteadOfEllipsizing() {
        // 只影响导览演示行：真实目标页的行高规范不动（GoalRow / GoalStateLine 的默认值仍是单行省略）
        val parts = src("java/dev/yoli/pam/ui/GoalParts.kt")
        val wrapBranch = parts.substringAfter("if (wrap) {").substringBefore("return")
        assertTrue("演示态允许换行", "softWrap = true" in wrapBranch)
        assertTrue("最多两行", "maxLines = 2" in wrapBranch)
        assertTrue("不截断（Clip，不是 Ellipsis）", "overflow = TextOverflow.Clip" in wrapBranch)
        assertFalse("换行分支里不许出现省略号", "TextOverflow.Ellipsis" in wrapBranch)
        assertTrue("真实页默认仍是单行省略", "wrap: Boolean = false" in parts)
        val goals = src("java/dev/yoli/pam/ui/GoalsScreen.kt")
        assertTrue("真实目标页不传这个开关", "GoalRow(" in goals && "wrapState: Boolean = false" in goals)
        assertTrue("只有导览传它", "wrapState = true" in src("java/dev/yoli/pam/ui/FirstRunGuide.kt"))
        assertTrue("状态行把开关透下去", "GoalStateLine(goal, note, wrap = wrapState)" in goals)
    }

    @Test fun theThreeHandoffLinesFitTheTwoLineBudget() {
        // 计划原文那三句（与 zh 资源逐字一致），最长 39 字：换行成两行放得下，别再把 project / 日期截掉
        val plan = listOf(
            "从 Claude Code 发现 · pixel-rogue · 11月28日",
            "从 Antigravity 发现 · kansai-trip · 12月2日",
            "从 DSH 发现 · portfolio-2026 · 11月19日",
        )
        for (line in plan) {
            assertTrue("「$line」有 ${line.length} 字，超过两行预算 ${TOUR_NOTE_MAX_CHARS}：换行策略要重新选", line.length <= TOUR_NOTE_MAX_CHARS)
        }
        // 真机截断的样子（旧实现）：单行省略号；现在这三句都不该再走到那条路
        assertTrue("最长的一句是 Claude Code 那条", plan.maxByOrNull { it.length }!!.length <= TOUR_NOTE_MAX_CHARS)
        // 与资源里的格式串对得上（三段都还在）
        assertEquals("从 %1\$s 发现 · %2\$s · %3\$s", zh1("guide_goal_handoff_fmt"))
    }
}
