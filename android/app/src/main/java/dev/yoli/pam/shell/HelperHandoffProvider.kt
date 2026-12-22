package dev.yoli.pam.shell

import dev.yoli.pam.hands.shell.HandoffProvider

/** 内置助手交接 Binder 的入口：清单里登记的是这个全名；实现在 hands/shell。 */
class HelperHandoffProvider : HandoffProvider()
