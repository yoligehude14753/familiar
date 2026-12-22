# 工作契约

来源：phase1-skill-contracts.json 的 a-588；冻结 schema：proto/CONTRACT.md 第 9-45 行。

输入是“角色动作、循环、目标尺寸和体积限制”，输出是“能无缝循环、尺寸体积达标的GIF表情文件”。步骤是确认规格、设计回环关键帧、用授权素材合成、编码调色板与帧率、检查首尾和体积。adapter 只接受显式帧清单，未提供帧时不合成替代素材。

历史来源 `slack-gif-creator` 的 `core/gif_builder.py` 与 `core/validators.py` 已检查接口和 Apache-2.0 LICENSE；本包不复制其代码。cl-gif-sticker 的图像和 demo 标为内部使用，只作方法参考，不进入本包公开 fixture/media。
