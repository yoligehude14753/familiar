// 系统默认数字助理入口（Android 12+）：用户在系统里选了 Familiar 后，长按电源键 / 角落滑动由系统拉起 session，
// session 不画自己的窗口，直接起快速对话浮层 QuickChatActivity；浮层关闭时结束 session。不读屏幕内容、不做热词。
// 类名发布后不改（系统按组件名记默认助手，改名后 OTA 覆盖安装会丢）。
package dev.yoli.pam.assist

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import java.lang.ref.WeakReference

class FamiliarVoiceInteractionService : VoiceInteractionService()

class FamiliarVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = FamiliarSession(this)
}

class FamiliarSession(context: Context) : VoiceInteractionSession(context) {
    override fun onPrepareShow(args: Bundle?, showFlags: Int) {
        super.onPrepareShow(args, showFlags)
        setUiEnabled(false)
    }

    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        current = WeakReference(this)
        // 必须在 session 显示期间调；系统把它放进独立任务，显示在其他应用之上
        startAssistantActivity(Intent(context, QuickChatActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    override fun onHide() {
        super.onHide()
        if (current?.get() === this) current = null
    }

    companion object {
        @Volatile private var current: WeakReference<FamiliarSession>? = null

        /** 浮层关闭时调：结束当前 session（Android 10–11 直接走 ASSIST，没有 session，空操作） */
        fun finishCurrent() {
            current?.get()?.let { runCatching { it.hide() } }
            current = null
        }
    }
}
