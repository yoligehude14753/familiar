# 来源与运行契约

## 固定来源

本包固定 ID 为 `b-125`，展示名由 `phase1-display-names.json` 的 names 条目确定为“家电排障顾问”。来源条目是 `b2-home-troubleshoot`，不是 SMZDM。来源需求为按症状和型号匹配的说明书内容逐步排查、优先安全和可恢复检查，并整理维修交接信息。

来源记录列出 `materials/panel-e21.png`、`materials/manual-troubleshooting.pdf`、`materials/situation.md`，但三个文件的材料复用记录均为 `permission: unknown`。来源 provenance 说明面板图及情境稿自制，PDF 内容自写但嵌入 macOS 华文黑体的再分发权未核实。依照更严格的逐项记录，本包不复制这些文件，不把它们放入运行 fixture，也不将其运行产物纳入展示。

历史 HTML、检查树脚本、泛化材料和 GIF 仅供方法与来源审阅，不是本包输入、执行器或当前证据。历史报告的路径数、检查通过数和截图均不代表本适配器或 Familiar 的运行结果。未复制源项目脚本，未安装其依赖。

## 本地适配器

使用者须自行从其有权使用的说明书中提取并核对结构化内容。输入 JSON 示例结构（仅为字段契约，不是设备样例）：

```json
{
  "schema_version": 1,
  "appliance": {"type": "user supplied", "brand": "", "model": ""},
  "symptoms": ["user supplied symptom"],
  "error_code": "",
  "manual": {
    "document": "user-selected manual filename",
    "section": "user-verified page or section",
    "code_meaning": "user-transcribed manual meaning",
    "safety_notes": ["user-verified warning"],
    "causes": [
      {"id": "cause-1", "label": "manual wording", "question": "one observable question", "check": "safe observation only", "reference": "page or section"}
    ]
  },
  "hazards": {"smoke_or_burning": false},
  "answers": {"cause-1": "unknown"}
}
```

The example values above are placeholders, not a valid completed case or expected diagnosis. Hazards accept only the keys enumerated by the CLI and boolean values. Answers are `yes`, `no`, or `unknown`. Omitted hazards remain explicitly unconfirmed and prevent the adapter from returning a device-check question until the user assesses each signal.

Run with Python 3.10+ standard library:

```sh
python3 -I core/catalog/inspiration/b-125/scripts/triage.py --input CASE.json --out REPORT.json
```

The script validates the structure, computes the input SHA-256, applies hazard stops, reports answer states, and returns at most one question. If any hazard flag is omitted, it returns one consolidated safety question and no appliance-check question. If any provided hazard is true, it stops and emits only conservative stop guidance. It does not read PDFs, determine source accuracy, interactively collect answers, control appliances, or call Familiar. Use a new private output path; existing outputs are never overwritten. A successful CLI result is not proof that the source excerpt is accurate or that any physical check occurred.

## Evidence and publish gate

Fixture state is blocked because every specific historical material has unknown redistribution permission in the prerequisite record. No historical material is copied into this package; the demo manifest records source identifiers and rights status only. No Familiar execution evidence is claimed. The catalog follows the frozen v1 contract in `proto/CONTRACT.md`: `fixture` and `media` are null, `evidence.verified` is false and `entry.publish_state` is blocked.

Before a real demo, clear item-level material and font rights, provide authorized inputs, perform a real run using the same version and verify each output against the source, then record a continuous unaltered capture. Familiar integration needs a separate run in the target application; local tests cannot establish it.
