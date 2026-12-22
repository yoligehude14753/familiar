package dev.yoli.pam.net

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareUriGuardTest {
    private val pkg = "dev.yoli.pam"
    private val roots = listOf("/data/user/0/dev.yoli.pam", "/data/data/dev.yoli.pam")
    private fun ok(scheme: String?, auth: String? = null, path: String? = null) = ShareUriGuard.allowed(scheme, auth, path, pkg, roots)

    @Test fun ownPrivateFilesAreRejected() {
        assertFalse(ok("file", null, "/data/user/0/dev.yoli.pam/files/datastore/session.pb"))
        assertFalse(ok("file", null, "/data/data/dev.yoli.pam/files/logs/2026-11-19.log"))
        assertFalse(ok("file", null, "/data/user/0/dev.yoli.pam/../dev.yoli.pam/files/x")) // 绕路写法
        assertFalse(ok("file", null, "/proc/self/environ"))
        assertFalse(ok("content", "dev.yoli.pam.fileprovider", "/x"))
        assertFalse(ok("content", "dev.yoli.pam", "/x"))
        assertFalse(ok("android.resource", "dev.yoli.pam"))
        assertFalse(ok(null))
    }

    @Test fun otherAppsAndSharedStorageAreAccepted() {
        assertTrue(ok("content", "com.android.providers.media.documents", "/document/image:1"))
        assertTrue(ok("content", "media", "/external/images/media/9"))
        assertTrue(ok("file", null, "/sdcard/Download/a.pdf"))
        assertTrue(ok("file", null, "/storage/emulated/0/DCIM/a.jpg"))
        assertTrue(ok("content", "dev.yoli.pamx.docs", "/a")) // 前缀只认「包名.」，不误伤别的 App
    }
}
