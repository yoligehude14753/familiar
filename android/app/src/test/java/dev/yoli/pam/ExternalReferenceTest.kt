// 验证消息外部引用拆分，旧消息和残缺标记保留原文。
// 运行：daheng 上按仓库约定运行 testCnDebugUnitTest。
// 依赖：Android 工程现有 JUnit 与 Compose 编译环境。
package dev.yoli.pam

import dev.yoli.pam.ui.ExternalPart
import dev.yoli.pam.ui.splitExternal
import org.junit.Assert.assertEquals
import org.junit.Test

class ExternalReferenceTest {
    private val quote = "<<<外部内容 id=\"abcd\">>>\n来源：主动卡\n周日下午三点\n<<<外部内容结束 id=\"abcd\">>>"

    @Test fun completeReferenceDropsOnlyTheCoreSeparator() {
        val body = "生成我的年度总结\n\n  保留缩进和末尾换行\n"
        assertEquals(listOf(ExternalPart(body), ExternalPart("周日下午三点", "来源：主动卡")), splitExternal(body + "\n\n" + quote))
    }

    @Test fun proactiveCardDoesNotLeaveBlankLinesAboveItsSource() {
        val card = quote.replace("来源：主动卡", "来源：主动卡上要办的事")
        assertEquals(listOf(ExternalPart("生成我的年度总结"), ExternalPart("周日下午三点", "来源：主动卡上要办的事")),
            splitExternal("生成我的年度总结\n\n$card"))
    }

    @Test fun oldAndBrokenMessagesKeepOriginalText() {
        assertEquals(listOf(ExternalPart("原来的字")), splitExternal("原来的字"))
        val broken = "原来的字\n\n" + quote.replace("结束 id=\"abcd\"", "结束 id=\"other\"")
        assertEquals(listOf(ExternalPart(broken)), splitExternal(broken))
    }

    @Test fun englishLabelAndMultipleReferences() {
        val english = quote.replace("来源：主动卡", "Source: Card")
        assertEquals(listOf(ExternalPart("周日下午三点", "来源：主动卡"), ExternalPart("周日下午三点", "Source: Card")),
            splitExternal(quote + "\n" + english))
    }
}
