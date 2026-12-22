// 本机核这一版的依赖装没装上（docs/design/deps-mirror.md、proto/CONTRACT.md hello_ok.deps / deps.status）：装不上时 Core 用上一版环境起，
// 端上顶部提示一句；Core 联网后后台补装好了发 deps.status（ok=true）收起。手机连 Mac / Windows 本机核时也一样。
package dev.yoli.pam.net

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/** {ok, missing} → 装好没有；只有明确 ok == false 才算没装上（旧 Core 没这个字段、服务器部署都算装好了） */
fun depsOkOf(o: JsonObject?): Boolean = (o?.get("ok") as? JsonPrimitive)?.booleanOrNull != false
