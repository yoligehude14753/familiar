# 波形差异分析仪

比较同一 testbench 下两次真实仿真的 VCD 波形，定位首个差异的时间、时钟周期和信号，并用握手计数说明行为差别。

## 固定工程输入

- 先确认被测 RTL、testbench、要比较的改动、时钟信号和关注的 valid/ready 握手对。
- 在比较之前按设计参数独立写出预期结果，至少包含首个差异时间、相关信号和握手计数。
- 不把剧情视频、CSV 或口头描述当作波形输入，缺真实源文件时停止。

## 仿真两个版本

- 使用 `python3 -I scripts/waveform_diff.py run --fixture fixtures --out references/local-run`，脚本按 `fixtures/waveform-case.json` 编译原设计与打补丁版本。
- 补丁按统一 diff 精确匹配上下文后再应用，上下文对不上就报错，不会模糊套用。
- 两次仿真都由 Icarus Verilog 真实运行并写出 VCD，命令、返回码和输出哈希记录在报告里。

## 比较波形与握手

- 解析 VCD 中的作用域、别名信号、标量和向量变化，要求两份波形时间单位一致。
- 对选中信号逐一给出首个差异时间、所在周期、两边取值和全部差异区间。
- 在时钟上升沿采样 valid 与 ready，统计总握手数以及首次反压之前的握手数。
- 已有两份 VCD 时可用 `compare --actual A.vcd --expected G.vcd --signals 'tb.dut.*' --clock tb.dut.clk --handshake tb.dut.s_axis_tvalid,tb.dut.s_axis_tready` 单独比较。

## 验收与边界

- 报告里的 acceptance 逐项对照独立预期，全部一致才算通过，任何一项不符都把状态改为 acceptance_failed。
- x 与 z 按字面状态比较，不做等价推断。比较器只说明哪里不同，是否属于缺陷要由工程师在波形查看器中复核。

## Available connectors

- 本地文件连接用于读取用户明确提供的 RTL、testbench、补丁和 VCD 文件。

## Alternatives for better results

- 对大型设计改用 FST 格式和 GTKWave 等查看器，以免 VCD 体积过大。
- 让工程原有回归环境产出 golden 波形，比较结果会更贴近真实验收口径。
