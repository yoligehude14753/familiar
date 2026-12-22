package dev.yoli.pam

import dev.yoli.pam.proto.StreamV2
import org.junit.Assert.*
import org.junit.Test

class StreamV2Test {
    private val id = StreamV2.Identity("epoch", "session", "turn", "message", "gen")
    private fun opened(): StreamV2 = StreamV2().apply {
        begin(id.message); request(id.message, "r")
        snapshot(id, "r", emptyMap())
    }
    @Test fun utf8OffsetsAndReplay() {
        val s = opened()
        assertEquals(StreamV2.Result.APPLIED, s.append(id, "text", 0, 3, "你"))
        assertEquals(StreamV2.Result.IGNORE, s.append(id, "text", 0, 3, "你"))
        assertEquals(StreamV2.Result.APPLIED, s.append(id, "text", 3, 7, "😀"))
        assertEquals("你😀", s.channels(id.message)["text"]!!.text)
    }
    @Test fun gapOverlapAndGenerationRequireSnapshot() {
        val s = opened()
        s.append(id, "text", 0, 3, "abc")
        assertEquals(StreamV2.Result.SNAPSHOT, s.append(id, "text", 4, 5, "x"))
        assertEquals(StreamV2.Result.SNAPSHOT, s.append(id, "text", 2, 4, "xx"))
        assertEquals(StreamV2.Result.SNAPSHOT, s.append(id.copy(generation = "new"), "text", 3, 4, "x"))
    }
    @Test fun snapshotResponseRaceRetainsLaterFrames() {
        val s = opened()
        s.request(id.message, "r2")
        s.append(id, "text", 0, 3, "abc")
        s.append(id, "text", 3, 6, "def")
        assertEquals(StreamV2.Result.APPLIED, s.snapshot(id, "r2", mapOf("text" to StreamV2.Channel("abc", 3))))
        assertEquals("abcdef", s.channels(id.message)["text"]!!.text)
        assertEquals(StreamV2.Result.IGNORE, s.snapshot(id, "r", emptyMap()))
    }
    @Test fun delayedSnapshotCannotReplaceNewerPrefix() {
        val s = opened()
        s.append(id, "text", 0, 3, "abc")
        assertEquals(StreamV2.Result.IGNORE, s.snapshot(id, "r", emptyMap()))
        assertEquals("abc", s.channels(id.message)["text"]!!.text)
    }
    @Test fun reconnectInvalidatesOldSnapshotAndTerminalFencesAllFrames() {
        val s = opened()
        s.reconnect(); s.request(id.message, "new")
        assertEquals(StreamV2.Result.IGNORE, s.snapshot(id, "r", emptyMap()))
        s.terminal(id.message)
        assertEquals(StreamV2.Result.IGNORE, s.snapshot(id, "new", mapOf("text" to StreamV2.Channel("abc", 3))))
        assertEquals(StreamV2.Result.IGNORE, s.append(id, "text", 0, 3, "abc"))
        assertFalse(s.request(id.message, "later"))
        assertTrue(s.channels(id.message).isEmpty())
    }
    @Test fun reasoningOffsetsAreIndependentAndInvalidLengthsRequireSnapshot() {
        val s = opened()
        assertEquals(StreamV2.Result.APPLIED, s.append(id, "text", 0, 1, "a"))
        assertEquals(StreamV2.Result.APPLIED, s.append(id, "reasoning:r1", 0, 3, "想"))
        assertEquals(StreamV2.Result.SNAPSHOT, s.append(id, "text", 1, 2, "你"))
    }
    @Test fun terminalIsRecordedOnceAndRepeatsAreFenced() {
        val s = opened()
        assertFalse(s.isTerminal(id.message))
        s.terminal(id.message)
        assertTrue(s.isTerminal(id.message))
        s.terminal(id.message) // 重复终态（message_done 补推 / 终态快照后又到）不复活
        assertTrue(s.isTerminal(id.message))
        assertFalse(s.acceptsSnapshot(id.message, "r"))
        assertFalse(s.request(id.message, "again"))
    }
    @Test fun reconnectMidTurnSnapshotThenFramesNoDuplicateNoGap() {
        val s = opened()
        s.append(id, "text", 0, 3, "你")
        s.reconnect()
        assertTrue(s.request(id.message, "after"))
        assertEquals(StreamV2.Result.IGNORE, s.append(id, "text", 6, 9, "呀")) // 快照前到的新连接帧先缓冲
        assertEquals(StreamV2.Result.APPLIED, s.snapshot(id, "after", mapOf("text" to StreamV2.Channel("你好", 6))))
        assertEquals("你好呀", s.channels(id.message)["text"]!!.text)
        assertEquals(StreamV2.Result.IGNORE, s.append(id, "text", 6, 9, "呀"))
        assertEquals("你好呀", s.channels(id.message)["text"]!!.text)
    }
    @Test fun multiSegmentTurnKeepsSegmentsIndependent() {
        val s = opened()
        s.append(id, "text", 0, 3, "abc")
        s.terminal(id.message) // 第一段 tool_calls 结束
        val second = id.copy(message = "message-2", generation = "gen-2")
        s.begin(second.message); assertTrue(s.request(second.message, "r2"))
        assertEquals(StreamV2.Result.APPLIED, s.snapshot(second, "r2", mapOf("text" to StreamV2.Channel("de", 2))))
        assertEquals("de", s.channels(second.message)["text"]!!.text)
        assertTrue(s.isTerminal(id.message))
    }
}
