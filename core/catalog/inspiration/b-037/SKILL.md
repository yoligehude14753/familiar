# 3D打印建模师

用户需要按真实尺寸生成可修改的打印零件时使用。先确认零件用途、尺寸、材料与工艺，避免把网格检查或切片成功说成装配、承载或耐久验证。

## 约束与参数

从用户实测尺寸建立参数表，注明单位、公差、余量和自定参数。确认材料、喷嘴、打印板和摆放要求。本包自带的参数源 `scripts/headphone_hook.py` 只覆盖桌边耳机挂钩，参数入口为桌板厚度和夹口余量。其他零件需要实际可编辑CAD源或专用引擎，不能强套这个模型。

## 生成与几何核对

- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括子目录，再从该技能目录运行包内脚本，出错就修正输入或参数，不要另写脚本替代。把最终交付文件写到工作区 `outputs/<任务名>/`，Familiar 只把 `outputs/` 里的文件登记为本次产物。
运行 `uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 python -I scripts/slice_hook.py --out-dir <输出目录> --desk 25 --fit -0.4`。脚本先导出 STL，再由 `scripts/measure_hook.py` 用射线从网格本身量出夹口内宽、钩子内宽、壁厚、下伸深度和上臂长度，同时报告闭合性、面朝向一致性与体积。把实测值逐项对照请求里独立算出的期望值，例如 25 加上 -0.4 得到夹口 24.6mm。需要STEP或其他实体格式时，必须使用真正支持该格式的CAD引擎，不能重命名STL。

## 切片与打印条件

同一脚本把 BambuStudio 自带的打印机、工艺和耗材系统预设展开成独立文件，按请求改用纹理 PEI 板，再调用 BambuStudio 命令行切片并导出 3MF 工程。读回 G-code 头部和配置块，确认机型、喷嘴、材料、热床温度、层高、墙数和支撑开关与请求一致，记录预计时间与耗材克数。所有输出只写进指定目录。切片成功只说明可切片，不说明已经打印。

## 交付与制造边界

交付参数源、STL、3MF 切片工程、实测尺寸记录和打印条件。对夹持余量、材料弹性和承载只记录依据与未知项，并说明太紧或太松时改 `--fit` 的方向。未试打时明确装配与强度未验收。缺少输入尺寸、切片器或依赖时停止在缺失阶段，不能复用旧结果冒充新运行。

## Available connectors

No connector is required. The run needs uv for the ephemeral numpy and trimesh environment and a local BambuStudio install for slicing. No printer connection is used or claimed.

## Websites

Use printer and material vendor specifications only when provided or authorized for lookup. Record the exact profile and date. Do not infer a material's print conditions from a different printer.

## Alternatives for better results

Use a solid CAD engine for STEP and exact topology requirements. Use the slicer GUI preview for detailed support, overhang and seam review. Use a measured test print before claiming fit, strength or durability.
