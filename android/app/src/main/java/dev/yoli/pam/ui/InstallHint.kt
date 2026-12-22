// 互装建议（Core home.install_hint，CONTRACT「装完首屏」；电脑端是 web components/InstallHint.tsx）：
// 设备表里没有装了 App 的电脑（网页临时登录、内部节点不算，Core 判）时，首屏和动态页顶部一张可关的「在电脑上也装 Familiar」。
// 要让电脑加入手机现在用的这台 Familiar，而不是在电脑上另起一台：「复制」「发到电脑」给的是同一段话——公开下载页（AgentPrompt.DOC_BASE，
// 不带种子）+ 现生成的加入链接（devices.pairing.create ttl_s=86400，24 小时 / 1 天、用一次）+ 电脑上怎么粘贴。生成不了链接时只给下载页。
// 关掉记在 Core，换台手机也不再出。
package dev.yoli.pam.ui

import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.ClientConfig
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

object InstallHintLogic {
    const val WANT = "computer"
    /** 一次性加入链接的有效期：1 天（与 Core 的 PAIRING_TTL_S = 86400 对齐） */
    const val LINK_TTL_S = 86400
    /** 复制 / 分享时链接至少还剩这么久才复用，否则重新生成（电脑那边下载安装要几分钟） */
    const val REUSE_MIN_LEFT_MS = 20 * 60_000L

    /** home.install_hint 回包：Core 已按「没装 + 没关掉」算好 show；缺字段当不出，免得老 Core 上乱出卡 */
    fun show(r: JsonObject): Boolean = r.bool("show") == true

    /** 公开下载页；英文渠道带 lang=en（同 AgentPromptText 里给 global 的写法）。Core 能经 client.toml links.download 换掉 */
    fun downloadUrl(english: Boolean): String {
        val u = ClientConfig.link("download", AgentPrompt.DOC_BASE)
        return if (english) u + (if ('?' in u) "&" else "?") + "lang=en" else u
    }

    data class Link(val link: String, val expiresAtMs: Long)

    /** devices.pairing.create 回包 → 加入链接和到期时间；不是加入链接的不要。
     *  认的形状走 JoinLink.find（本档 scheme + 同族 + 构建期注入的历史别名，含 `/#`、`/?` 写法）：
     *  以前拿 `startsWith(JoinLink.prefix())` 硬比本档一种写法，旧版 Core（按旧 scheme 生成）或历史别名生成的链接会被静默丢掉，
     *  用户拿到的是「只有下载页、没有加入链接」的那句话。 */
    fun link(r: JsonObject, nowMs: Long): Link? {
        val raw = r.str("link")
        if (raw == null || dev.yoli.pam.net.JoinLink.find(raw) == null) return null
        return Link(raw, nowMs + (r.long("expires_in") ?: return null) * 1000)
    }

    fun reuse(l: Link?, nowMs: Long): Boolean = l != null && l.expiresAtMs - nowMs >= REUSE_MIN_LEFT_MS
}

@Composable
fun InstallComputerHint(modifier: Modifier = Modifier) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { InstallHintLogic.show(g.client.request("home.install_hint", jsonOf("want" to InstallHintLogic.WANT))) }
    ReloadOn(l, "home.updated", "devices.updated")
    var gone by remember { mutableStateOf(false) }
    var link by remember { mutableStateOf<InstallHintLogic.Link?>(null) }
    var busy by remember { mutableStateOf(false) }
    ClientConfig.values.collectAsState().value // 下发的链接、文案改了跟着重画
    if (l.data != true || gone) return
    val english = tr(R.string.lang_code).startsWith("en")
    val url = InstallHintLogic.downloadUrl(english)
    // 现生成（或复用还够新的）加入链接，拼成发给电脑的那段话；生成不了就只有下载页
    suspend fun message(): Pair<String, Boolean> {
        val now = System.currentTimeMillis()
        if (!InstallHintLogic.reuse(link, now)) link = runCatching {
            InstallHintLogic.link(g.client.request("devices.pairing.create", jsonOf("ttl_s" to InstallHintLogic.LINK_TTL_S)), now)
        }.getOrNull()
        val k = link
        return if (k != null) tr(R.string.ih_send_text, url, k.link) to true else tr(R.string.ih_send_text_no_link, url) to false
    }
    fun send() {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val (text, ok) = message()
                val i = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
                runCatching { ctx.startActivity(Intent.createChooser(i, tr(R.string.ih_share_link))) }
                snack.show(tr(if (ok) R.string.ih_shared else R.string.ih_no_link))
            } finally { busy = false }
        }
    }
    fun dismiss() {
        gone = true
        scope.launch { if (runCatching { g.client.request("home.install_hint.dismiss", jsonOf("want" to InstallHintLogic.WANT)) }.isFailure) gone = false }
    }
    // 主动卡的小卡样式（T-109，原型 782:12685）：一句话、一个主按钮、一个「不用了」；复制在系统分享面板里就有
    Column(
        modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(Muse.accentSoft).padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(ClientConfig.text("install_hint.computer.title", english, tr(R.string.ih_computer_title)), style = MuseType.body.copy(fontWeight = FontWeight.SemiBold), color = Muse.text)
        Text(ClientConfig.text("install_hint.computer.body", english, tr(R.string.ih_computer_body)), style = MuseType.caption, color = Muse.textSecondary)
        Row(Modifier.padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Pill(tr(R.string.ih_share_link), { send() }, compact = true, kind = PillKind.Primary, enabled = !busy)
            Pill(tr(R.string.ih_no_thanks), { dismiss() }, compact = true, kind = PillKind.Ghost)
        }
    }
}
