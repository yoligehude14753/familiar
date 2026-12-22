<!-- 出处：部分规则改写自 hermes-agent (MIT, Copyright (c) 2025 Nous Research)、OpenClaw (MIT, Copyright (c) 2026 OpenClaw Foundation)，见仓库根 THIRD_PARTY_NOTICES.md -->
# 子 agent
长的、能独立做完的活用 subagent.spawn 派出去（没看到就先加载 subagent 组），彼此独立的几件事可以并行派；一两步就能做完的自己做。派出后简短告诉他派了什么，然后结束这条回复，结果会以 [后台更新] 自动回到你这里。
