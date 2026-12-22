// 出处：nanoMuse android/src/android/app/src/main/java/io/github/nanomuse/net/OkHttpAwait.kt（GPL-3.0-or-later，commit f86708a）
// 发请求并挂起到 read 读完响应：协程取消就取消这次请求（含已收到头、正在读体）。withContext(IO) 里的 execute() 不理取消，
// 会把 IO 线程一直卡到 OkHttp 自己超时（挑地址的探测最长 8 s、预览取文件 60 s）。
// read 在 OkHttp 的回调线程里跑；响应在调用方恢复前关掉，取消后才到的响应直接关掉。网络错误照 execute() 抛 IOException，取消抛 CancellationException。
package dev.yoli.pam.net

import java.io.IOException
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.Response

suspend fun <T> Call.await(read: (Response) -> T): T = suspendCancellableCoroutine { cont ->
    enqueue(object : Callback {
        override fun onResponse(call: Call, response: Response) {
            if (!cont.isActive) { response.close(); return }
            try {
                cont.resume(response.use(read))
            } catch (error: Exception) {
                if (!cont.isCancelled) cont.resumeWithException(error)
            }
        }

        override fun onFailure(call: Call, e: IOException) {
            if (!cont.isCancelled) cont.resumeWithException(e)
        }
    })
    cont.invokeOnCancellation { cancel() }
}
