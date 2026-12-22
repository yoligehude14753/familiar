// 主动上报的采集器调度：每个数据源一个 DataWatcher（各领域文件里实现），开关打开就 start、关上就 stop。
// 用法：App 启动时 DataSourceWatchers.start(app, scope)；开关（DataSources.version）、phone 或数据来源模块（ModuleStore）变化时自动重挂；
// 任何界面回到前台（系统授权框关掉、从系统设置回来）也重挂一次——缺权限时没挂上的采集器在授权后自动开始，不用重启 App。
// 采集器只负责发现变化并调 DataSources.publish(source, items)；不在线、开关关着的处理都在 DataSources 里。挂上后顺带启动存量回填（DataBackfill）。
package dev.yoli.pam.node

import android.app.Activity
import android.app.Application
import android.content.Context
import android.os.Bundle
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

interface DataWatcher {
    val source: DataSources.Source
    /** 挂监听（ContentObserver / BroadcastReceiver / 定时）。重复调用要幂等；缺系统权限时静默不挂 */
    fun start(ctx: Context)
    fun stop(ctx: Context)
}

object DataSourceWatchers {
    val all: List<DataWatcher> by lazy {
        listOf(
            ContactsWatcher, CalendarWatcher, SmsWatcher, CallLogWatcher, LocationWatcher, GeofencesWatcher,
            AlarmsWatcher, RemindersWatcher, BatteryWatcher, NotificationsWatcher, HealthWatcher, PhotosWatcher,
            dev.yoli.pam.hands.observe.ScreenWatcher, dev.yoli.pam.hands.watch.AppWatch,
        )
    }
    private val running = mutableSetOf<String>()
    private var scope: CoroutineScope? = null

    fun start(app: Application, scope: CoroutineScope) {
        this.scope = scope
        scope.launch { DataSources.version.collect { sync(app) } }
        scope.launch {
            // switchesFlow 随模块表和无限制模式一起变：phone / ingest 模块、八个高敏模块任一变了才重挂
            PhoneModules.switchesFlow.map { Triple(DataSources.moduleOn(), DataSources.ingestOn(), it.snapshot()) }.distinctUntilChanged().collect {
                DataSources.clearCoreOff()
                sync(app)
            }
        }
        app.registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityResumed(a: Activity) { syncLater(app) }
            override fun onActivityCreated(a: Activity, b: Bundle?) {}
            override fun onActivityStarted(a: Activity) {}
            override fun onActivityPaused(a: Activity) {}
            override fun onActivityStopped(a: Activity) {}
            override fun onActivitySaveInstanceState(a: Activity, b: Bundle) {}
            override fun onActivityDestroyed(a: Activity) {}
        })
    }

    /** 主线程回调里用：挂监听会查一次 ContentProvider，放到后台跑 */
    fun syncLater(ctx: Context) {
        val s = scope ?: return sync(ctx)
        s.launch { sync(ctx) }
    }

    /** 按开关挂 / 摘；系统权限后来才给的，回前台时也调一次 */
    @Synchronized fun sync(ctx: Context) {
        for (w in all) {
            val on = DataSources.active(ctx, w.source)
            val id = w.source.id
            runCatching {
                if (on) { w.start(ctx); running += id } else if (id in running) { w.stop(ctx); running -= id }
            }.onFailure { Log.w("PamDataSources", "watcher $id", it) }
        }
        DataBackfill.kick(ctx)
    }

    /** 自愈（datasource.heal）：摘掉再挂上这个源的采集器，挂上时按水位补扫 */
    @Synchronized fun restart(ctx: Context, s: DataSources.Source) {
        val w = all.firstOrNull { it.source == s } ?: return
        // 通知的 stop 会清掉 1 s 去抖里还没报的那几条；它的监听在系统服务里，重挂靠 requestRebind，这里只 start
        runCatching { if (w !== NotificationsWatcher) w.stop(ctx); w.start(ctx); running += s.id }.onFailure { Log.w("PamDataSources", "restart ${s.id}", it) }
    }
}
