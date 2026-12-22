package dev.yoli.pam.net

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import kotlinx.serialization.json.JsonObject

/** 目标详情「设为子目标」的候选上级：Core 算好（goals.parent_candidates：不含自己、子孙、现在的上级，每项 goal_id / title / status / parent_id），打开选择器时才取。对应 web lib/parentCandidates.ts */
object ParentCandidates {
    suspend fun load(request: suspend (String, JsonObject) -> JsonObject, goalId: String): List<JsonObject> =
        request("goals.parent_candidates", jsonOf("goal_id" to goalId)).objs("goals")
}
