# 工作契约

本项只完成冻结工作「验证上下文图压缩后的回放一致性」。使用 `schema_version: 1` 的 JSON 对象调用 `scripts/check_replay.py --input PATH`。本地 checker 不压缩原文、不调用模型、不执行图中指令。

## 输入结构

- `sources` 是非空列表，每项含唯一字符串 `id`、非空 `text`、非空 `at`。`at` 是来源时点标签，按原样比较，不推断时间先后。
- `original` 和 `replay` 都含非空字符串 `checkpoint`、`facts` 列表及 `edges` 列表。两图必须指向同一检查时点。
- 每个事实含唯一字符串 `id`、`text`、`at`、非空 `refs`。每个引用含 `source_id`、整数 `start`、整数 `end`、`quote`。范围采用 Python Unicode 字符索引 `[start,end)`，不是 UTF-8 字节偏移。每条引用都必须精确匹配原文切片，事实 `text` 必须等于至少一个引用的 `quote`，事实 `at` 必须等于每个所引来源的时点。
- 每条因果边含唯一字符串 `id`、`from`、`to`、`relation`、`text`、`refs`。端点引用事实 ID。边的 `text` 也须为精确原句引用。原始边方向与关系由独立标注者从该原句确认，checker 不推断语义。自环不被自动视为错误，是否允许由冻结判据决定。
- `requirements` 含 `facts` 与 `edges` 两个 ID 列表，必须指向原始图，禁止重复，合计至少一项。必需边会自动要求其两端事实。判据应在观察压缩结果前独立冻结，不能由压缩图反向生成。

原始图必须有事实，原文引用及端点无效则整个输入无效。回放图可删除非必需节点和边，但留下的边不能悬空。所有保留记录须与原始记录完全相等，包括引用、时间及扩展字段。本实现有意采用严格相等，改写、重命名与仅同义的表述都需要另行人工标注，而不能自动算通过。

## 输出与评分

输出 `input_sha256`、`requirements_sha256` 固定解析后规范化 JSON 的版本。`consistency` 给出整体判定、逐项失败和逐引用追溯，`retention` 给出独立保留项及自动扩展端点的 required/present。present 只代表 ID 存在，内容错误仍会失败。缺失边、变向、时间改变、原句不符、无支持新增事实与悬空端点均不能通过。

`size` 使用确定性 JSON 编码的 UTF-8 字节。原始请求计 `sources` 加 `original` 图，压缩请求计 `replay` 图，独立判据不进入任一请求。原文仅供本机 checker 查证，可按引用从外部原文库读取，不代表压缩请求拥有完整原文。指标不是 token 数，也不表示历史请求大小可直接比较。任何负压缩率或高压缩率都不参与一致性判分。

退出码 0 为显式判据通过，1 为回放不一致，2 为无效输入或读取失败。报告通过不保证因果标注真实、判据完整或模型具备自然语言推理能力。原文输出引用可能私密，调用方须在获准位置保存报告。

## 冻结依据

2026-11-04 读取 additional-review 下 phase1-skill-contracts.json、phase1-skill-manifest.json、phase1-prerequisites.json、phase1-display-names.json 的 scene-local-052 条目。名称与摘要按冻结值保留。准确来源、字段与适配边界见 sources.json。未复制历史 payload、模型输出、客户信息或剧情数据。测试内短文本仅为算法单元测试，不充当公开示例或演示夹具。
