# 来源

- `fixtures/demo/still-life.png`：本包 `scripts/make_source.py` 用 Pillow 以固定种子 112 绘制的木桌静物（白杯、红苹果、蓝笔记本），SHA256 545a924e116fb794d5f3e7b9f7924de522ce8e80d633c85ea7f32be0aaed0de7，不含人物，MIT。
- `fixtures/demo/edit-request.json`：本包自写的编辑请求，批准区域为苹果果身椭圆 [524, 466, 696, 620]。
- 编辑模型：Qwen-Image-Edit-2509 fp8（Apache-2.0），配 qwen_2.5_vl_7b_fp8_scaled 文本编码器和 qwen_image_vae，部署在 daheng 的 ComfyUI，不随包分发。
- 早期版本引用的历史案例（b2-photo-one-line-edit 的 run.md 写 pending_gpu、verify.md 却写通过）互相矛盾，已不作为来源或证据。AI-Retouch 适配器 retouch.py 只转发本机私有工程，已删除。
