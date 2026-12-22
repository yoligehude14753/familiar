# 材料来源记录

本包没有可复用的历史材料。按用户本轮授权，两组输入为本包自制的虚构材料，可对外公开。所有人物、作息、地点和活动均为虚构，不含真实个人信息、坐标、雇主、病区或联系方式。包内没有 PDF、PNG 或嵌入字体，因此不涉及字体许可。

| 文件 | 来源 | 生成方式 | 许可 | 去标识说明 |
|---|---|---|---|---|
| `fixtures/demo-input.json` | 本包自制虚构材料：芯片验证工程师近七天加班记录（Asia/Shanghai），含两次跨零点下班、连续晚归、三个空闲窗口及 4 个活动候选 | 手写 JSON，按 `references/input.schema.json` 与 `references/work-contract.md` 编写 | 自制，可对外公开 | 无姓名、公司、工号或真实地址；地点标签标注“虚构”；来源均为 `user` |
| `fixtures/generalize/input.json` | 本包自制虚构材料：病房护士早、晚、夜班轮换（Europe/Berlin），含过短窗口、超距、过期网页来源、窗口外、距离未知、非偏好和与休息冲突的候选 | 手写 JSON，规则同上 | 自制，可对外公开 | 无姓名、医院或病区；仅一个候选引用真实公开网页 |
| `examples/demo/outputs/demo-report.json` | `scripts/rest_advisor.py` 处理 demo 组的实际输出 | 见 `examples/demo/runs/demo-local-20261104.json` | 自制，可对外公开 | 只含上述虚构内容 |
| `examples/demo/outputs/generalize-report.json` | `scripts/rest_advisor.py` 处理泛化组的实际输出 | 见 `examples/demo/runs/generalize-local-20261104.json` | 自制，可对外公开 | 只含上述虚构内容 |

## 网页引用

泛化组中的 “Indoor pool lane swim” 引用 https://www.berlinerbaeder.de/ （Berliner Bäder-Betriebe，柏林公共泳池运营方官网首页）。该页面已于 2026-11-04T04:05+01:00 实际打开，页面标题为 “Startseite | Berliner Bäder-Betriebe”。引用只说明运营方网站存在，具体泳池、时段和距离由虚构用户自行填写，未经核实。没有复制页面内容。核验时间早于计划时点超过 24 小时，因此按设计被适配器排除。

## 方法参考

`工程师.mp4` 仍然只作场景参考，没有复制，也不作为输入，见 `assets/manifest.json`。
