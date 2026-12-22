// 加入失败时的「逐条线路为什么没通」（App.kt 的 joinDiagOf，P0-3）：ProbeReason 有记录就用它，没有就写「不可达」；
// 顺序按链接里的名册（优先级），重复地址只留一条，kind 优先用名册给的（没有才按地址形态猜）。
package dev.yoli.pam

import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.RouteDiag
import org.junit.Assert.assertEquals
import org.junit.Test

class JoinDiagTest {
    private val lan = "http://192.168.1.23:18810"
    private val pub = "https://familiar.203-0-113-9.sslip.io:8443"

    @Test fun reasonComesFromProbeFailFallsBackToUnreachable() {
        AuthApi.probeFail.clear()
        try {
            AuthApi.probeFail[AuthApi.normalize(lan)] = RouteDiag.TIMEOUT
            val diag = joinDiagOf(listOf(lan, pub), mapOf(lan to "lan", pub to "public"))
            assertEquals(listOf(lan, pub), diag.map { it.url })          // 顺序 = 名册顺序
            assertEquals(listOf("lan", "public"), diag.map { it.kind })  // kind 用名册给的
            assertEquals(listOf(RouteDiag.TIMEOUT, RouteDiag.UNREACHABLE), diag.map { it.reason })
        } finally {
            AuthApi.probeFail.clear()
        }
    }

    @Test fun kindFallsBackToAddressShapeAndDuplicatesCollapse() {
        AuthApi.probeFail.clear()
        try {
            val diag = joinDiagOf(listOf(lan, lan, pub))
            assertEquals(listOf(lan, pub), diag.map { it.url })
            assertEquals(AuthApi.urlKind(lan), diag[0].kind)
            assertEquals(AuthApi.urlKind(pub), diag[1].kind)
        } finally {
            AuthApi.probeFail.clear()
        }
    }

    @Test fun emptyRosterGivesEmptyDiag() {
        assertEquals(emptyList<Any>(), joinDiagOf(emptyList(), emptyMap()))
    }
}
