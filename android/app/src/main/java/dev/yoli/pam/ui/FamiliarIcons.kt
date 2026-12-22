// 由 design/icons/gen_icons.py 生成，不要手改；加图标：在 design/icons/manifest.tsv 加一行再跑脚本。见 docs/design/icons.md。
// 图标集：Lucide（ISC，版本见 design/icons/LUCIDE_VERSION）+ 少量同规则自绘；24 网格，描边 1.75，圆头圆角。
// 用法：Icon(FamiliarIcons.chat, desc, tint = Muse.text)；尺寸只用 16 / 20 / 24 dp，点按区域至少 44dp。
package dev.yoli.pam.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.unit.dp

object FamiliarIcons {
    /** 主要聊天 tab、搜索分组、点子来源、首次引导 */
    val chat: ImageVector by lazy { build("chat", false, false, "M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719") }
    val chatFilled: ImageVector by lazy { build("chat.filled", true, false, "M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719") }
    /** 动态 tab、搜索分组、点子来源、首次引导、动态空状态 */
    val feed: ImageVector by lazy { build("feed", false, false, "M15 18h-5", "M18 14h-8", "M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-4 0v-9a2 2 0 0 1 2-2h2", "M11 6h6a1 1 0 0 1 1 1v2a1 1 0 0 1 -1 1h-6a1 1 0 0 1 -1 -1v-2a1 1 0 0 1 1 -1Z") }
    val feedFilled: ImageVector by lazy { build("feed.filled", true, false, "M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v5H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2Z M10.25 5.25h7.5v5.5h-7.5Z M9.5 12.75h9v2.5h-9Z M9.5 16.75h6v2.5h-6Z") }
    /** 点子 tab、搜索分组 */
    val idea: ImageVector by lazy { build("idea", false, false, "M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5", "M9 18h6", "M10 22h4") }
    val ideaFilled: ImageVector by lazy { build("idea.filled", true, false, "M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5", "M9 18h6", "M10 22h4") }
    /** 目标 tab、搜索分组、点子来源（Muse 目标 tab 是方框勾） */
    val goal: ImageVector by lazy { build("goal", false, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z", "m16 9-5.5 5.5L8 12") }
    val goalFilled: ImageVector by lazy { build("goal.filled", true, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M6.87 13.13L10.5 16.76L17.13 10.13L14.87 7.87L10.5 12.24L9.13 10.87Z") }
    /** 产物 tab（Muse 资源库 tab 是 2×2 四形状：菱形、三角、圆、方块）、搜索分组 */
    val artifact: ImageVector by lazy { build("artifact", false, false, "M7 3L10.5 6.5L7 10L3.5 6.5Z", "M17 3.2L20.8 10H13.2Z", "M3.5 17a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0Z", "M15 13.5h4a1.5 1.5 0 0 1 1.5 1.5v4a1.5 1.5 0 0 1 -1.5 1.5h-4a1.5 1.5 0 0 1 -1.5 -1.5v-4a1.5 1.5 0 0 1 1.5 -1.5Z") }
    val artifactFilled: ImageVector by lazy { build("artifact.filled", true, false, "M7 3L10.5 6.5L7 10L3.5 6.5Z", "M17 3.2L20.8 10H13.2Z", "M3.5 17a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0Z", "M15 13.5h4a1.5 1.5 0 0 1 1.5 1.5v4a1.5 1.5 0 0 1 -1.5 1.5h-4a1.5 1.5 0 0 1 -1.5 -1.5v-4a1.5 1.5 0 0 1 1.5 -1.5Z") }
    /** 日记、点子默认来源 */
    val diary: ImageVector by lazy { build("diary", false, false, "M2 6h4", "M2 10h4", "M2 14h4", "M2 18h4", "M6 2h12a2 2 0 0 1 2 2v16a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-16a2 2 0 0 1 2 -2Z", "M16 2v20") }
    val diaryFilled: ImageVector by lazy { build("diary.filled", true, false, "M2 6h4", "M2 10h4", "M2 14h4", "M2 18h4", "M6 2h8.5v20H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Z", "M17.5 2h.5a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2h-.5Z") }
    /** 设置「记忆」行（memory-ui E01） */
    val memory: ImageVector by lazy { build("memory", false, false, "M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20", "M8.62 9.8A2.25 2.25 0 1 1 12 6.836a2.25 2.25 0 1 1 3.38 2.966l-2.626 2.856a.998.998 0 0 1-1.507 0z") }
    /** 旁聊（搜索分组） */
    val side: ImageVector by lazy { build("side", false, false, "M16 10a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 14.286V4a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z", "M20 9a2 2 0 0 1 2 2v10.286a.71.71 0 0 1-1.212.502l-2.202-2.202A2 2 0 0 0 17.172 19H10a2 2 0 0 1-2-2v-1") }
    /** 顶栏会话列表（Muse 两横线） */
    val menu: ImageVector by lazy { build("menu", false, false, "M5 9h14", "M5 15h14") }
    /** ⋯ 更多 */
    val more: ImageVector by lazy { build("more", false, false, "M11 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M18 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M4 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z") }
    /** 文件卡菜单 */
    val moreVertical: ImageVector by lazy { build("more-vertical", false, false, "M11 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M11 5a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M11 19a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z") }
    /** 设置 */
    val settings: ImageVector by lazy { build("settings", false, false, "M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915", "M9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z") }
    /** 搜索 */
    val search: ImageVector by lazy { build("search", false, false, "m21 21-4.34-4.34", "M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0Z") }
    /** 搜索无结果 */
    val searchOff: ImageVector by lazy { build("search-off", false, false, "m13.5 8.5-5 5", "m8.5 8.5 5 5", "M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0Z", "m21 21-4.3-4.3") }
    /** 最近搜索 */
    val history: ImageVector by lazy { build("history", false, false, "M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8", "M3 3v5h5", "M12 7v5l4 2") }
    /** 新建旁聊 */
    val compose: ImageVector by lazy { build("compose", false, false, "M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7", "M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z") }
    /** 编辑、改写 */
    val edit: ImageVector by lazy { build("edit", false, false, "M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z", "m15 5 4 4") }
    /** 新增、附件菜单 */
    val plus: ImageVector by lazy { build("plus", false, false, "M5 12h14", "M12 5v14") }
    /** 减少数量 */
    val minus: ImageVector by lazy { build("minus", false, false, "M5 12h14") }
    /** 关闭、拒绝 */
    val close: ImageVector by lazy { build("close", false, false, "M18 6 6 18", "m6 6 12 12") }
    /** 完成、批准、已选 */
    val check: ImageVector by lazy { build("check", false, false, "M20 6 9 17l-5-5") }
    /** 返回 */
    val back: ImageVector by lazy { build("back", false, true, "m15 18-6-6 6-6") }
    /** 进入下一级（列表行右箭头） */
    val chev: ImageVector by lazy { build("chev", false, true, "m9 18 6-6-6-6") }
    /** 展开、折叠 */
    val expand: ImageVector by lazy { build("expand", false, false, "m6 9 6 6 6-6") }
    /** 下载、跳到最新 */
    val down: ImageVector by lazy { build("down", false, false, "M12 5v14", "m19 12-7 7-7-7") }
    /** 发送消息 */
    val send: ImageVector by lazy { build("send", false, false, "m5 12 7-7 7 7", "M12 19V5") }
    /** 停止回复 */
    val stop: ImageVector by lazy { build("stop", false, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z") }
    val stopFilled: ImageVector by lazy { build("stop.filled", true, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z") }
    /** 赞、多来点这种 */
    val like: ImageVector by lazy { build("like", false, false, "M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z", "M7 10v12") }
    val likeFilled: ImageVector by lazy { build("like.filled", true, false, "M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z", "M7 10v12") }
    /** 踩、少来点这种 */
    val dislike: ImageVector by lazy { build("dislike", false, false, "M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z", "M17 14V2") }
    val dislikeFilled: ImageVector by lazy { build("dislike.filled", true, false, "M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z", "M17 14V2") }
    /** 喜欢、健康类目标 */
    val heart: ImageVector by lazy { build("heart", false, false, "M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5") }
    val heartFilled: ImageVector by lazy { build("heart.filled", true, false, "M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5") }
    /** 回复消息 */
    val reply: ImageVector by lazy { build("reply", false, true, "M20 18v-2a4 4 0 0 0-4-4H4", "m9 17-5-5 5-5") }
    /** 复制 */
    val copy: ImageVector by lazy { build("copy", false, false, "M10 8h10a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-10a2 2 0 0 1 -2 -2v-10a2 2 0 0 1 2 -2Z", "M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2") }
    /** 重新生成、刷新 */
    val refresh: ImageVector by lazy { build("refresh", false, false, "M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8", "M21 3v5h-5", "M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16", "M8 16H3v5") }
    /** 重试 */
    val retry: ImageVector by lazy { build("retry", false, false, "M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8", "M3 3v5h5") }
    /** 撤销、恢复 */
    val undo: ImageVector by lazy { build("undo", false, true, "M9 14 4 9l5-5", "M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11") }
    /** 删除 */
    val trash: ImageVector by lazy { build("trash", false, false, "M10 11v6", "M14 11v6", "M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6", "M3 6h18", "M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2") }
    /** 归档 */
    val archive: ImageVector by lazy { build("archive", false, false, "M3 3h18a1 1 0 0 1 1 1v3a1 1 0 0 1 -1 1h-18a1 1 0 0 1 -1 -1v-3a1 1 0 0 1 1 -1Z", "M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8", "M10 12h4") }
    /** 取消归档 */
    val unarchive: ImageVector by lazy { build("unarchive", false, false, "M3 3h18a1 1 0 0 1 1 1v3a1 1 0 0 1 -1 1h-18a1 1 0 0 1 -1 -1v-3a1 1 0 0 1 1 -1Z", "M4 8v11a2 2 0 0 0 2 2h2", "M20 8v11a2 2 0 0 1-2 2h-2", "m9 15 3-3 3 3", "M12 12v9") }
    /** 置顶 */
    val pin: ImageVector by lazy { build("pin", false, false, "M12 17v5", "M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z") }
    /** 分享文件 */
    val share: ImageVector by lazy { build("share", false, false, "M15 5a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z", "M3 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z", "M15 19a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z", "M8.59 13.51L15.42 17.49", "M15.41 6.51L8.59 10.49") }
    /** 在外部打开 */
    val ext: ImageVector by lazy { build("ext", false, false, "M15 3h6v6", "M10 14 21 3", "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6") }
    /** 链接 */
    val link: ImageVector by lazy { build("link", false, false, "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71", "M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71") }
    /** 附件 */
    val clip: ImageVector by lazy { build("clip", false, false, "m16 6-8.414 8.586a2 2 0 0 0 2.829 2.829l8.414-8.586a4 4 0 1 0-5.657-5.657l-8.379 8.551a6 6 0 1 0 8.485 8.485l8.379-8.551") }
    /** 图片 */
    val image: ImageVector by lazy { build("image", false, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z", "M7 9a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z", "m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21") }
    /** 文档、产物默认 */
    val file: ImageVector by lazy { build("file", false, false, "M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z", "M14 2v5a1 1 0 0 0 1 1h5", "M10 9H8", "M16 13H8", "M16 17H8") }
    /** 简报、邮件 */
    val letter: ImageVector by lazy { build("letter", false, false, "m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7", "M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-16a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z") }
    /** 清单 */
    val list: ImageVector by lazy { build("list", false, false, "M3 5h.01", "M3 12h.01", "M3 19h.01", "M8 5h13", "M8 12h13", "M8 19h13") }
    /** 网页、网络来源 */
    val globe: ImageVector by lazy { build("globe", false, false, "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z", "M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20", "M2 12h20") }
    /** 本设备、设备来源、设备页电脑 */
    val monitor: ImageVector by lazy { build("monitor", false, false, "M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-16a2 2 0 0 1 -2 -2v-10a2 2 0 0 1 2 -2Z", "M8 21L16 21", "M12 17L12 21") }
    /** 设备页手机 */
    val phone: ImageVector by lazy { build("phone", false, false, "M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1 -2 2h-10a2 2 0 0 1 -2 -2v-16a2 2 0 0 1 2 -2Z", "M12 18h.01") }
    /** 效率类目标 */
    val laptop: ImageVector by lazy { build("laptop", false, false, "M18 5a2 2 0 0 1 2 2v8.526a2 2 0 0 0 .212.897l1.068 2.127a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45l1.068-2.127A2 2 0 0 0 4 15.526V7a2 2 0 0 1 2-2z", "M20.054 15.987H3.946") }
    /** 网格视图 */
    val grid: ImageVector by lazy { build("grid", false, false, "M4 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M15 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M15 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M4 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z") }
    /** 列表视图 */
    val rows: ImageVector by lazy { build("rows", false, false, "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z", "M21 9H3", "M21 15H3") }
    /** 目标页折叠行「再显示 N 项」的点阵 */
    val grip: ImageVector by lazy { build("grip", false, false, "M8 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M8 5a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M8 19a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M14 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M14 5a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z", "M14 19a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z") }
    /** 时间、定时、过期 */
    val clock: ImageVector by lazy { build("clock", false, false, "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z", "M12 6v6l4 2") }
    /** 心跳任务、可见 */
    val eye: ImageVector by lazy { build("eye", false, false, "M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0", "M9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z") }
    /** 出错、警告 */
    val warn: ImageVector by lazy { build("warn", false, false, "m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3", "M12 9v4", "M12 17h.01") }
    /** 连接断开 */
    val cloudOff: ImageVector by lazy { build("cloud-off", false, false, "M10.94 5.274A7 7 0 0 1 15.71 10h1.79a4.5 4.5 0 0 1 4.222 6.057", "M18.796 18.81A4.5 4.5 0 0 1 17.5 19H9A7 7 0 0 1 5.79 5.78", "m2 2 20 20") }
    /** 权限、安全 */
    val shield: ImageVector by lazy { build("shield", false, false, "M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z") }
    /** 工具、代码 */
    val tool: ImageVector by lazy { build("tool", false, false, "M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.106-3.105c.32-.322.863-.22.983.218a6 6 0 0 1-8.259 7.057l-7.91 7.91a1 1 0 0 1-2.999-3l7.91-7.91a6 6 0 0 1 7.057-8.259c.438.12.54.662.219.984z") }
    /** AI 生成 */
    val sparkle: ImageVector by lazy { build("sparkle", false, false, "M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z", "M20 2v4", "M22 4h-4", "M2 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z") }
    /** 灵感入口、聊天操作与灵感详情 */
    val inspiration: ImageVector by lazy { build("inspiration", false, false, "M10 4C10.5 9.3 13.7 12.5 19 13C13.7 13.5 10.5 16.7 10 22C9.5 16.7 6.3 13.5 1 13C6.3 12.5 9.5 9.3 10 4Z", "M19 1C19.2 3.2 20.8 4.8 23 5C20.8 5.2 19.2 6.8 19 9C18.8 6.8 17.2 5.2 15 5C17.2 4.8 18.8 3.2 19 1Z") }
    val inspirationFilled: ImageVector by lazy { build("inspiration.filled", true, false, "M10 4C10.5 9.3 13.7 12.5 19 13C13.7 13.5 10.5 16.7 10 22C9.5 16.7 6.3 13.5 1 13C6.3 12.5 9.5 9.3 10 4Z", "M19 1C19.2 3.2 20.8 4.8 23 5C20.8 5.2 19.2 6.8 19 9C18.8 6.8 17.2 5.2 15 5C17.2 4.8 18.8 3.2 19 1Z") }
    /** 设为默认助手 */
    val assistant: ImageVector by lazy { build("assistant", false, false, "M12 8V4H8", "M6 8h12a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-8a2 2 0 0 1 2 -2Z", "M2 14h2", "M20 14h2", "M15 13v2", "M9 13v2") }
    /** 深色 */
    val moon: ImageVector by lazy { build("moon", false, false, "M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401") }
    /** 播放 */
    val play: ImageVector by lazy { build("play", false, false, "M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z") }
    val playFilled: ImageVector by lazy { build("play.filled", true, false, "M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z") }
    /** 引用 */
    val quote: ImageVector by lazy { build("quote", false, false, "M16 3a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2 1 1 0 0 1 1 1v1a2 2 0 0 1-2 2 1 1 0 0 0-1 1v2a1 1 0 0 0 1 1 6 6 0 0 0 6-6V5a2 2 0 0 0-2-2z", "M5 3a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2 1 1 0 0 1 1 1v1a2 2 0 0 1-2 2 1 1 0 0 0-1 1v2a1 1 0 0 0 1 1 6 6 0 0 0 6-6V5a2 2 0 0 0-2-2z") }
    /** 讨论 */
    val discuss: ImageVector by lazy { build("discuss", false, false, "M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z", "M7 11h10", "M7 15h6", "M7 7h8") }
    /** 快捷键提示 */
    val cmd: ImageVector by lazy { build("cmd", false, false, "M15 6v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3") }
    /** 付款审批 */
    val cart: ImageVector by lazy { build("cart", false, false, "m2.05 2.05 1.099-.028a1 1 0 0 1 1.008.815l2.69 14.347A1 1 0 0 0 7.83 18H18", "M4.563 5h16.435a1 1 0 0 1 .981 1.204l-1.026 6.226A2 2 0 0 1 18.962 14H6.25", "M16 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z", "M6 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z") }
    /** 对外发送审批 */
    val plane: ImageVector by lazy { build("plane", false, false, "M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z", "m21.854 2.147-10.94 10.939") }
    /** 心情、表情回应 */
    val emoji: ImageVector by lazy { build("emoji", false, false, "M15 10V9", "M16.472 15a6 6 0 01-8.943 0", "M9 10V9", "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z") }
    /** 单人头像（账号卡没设称呼时） */
    val user: ImageVector by lazy { build("user", false, false, "M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2", "M8 7a4 4 0 1 0 8 0a4 4 0 1 0 -8 0Z") }
    /** 人际关系类目标 */
    val people: ImageVector by lazy { build("people", false, false, "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2", "M16 3.128a4 4 0 0 1 0 7.744", "M22 21v-2a4 4 0 0 0-3-3.87", "M5 7a4 4 0 1 0 8 0a4 4 0 1 0 -8 0Z") }
    /** 钱包与金融 */
    val wallet: ImageVector by lazy { build("wallet", false, false, "M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1 M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4") }
    /** 金融类目标 */
    val dollar: ImageVector by lazy { build("dollar", false, false, "M12 3v18", "M17 5H9.5a1 1 0 000 7h5a1 1 0 010 7H6") }
    /** 事业类目标 */
    val building: ImageVector by lazy { build("building", false, false, "M10 12h4", "M10 8h4", "M14 21v-3a2 2 0 0 0-4 0v3", "M6 10H4a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-2", "M6 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16") }
    /** 兴趣类目标 */
    val palette: ImageVector by lazy { build("palette", false, false, "M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8z", "M13 6.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z", "M17 10.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z", "M6 12.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z", "M8 7.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z") }
    /** 其他类目标（Muse 同心双环） */
    val ring: ImageVector by lazy { build("ring", false, false, "M3 12a9 9 0 1 0 18 0a9 9 0 1 0 -18 0Z", "M7 12a5 5 0 1 0 10 0a5 5 0 1 0 -10 0Z") }
    /** 新版本已就绪 */
    val update: ImageVector by lazy { build("update", false, false, "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z", "m16 12-4-4-4 4", "M12 16V8") }
    /** 连接器（设置根页） */
    val plug: ImageVector by lazy { build("plug", false, false, "M12 22v-5", "M15 8V2", "M17 8a1 1 0 0 1 1 1v4a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V9a1 1 0 0 1 1-1z", "M9 8V2") }
    /** 通知（设置根页） */
    val bell: ImageVector by lazy { build("bell", false, false, "M10.268 21a2 2 0 0 0 3.464 0", "M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326") }
    /** 应用锁（设置根页） */
    val lock: ImageVector by lazy { build("lock", false, false, "M5 11h14a2 2 0 0 1 2 2v7a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-7a2 2 0 0 1 2 -2Z", "M7 11V7a5 5 0 0 1 10 0v4") }
    /** 关于（设置根页）；报告问题改用 flag */
    val info: ImageVector by lazy { build("info", false, false, "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z", "M12 16v-4", "M12 8h.01") }
    /** 日历连接器 */
    val calendar: ImageVector by lazy { build("calendar", false, false, "M8 2v3", "M16 2v3", "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z", "M3 9h18") }
    /** 输入栏语音输入入口（chat-composer） */
    val mic: ImageVector by lazy { build("mic", false, false, "M12 19v3", "M19 10v2a7 7 0 0 1-14 0v-2", "M12 2h0a3 3 0 0 1 3 3v7a3 3 0 0 1 -3 3h0a3 3 0 0 1 -3 -3v-7a3 3 0 0 1 3 -3Z") }
    /** 外观（设置根页） */
    val contrast: ImageVector by lazy { build("contrast", false, false, "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z", "M12 18a6 6 0 0 0 0-12v12z") }
    /** 产物类型：幻灯片 */
    val slides: ImageVector by lazy { build("slides", false, false, "M5 4h14a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-8a2 2 0 0 1 2 -2Z", "M12 16v4", "M8 20h8", "M7 9h6", "M7 12h4") }
    /** 产物类型：表格 */
    val table: ImageVector by lazy { build("table", false, false, "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z", "M3 10h18", "M3 15h18", "M9 4v16") }
    /** 产物类型：代码 */
    val code: ImageVector by lazy { build("code", false, false, "m8 7-5 5 5 5", "m16 7 5 5-5 5", "m13.5 5-3 14") }
    /** 产物类型：PDF */
    val pdf: ImageVector by lazy { build("pdf", false, false, "M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8l6 6v12a2 2 0 0 1-2 2z", "M14 2v6h6", "M8 13h8", "M8 17h5") }
    /** 设置 > 权限：位置（settings-permissions） */
    val mapPin: ImageVector by lazy { build("map-pin", false, false, "M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0", "M9 10a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z") }
    /** 设置 > 权限：后台运行（settings-permissions） */
    val battery: ImageVector by lazy { build("battery", false, false, "M4 7h12a2 2 0 0 1 2 2v6a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-6a2 2 0 0 1 2 -2Z", "M22 11v2") }
    /** 设置 > 权限：自启动（settings-permissions） */
    val power: ImageVector by lazy { build("power", false, false, "M12 2v10", "M18.4 6.6a9 9 0 1 1-12.77.04") }
    /** 浏览器查看器控制中弹出软键盘（Android，browser-ui BU-16） */
    val keyboard: ImageVector by lazy { build("keyboard", false, false, "M10 8h.01", "M12 12h.01", "M14 8h.01", "M16 12h.01", "M18 8h.01", "M6 8h.01", "M7 16h10", "M8 12h.01", "M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-16a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z") }
    /** 被屏蔽的文件夹（设置 > 权限） */
    val folder: ImageVector by lazy { build("folder", false, false, "M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z") }
    /** 连接器（设置根页，Muse 四宫格） */
    val grid4: ImageVector by lazy { build("grid4", false, false, "M4 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M15 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M15 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z", "M4 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z") }
    /** 权限（设置根页，Muse 手形） */
    val hand: ImageVector by lazy { build("hand", false, false, "M18 11V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2", "M14 10V4a2 2 0 0 0-2-2a2 2 0 0 0-2 2v2", "M10 10.5V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2v8", "M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15") }
    /** 设备（设置根页，Muse 手机加眼镜） */
    val deviceGlasses: ImageVector by lazy { build("device-glasses", false, false, "M4.5 2h6a1.5 1.5 0 0 1 1.5 1.5v12a1.5 1.5 0 0 1 -1.5 1.5h-6a1.5 1.5 0 0 1 -1.5 -1.5v-12a1.5 1.5 0 0 1 1.5 -1.5Z", "M7.5 14h.01", "M8.5 19a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0Z", "M16.5 19a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0Z", "M13.5 19c.5-.7 2.5-.7 3 0", "M21.5 18.5 20.6 15") }
    /** 外观（设置根页，Muse 刷子） */
    val brush: ImageVector by lazy { build("brush", false, false, "m11 10 3 3", "M6.5 21A3.5 3.5 0 1 0 3 17.5a2.62 2.62 0 0 1-.708 1.792A1 1 0 0 0 3 21z", "M9.969 17.031 21.378 5.624a1 1 0 0 0-3.002-3.002L6.967 14.031") }
    /** 应用锁（设置根页，Muse 带钥匙孔的房子） */
    val houseKeyhole: ImageVector by lazy { build("house-keyhole", false, false, "M3 10a2 2 0 0 1 .709-1.528l7-6a2 2 0 0 1 2.582 0l7 6A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z", "M10 12.5a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z", "M12 14.5v3") }
    /** 设为默认助手（设置根页，Muse 带徽标的手机） */
    val phoneBadge: ImageVector by lazy { build("phone-badge", false, false, "M13 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-8", "M11 18h.01", "M15 6a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z") }
    /** 长按菜单「选择文本」（Android，react-ui：几行字 + 光标） */
    val textSelect: ImageVector by lazy { build("text-select", false, false, "M4 7h9", "M4 12h7", "M4 17h9", "M18 5v14", "M16 5h4", "M16 19h4") }
    /** 目标页手动排序的拖动手柄（三横线，和折叠行的 grip 点阵区分） */
    val dragLines: ImageVector by lazy { build("drag-lines", false, false, "M6 8h12", "M6 12h12", "M6 16h12") }
    /** 文件类型：压缩包（不用 archive，它是“归档会话”） */
    val zipfile: ImageVector by lazy { build("zipfile", false, false, "M13.659 22H18a2 2 0 0 0 2-2V8a2.4 2.4 0 0 0-.706-1.706l-3.588-3.588A2.4 2.4 0 0 0 14 2H6a2 2 0 0 0-2 2v11.5", "M14 2v5a1 1 0 0 0 1 1h5", "M8 12v-1", "M8 18v-2", "M8 7V6", "M6 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z") }
    /** 文件类型：音频 */
    val audio: ImageVector by lazy { build("audio", false, false, "M2 10v3", "M6 6v11", "M10 3v18", "M14 8v7", "M18 5v13", "M22 10v3") }
    /** 文件类型：视频 */
    val video: ImageVector by lazy { build("video", false, false, "m12.296 3.464 3.02 3.956", "M20.2 6 3 11l-.9-2.4c-.3-1.1.3-2.2 1.3-2.5l13.5-4c1.1-.3 2.2.3 2.5 1.3z", "M3 11h18v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z", "m6.18 5.276 3.1 3.899") }
    /** 文件卡音频播放条：暂停 */
    val pause: ImageVector by lazy { build("pause", false, false, "M15 3h3a1 1 0 0 1 1 1v16a1 1 0 0 1 -1 1h-3a1 1 0 0 1 -1 -1v-16a1 1 0 0 1 1 -1Z", "M6 3h3a1 1 0 0 1 1 1v16a1 1 0 0 1 -1 1h-3a1 1 0 0 1 -1 -1v-16a1 1 0 0 1 1 -1Z") }
    /** 报告问题（设置根页，照 Muse） */
    val flag: ImageVector by lazy { build("flag", false, false, "M4 22V4a1 1 0 0 1 .4-.8A6 6 0 0 1 8 2c3 0 5 2 7.333 2q2 0 3.067-.8A1 1 0 0 1 20 4v10a1 1 0 0 1-.4.8A6 6 0 0 1 16 16c-3 0-5-2-8-2a6 6 0 0 0-4 1.528") }
    /** 模型（设置根页；Bot 用 assistant） */
    val cpu: ImageVector by lazy { build("cpu", false, false, "M12 20v2", "M12 2v2", "M17 20v2", "M17 2v2", "M2 12h2", "M2 17h2", "M2 7h2", "M20 12h2", "M20 17h2", "M20 7h2", "M7 20v2", "M7 2v2", "M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-12a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z", "M9 8h6a1 1 0 0 1 1 1v6a1 1 0 0 1 -1 1h-6a1 1 0 0 1 -1 -1v-6a1 1 0 0 1 1 -1Z") }
    /** 密码（设置根页，服务器凭据 Vault） */
    val key: ImageVector by lazy { build("key", false, false, "M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z", "M16 7.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z") }
    /** 管理（设置根页：选项卡顺序、功能开关） */
    val sliders: ImageVector by lazy { build("sliders", false, false, "M10 5H3", "M12 19H3", "M14 3v4", "M16 17v4", "M21 12h-9", "M21 19h-5", "M21 5h-7", "M8 10v4", "M8 12H3") }
    /** 数据控制（设置根页：下载、恢复、重置你的数据） */
    val database: ImageVector by lazy { build("database", false, false, "M3 5a9 3 0 1 0 18 0a9 3 0 1 0 -18 0Z", "M3 5V19A9 3 0 0 0 21 19V5", "M3 12A9 3 0 0 0 21 12") }

    private fun build(name: String, filled: Boolean, mirror: Boolean, vararg d: String): ImageVector {
        val b = ImageVector.Builder(name, 24.dp, 24.dp, 24f, 24f, autoMirror = mirror)
        for (p in d) b.addPath(
            addPathNodes(p), pathFillType = PathFillType.EvenOdd,
            fill = if (filled) SolidColor(Color.Black) else null,
            stroke = SolidColor(Color.Black), strokeLineWidth = 1.75f,
            strokeLineCap = StrokeCap.Round, strokeLineJoin = StrokeJoin.Round,
        )
        return b.build()
    }
}
