# 图片精修工作室

仅在用户授权编辑已有图片，并明确目标区域、要做的改动和必须保留的内容时使用。用真实的图像编辑模型改图，只把批准区域贴回原图，然后打开结果逐像素核对。不要把文生图、全图重绘、代码涂色或历史演示称作这次的编辑结果。

## 理解输入

先读完用户的编辑请求，确认原图文件、批准区域（形状和像素框）、目标效果、保留清单和随机种子。用 pam.exec 算原图 SHA256，和请求里批准的 source_sha256 比对，不一致就停下，区域不能套到另一张图上。区域不清楚、保留条件互相冲突或原图来源不明时先问用户。

## 调用真实编辑模型

编辑请求要写成 JSON 文件交给脚本，包含 instruction、region、source_sha256、seed 等字段。用 pam.exec 运行编辑脚本，它会把原图上传给已部署的 Qwen-Image-Edit-2509（ComfyUI），等模型返回结果，再只在批准区域内贴回原图：

```sh
"$PAM_PYTHON" skills/inspiration_v_edit_image/scripts/edit_image.py --request <编辑请求.json> --image <原图> --out outputs/v-edit
```

服务地址默认读环境变量 EDIT_COMFY_URL。脚本返回 status blocked 表示编辑服务不可用，这时如实告诉用户缺编辑服务，不要换别的办法造一张图。返回 ok 时会写出 model-output.png（模型原始输出）、region-mask.png、edited.png 和 edit-record.json（端点、模型文件、prompt_id、种子、耗时）。

## 打开结果核对保留约束

用 pam.exec 运行核对脚本，它逐像素比较原图和结果：区域外必须完全相同，区域内的改动要看得见、颜色要落在目标色相范围里，同时如实记录模型原始输出在区域外改了多少：

```sh
"$PAM_PYTHON" skills/inspiration_v_edit_image/scripts/check_edit.py --source <原图> --request <编辑请求.json> --edit outputs/v-edit --report outputs/v-edit/check.json
```

能看图时再读一遍 edited.png，确认苹果、杯子这类主体形状没坏，保留清单里的东西都还在。status 不是 ok 就把失败项原样告诉用户，不说完成。

## 交付与停止条件

对 outputs/v-edit 下的 edited.png、model-output.png、region-mask.png、edit-record.json、check.json 逐个调用 artifact.publish。回复里写清改了哪个区域、用的模型和种子、目标色相前后数值、区域外是否逐像素不变、模型原始输出在区域外改了多少比例（这些改动没有进交付图）。原图永不覆盖。未授权的个人或客户图像不进公开示例。

## Available connectors

编辑模型由部署方提供的 ComfyUI 服务承担，脚本只发 /upload/image、/prompt、/history、/view 请求，不起停服务。没有可用服务时停在 blocked。

## Websites

不需要网站。

## Alternatives for better results

需要精确边缘时，提供批准的掩膜 PNG 代替椭圆或矩形区域。需要多处改动时逐处单独请求和核对，不要一次全图重绘。只需调色、裁切这类确定性操作时，不必调用生成式模型。
