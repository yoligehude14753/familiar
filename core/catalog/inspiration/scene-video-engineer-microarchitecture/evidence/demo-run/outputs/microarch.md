# PicoRV32 主控状态机与数据流

源文件：picorv32.v（sha256 `0836050971b3c6cd…`）、testbench_ez.v（`bc4bb99e07b5f49f…`），ISC 许可，上游 YosysHQ/picorv32。
工具：Icarus Verilog version 13.0 (stable) (v13_0)。仿真 200 拍，时钟周期 10 ns，VCD sha256 `5966124dd3ba3b83…`。

## 模块连线

testbench 里的 `picorv32 uut` 只通过一组原生内存接口连到 256 字的测试内存：

| 端口 | 连到 testbench 信号 |
|---|---|
| clk | clk |
| resetn | resetn |
| trap | trap |
| mem_valid | mem_valid |
| mem_instr | mem_instr |
| mem_ready | mem_ready |
| mem_addr | mem_addr |
| mem_wdata | mem_wdata |
| mem_wstrb | mem_wstrb |
| mem_rdata | mem_rdata |

一次访存以 mem_valid 与 mem_ready 同拍为高完成；mem_instr 区分取指，mem_wstrb 非零为写。

## 状态（uut.cpu_state，one-hot 8 位）

| 状态 | 编码 | 定义行 |
|---|---|---|
| trap | 8'b10000000 | L1172 |
| fetch | 8'b01000000 | L1173 |
| ld_rs1 | 8'b00100000 | L1174 |
| ld_rs2 | 8'b00010000 | L1175 |
| exec | 8'b00001000 | L1176 |
| shift | 8'b00000100 | L1177 |
| stmem | 8'b00000010 | L1178 |
| ldmem | 8'b00000001 | L1179 |

## 状态转移（RTL 里每一处 `cpu_state <=` 赋值）

| 从 | 到 | RTL 行 | 仿真里出现次数 |
|---|---|---|---|
| exec | fetch | L1816, L1825 | 9 |
| fetch | ld_rs1 | L1574 | 28 |
| ld_rs1 | exec | L1648, L1722, L1750 | 9 |
| ld_rs1 | fetch | L1603, L1610, L1621, L1639, L1656, L1665, L1676, L1685, L1694 | 0 |
| ld_rs1 | ld_rs2 | L1615, L1754 | 0 |
| ld_rs1 | ldmem | L1701 | 9 |
| ld_rs1 | shift | L1710, L1742 | 0 |
| ld_rs1 | stmem | L1738 | 9 |
| ld_rs1 | trap | L1612, L1623 | 0 |
| ld_rs2 | exec | L1800 | 0 |
| ld_rs2 | fetch | L1775, L1782 | 0 |
| ld_rs2 | shift | L1792 | 0 |
| ld_rs2 | stmem | L1788 | 0 |
| ld_rs2 | trap | L1784 | 0 |
| ldmem | fetch | L1909 | 9 |
| shift | fetch | L1834 | 0 |
| stmem | fetch | L1873 | 9 |

仿真走过 7 条转移，全部能在上表找到对应 RTL 赋值；没走到的 10 条：ld_rs1->fetch、ld_rs1->ld_rs2、ld_rs1->shift、ld_rs1->trap、ld_rs2->exec、ld_rs2->fetch、ld_rs2->shift、ld_rs2->stmem、ld_rs2->trap、shift->fetch。测试程序没有移位、寄存器-寄存器运算和非法指令，所以这些转移未被仿真覆盖。

## 每类指令走的状态

| 指令 | 状态序列 |
|---|---|
| addi | fetch → ld_rs1 → exec |
| j | fetch |
| li | fetch → ld_rs1 → exec |
| lw | fetch → ld_rs1 → ldmem |
| sw | fetch → ld_rs1 → stmem |

跳转 j（JAL）在 fetch 态里直接改写 PC 并重新取指（RTL L1566–L1569），不进 ld_rs1。load/store 的下一条指令在 ldmem/stmem 态里就已取回（预取），所以取指握手出现在上一条指令的访存态里。

## 图和动画

- fsm-diagram.png：深色边是仿真里走过的转移，标注首个 RTL 行号和次数，浅色是只在 RTL 里出现的。
- pipeline-trace.mp4：前 60 拍逐拍高亮当前状态，右侧列出内存总线握手；每帧左下烧入拍号和状态编码。

## 没有验证的

- 只用了 testbench_ez 的 6 条指令，没有覆盖乘除法、压缩指令、中断和 trap。
- 这是行为级仿真的状态序列，不涉及时序收敛、面积或综合后的结构。
