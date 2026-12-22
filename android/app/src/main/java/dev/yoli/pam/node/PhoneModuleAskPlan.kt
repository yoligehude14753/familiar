// 用户在这台手机的设置里打开一个高敏手机模块（PhoneModules）时，要问哪几步授权、按什么顺序（界面在 ui/PhoneModuleAsk.kt）。
// 能弹系统框的项并成一步（系统依次弹框），要去系统设置开的每项一步；已经开着的、这台手机上用不上的不问。
// 每一步在这次打开里只走一次：拒了或跳过，模块照样开着，缺的项留在 设置 › 权限 显示「去开启」。纯逻辑，单测 PhoneModuleAskPlanTest
package dev.yoli.pam.node

object PhoneModuleAskPlan {
    sealed interface Step {
        /** 一次弹系统授权框：items 是权限页的项名 */
        data class Runtime(val items: List<String>) : Step
        /** 去系统设置（或 Health Connect、无线调试配对）开一项 */
        data class Settings(val item: String) : Step
    }

    /**
     * [applicable] 这台手机上有没有这一项（小米专有项、Android 12 以下的无线调试配对没有）；[granted] 此刻开没开；
     * [byDialog] 这一项能不能直接弹系统框（后台定位在 Android 11+ 只能去设置里选「始终允许」，算设置项）。
     * 弹框的项排在前面一起问：到某地提醒要先有前台定位，系统才给后台定位
     */
    fun steps(moduleId: String, applicable: (String) -> Boolean, granted: (String) -> Boolean, byDialog: (String) -> Boolean): List<Step> {
        val missing = PhoneModules.askItems(moduleId).filter { applicable(it) && !granted(it) }
        val dialogItems = missing.filter(byDialog)
        val settingsSteps = missing.filterNot(byDialog).map { Step.Settings(it) }
        return (if (dialogItems.isEmpty()) emptyList() else listOf(Step.Runtime(dialogItems))) + settingsSteps
    }

    /** 下一步：按顺序第一个这次还没走过、且还没开的（配对成功后无障碍可能已经被 Familiar 自己开了，就不再问） */
    fun next(steps: List<Step>, visited: Set<Step>, granted: (String) -> Boolean): Step? = steps.firstOrNull { step ->
        step !in visited && when (step) {
            is Step.Runtime -> !step.items.all(granted)
            is Step.Settings -> !granted(step.item)
        }
    }
}
