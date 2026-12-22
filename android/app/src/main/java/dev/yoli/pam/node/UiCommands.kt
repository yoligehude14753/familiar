// 应用内界面遥控（照 Muse hatch_app_commands，muse-android 逆向 §1.5）：Core 发 ui.navigate.<页面>，App 在前台时跳到 Familiar 已有的那一页。
// 用法：NodeExecutor.modules 里的 UiCommands()（命令随 node.register 上报）。命令把 UiRequest 放进 UiRemote.requests，
// MainScaffold 收集后落到现有导航（tab / 覆盖页 / openChat / vm.newSide），再把结果交回 ack。后台时 Android 不许拉起界面，只发通知、回 opened=false。
package dev.yoli.pam.node

import dev.yoli.pam.AppLock
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import dev.yoli.pam.ui.MemFile
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject

/** 一次跳转请求：target 是去掉 ui.navigate. 前缀的页面名；ack 由 MainScaffold 交回结果（不是 data class：StateFlow 按实例比较，两次同样的跳转也各算一次） */
class UiRequest(val target: String, val args: JsonObject, val nonce: Long) {
    val ack = CompletableDeferred<JsonObject>()
}

object UiRemote {
    val requests = MutableStateFlow<UiRequest?>(null)
    /** 正在显示的 MainScaffold 个数（MainScaffold 进出组合时加减，主线程写）：0 = 主界面没起来（首启引导页等），请求没人接 */
    @Volatile var attached = 0

    /** 给模型看的结果：offModule 不为空 = 那一页所属的功能模块关着，用户看到的是「功能已关闭」页 */
    fun result(screen: String, offModule: String?, opened: Boolean = true, message: String? = null): JsonObject {
        val locked = AppLock.locked.value
        return jsonOf(
            "opened" to (opened && offModule == null),
            "screen" to screen,
            "module_off" to offModule,
            "app_locked" to locked,
            "message" to (message
                ?: offModule?.let { "这一页所属的功能模块「$it」关着，用户看到的是「功能已关闭」提示页；要用的话请用户到 设置 › 关于 › 开发者选项 › 功能模块 里打开" }
                ?: if (locked) "已跳转，但应用锁开着，用户解锁后才看得到这一页" else null),
        )
    }
}

class UiCommands : CommandModule {
    /** 一页：name 是 ui.navigate. 之后的部分；required 是必填参数 */
    private class Screen(val name: String, val description: String, val required: Map<String, Arg> = emptyMap(), val optional: Map<String, Arg> = emptyMap())

