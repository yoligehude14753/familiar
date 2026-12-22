// FileTransfer 的缓存路径：artifact_id / 下载名来自 Core 的卡片数据，只剩点的名字（. / ..）会让路径回到上一层。
// 验：任何名字拼出来的缓存文件都落在 <cacheDir>/files/ 之内；evict 的目标永远是 files/ 下面的子目录，不会是 cacheDir 本身。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class FileTransferPathTest {
    private val cache = File("/data/user/0/dev.yoli.pam/cache")
    private fun info(id: String, name: String, mtime: Long = 0) =
        FileTransfer.Info(id, name, name, "txt", "text/plain", 1, "/v1/artifacts/$id/file", "", null, null, null, null, mtime = mtime)

    private fun inside(f: File) = f.canonicalFile.path.startsWith(File(cache, "files").canonicalFile.path + File.separator)

    @Test fun dotNamesCannotLeaveTheFilesDirectory() {
        for (id in listOf("..", ".", "...", "art_1")) for (name in listOf("..", ".", "report.txt")) {
            val f = FileTransfer.cachePath(cache, info(id, name, mtime = 5))
            assertTrue("缓存文件跑出了 files/：$id / $name → ${f.path}", inside(f))
        }
        assertEquals("__", FileTransfer.safeName(".."))
        assertEquals("report.txt", FileTransfer.safeName("report.txt"))
        assertEquals("a..b", FileTransfer.safeName("a..b")) // 中间带点的正常名字不动
    }

    @Test fun evictNeverTargetsTheCacheDirItself() {
        for (id in listOf("..", ".", "")) {
            val target = FileTransfer.evictPath(cache, id)
            assertNotEquals("删缓存不能删到 cacheDir 本身", cache.canonicalFile, target.canonicalFile)
            assertTrue(inside(File(target, "x")))
        }
    }
}
