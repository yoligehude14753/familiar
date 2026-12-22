// 应用锁 §3.5：锁着时藏起主窗口以外的 Compose 窗口（AlertDialog、Dialog、ModalBottomSheet、DropdownMenu 等弹出层）。
// 这些都是独立的系统窗口，层级在 Activity 主窗口之上，主窗口里的锁屏盖不住。做法：记下每个 Compose 根视图，锁着时把
// 非主窗口改成透明、不收触摸、不抢焦点、不压暗、读屏不进；解锁时只撤掉自己加的那几位。弹层本身不关、状态不丢。
package dev.yoli.pam

import android.view.View
import android.view.WindowManager
import androidx.compose.ui.platform.ViewRootForTest
import java.util.WeakHashMap

object SecondaryWindows {
    private class Saved(val addedFlags: Int, val dim: Boolean, val alpha: Float, val a11y: Int)

    /** 所有 Compose 根视图（AndroidComposeView），弱引用 */
    private val roots = WeakHashMap<View, Unit>()
    /** 被藏起来的窗口根视图 → 原值 */
    private val hidden = WeakHashMap<View, Saved>()
    private var locked = false
    private const val ADD = WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE

    fun install() {
        val prev = ViewRootForTest.onViewCreatedCallback
        ViewRootForTest.onViewCreatedCallback = { r ->
            prev?.invoke(r)
            val v = r.view
            roots[v] = Unit
            v.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
                override fun onViewAttachedToWindow(x: View) { if (locked) x.post { hide(x.rootView) } }
                override fun onViewDetachedFromWindow(x: View) { hidden.remove(x.rootView) }
            })
        }
    }

    fun apply(lock: Boolean) {
        locked = lock
        if (lock) roots.keys.toList().filter { it.isAttachedToWindow }.forEach { hide(it.rootView) }
        else hidden.keys.toList().forEach(::show)
    }

    private fun lp(root: View) = root.layoutParams as? WindowManager.LayoutParams
    private fun isSecondary(p: WindowManager.LayoutParams) = p.type != WindowManager.LayoutParams.TYPE_BASE_APPLICATION &&
        p.type != WindowManager.LayoutParams.TYPE_APPLICATION_STARTING

    private fun update(root: View, p: WindowManager.LayoutParams) {
        runCatching { root.context.getSystemService(WindowManager::class.java)?.updateViewLayout(root, p) }
    }

    private fun hide(root: View) {
        if (!locked || hidden.containsKey(root) || !root.isAttachedToWindow) return
        val p = lp(root) ?: return
        if (!isSecondary(p)) return
        val dim = p.flags and WindowManager.LayoutParams.FLAG_DIM_BEHIND != 0
        hidden[root] = Saved(ADD and p.flags.inv(), dim, root.alpha, root.importantForAccessibility)
        root.alpha = 0f // 立刻生效，不等窗口属性下一帧
        root.importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
        p.flags = (p.flags or ADD) and WindowManager.LayoutParams.FLAG_DIM_BEHIND.inv()
        update(root, p)
    }

    private fun show(root: View) {
        val s = hidden.remove(root) ?: return
        if (!root.isAttachedToWindow) return
        root.alpha = s.alpha
        root.importantForAccessibility = s.a11y
        val p = lp(root) ?: return
        p.flags = (p.flags and s.addedFlags.inv()) or (if (s.dim) WindowManager.LayoutParams.FLAG_DIM_BEHIND else 0)
        update(root, p)
    }
}
