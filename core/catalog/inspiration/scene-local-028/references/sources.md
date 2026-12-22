# 方法来源与迁移限制

冻结信源是 `~/Documents/familiar-capability-research/additional-review/` 中 phase1-skill-manifest.json、phase1-skill-contracts.json、phase1-prerequisites.json、phase1-display-names.json 的 scene-local-028 完整记录。名称与范围未改。包内实现不代表冻结计划已全部验收。

准确工程为 `~/Documents/video/output/k3_model_comparison_20260717`。glm52 与 v4flash 的 content 目录中含真实 facts_and_boundaries.md、storyboard.json、narration.md 与 captions.srt。各路线的 call_manifest.json 记录调用链，qa_independent 保存历史 QA。成片已从旧 manifest 路径移走，需显式重新绑定 `~/Desktop/K3视频/` 中文件。仅找到影片的 GPT56SOL 和 KIMIK3 不进入本次双路线导入，文件名不能证明模型身份。

参考 `glm52/qa_independent/run_independent_qa.py` 的 SRT、时间轴、哈希和媒体 probe 方法，重新实现参数化轻量检查。没有复制源脚本，没有执行其中读取凭证、跑项目测试、固定 verdict、像素测量或写 QA 的逻辑。`v4flash/qa/build_quality_report.py` 提供自检思路，但不能当独立 QA。

`glm52/generate_glm52.py` 的字幕是从场景旁白派生后均分时间，不是语音对齐。`v4flash/finalize_boundary_safe_content.py` 使用固定句子清洗，本包只保留编辑留痕，不迁入固定文稿。没有迁入 renderer.py、v4_renderer.py 或生成引擎。

GLM52 的历史顶层 PASS 不抵消 PREVIEW_ONLY 音频。V4Flash 原始正文来自第三次响应，第四次为空，第四次耗时未知。不能将前三次之和当完整模型耗时，不能将第四次 request_redacted.json 认作第三次响应的配对请求。正文不能重建 usage 或调用耗时。

这些材料无本包适用的已确认再分发许可证。参考方法不授予原代码、文章、图、字体、TTS 声音或成片公开权利。verification 只保留本地证据定位与重检摘要，不是可公开 fixture，不进入外部展示包。
