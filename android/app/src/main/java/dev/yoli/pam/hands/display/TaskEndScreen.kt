// 任务结束 / 停下时，后台屏上的 App 要不要挪到用户的主屏（纯函数，测试：android/app/src/test/java/dev/yoli/pam/hands/display/TaskEndScreenTest.kt）。
// 后台屏上做的任务本来就不占用户的屏幕，收尾时也不去占：App 留在后台屏上，随屏一起关掉（用户当前前台是 Familiar 或别的 App 都一样）。
// 只有两种情况会挪到主屏：
//  - 要用户亲手做的那一页（登录、验证码、系统授权框；handover）：由 AgentScreen.handToUser 挪，挪之前通知上已经写明要他做什么，这里不再另挪；
//  - 用户在任务卡上明确要「去手机上看」（userAsked）：用户自己要的，才挪，并且用户正看着这个 App 时不重复挪。
// 以前这里是「用户不用手机（锁屏 / 2 分钟没碰）就把 App 还回最近任务」：会在主屏上闪一下美团 / 12306，录屏里也看得到，已去掉。
package dev.yoli.pam.hands.display

object TaskEndScreen {
    enum class Plan {
        /** App 留在后台屏上，随屏关闭（默认） */
        STAY,

        /** 已经（或正要）由 handToUser 交给用户，这里不另挪 */
        HANDED,

        /** 把 App 挪到主屏最近任务（用户明确要看） */
        MOVE,
    }

    /**
     * @param onDisplay 这件任务是在后台屏上做的（主屏上做的不归这里管）
     * @param handover 结果是要用户亲手做的那一页
     * @param userAsked 用户在卡上点了「去手机上看」
     * @param front 此刻用户前台的 App 包名（读不到为 null）
     * @param appPkg 后台屏上那个 App 的包名（读不到为 null）
     */
    fun plan(onDisplay: Boolean, handover: Boolean, userAsked: Boolean, front: String?, appPkg: String?): Plan = when {
        !onDisplay -> Plan.STAY
        handover -> Plan.HANDED
        !userAsked -> Plan.STAY
        front != null && front == appPkg -> Plan.STAY
        else -> Plan.MOVE
    }
}
