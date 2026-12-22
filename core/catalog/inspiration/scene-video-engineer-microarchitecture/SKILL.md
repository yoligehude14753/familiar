# 微架构可视化工作室

在用户提供真实 RTL 和对应 testbench，想看清处理器或模块内部的状态机、数据流和模块连线时使用。所有状态、转移和连线都要能指回源文件里的具体行或 testbench 里的端口连接，并用仿真波形核对。剧情视频、宣传图或模块名都不能当作规格。

## 确认源资料

先确认用户给的 RTL 文件、testbench、顶层模块名和被测实例名，记录文件哈希和上游版本。找出要可视化的状态寄存器，读它的 localparam 定义和 `case` 块。testbench 必须能用 `+vcd` 写出波形。缺 testbench、顶层名不明或要专用仿真器时，停下来列出缺什么，不从模块名推断功能。

## 从 RTL 抽结构并用仿真核对

用 pam.exec 运行抽取脚本。它从 RTL 读出每个状态的编码和定义行，以及 `case` 块里每一处状态赋值的行号，再用 Icarus Verilog 编译仿真，在时钟下降沿逐拍采样状态寄存器和内存总线握手：

```sh
python3 -I skills/inspiration_scene_video_engineer_microarchitecture/scripts/extract_fsm.py --rtl <RTL路径> --testbench <testbench路径> --top testbench --out work/microarch/fsm.json
```

status 为 ok 表示仿真里走过的每条转移都能在 RTL 找到对应赋值。status 为 mismatch 或报错时，把具体转移或报错原文告诉用户，不画图。用 pam.read 读 fsm.json，核对每类指令走的状态序列是否说得通，例如跳转只在取指态完成、访存指令进入访存态。

## 生成结构图、动画和说明

确认无误后渲染。结构图里深色边是仿真走过的转移，浅色边只在 RTL 里出现。动画逐拍高亮当前状态并列出总线握手，每帧烧入拍号和状态编码，便于逐帧核对：

```sh
"$PAM_PYTHON" skills/inspiration_scene_video_engineer_microarchitecture/scripts/render_microarch.py --fsm work/microarch/fsm.json --testbench <testbench路径> --out outputs/microarch
```

把 work/microarch/fsm.json 复制到 outputs/microarch，然后对 outputs/microarch 下的 fsm.json、fsm-diagram.png、pipeline-trace.mp4、microarch.md 逐个调用 artifact.publish。回复里写出状态数、RTL 转移数、仿真覆盖了几条、哪些没覆盖，以及每类指令走的状态序列。

## Available connectors

不需要外部连接器。只用 Familiar 的 pam.read、pam.exec、artifact.publish，以及本机的 Icarus Verilog（iverilog、vvp）和 ffmpeg。私有 RTL 仓库和规格文档需要用户授权后提供。

## Websites

只引用用户指定的项目文档和带版本的标准，记录版本和章节。

## Alternatives for better results

要看具体信号时序，用项目自己的波形查看器打开同一份 VCD。要做层级连线图，提供综合工具导出的网表或层级报告。时序收敛、面积和物理设计结论需要对应的 EDA 工具和签核报告，本技能不给这类结论。
