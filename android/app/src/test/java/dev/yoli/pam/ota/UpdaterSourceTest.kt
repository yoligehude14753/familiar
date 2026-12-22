package dev.yoli.pam.ota

import org.junit.Assert.assertEquals
import org.junit.Test

class UpdaterSourceTest {
    private val path = "/v1/app/i/0123456789abcdef/android-cn.apk"
    private val mirror = "http://59.110.42.197:28811$path"
    private val bases = listOf("https://a.example", "https://b.example")

    @Test fun mirrorFirstThenEveryEntry() {
        val rel = Updater.Release("0.1.0", 2, path, "a".repeat(64), mirror = mirror)
        assertEquals(listOf(mirror, "https://a.example$path", "https://b.example$path", mirror),
            (0..3).map { Updater.sourceAt(rel, bases, it) })
    }

    @Test fun withoutMirrorUnchanged() {
        val rel = Updater.Release("0.1.0", 2, path, "a".repeat(64))
        assertEquals(listOf("https://a.example$path", "https://b.example$path"), (0..1).map { Updater.sourceAt(rel, bases, it) })
        assertEquals("https://x$path", Updater.sourceAt(rel.copy(url = "https://x$path"), emptyList(), 1))
    }

    @Test fun onlyContentAddressedApkMirrors() {
        assertEquals(mirror, Updater.mirrorOf(mirror))
        for (bad in listOf(null, "", "ftp://h$path", "http://u@h$path", "http://h/v1/app/android-cn.apk", "http://h/v1/app/i/0123456789abcdef/a.exe"))
            assertEquals(bad.toString(), "", Updater.mirrorOf(bad))
    }
}
