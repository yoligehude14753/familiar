// 扫码加入的凭据带一次性配对令牌：凭据本身不许配赛跑的第二条入口（App.joinCredentials），CoreClient 也不许在首选还没
// hello_ok 时并发起它（RaceTick）。令牌一次有效：两条 hello 同时发出时先到的把令牌消费掉，后到的必被 Core 判「已用过」；
// 更糟的是先赢的那条若随后被取消 / 断开，onAuth 存下的就是一条作废的令牌（下次连不上，只能重新出二维码）。
// withAlt 是 App 的私有方法、起不了 JVM 单测，所以这里读源码做静态守卫；行为面在 net/CoreClientRaceTest.pairingTokenNeverRacesTheAlternate。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class JoinPairingNoRaceTest {
    private fun src(rel: String) =
        (File("src/main/$rel").takeIf { it.exists() } ?: File("app/src/main/$rel")).readText()

    @Test fun joinCredentialsOnlyBuildsStrictSerialJoinPlan() {
        val s = src("java/dev/yoli/pam/App.kt")
        val join = s.substringAfter("private suspend fun joinCredentials(").substringBefore("/** 加入失败时的文案")
        assertTrue("加入的凭据要带一次性配对令牌", "pairingToken = j.token" in join)
        assertTrue("带配对令牌的凭据不许套 withAlt（只由 CoreClient 串行兑换）", "withAlt(" !in join)
        assertTrue("扫码加入不再先等独立 HTTP health pick", "auth.pick(" !in join)
        assertTrue("候选计划随凭据交给 CoreClient 统一调度", "joinCandidates = list" in join)
        assertTrue("已验证候选在 node_taken 重放时优先", "client.joinTrustedBases()" in join)
    }

    @Test fun tokenLoginStillRacesTheAlternate() {
        // 改动只落在扫码加入：会话（没有配对令牌）那条路照旧配 alt 赛跑
        val s = src("java/dev/yoli/pam/App.kt")
        val credsOf = s.substringAfter("private fun credsOf(").substringBefore("/** 给凭据配上赛跑的下一条入口")
        assertTrue("会话凭据仍要配 alt（无令牌，赛跑安全）", "return withAlt(c," in credsOf)
    }

    @Test fun coreClientNeverRaceTicksPairingTokenCredentials() {
        val s = src("java/dev/yoli/pam/net/CoreClient.kt")
        assertTrue("带配对令牌时不许排 RaceTick",
            "if (alt != null && cred0.pairingToken == null) deadlines += connScope.launch { delay(raceDelayMs); if (!helloOk) ch.trySend(RaceTick) }" in s)
        assertTrue("唯一兑换资格决定只发一条带令牌的 hello", "if (redeeming == null)" in s)
        assertTrue("未获准的候选返回 hello_ok 不得提交", "unexpected hello_ok before redemption" in s)
        assertEquals("并发赛跑只留这一处排程（只有无令牌时才会走）", 1,
            Regex("""ch\.trySend\(RaceTick\)""").findAll(s).count())
    }
}
