package dev.yoli.pam.shell

import dev.yoli.pam.hands.shell.HelperProcess

/** 内置助手进程的入口：启动命令里写的是这个全名（见 HelperHandoff.HELPER_CLASS），发布后不改；实现在 hands/shell。 */
object HelperMain {
    @JvmStatic
    fun main(args: Array<String>) = HelperProcess.main(args)
}
