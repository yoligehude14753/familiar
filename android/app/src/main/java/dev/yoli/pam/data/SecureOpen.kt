// 加密存储（pam_secure：Core 地址、令牌、bound_host、名册）打不开时怎么办。
// 原来 SecureStore.open() 对「任何异常」都删掉整个 pam_secure 重建：换包 / 开机早期 / 密钥库暂时不可用这类瞬时错误也会把登录态和配对绑定清空，
// 用户感受就是「升级后又要重新配对」。现在只对明确的密钥永久失效（还原备份 / 恢复出厂换了密钥）才清；瞬时错误重试，仍失败就用内存兜底（本次进程要重新登录），
// 磁盘上的文件原样保留，下次启动密钥库恢复后自己回来。
package dev.yoli.pam.data

import android.content.SharedPreferences
import java.security.UnrecoverableKeyException
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.AEADBadTagException

internal object SecureOpenPolicy {
    enum class Action { Retry, Wipe, Defer }

    const val MAX_RETRIES = 3
    const val RETRY_GAP_MS = 150L

    /** 打开失败时执行重试 / 清理 / 内存兜底；存储操作由调用方提供。 */
    fun open(create: () -> SharedPreferences, wipe: () -> Unit, onFailure: (Exception, Int) -> Unit,
             pause: (Long) -> Unit = Thread::sleep): SharedPreferences {
        var failures = 0
        var wiped = false
        while (true) {
            try {
                return create()
            } catch (e: Exception) {
                failures++
                onFailure(e, failures)
                when (decide(e, failures, wiped)) {
                    Action.Retry -> pause(RETRY_GAP_MS * failures)
                    Action.Wipe -> { wipe(); wiped = true }
                    Action.Defer -> return MemoryPrefs()
                }
            }
        }
    }

    /** 异常链里有这些才算「密钥永久对不上文件」，其余一律当瞬时 */
    fun permanent(e: Throwable): Boolean {
        var t: Throwable? = e
        var depth = 0
        while (t != null && depth++ < 8) {
            if (t is AEADBadTagException || t is UnrecoverableKeyException ||
                t.javaClass.name == "android.security.keystore.KeyPermanentlyInvalidatedException"
            ) return true
            t = t.cause
        }
        return false
    }

    /** [failures] = 到这次为止连续失败几次（≥1）；[wiped] = 已经清过一次还是不行 */
    fun decide(e: Throwable, failures: Int, wiped: Boolean): Action = when {
        permanent(e) && !wiped -> Action.Wipe
        permanent(e) -> Action.Defer
        failures <= MAX_RETRIES -> Action.Retry
        else -> Action.Defer
    }
}

/** 只在内存里的 SharedPreferences：加密存储暂时打不开时顶一下，不写磁盘 */
internal class MemoryPrefs : SharedPreferences {
    private val m = ConcurrentHashMap<String, Any>()

    override fun getAll(): MutableMap<String, *> = HashMap(m)
    override fun getString(key: String, defValue: String?): String? = m[key] as? String ?: defValue
    @Suppress("UNCHECKED_CAST")
    override fun getStringSet(key: String, defValues: MutableSet<String>?): MutableSet<String>? = (m[key] as? Set<String>)?.toMutableSet() ?: defValues
    override fun getInt(key: String, defValue: Int): Int = m[key] as? Int ?: defValue
    override fun getLong(key: String, defValue: Long): Long = m[key] as? Long ?: defValue
    override fun getFloat(key: String, defValue: Float): Float = m[key] as? Float ?: defValue
    override fun getBoolean(key: String, defValue: Boolean): Boolean = m[key] as? Boolean ?: defValue
    override fun contains(key: String): Boolean = m.containsKey(key)
    override fun registerOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) {}
    override fun unregisterOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) {}

    override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
        private val puts = HashMap<String, Any>()
        private val removes = HashSet<String>()
        private var clear = false
        override fun putString(key: String, value: String?) = apply { if (value == null) removes += key else puts[key] = value }
        override fun putStringSet(key: String, values: MutableSet<String>?) = apply { if (values == null) removes += key else puts[key] = values.toSet() }
        override fun putInt(key: String, value: Int) = apply { puts[key] = value }
        override fun putLong(key: String, value: Long) = apply { puts[key] = value }
        override fun putFloat(key: String, value: Float) = apply { puts[key] = value }
        override fun putBoolean(key: String, value: Boolean) = apply { puts[key] = value }
        override fun remove(key: String) = apply { removes += key }
        override fun clear() = apply { clear = true }
        override fun commit(): Boolean {
            if (clear) m.clear()
            removes.forEach { m.remove(it) }
            m.putAll(puts)
            return true
        }
        override fun apply() { commit() }
    }
}
