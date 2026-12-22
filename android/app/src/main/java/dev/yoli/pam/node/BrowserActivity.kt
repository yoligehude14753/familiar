// 手机本地浏览器的显示页（Manifest 已声明 .node.BrowserActivity，主题 Theme.Pam）：顶栏 关闭 + 标题 / 网址 + 刷新，下面是 LocalBrowser 的 WebView。
// 用法：只由 LocalBrowserCommands 的 browser.open 拉起；WebView 归 LocalBrowser 单例，这里 onCreate 挂上、onDestroy 摘下，旋转等重建不丢页面。
// 关闭按钮 / 返回到底 = 关掉浏览器（销毁页面）；页面里有历史时系统返回先后退。外面包应用锁，锁着时不露出网页内容。
package dev.yoli.pam.node

import android.os.Bundle
import android.view.ViewGroup
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import dev.yoli.pam.ui.enableWarmSystemBars
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.AppLockGate
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.ui.PamTheme
import dev.yoli.pam.ui.FamiliarIcons
import dev.yoli.pam.ui.RoundButton

class BrowserActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 进程被回收后系统重建这一页，单例里已经没有页面：直接关掉，不显示空壳
        if (LocalBrowser.web == null) { finish(); return }
        enableWarmSystemBars()
        LocalBrowser.attach(this)
        setContent { PamTheme { AppLockGate { BrowserScreen(onClose = { LocalBrowser.destroy(); finish() }) } } }
    }

    override fun onResume() { super.onResume(); if (LocalBrowser.web != null) LocalBrowser.visible.value = true }
    override fun onPause() { super.onPause(); LocalBrowser.visible.value = false }

    override fun onDestroy() {
        LocalBrowser.detach(this, finishing = isFinishing && !isChangingConfigurations)
        super.onDestroy()
    }
}

@Composable
private fun BrowserScreen(onClose: () -> Unit) {
    val url by LocalBrowser.url.collectAsStateWithLifecycle()
    val title by LocalBrowser.title.collectAsStateWithLifecycle()
    val loading by LocalBrowser.loading.collectAsStateWithLifecycle()
    val progress by LocalBrowser.progress.collectAsStateWithLifecycle()
    val web = LocalBrowser.web ?: return
    // 页面有历史先后退，没有就关掉浏览器；url 变化时重新判断（canGoBack 不是 Compose 状态）
    val canBack = url.isNotEmpty() && web.canGoBack()
    BackHandler(enabled = canBack) { web.goBack() }
    BackHandler(enabled = !canBack, onBack = onClose)

    Column(Modifier.fillMaxSize().background(Muse.bg).statusBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            RoundButton(FamiliarIcons.close, tr(R.string.nd_browser_close), Modifier, onClose)
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(title.ifBlank { if (url.isBlank() || url == "about:blank") tr(R.string.nd_browser_blank) else tr(R.string.nd_browser_title) },
                    style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (url.isNotBlank() && url != "about:blank")
                    Text(url.removePrefix("https://").removePrefix("http://"), style = MuseType.caption.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(12.dp))
            RoundButton(FamiliarIcons.refresh, tr(R.string.nd_browser_reload), Modifier) { web.reload() }
        }
        // 加载条：没有进度时留同样高度，页面不上下跳
        if (loading && progress in 1..99) LinearProgressIndicator(progress = { progress / 100f }, modifier = Modifier.fillMaxWidth(), color = Muse.accent)
        else if (loading) LinearProgressIndicator(Modifier.fillMaxWidth(), color = Muse.accent)
        else Spacer(Modifier.height(4.dp))
        Box(Modifier.fillMaxSize().navigationBarsPadding().imePadding()) {
            // 同一个 WebView 在 Activity 重建时挂到新的 AndroidView 上：先从旧父容器摘下
            AndroidView(
                factory = { (web.parent as? ViewGroup)?.removeView(web); web.layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT); web },
                modifier = Modifier.fillMaxSize(),
                onRelease = { (it.parent as? ViewGroup)?.removeView(it) },
            )
        }
    }
}
