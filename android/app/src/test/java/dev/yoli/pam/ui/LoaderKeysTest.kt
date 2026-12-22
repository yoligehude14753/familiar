package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** rememberLoader：换了 key（查询词 / 对象）再拉失败，旧 key 的内容不能留在新 key 名下显示 */
class LoaderKeysTest {
    @Test fun failureUnderOtherKeyDropsOldData() {
        assertFalse(Loader.keepAfterFailure(listOf<Any?>("goal-1"), listOf<Any?>("goal-2")))
        assertFalse(Loader.keepAfterFailure(listOf<Any?>(true, "张"), listOf<Any?>(true, "张三")))
    }

    @Test fun failureUnderSameKeysOrCacheKeepsData() {
        assertTrue(Loader.keepAfterFailure(listOf<Any?>("goal-1"), listOf<Any?>("goal-1")))
        assertTrue(Loader.keepAfterFailure(null, listOf<Any?>("goal-2"))) // 只是首屏缓存：照旧留着
        assertTrue(Loader.keepAfterFailure(emptyList(), emptyList()))
    }

    @Test fun loaderRecordsKeysItsDataWasLoadedUnder() {
        val l = Loader<String>(null)
        assertTrue(l.dataKeys == null)
        l.dataKeys = listOf<Any?>("a")
        assertFalse(Loader.keepAfterFailure(l.dataKeys, listOf<Any?>("b")))
    }
}
