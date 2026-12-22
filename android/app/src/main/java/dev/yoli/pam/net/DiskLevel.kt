// 磁盘低水位档（docs/design/storage.md、proto/CONTRACT.md hello_ok.disk / storage.level）：Core 按剩余空间分 ok / low / critical / readonly 四档。
package dev.yoli.pam.net

val DISK_LEVELS = listOf("ok", "low", "critical", "readonly")

/** 旧 Core 没有这个字段、或新 Core 多出不认识的档：都当 ok，不误报 */
fun diskLevelOf(v: String?): String = v?.takeIf { it in DISK_LEVELS } ?: "ok"
