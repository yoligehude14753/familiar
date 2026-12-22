// 只在内存中把外部团队邀请传给项目页。
// MainActivity 写入，项目页显示确认并消费。
// 需要用户确认后才可调用 member.join。
package dev.yoli.pam.ui

import kotlinx.coroutines.flow.MutableStateFlow

internal val PendingTeamInvite = MutableStateFlow<String?>(null)
