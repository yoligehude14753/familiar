# SystemC仿真工作台

为真实 SystemC 模型建立可复查的编译、运行、日志对照和瓶颈结论链路，并用独立复算核对每个数字。

## 固定模型与预期

- 先确认模型源文件、上游 golden 日志、要扫描的参数和性能目标。
- 在运行 SystemC 之前用不依赖 SystemC 的方法写出预期指标，本包用 `fixtures/independent_replica.py` 按模型语义做纯 Python 离散事件复算。
- 不把剧情视频或编造的 CSV 当作 SystemC 输入，缺真实模型时停止。

## 准备工具链

- 已安装 SystemC 时用 `--systemc-home` 或环境变量 `SYSTEMC_HOME` 指向含 `include/systemc.h` 和 `lib/libsystemc.*` 的目录。
- 未配置时 `run` 会下载 SystemC 3.0.1 官方归档，校验 sha256 后用 CMake 构建到临时目录，用完即删。
- 也可以用 `setup --prefix DIR` 把同一版本长期安装到指定目录。

## 编译运行并对照

- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括 `fixtures/` 下的子目录，再从该技能目录运行包内脚本。脚本报错就修正输入或参数，不要另写一份脚本替代它。
- 使用 `python3 -I scripts/systemc_run.py run --fixture fixtures --out references/local-run`，脚本逐个编译模型并运行。
- simple_fifo 的输出去掉库启动横幅后必须与上游 golden.log 完全一致。
- simple_perf 按配置的 FIFO 深度逐一运行，解析平均深度、最大深度、传输字符数、总时间和每字符传输时间，并按 sc_time 打印单位换算。

## 判定瓶颈与边界

- 在 Familiar 中运行时，脚本是从技能目录运行的，工作区 `outputs/` 在上两级，所以写 `--out ../../outputs/<任务名>/`。写成 `--out outputs/<任务名>/` 会把报告留在技能目录里，Familiar 只把工作区 `outputs/` 里的文件登记为本次产物，报告、日志等最终交付文件都要留在那里。
- 对每个性能目标取满足目标的最小 FIFO 深度，再与独立复算的答案对照。
- 脚本先探测本机 C 库 rand 的前五个值，只有确认是 Park-Miller 序列时才拿指标和复算比较，否则状态记为 platform_mismatch。
- 编译成功不等于结论正确，acceptance 全部通过才算验证完成。

## Available connectors

- 本地文件连接用于读取用户明确提供的 SystemC 模型、golden 日志和预期结果。

## Alternatives for better results

- 让模型使用自带的确定性随机数生成器，结果就不再依赖平台的 rand 实现。
- 对更大的模型使用工程原有的 CMake 构建入口和回归脚本，避免手工拼接编译参数。
