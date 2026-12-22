# 工作契约

来源是 phase1-skill-contracts.json 与 phase1-prerequisites.json 的 `scene-video-engineer-systemc`。输入为架构方案、SystemC工具链与仿真条件，输出为模型文件、编译运行记录及瓶颈结果。

已检查本机 `pkg-config --modversion systemc`，实际返回找不到 systemc。C++ 编译器与 cmake 存在。真实模型/testbench/golden 仍未定位，剧情 MP4 不构成工程输入。

adapter 查询现有工具链和真实工程文件，不生成模型，不猜测构建入口，不执行远程写入或高资源任务。
