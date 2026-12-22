# 执行

1. `edit_image.py`：核对原图 SHA256 → 检查 ComfyUI 可达且装有 qwen_image_edit_2509 权重 → 上传原图 → 提交 TextEncodeQwenImageEditPlus 工作流（euler/simple，默认 20 步、cfg 2.5）→ 取回模型输出 → 只在批准区域内羽化贴回原图。服务不可达返回 blocked（退出码 3），不写任何文件。
2. `check_edit.py`：逐像素比较区域外、统计区域内变化比例和主色相，并记录模型原始输出在区域外的改动比例。
3. `accept.py`：审核方用包内原图和请求重新跑 check_edit.py 并核对编辑记录。

本机只做第 2、3 步；第 1 步需要 GPU 租约，在 daheng 上的 ComfyUI 执行。
