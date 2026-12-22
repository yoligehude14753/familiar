// join / invite 深链的判定与「无 Group 版」的统一定义行为（ui/GroupLinks.kt）：
//   host=="join" 是设备配对链接（属 core 模块，不是 Group）：**两档完全一致**，照原来那套交给 Graph.join（已在用 / 该加入 / 链接不对）；
//   host=="invite" 是团队邀请：enabled=true 仍记成待确认邀请（缺载荷 / 先配对各有提示），enabled=false（-PpamGroup=false）→ NoGroup
//     （不解析载荷、不发 RPC、不提示，开 NoGroupScreen 固定屏）。
package dev.yoli.pam

import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.ui.GroupFeature
import dev.yoli.pam.ui.GroupLink
import dev.yoli.pam.ui.GroupLinks
import dev.yoli.pam.ui.InviteIssue
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.util.Base64

class GroupLinksTest {
    private val pub = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { it.toByte() })
    private fun link(json: String) = JoinLink.prefix() + Base64.getUrlEncoder().withoutPadding().encodeToString(json.toByteArray())
    private val good = link("""{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],"k":"$pub","h":"h1"}""")
    private val scheme = JoinLink.SCHEME
    private fun frag(l: String) = l.substringAfter('#', "")

    @Test fun defaultBuildIsGroupBuild() {
        // 默认档（不带 -PpamGroup=false）开关是开的。用 -PpamGroup=false 跑同一套单测时这一条 skip（不是红），
        // 开关是否真的进了 BuildConfig 由 app/build/generated/source/buildConfig/.../BuildConfig.java 与这里的 skip 一起证明。
        assumeTrue("无 Group 构建（-PpamGroup=false）：本条不适用", dev.yoli.pam.BuildConfig.GROUP_ENABLED)
        assertEquals(true, GroupFeature.enabled)
        assertEquals(true, dev.yoli.pam.BuildConfig.GROUP_ENABLED)
        assertEquals(true, GroupFeature.entries().isNotEmpty())
    }

    @Test fun noGroupBuildStillJoinsACore() {
        // ① 设备配对链接不属于 Group：false 档照样是 Join（不吞、不改道、不落到固定屏）
        assertEquals(GroupLink.Join(JoinLink.DeepLink.Join), GroupLinks.resolve(scheme, "join", hasSession = false, removed = false, link = good, fragment = frag(good), enabled = false))
        assertEquals(GroupLink.Join(JoinLink.DeepLink.Join), GroupLinks.resolve(scheme, "join", hasSession = true, removed = true, link = good, fragment = frag(good), enabled = false))
        // 语义与默认档一致：已登录只提示「已经在用」，坏链接仍是 BadLink（不是 NoGroup）
        assertEquals(GroupLink.Join(JoinLink.DeepLink.AlreadyIn), GroupLinks.resolve(scheme, "join", hasSession = true, removed = false, link = good, fragment = frag(good), enabled = false))
        assertEquals(GroupLink.Join(JoinLink.DeepLink.BadLink), GroupLinks.resolve(scheme, "join", hasSession = false, removed = false, link = JoinLink.prefix() + "x", fragment = "x", enabled = false))
        // 两档逐项相同（同一链接、同一会话状态）
        listOf(false to false, true to false, false to true, true to true).forEach { (has, removed) ->
            assertEquals(
                "join 深链两档必须一致（hasSession=$has removed=$removed）",
                GroupLinks.resolve(scheme, "join", has, removed, good, frag(good), enabled = true),
                GroupLinks.resolve(scheme, "join", has, removed, good, frag(good), enabled = false),
            )
        }
    }

    @Test fun noGroupBuildSendsInviteDeepLinkToNoGroupScreen() {
        // ② 团队邀请才是 Group 的：false 档一律固定屏，连载荷都不解析
        val inv = "$scheme://invite#abcDEF_123"
        assertEquals(GroupLink.NoGroup, GroupLinks.resolve(scheme, "invite", hasSession = true, removed = false, link = inv, fragment = frag(inv), enabled = false))
        assertEquals(GroupLink.NoGroup, GroupLinks.resolve(scheme, "invite", hasSession = false, removed = false, link = inv, fragment = frag(inv), enabled = false)) // 也不会提示「先配对」
        assertEquals(GroupLink.NoGroup, GroupLinks.resolve(scheme, "invite", hasSession = true, removed = false, link = "$scheme://invite", fragment = null, enabled = false)) // 缺载荷也不提示
        assertEquals(GroupLink.NoGroup, GroupLinks.resolve(scheme, "invite", hasSession = true, removed = true, link = inv, fragment = frag(inv), enabled = false))
    }

    @Test fun groupBuildKeepsJoinBranch() {
        // true 档 = Join（与上一节 false 档同值，两档一致）
        assertEquals(GroupLink.Join(JoinLink.DeepLink.Join), GroupLinks.resolve(scheme, "join", false, false, good, frag(good), enabled = true))
        assertEquals(GroupLink.Join(JoinLink.DeepLink.Join), GroupLinks.resolve(scheme, "join", true, true, good, frag(good), enabled = true))
        // 已在用 / 链接不对：仍是原来那两条结论，不是 NoGroup
        assertEquals(GroupLink.Join(JoinLink.DeepLink.AlreadyIn), GroupLinks.resolve(scheme, "join", true, false, good, frag(good), enabled = true))
        assertEquals(GroupLink.Join(JoinLink.DeepLink.BadLink), GroupLinks.resolve(scheme, "join", false, false, JoinLink.prefix() + "x", "x", enabled = true))
        assertEquals(GroupLink.Join(JoinLink.DeepLink.BadLink), GroupLinks.resolve(scheme, "join", false, false, null, null, enabled = true))
    }

    @Test fun groupBuildKeepsInviteBranch() {
        val inv = "$scheme://invite#abcDEF_123"
        assertEquals(GroupLink.Invite(inv, null), GroupLinks.resolve(scheme, "invite", true, false, inv, frag(inv), enabled = true))
        assertEquals(GroupLink.Invite(inv, InviteIssue.PairFirst), GroupLinks.resolve(scheme, "invite", false, false, inv, frag(inv), enabled = true))
        assertEquals(GroupLink.Invite(inv, InviteIssue.PairFirst), GroupLinks.resolve(scheme, "invite", true, true, inv, frag(inv), enabled = true))
        assertEquals(GroupLink.Invite(null, InviteIssue.Incomplete), GroupLinks.resolve(scheme, "invite", true, false, "$scheme://invite", null, enabled = true))
    }

    @Test fun otherLinksAreNeverGroupLinks() {
        // 不是 join / invite 的 VIEW 深链、别的 scheme：两种开关下都原样放过（算力链接 share 等行为不变）
        listOf(true, false).forEach { on ->
            assertEquals(GroupLink.NotGroup, GroupLinks.resolve(scheme, "share", false, false, "$scheme://share?code=X", null, enabled = on))
            assertEquals(GroupLink.NotGroup, GroupLinks.resolve("https", "join", false, false, good, frag(good), enabled = on))
            assertEquals(GroupLink.NotGroup, GroupLinks.resolve(null, "join", false, false, good, frag(good), enabled = on))
            assertEquals(GroupLink.NotGroup, GroupLinks.resolve(scheme, null, false, false, null, null, enabled = on))
        }
    }
}
