package dev.yoli.pam

import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.node.NodePolicy.Answer
import org.junit.Assert.assertEquals
import org.junit.Test

class NodeAskAnswerTest {
    @Test
    fun timeoutIsUnansweredNotDenied() {
        assertEquals(Answer.Unanswered, NodePolicy.answerOf(null))
    }

    @Test
    fun userChoices() {
        assertEquals(Answer.Allowed, NodePolicy.answerOf("allow_once"))
        assertEquals(Answer.Allowed, NodePolicy.answerOf("allow_always"))
        assertEquals(Answer.Denied, NodePolicy.answerOf("deny"))
        assertEquals(Answer.Denied, NodePolicy.answerOf("deny_always"))
    }
}
