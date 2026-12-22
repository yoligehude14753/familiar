// E2（明文流量）的守卫：network_security_config 的明文口径钉死在这里。
//
// 2026-12-17 口径翻转（RC6 定案，唯一一套，不许再翻回去）：
//   base-config 必须是 cleartextTrafficPermitted="true"，公网明文由应用层拦 —— net/LanOnly.kt 的
//   OkHttp 拦截器拒绝任何指向非本地地址的 http:// / ws:// 请求（令牌不会走明文）。
//   为什么不能是 false：Android 的 domain-config 只能写具体主机名（完整相等 / .后缀），写不了 RFC1918 / CGNAT
//   网段，base-config=false 会把「手机在局域网直连自己电脑 http://192.168.x.x:18820」这条产品主路径打死，
//   而公网明文入口（只跑 Noise、不带令牌）本来就是按 IP 一条条注入白名单的，写网段永远不命中。
//   与 docs/network-policy.md 的表同口径；谁把 base-config 改回 false，或者把放行挪到 domain-config 之外，这里先红。
//
// 读的是磁盘上的 xml（单元测试的工作目录是 android/app），先去掉注释再按元素扫，纯字符串规则，不做 Android 解析。
package dev.yoli.pam.xml

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NetworkSecurityConfigTest {

    private val raw: String by lazy {
        val candidates = listOf(
            "src/main/res/xml/network_security_config.xml",
            "app/src/main/res/xml/network_security_config.xml",
        )
        val f = candidates.map(::File).firstOrNull { it.isFile }
            ?: error("找不到 network_security_config.xml（工作目录 ${File(".").absolutePath}）")
        f.readText()
    }

    /** 去掉 XML 注释再判：注释里写着「例：<domain>…</domain>」的注入示例不能被当成真配置 */
    private val xml: String by lazy { Regex("<!--.*?-->", RegexOption.DOT_MATCHES_ALL).replace(raw, "") }

    /** 允许出现在 domain-config 里的本地名后缀（与 net/LanOnly.kt 的 localSuffixes 同一批形态） */
    private val localSuffixes = listOf("local", "lan", "home", "internal", "home.arpa", "localdomain", "ts.net")

    private fun domainConfigs(): List<String> =
        Regex("<domain-config\\b([^>]*)>(.*?)</domain-config>", RegexOption.DOT_MATCHES_ALL)
            .findAll(xml).map { it.groupValues[1] to it.groupValues[2] }.toList()
            .map { (attrs, body) -> "$attrs\n$body" }

    private fun domainsIn(block: String): List<String> =
        Regex("<domain[^>]*>([^<]*)</domain>").findAll(block).map { it.groupValues[1].trim() }.toList()

    /** 最终口径（2026-12-17 定案）：系统层放行明文，公网由 LanOnly.kt 在应用层拦。改回 false 就等于掐断局域网直连主路径。 */
    @Test fun `base-config 放行明文（最终口径：公网由 LanOnly 拦）`() {
        val base = Regex("<base-config\\b[^>]*>").find(xml)?.value
            ?: error("必须显式写出 base-config")
        assertTrue(
            "base-config 必须 cleartextTrafficPermitted=\"true\"（2026-12-17 定案：写不了私网网段，false 会打死局域网直连这条主路径）：$base",
            base.contains("cleartextTrafficPermitted=\"true\""),
        )
    }

    @Test fun `明文放行只出现在 base-config 与 domain-config 上`() {
        val blocks = domainConfigs()
        assertTrue("至少要有一块点名本机 / 本地名的 domain-config", blocks.isNotEmpty())
        // 全文 cleartextTrafficPermitted="true" 的处数 == base-config 那一处 + 带 true 的 domain-config 处数：
        // 别处（debug-overrides、某个 annotation、随手加的一行）一律不许偷偷放行明文
        val trues = Regex("cleartextTrafficPermitted=\"true\"").findAll(xml).count()
        val permissiveBlocks = blocks.count { it.contains("cleartextTrafficPermitted=\"true\"") }
        assertEquals(
            "明文放行只能出现在 base-config 与 domain-config 上（true=$trues，放行块=$permissiveBlocks）",
            permissiveBlocks + 1,
            trues,
        )
        // 口径只此一套：系统层全局放行 + 应用层拦公网，不存在「靠 domain-config 白名单拦网段」的第二种写法
        assertTrue(
            "base-config 必须是全局放行（最终口径）：$xml",
            Regex("<base-config\\b[^>]*cleartextTrafficPermitted=\"true\"").containsMatchIn(xml),
        )
    }

    @Test fun `放行的主机只能是本机 本地名或 IP 字面量`() {
        val seen = domainsIn(domainConfigs().joinToString("\n"))
        assertTrue("domain-config 里应该有点名的放行主机", seen.isNotEmpty())
        for (d in seen) {
            val host = d.lowercase()
            assertFalse("不允许写网段：Android 只做主机名相等或 .后缀 匹配，网段永远不会命中（$d）", '/' in host)
            val local = host == "localhost" || host == "127.0.0.1" || localSuffixes.any { host == it || host.endsWith(".$it") }
            val ipLiteral = Regex("^\\d{1,3}(\\.\\d{1,3}){3}$").matches(host)
            assertTrue("放行里出现了既不是本机 / 本地名、也不是 IP 字面量的主机：$d", local || ipLiteral)
        }
    }

    @Test fun `每一块 domain-config 都得写明 cleartext 取值`() {
        for (attrs in domainConfigs()) {
            assertTrue("domain-config 必须显式写 cleartextTrafficPermitted：$attrs", attrs.contains("cleartextTrafficPermitted="))
        }
    }
}
