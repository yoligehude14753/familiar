// App 更新后（MY_PACKAGE_REPLACED）立刻保证通知监听绑上（换包后系统不一定重绑，见 ListenerBind）。
package dev.yoli.pam.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class PackageReplacedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val pending = goAsync()
        CoroutineScope(Dispatchers.Default).launch {
            try { ListenerBind.ensure(context, "换包") } finally { pending.finish() }
        }
    }
}
