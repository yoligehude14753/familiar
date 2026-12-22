# 来源

- `fixtures/rtl/picorv32.v`、`fixtures/rtl/testbench_ez.v`、`fixtures/rtl/PICORV32-LICENSE.txt`：YosysHQ/picorv32 上游提交 ef203c2b0a3fb793280f5114941416c425c5b461 的原文件，未修改，和本仓库 scene-video-engineer-handoff 包里的同名文件逐字节相同。picorv32.v 为 ISC 许可（Copyright (C) 2015-2021 Claire Xenia Wolf），testbench_ez.v 文件头声明为 public domain。
- `fixtures/expected/expected-fsm.json`：按 picorv32.v L1172–L1179 的 localparam 和 L1486 起 `case (cpu_state)` 里每处 `cpu_state <=` 人工核对的状态与转移，以及 testbench_ez 复位后 200 拍的转移次数和指令路径。
- `scripts/extract_fsm.py`、`scripts/render_microarch.py`、`scripts/accept.py`：本包自写，MIT。
- 早期版本只引用一段剧情视频作场景参考，已移除：它不是工程资料。
