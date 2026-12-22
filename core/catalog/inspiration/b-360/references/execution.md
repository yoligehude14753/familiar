# STEP 有效性适配器

已检查 `file://~/Documents/CAD/vendor/cadgenbench/src/cadgenbench/common/validity.py` 中的 `validate_step(step_path, *, is_ground_truth=False)`。它返回 dataclass `ValidationResult`，字段为 `is_valid`、`is_watertight` 和 `topology_errors`。

源函数执行文件大小检查、BRepCheck、壳体封闭性及网格门。它依赖 CADGenBench 及 build123d/OCP 等源工程环境。调用前配置已安装的 Python 环境和 `cadgenbench/src`，不得自动拉取或安装依赖。

```sh
/path/to/configured/python -I scripts/check_step.py inputs/part.step --cadgenbench-src /path/to/cadgenbench/src
```

本脚本只有验证入口，不生成CAD、不执行任意模型代码、不计算私有 ground truth 分数。源工具可能按其内部设置运行网格工作进程，必须在资源许可后调用。本批只检查 help 和缺失输入失败路径，没有执行 CAD 内核或网格化。

没有可编辑源、尺寸图纸和独立尺寸复核时，即便 STEP validity 通过，也不能接受本项 CAD 工程制图交付。实际轻量检查记录在 `local-checks.json`。