# 打印任务准备适配器

`scripts/prepare_job.py` 是本包原写的本地任务准备器，没有声称它连接或实现了打印机API。它只接受用户提供的真实任务信息，读取模型的文件大小和 SHA-256，然后输出供确认的准备记录。它不检查几何、不切片、不提交、不模拟设备状态。

```sh
python3 -I scripts/prepare_job.py --request inputs/print-request.json
```

请求必须为 JSON object，包含非空字符串 `model`、`unit`、`printer_model`、`material`、`slicer_profile`、`authorization_scope`。`model` 是包内真实文件的相对路径，支持 `.stl`、`.3mf`、`.step`、`.stp`、`.gcode`。单位只能明确写 `mm` 或 `inch`。不要把示例值或假模型放入演示夹具。字段仅定义本地准备记录，不是任何设备协议。

缺少实际设备接口时只能停在准备阶段。成功准备记录仍包含 `submitted:false`、`sliced:false`、`geometry_checked:false` 和 `device_status:unknown`。必须取得官方设备协议、真实连接和该具体任务确认后，才能实现独立提交适配器。没有依据时不猜设备路径、载荷或完成状态。

本批尝试读取候选 OctoPrint 官方文档失败，错误 `getaddrinfo ENOTFOUND docs.octoprint.org`。因此没有实现其接口。测试只检查不完整输入和越界模型路径被拒绝，不是打印功能实测。