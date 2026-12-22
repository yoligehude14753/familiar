// 取外部地址（文档里的网络图片等）时限制读多少：对方给多大都整份 bytes() 进内存会撑爆内存，超过上限就当没取到。
package dev.yoli.pam.net

import java.io.InputStream

object BodyCap {
    /** 外链图片最多读这么多（解码前的字节） */
    const val IMAGE_LIMIT = 12L * 1024 * 1024

    /** 声明的长度（-1 = 没声明）已超限直接不读；否则最多读 limit 字节，多出一个字节就返回 null，不把后面的读进来 */
    fun read(input: InputStream, declared: Long, limit: Long): ByteArray? {
        if (declared > limit) return null
        val out = java.io.ByteArrayOutputStream()
        val buf = ByteArray(16 * 1024)
        var total = 0L
        while (true) {
            val n = input.read(buf)
            if (n < 0) break
            total += n
            if (total > limit) return null
            out.write(buf, 0, n)
        }
        return out.toByteArray()
    }
}
