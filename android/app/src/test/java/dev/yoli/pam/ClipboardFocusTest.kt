// 真正的剪贴板读取只能发生在窗口获焦后，等待期间界面可销毁。
// 用 JUnit 运行 ClipboardFocusTest，按顺序发送窗口焦点事件。
// 依赖 Android SDK 的监听接口和 Kotlin 协程，无需设备。
package dev.yoli.pam

import android.view.ViewTreeObserver.OnWindowFocusChangeListener
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class ClipboardFocusTest {
    private var focused = false
    private var listener: OnWindowFocusChangeListener? = null
    private var reads = 0

    private fun focus(value: Boolean) {
        focused = value
        listener?.onWindowFocusChanged(value)
    }

    private suspend fun inspect() {
        awaitClipboardFocus(
            hasFocus = { focused },
            addListener = { check(listener == null); listener = it },
            removeListener = { assertSame(listener, it); listener = null },
        )
        check(focused)
        reads++
    }

    @Test fun coldStartDefersUntilFocusAndDoesNotReadAgainOnResume() = runBlocking {
        val startup = launch(start = CoroutineStart.UNDISPATCHED) { inspect() }
        assertEquals(0, reads)
        focus(false)
        yield()
        assertEquals(0, reads)
        focus(true)
        startup.join()
        assertEquals(1, reads)
        assertNull(listener)
        focus(false)
        focus(true)
        assertEquals(1, reads)
    }

    @Test fun focusLostBeforeContinuationRunsStillPreventsRead() = runBlocking {
        val request = launch(start = CoroutineStart.UNDISPATCHED) { inspect() }
        focus(true)
        focus(false)
        yield()
        assertEquals(0, reads)
        focus(true)
        request.join()
        assertEquals(1, reads)
    }

    @Test fun disposedWindowCancelsInspectionAndRemovesListener() = runBlocking {
        val request = launch(start = CoroutineStart.UNDISPATCHED) { inspect() }
        request.cancelAndJoin()
        assertNull(listener)
        focus(true)
        assertEquals(0, reads)
    }

    @Test fun focusedPasteReadsImmediatelyWithoutListener() = runBlocking {
        focus(true)
        awaitClipboardFocus({ focused }, { error("already focused") }, { error("no listener") })
        inspect()
        assertEquals(1, reads)
        assertNull(listener)
    }
}
