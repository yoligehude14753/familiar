// 测试用：慢线路模拟。客户端 Socket 的写出流按 bps 字节/秒限速（每写一块就睡到该块在线上「走完」的时间），
// 所以排不出去的字节只会堆在 OkHttp 的发送队列里，和真实 100–200 KB/s 公网线路上「内核缓冲很小」的情形一致。
// 不用 TCP 限速代理：代理只能限住代理自己的读取速度，客户端发送缓冲 + 代理接收缓冲这两段内核缓冲吞多少由操作系统说了算——
// macOS 15（darwin 25）上 SO_SNDBUF/SO_RCVBUF 设成 16 KB 也不生效，实测一个方向能吞约 400–600 KB，100 KB/s 下就是 4–6 s 的「假排队」，
// 把 NoisePriorityTest / UploadStarvationTest 要量的「ping 前面排了多少字节」盖住，测试在新系统上稳定红、在旧系统上绿。
package dev.yoli.pam.net

import java.io.OutputStream
import java.net.InetAddress
import java.net.Socket
import java.net.SocketAddress
import javax.net.SocketFactory

class SlowLinkSocketFactory(private val bps: Long) : SocketFactory() {
    private val d = getDefault()
    private fun slow(s: Socket): Socket = SlowSocket(s, bps)
    override fun createSocket() = slow(d.createSocket())
    override fun createSocket(h: String?, p: Int) = slow(d.createSocket(h, p))
    override fun createSocket(h: String?, p: Int, a: InetAddress?, lp: Int) = slow(d.createSocket(h, p, a, lp))
    override fun createSocket(a: InetAddress?, p: Int) = slow(d.createSocket(a, p))
    override fun createSocket(a: InetAddress?, p: Int, la: InetAddress?, lp: Int) = slow(d.createSocket(a, p, la, lp))
}

/** OkHttp 用到的 Socket 方法全部转给真 socket，只把写出流换成限速的 */
private class SlowSocket(private val s: Socket, bps: Long) : Socket() {
    private val out = object : OutputStream() {
        private val o get() = s.getOutputStream()
        override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
        override fun write(b: ByteArray, off: Int, len: Int) {
            var i = 0
            while (i < len) {
                val n = minOf(1460, len - i)
                o.write(b, off + i, n); o.flush()
                Thread.sleep(maxOf(1L, n * 1000L / bps))
                i += n
            }
        }
        override fun flush() = o.flush()
        override fun close() = o.close()
    }
    override fun connect(e: SocketAddress?) = s.connect(e)
    override fun connect(e: SocketAddress?, t: Int) = s.connect(e, t)
    override fun bind(a: SocketAddress?) = s.bind(a)
    override fun getInputStream() = s.getInputStream()
    override fun getOutputStream(): OutputStream = out
    override fun close() = s.close()
    override fun isClosed() = s.isClosed
    override fun isConnected() = s.isConnected
    override fun isBound() = s.isBound
    override fun shutdownInput() = s.shutdownInput()
    override fun shutdownOutput() = s.shutdownOutput()
    override fun isInputShutdown() = s.isInputShutdown
    override fun isOutputShutdown() = s.isOutputShutdown
    override fun setSoTimeout(t: Int) { s.soTimeout = t }
    override fun getSoTimeout() = s.soTimeout
    override fun setTcpNoDelay(on: Boolean) { s.tcpNoDelay = on }
    override fun getTcpNoDelay() = s.tcpNoDelay
    override fun setKeepAlive(on: Boolean) { s.keepAlive = on }
    override fun getKeepAlive() = s.keepAlive
    override fun getInetAddress(): InetAddress? = s.inetAddress
    override fun getLocalAddress(): InetAddress = s.localAddress
    override fun getPort() = s.port
    override fun getLocalPort() = s.localPort
    override fun getRemoteSocketAddress(): SocketAddress? = s.remoteSocketAddress
    override fun getLocalSocketAddress(): SocketAddress? = s.localSocketAddress
}
