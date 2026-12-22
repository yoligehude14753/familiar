package dev.yoli.pam

import dev.yoli.pam.ui.platformSub
import org.junit.Assert.assertEquals
import org.junit.Test

class ModelsPlatformSubTest {
    private fun sub(model: String?, n: Int) = platformSub(model, n, { "$it 个服务互为备用" }, "不走付费 API")

    @Test
    fun singleProviderShowsNoBackup() {
        assertEquals("qwen3.6-35b · 不走付费 API", sub("qwen3.6-35b", 1))
    }

    @Test
    fun backupCountComesFromCore() {
        assertEquals("qwen3.6-35b · 2 个服务互为备用 · 不走付费 API", sub("qwen3.6-35b", 2))
    }

    @Test
    fun missingModel() {
        assertEquals("不走付费 API", sub(null, 0))
    }
}