    companion object {
        private const val PREFIX = "ui.navigate."
        /** 等 MainScaffold 处理完的上限（命令 timeout 10 s，留余量给回传） */
        private const val ACK_MS = 4_000L

        private val MODE = mapOf("mode" to str("只支持 perform（默认）：直接跳到那一页。Familiar 没有高亮 / 渲染建议模式，传别的值会回 invalid_params"))
        private const val COMMON = "只在 Familiar 在手机前台时能跳；在后台时 Android 不允许拉起界面，会回 opened=false、reason=app_in_background 并给用户发一条通知，" +
            "这时请用户打开 Familiar 后再试，不要反复重试。结果：opened 是否跳到了、screen 目标页、module_off 该页所属功能模块关着时是模块 id（用户看到的是「功能已关闭」页）、" +
            "app_locked 应用锁是否开着（开着时跳转照做，用户解锁后才看得到）、message 补充说明。只在用户要你打开某一页、或看那一页对用户明显有帮助时用，不要在用户没要求时随手切页。"

        private val ALL = listOf(
            Screen("chat", "打开主要聊天（主线程会话）。不需要参数。"),
            Screen("chat.session", "打开某个会话：旁聊、Bot 私聊、群聊都用这个。session_id 是会话 ID（来自会话列表或聊天记录里的 session_id）；传主聊天的 ID 等同 ui.navigate.chat。" +
                "不检查会话是否存在：ID 不对时用户会看到空的会话页。", mapOf("session_id" to str("要打开的会话 ID"))),
            Screen("thread.create", "开一个新旁聊（side chat）的草稿页，用户输入第一句后才真正建会话。可选 text 预填进输入框（不会自动发出，用户自己点发送）。",
                optional = mapOf("text" to str("预填进新旁聊输入框的文字（可选，不会自动发送）"))),
            Screen("thread.search", "打开应用内搜索页并按 query 搜索（会话、旁聊、动态、点子、目标、产物、记忆一起搜）。search 模块关着时 module_off=search。",
                mapOf("query" to str("搜索词"))),
            Screen("library", "打开产物 tab（助手做过的文件、文档、图片列表）。Familiar 的资料库就是产物页，和 ui.navigate.artifacts 落到同一页。"),
            Screen("artifacts", "打开产物 tab（助手做过的文件、文档、图片列表）。"),
            Screen("library.item", "打开某个产物的预览页。item_id 是产物 ID（artifact_id）。不检查是否存在：ID 不对时预览页会提示打不开。",
                mapOf("item_id" to str("产物 ID（artifact_id）"))),
            Screen("ideas", "点子不再单独一页：打开目标 tab，点子在「主动发现」的「建议」栏。goals 模块关着时 module_off=goals。"),
            Screen("feed", "打开动态 tab（每日期刊 + 动态流）。feed 模块关着时 module_off=feed。"),
            Screen("feed.unit", "打开动态 tab 并滚到某一条、闪一下。unit_id 是动态单条 ID。feed 模块关着时 module_off=feed。",
                mapOf("unit_id" to str("动态单条 ID（unit_id）"))),
            Screen("goals", "打开目标 tab（追踪的事、定时任务、用户目标都在这一页）。goals 模块关着时 module_off=goals。"),
            Screen("settings", "打开设置首页。"),
            Screen("settings.identity", "打开助手的「身份」（IDENTITY.md：名字、形象、说话方式），在 记忆 › 性格与身份 下面。"),
            Screen("memory", "打开记忆首页（关于你、长期记忆、人物、性格与身份）。"),
            Screen("memory.item", "打开某一份记忆。path 是工作区里的记忆路径：USER.md、MEMORY.md、SOUL.md、IDENTITY.md、AGENTS.md、TOOLS.md 打开对应文件；" +
                "people/<slug>.md 打开人物页、groups/<slug>.md 打开圈子页" +
                "（relationships 模块关着时 module_off=relationships）；GOALS.md 打开目标 tab。前面带不带 memory/ 都行。别的路径回 invalid_params。",
                mapOf("path" to str("记忆路径，例如 MEMORY.md、people/<slug>.md"))),
            Screen("scheduled.tasks", "打开定时任务列表：Familiar 的定时任务在目标 tab 的「追踪」组里，落到目标 tab。goals 模块关着时 module_off=goals。"),
            Screen("scheduled.task", "打开某个定时任务的详情。task_id 是任务 ID（job_id）。落在目标 tab 上打开详情；goals 模块关着时 module_off=goals。",
                mapOf("task_id" to str("定时任务 ID（job_id）"))),
            Screen("back", "相当于用户按一次返回：关抽屉 → 关当前覆盖页回上一级 → 回到跳出前的页面 → 旁聊回主聊天 → 别的 tab 回聊天 tab。" +
                "已经在主聊天、没有可返回的时回 opened=false。"),
        )

        private val MEM_FILES = MemFile.entries.associateBy { it.core.lowercase() }
        private val SLUG = Regex("^[A-Za-z0-9._\\-\\p{L}]+$")

        /** memory.item 的 path → (kind, key)：kind = file（key 是 MemFile 名）/ person / group（key 是 slug）/ goals；不认识回 null */
        fun memoryTarget(path: String): Pair<String, String>? {
            val p = path.trim().trimStart('/').removePrefix("memory/").removeSuffix(".md")
            if (p.isEmpty()) return null
            if (!p.contains('/')) {
                if (p.equals("GOALS", ignoreCase = true)) return "goals" to ""
                return MEM_FILES[p.lowercase()]?.let { "file" to it.name }
            }
            val (dir, rest) = p.substringBefore('/') to p.substringAfter('/')
            if (rest.isEmpty() || rest.contains('/')) return null
            return when (dir) {
                "people" -> rest.takeIf { SLUG.matches(it) }?.let { "person" to it }
                "groups" -> rest.takeIf { SLUG.matches(it) }?.let { "group" to it }
                else -> null
            }
        }
    }

    override val specs: List<CommandSpec> = ALL.map { s ->
        CommandSpec(PREFIX + s.name, s.description + " " + COMMON, required = s.required, optional = s.optional + MODE)
    }

    private val byName = ALL.associateBy { it.name }

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject {
        val target = command.removePrefix(PREFIX)
        val screen = byName[target] ?: invalid("不支持的页面：$target")
        val mode = p.str("mode")?.takeIf { it.isNotBlank() } ?: "perform"
        if (mode != "perform") invalid("mode 只支持 perform，收到的是 $mode")
        for (k in screen.required.keys) if (p.str(k).isNullOrBlank()) invalid("缺少 $k")
        if (target == "memory.item" && memoryTarget(p.str("path")!!) == null)
            invalid("path 不认识：${p.str("path")}。支持 USER.md、MEMORY.md、SOUL.md、IDENTITY.md、AGENTS.md、TOOLS.md、GOALS.md、people/<slug>.md、groups/<slug>.md")

        if (!x.isForeground()) {
            // 后台拉不起界面（Android 10+ 后台启动限制）；通知只能打开 App，带不了落点，所以不排队跳转，让模型等用户打开后重试
            val shown = x.notifier.canAsk()
            if (shown) x.notifier.nodeNotify(tr(R.string.nd_ui_bg_title), tr(R.string.nd_ui_bg_body), cls = "blocked")
            return jsonOf(
                "opened" to false, "screen" to target, "reason" to "app_in_background", "notified" to shown,
                "message" to if (shown) "Familiar 在后台，Android 不允许后台拉起界面；已给用户发通知，请用户打开 Familiar 后再调一次这个命令" else "Familiar 在后台且通知被关掉，用户看不到提示；请用户自己打开 Familiar 后再试",
            )
        }
        if (UiRemote.attached == 0)
            return jsonOf("opened" to false, "screen" to target, "reason" to "main_ui_not_ready", "message" to "Familiar 在前台但主界面还没显示（首次引导页等），等用户进到主界面后再试")

        val r = UiRequest(target, p, System.nanoTime())
        UiRemote.requests.value = r
        return withTimeoutOrNull(ACK_MS) { r.ack.await() } ?: run {
            UiRemote.requests.compareAndSet(r, null)
            jsonOf("opened" to false, "screen" to target, "reason" to "timeout", "message" to "主界面没有及时响应这次跳转，可以再试一次")
        }
    }
}
