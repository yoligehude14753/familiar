// 「本地算力」项（计划 6.2 / D5）的纯逻辑证据：设置 › 模型 › `+ 添加模型来源` 在 API 服务商列表之后多出「本地算力」，
// 点进去按 models.engine_plan 给的三件事（装得动 / 已经在跑 / 装不了）说人话，并且**高配机不锁死**。
// 怎么跑（android 下）：JAVA_HOME="…/jbr/Contents/Home" ./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.ModelsLocalComputeTest'
// 需要：无（纯 JVM；不连 Core）。
package dev.yoli.pam.ui

import dev.yoli.pam.L
import dev.yoli.pam.R
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File

class ModelsLocalComputeTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    private fun plan(json: String): JsonObject = Json.parseToJsonElement(json) as JsonObject

    /** 纯逻辑里的 tr() 要 Context：单测没有 Context（tr 回空串），断言只看拼装出来的结构 */
    @Before fun setUp() {
        L.app = null
    }

    @After fun tearDown() {
        L.app = null
    }

    @Test fun canInstallFollowsTheEnginePlanBecauseThereIsNoInstallableField() {
        // 装得动：ok 且引擎没在跑、没装完
        assertTrue(LocalEngineLogic.canInstall(plan("""{"ok":true,"minutes":9,"disk_need_gb":4}""")))
        // 已经在跑：不推安装（改推「接上」）
        assertFalse(LocalEngineLogic.canInstall(plan("""{"ok":true,"already_running":true}""")))
        assertTrue(LocalEngineLogic.running(plan("""{"ok":true,"already_running":true}""")))
        // 装完了：也按「已经在跑」处理
        assertFalse(LocalEngineLogic.canInstall(plan("""{"ok":true,"progress":{"state":"done"}}""")))
        assertTrue(LocalEngineLogic.running(plan("""{"ok":true,"progress":{"state":"done"}}""")))
        // 正在装 / 装失败：仍然给按钮（失败要能重试，边下边继续）
        assertTrue(LocalEngineLogic.canInstall(plan("""{"ok":false,"progress":{"state":"running"}}""")))
        assertTrue(LocalEngineLogic.canInstall(plan("""{"ok":false,"progress":{"state":"failed"}}""")))
        // 装不了：ok=false 且没进度
        assertFalse(LocalEngineLogic.canInstall(plan("""{"ok":false,"reason":"这块显卡要先自己准备模型文件"}""")))
        assertFalse("旧 Core 没有 engine_plan（null）也不许推安装", LocalEngineLogic.canInstall(null))
    }

    @Test fun installFailureUsesLocalCopyEvenWhenHostReturnsRawDetails() {
        val disk = plan("""{"ok":false,"fail_code":"disk","reason":"raw error","fail_text":"look at /tmp/install.log"}""")
        assertEquals(R.string.mdl_install_disk, LocalEngineLogic.unavailableRes(disk))
        assertEquals(R.string.mdl_install_network, LocalEngineLogic.unavailableRes(plan("""{"fail_code":"network"}""")))
        assertEquals(R.string.mdl_install_failed, LocalEngineLogic.unavailableRes(plan("""{"state":"failed","text":"exit 5"}""")))
        assertEquals(R.string.mdl_local_unavailable, LocalEngineLogic.unavailableRes(plan("""{"ok":false}""")))
        assertEquals(R.string.mdl_local_unavailable, LocalEngineLogic.unavailableRes(null))
    }

    @Test fun gbHasNoTrailingZero() {
        assertEquals("4", LocalEngineLogic.trimGb(4.0))
        assertEquals("4.5", LocalEngineLogic.trimGb(4.5))
        assertEquals("0", LocalEngineLogic.trimGb(0.0))
    }

    // ── 6.2：位置与不锁死（源码守卫） ─────────────────────────────────────

    @Test fun localComputeFollowsTheApiProviderList() {
        val s = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        // 「本地算力」这个选项在服务商预设之后（API 列表后），不是挤在最前面
        val presetsAt = s.indexOf("presets.forEach { p ->")
        val localAt = s.indexOf("ModelChoice(tr(R.string.mdl_local)")
        assertTrue("本地算力选项要在 API 服务商之后", presetsAt in 0 until localAt)
        assertTrue("点「本地算力」走自己的面板", "preset == LOCAL" in s && "LocalComputePanel(" in s)
        assertTrue("选项文案两个语言都有", "mdl_local" in src("java/dev/yoli/pam/ui/ModelsScreen.kt"))
    }

    @Test fun highEndMachineIsNotLockedIn() {
        val s = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        // D5：主推安装的同时，面板里永远留着「用朋友的算力链接 / 填我自己的 API Key」两条路
        assertTrue("留算力链接这条路", "R.string.mdl_local_share" in s && "onPick(SHARE)" in s)
        assertTrue("留 API Key 这条路", "R.string.mdl_local_key" in s && "onPick(\"custom\")" in s)
        // 安装走真契约：engine_plan / engine_install / engine_progress / discover / adopt，都不新造 RPC
        for (rpc in listOf("models.engine_plan", "models.engine_install", "models.engine_progress", "models.discover", "models.adopt")) {
            assertTrue("缺 $rpc", rpc in s)
        }
        // 进度轮询 5 s 一次（同 Web INSTALL_POLL_MS），不自己算时间
        assertTrue("轮询间隔 5 s", "5_000" in s)
    }

    @Test fun stringsShipInBothLanguages() {
        fun keys(rel: String) = Regex("""<string name="([a-z_0-9]+)"""")
            .findAll(File(root, rel).readText()).map { it.groupValues[1] }.toSet()
        val zh = keys("android/app/src/main/res/values/strings_models.xml")
        val en = keys("android/app/src/global/res/values/strings_models.xml")
        assertEquals("中英两份键必须一一对应", zh, en)
        for (k in listOf(
            "mdl_local", "mdl_local_desc", "mdl_local_install", "mdl_local_install_fmt", "mdl_local_installing",
            "mdl_local_retry", "mdl_local_attach", "mdl_local_unavailable", "mdl_local_alt", "mdl_local_share", "mdl_local_key",
        )) {
            assertTrue("缺 $k", k in zh)
        }
    }

    // ── 复审必修 ────────────────────────────────────────────────────────

    @Test fun alreadyRunningIsConnectableNotUnavailable() {
        // #3：{ok:true, already_running:true} 或 progress.state=done 时 canInstall 为 false，
        // 旧分支条件里没有 running(plan) → 直接掉到「这台机器装不了本机引擎」，可下面明明列出了在跑的引擎。
        val running = plan("""{"ok":true,"already_running":true}""")
        assertFalse("已在跑：不推安装", LocalEngineLogic.canInstall(running))
        assertTrue("已在跑：是「接上」这一态", LocalEngineLogic.running(running))
        val done = plan("""{"ok":true,"progress":{"state":"done"}}""")
        assertFalse(LocalEngineLogic.canInstall(done))
        assertTrue(LocalEngineLogic.running(done))
        val src = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        assertTrue("面板按 running 单独分支", "LocalEngineLogic.running(plan) && !LocalEngineLogic.canInstall(plan)" in src)
        assertTrue("那一支说「接上就能用」", "R.string.mdl_local_running" in src)
        // 真不可装（没显卡 / 磁盘不够）仍然说原因
        val blocked = plan("""{"ok":false,"fail_code":"gpu_unsupported"}""")
        assertFalse(LocalEngineLogic.canInstall(blocked))
        assertFalse("不可装不是 running", LocalEngineLogic.running(blocked))
        assertEquals(R.string.mdl_install_gpu, LocalEngineLogic.unavailableRes(blocked))
    }

    @Test fun installAndAdoptDoNotShareOneBusyFlag() {
        // #4：共用 busy 时，接入一个已发现的引擎也会启动安装轮询；上一轮进度是 done/failed 时第一拍就清掉 busy，
        // adopt 还没回来就能重复提交，界面还错报「正在安装」。
        val src = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        assertTrue("安装态独立", "var installing by remember { mutableStateOf(false) }" in src)
        assertTrue("接入态独立", "var adopting by remember { mutableStateOf(false) }" in src)
        assertTrue("轮询只跟 installing 走", "LaunchedEffect(installing)" in src)
        assertFalse("不再用单个 busy 驱动安装", "LaunchedEffect(busy)" in src)
        assertTrue("adopt 自己防重入", "if (adopting || installing) return" in src)
    }

    @Test fun resumedInstallKeepsPollingInsteadOfFreezing() {
        // P1-e：进面板时 Core 说还在装（progress.state=running）：接着轮询，否则按钮一直禁点、用户永远看到「正在安装」
        val src = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        assertTrue("running 把安装态打开", "if (progress?.str(\"state\") == \"running\") installing = true" in src)
        assertTrue("装完用最新 plan 重算", "models.engine_plan\", timeoutMs = 60_000) }.onSuccess { plan = it" in src)
        assertTrue("装完把本机引擎列出来", src.split("models.discover").size > 2)
    }

    @Test fun presetDefaultsDoNotLeakAcrossLocalCompute() {
        // P1-d：选 OpenAI → 本地算力 → DeepSeek，旧实现里「上一个预设」查不到（preset == local）→ 默认地址 / 模型还是 OpenAI 的
        val openai = PresetPick.Defaults("https://api.openai.com/v1", "gpt-5.5")
        val deepseek = PresetPick.Defaults("https://api.deepseek.com/v1", "deepseek-chat")
        // 没手改过（等于上一个预设的默认值）→ 跟着换
        assertEquals(deepseek.baseUrl to deepseek.model, PresetPick.next(openai.baseUrl, openai.model, openai, deepseek))
        // 手改过 → 原样保留
        assertEquals("https://my.gateway/v1" to "my-model", PresetPick.next("https://my.gateway/v1", "my-model", openai, deepseek))
        // 切到本地算力后字段被清空（pickNonApi）→ 再切 API 预设按新预设重算
        assertEquals(deepseek.baseUrl to deepseek.model, PresetPick.next("", "", openai, deepseek))
        // 上一个预设未知（null）且字段为空 → 也给新预设的默认值
        assertEquals(deepseek.baseUrl to deepseek.model, PresetPick.next("", "", null, deepseek))
        assertTrue("空值算没手改过", PresetPick.untouched(" ", openai))
        assertFalse("等于旧默认值也算没手改过", PresetPick.next(openai.model, openai.model, openai, deepseek).second == openai.model)
        // 源码：记住最后一个 API 预设 + 切非 API 选项清空未编辑字段
        val src = src("java/dev/yoli/pam/ui/ModelsScreen.kt")
        assertTrue("记住最后一个 API 预设", "var lastApi by remember { mutableStateOf(\"\") }" in src)
        assertTrue("切本地算力走 pickNonApi", "pickNonApi(LOCAL)" in src)
    }
}
