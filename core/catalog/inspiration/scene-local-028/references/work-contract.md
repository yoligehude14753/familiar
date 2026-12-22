# 本包输入与输出契约

本地 schema 为 `explainer-route-checks/1`。这是一份包内输入约定，未注册共享 runner 或协议。冻结名称为讲解视频路线对比台，ID 为 scene-local-028，单一工作为比较视频讲解模型及生成路线。

输入 JSON 根字段如下。除明确可空字段外，不使用猜测默认值。

- `schema_version` 固定为整数 1。
- `task` 包含非空 `version`、正数 `duration_seconds` 和可选 `tolerance_seconds`，默认 0.05 秒，允许 0 到 1 秒。所有路线必须绑定同一任务版本。任务版本由共享版本机制冻结，包内不创建版本系统。
- `evidence` 是材料数组。每项含唯一 `id`、当前 `path`、64 位小写 `sha256`、`permission`，许可枚举为 private、unknown、public-approved。可附 `license_evidence`、`usage`。相对路径相对于输入 JSON。绝对路径用于历史文件重新绑定。禁止符号链接。哈希按原始字节计算，不静默剥尾换行。
- `facts` 是共用事实清单。每项含 `id`、`source` 证据 ID、字面主题 `anchor`、完整 `expected` 表达，及可选 `surfaces` 数组，默认 narration、captions、screen。保留数字、单位、否定与限定语。数组为空即事实基线 missing。字面匹配不能完成语义审查。屏显取分镜 `on_screen_text`，不代表实片 OCR。
- 每条路线可设 `narration_format` 为 plain 或 scene_markdown。scene_markdown 会仅在比较视图中从首个二级标题开始、跳过标题行，过滤场景标题和前置元数据；不改源文件。其他格式拒绝猜测。
- `routes` 至少一项，各项唯一 `id` 和 `task_version`。`artifacts` 绑定 video、captions、narration、storyboard、call_manifest 五种证据 ID。SRT 使用编号与标准时间行。旁白是待比较的纯文本。分镜 JSON 含 `scenes` 数组，每个场景有 start、end 和可选 on_screen_text。时间支持非负秒数或 HH:MM:SS.mmm、MM:SS.mmm。
- 每条路线的 `steps` 包含 model、editing、render、audio。各步骤有 `status` 和 `evidence`，完成必须有哈希匹配的证据。not_applicable 必须有 reason。完成指导入证据存在，不能证明某个执行过程真实发生。
- `attempts` 列出全部调用。每项唯一 `id`、`seconds` 数字或 null、`evidence`，可保留 `usage`、`status`、`response_sha256`。`attempt_inventory_complete: true` 是导入者声明全部重试已列齐，脚本不能由缺失日志自行验证。任一未知耗时或未声明完整时 total_model_seconds 为 null，known_seconds_sum 单独保留。
- `timing` 含 render、audio、editing、end_to_end，每项 seconds、evidence、scope。证据或范围缺失时输出 null。模型累计只累加模型调用，不等于含重试间隙的墙钟耗时，阶段可重叠，不累加成端到端。
- `editing_steps` 原样保留变换记录，用 evidence、输入输出 ID 与 adopted attempt 描述原文到最终稿的关系。`provenance` 保留已采用响应、原始输出和导入限制。脚本不把模型正文反推为 usage 或模型身份。
- `reviews` 每项含 topic（semantic_facts、av_sync、visual_boundaries、independent_qa）、reviewer、independent、task_version、video_sha256、evidence、historical、result（pass 或 fail）。只有 independent=true、historical=false、审查者非空、版本和当前视频哈希匹配且两个证据均可读时才计入。自检不升级为独立审查，历史 QA 不升级为当前结论。报告明确标注 imported claims、authenticated=false。
- `audio_publication_state` 原样保留。PREVIEW_ONLY 或 NOT_PUBLICATION_READY 触发失败，其他值仍 unknown，本包不独立决定可发布。

输出包含 checker_version、task_version、run_id=null、execution_kind=local_evidence_recheck、publish_state=blocked、evidence 和逐路线 checks、counts、applicable_check_denominator、timing、editing_steps、provenance、reviews、media。每个检查有 id、status、detail、evidence。status 可为 completed、failed、missing、not_applicable、unknown。分母排除 not_applicable，unknown 和 missing 留在分母，不能通过删除失败抬高结果。无统一数值总分，ranking=null。

命令成功退出 0 表示检查报告已生成，报告内仍可有 failed 或 missing。输入结构错误、不可解析文件或写入错误退出 2。输出路径不可覆盖输入和证据。调用者必须使用独立输出目录，不将报告置于公开位置。脚本只写指定输出，不复制材料。

本机只做哈希、文本和 ffprobe 元数据等轻量操作。全片解码、渲染、模型执行和录屏应由共用调度器先分配远端资源，本包不创建调度器，不修改网络、代理、容器或共享远端。
