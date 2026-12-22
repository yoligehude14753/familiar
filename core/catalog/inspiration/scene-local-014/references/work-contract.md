# 本地比较工作契约

`compare_media.py audit` 接受 `task` JSON。路径相对 task 文件解析，symbolic links 禁止。每个文件路径旁必须声明真实 SHA-256。脚本读文件并重算摘要，不搬运历史材料。

任务对象必须含：

- `task_id`、`version`、`kind`（`image_generation`、`image_edit`、`video_generation`、`video_edit`）和 `prompt`。
- `inputs`：至少一项 `{path, sha256, version}`，图像编辑第一项或任务指定索引为原图。
- `criteria.dimensions`：任务定义的 `{id, definition}` 数组。要求候选 review 对每个维度给出 `pass`、`fail` 或 `uncertain` 及具体证据。定义不能只写维度名称。
- `candidates`：至少两项，ID 唯一。每个候选提供 `status`、`model`、`model_version`、`config`、`output:{path, sha256}`、`execution_evidence:{path, sha256}`、`elapsed_seconds`、`usage`。`usage` 需是真实用量对象，或包含明确未知原因的对象。缺输出就是失败，日志不能替代输出。

图像编辑在 `criteria.protection` 中声明：`metric` 固定为 `protected_rgb_changed_fraction`、任务标准定义的 `channel_delta` 和 `max_fraction`、`source_input`、`standard_basis`、`protected_mask` 与 `edit_mask` 文件和摘要。输入和输出须为同尺寸 RGB，mask 为同尺寸 1-bit/L 灰度且只有 0/255。脚本不推断缩放、配准、EXIF 方向或色彩空间。它测量保护区中 RGB 任一通道超过 delta 的像素占比，并与任务给定阈值比较；编辑区的质量由独立维度审看。

Review 文件结构为 `{task_sha256, candidates:{<candidate_id>: review}}`。Review 含匹配输出 `output_sha256`、`reviewer`、`reviewed_at`、完整 `dimensions`、`issues`、`evidence:{path, sha256}`。视频另含 `video:{watched_intervals:[[start,end],...], listened_intervals:[[start,end],...], continuity_issues:[], continuity_notes}`。区间以秒计，必须无间断覆盖真实时长。无音轨时以 `audio_absent_confirmed:true` 替代听取区间。它们是审看者声明，不是播放行为证明。

报告中的 `local_media_audit` 是本地检查结果，不是 marketplace `run_id`。只有所有候选真实输出、技术检查和所有冻结标准通过时 `quality_acceptance` 才为 passed；演示准备和发布许可始终另行核查。