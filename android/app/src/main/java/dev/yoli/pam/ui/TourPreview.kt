// 3 步导览里的**临时预制效果**（只活在内存里，绝不写 Core DB / kv：CONTRACT-1plusn §2.5「预览数据零脏写」）。
//
// 与 Web 的 web/src/lib/tourPreview.ts 是同一份内容：文案与数字逐字取自计划第三节 WP-3 表格，
// 任何改动都必须同时出现在 Web 与 Android 两份实现里（单测 FirstRunGuideTest 把这里的值逐条与计划原文比对）。
//
// 这里只产出**真实组件要的数据形状**，不画任何东西：
//   · 数据源行 → `DataSource`（喂 `ui/DataSources.kt` 的真实 `SourceRow(locked = true)`）
//   · 目标行   → `JsonObject`（喂 `ui/GoalsScreen.kt` 的真实 `GoalRow(locked = true)`，状态词与图标由真实 `GoalStateLine` 出）
//   · 聊天气泡 → `ChatMsg`（喂 `ui/ChatMessage.kt` 的真实 `MessageItem(interactive = false)`）
// 这样两端都是「真实组件 + 预制数据」，差别只在渲染容器（Web 在真页面里注入，Android 在覆盖层里渲染同款组件树）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

internal object TourPreview {
    /** 第 1 步：4 行数据源。数字照计划（Claude Code 1,280 / DSH 690 / Antigravity 310 / Codex 240） */
    data class SourceRow(val name: Int, val sessions: String, val since: String, val updated: Int) {
        /** 装成真实 `DataSource`：progressText 用两端约定的导览格式（`已读 N 个会话，最早到 YYYY-MM`），真实行原样显示 */
        fun dataSource(): DataSource = DataSource(
            source = "agent_runtime.agent",
            platform = "core",
            origin = "agent_runtime:agent",
            label = tr(name),
            state = "idle",              // → SourceStatus.Idle：真实行不会多出一行「正在读 / 上次没读成」
            permission = "not_required",
            readEnabled = true,          // 开关是「开」
            lastSyncedAt = null,         // 更新时间走 updatedText（导览文案）
            items = 0, observations = 0, pending = 0, progress = null,
            progressText = tr(R.string.guide_src_progress_fmt, sessions, since),
        )

        /** 「更新于 刚刚 / 3 分钟前 / …」：导览逐字文案（真实页写「最近更新 …」，那是页面文案，不是导览文案） */
        fun updatedText(): String = tr(R.string.guide_src_updated_fmt, tr(updated))
    }

    val SOURCES: List<SourceRow> = listOf(
        SourceRow(R.string.guide_src_claude, "1,280", "2026-06", R.string.guide_src_now),
        SourceRow(R.string.guide_src_dsh, "690", "2026-08", R.string.guide_src_3m),
        SourceRow(R.string.guide_src_antigravity, "310", "2026-10", R.string.guide_src_12m),
        SourceRow(R.string.guide_src_codex, "240", "2026-09", R.string.guide_src_today),
    )

    /**
     * 第 2 步：3 行目标（1 游戏 + 1 生活旅游 + 1 投资）。
     * [doing] = 正在推进（真实 `GoalStateLine` 走 `lp_running`「正在做…」）；false = 已停下、等你定（走 `ls_waiting`「等你定」）。
     */
    data class GoalRow(val title: Int, val doing: Boolean, val tool: String, val project: String, val day: Int) {
        /** 装成真实 `Goal`（`goals.list` 的行形状）：有 loop.display 才有状态词，有 loop.handoff 才有出处 */
        fun goal(): kotlinx.serialization.json.JsonObject = buildJsonObject {
            put("goal_id", "tour-" + project)
            put("title", tr(title))
            put("status", "active")
            put("origin", "agent_history") // = 从别的 AI 工具接过来的（LoopLogic.isHandoff）
            put("loop", buildJsonObject {
                put("display", buildJsonObject {
                    put("on", doing)                     // 持续推进开着 → GoalStateLine 出 LoopText.line 的状态词
                    put("state", if (doing) "running" else "done")
                    put("waiting_you", !doing)           // 已停下、等你定（lead §7.6 的形状）
                })
                put("handoff", buildJsonObject {
                    put("tool", tool)
                    put("project", project)
                    put("since", dayOf(project))         // 摘要行的日期（真实格式化函数按语言出 11月28日 / Nov 28）
                })
            })
        }

        /** 出处那一句（真实格式化：`从 X 发现 · project · 月日`）；与计划表格逐字一致，单测钉住 */
        fun handoffLine(): String = tr(R.string.guide_goal_handoff_fmt, tool, project, tr(day))
    }

    val GOALS: List<GoalRow> = listOf(
        GoalRow(R.string.guide_goal_1, true, "Claude Code", "pixel-rogue", R.string.guide_goal_day_1),
        GoalRow(R.string.guide_goal_2, false, "Antigravity", "kansai-trip", R.string.guide_goal_day_2),
        GoalRow(R.string.guide_goal_3, true, "DSH", "portfolio-2026", R.string.guide_goal_day_3),
    )

    /** 目标上记的「接过来的那天」（毫秒）：只给真实 loop.handoff 用（界面上的日期走 [GoalRow.day] 那份文案） */
    fun dayOf(project: String): Long {
        val (m, d) = when (project) {
            "pixel-rogue" -> 11 to 28
            "kansai-trip" -> 12 to 2
            else -> 11 to 19
        }
        return java.time.LocalDate.of(2026, m, d).atStartOfDay(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
    }

    /** 第 3 步：1 条用户气泡 + 1 条 Familiar 气泡（5 段，逐字照抄计划） */
    val USER_BUBBLE: Int = R.string.guide_chat_user
    val ASSISTANT_PARAGRAPHS: List<Int> = listOf(
        R.string.guide_chat_a1, R.string.guide_chat_a2, R.string.guide_chat_a3,
        R.string.guide_chat_a4, R.string.guide_chat_a5,
    )

    /** 装成真实 `ChatMsg`（喂真实 MessageItem）：一段一段之间空行，跟真实回复的段落排版一致 */
    fun userMsg(): ChatMsg = ChatMsg(id = "tour-user", role = "user", text = tr(USER_BUBBLE))

    fun assistantMsg(): ChatMsg = ChatMsg(
        id = "tour-assistant", role = "assistant",
        text = ASSISTANT_PARAGRAPHS.joinToString("\n\n") { tr(it) },
    )

    /** 三步各自的进度分母（严格 3 步，`1/3`…`3/3`） */
    val TOTAL: Int get() = Guide.ORDER.size
}
