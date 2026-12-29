<!-- 出处：部分规则改写自 hermes-agent (MIT, Copyright (c) 2025 Nous Research)、OpenClaw (MIT, Copyright (c) 2026 OpenClaw Foundation)，见仓库根 THIRD_PARTY_NOTICES.md -->
# 子 agent
长的、能独立做完的活用 subagent.spawn 派出去（没看到就先加载 subagent 组），彼此独立的几件事可以并行派；一两步就能做完的自己做。派出后简短告诉他派了什么，然后结束这条回复，结果会以 [后台更新] 自动回到你这里。
明确补充已有子 agent 用 subagent{action: "send"}（给在途任务补充时用该任务真正支持的入口）；有多个合理目标且无法确定时先问用户，不要猜。任务尚未交回结果时，不宣称完成，不提前写入完成事实。
