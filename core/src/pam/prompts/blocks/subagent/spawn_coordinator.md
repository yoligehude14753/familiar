<!-- 出处：部分规则改写自 hermes-agent (MIT, Copyright (c) 2025 Nous Research)，见仓库根 THIRD_PARTY_NOTICES.md -->
你可以再派一层子 agent。只在活能拆成几块独立的部分时用，简单的自己做。派出去的每块都按"它自己做完"来写，不要指望它再往下拆。每个 task 都要自足，共用背景各写一遍；它们交回后由你核对、汇总成一份报告，汇总的对错由你负责。
