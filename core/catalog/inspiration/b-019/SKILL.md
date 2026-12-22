# 流程架构制图师

仅在用户需要把说明中的流程、系统结构或实体关系转成可核对图示时使用。图示不是事实来源，未经确认的推断不能作为节点、箭头、条件或架构事实交付。

## 确认图示范围

先确认目标读者、图种、范围、方向、粒度和输出格式。区分流程步骤、系统组件、交互时序与状态转换。缺少会改变关系含义的前提时先询问。只画用户授权提供或明确允许读取的材料。

## 提取并核对关系

- 在 Familiar 里运行示例时，先在 `skills/<本技能>/` 下按 catalog.json 的 fixture 路径把附件还原成 `fixtures/` 目录结构，包括子目录，再从该技能目录运行包内脚本，出错就修正输入或参数，不要另写脚本替代。把最终交付文件写到工作区 `outputs/<任务名>/`，Familiar 只把 `outputs/` 里的文件登记为本次产物。
逐项列出实体/步骤及其来源，再记录有向连接、条件、顺序、责任边界和未决项。把含义不确定的关系作为问题交还用户确认，不用自动布局、领域常识或旧图补全事实。图示规模妨碍阅读时，先请用户确认拆分边界。

## 生成可编辑源

在用户确认节点和连接后，把它们写成 graph JSON，每个节点带 id、label、shape（rect、diamond 或 round）和来源行，待定事实加 pending，驳回或回退边设 style 为 dashed。运行 `python3 -I scripts/reviewed_graph_to_mermaid.py source GRAPH.json -o OUT.mmd` 生成简洁 Mermaid flowchart 源，保留箭头方向和条件文字。脚本不负责从自然语言抽取含义，也不证明关系正确。

## 渲染与验收

运行 `python3 -I scripts/reviewed_graph_to_mermaid.py render GRAPH.json --out-dir DIR`，脚本用随包 MIT 许可的 Mermaid 11.17.2 在 headless Google Chrome 中渲染出 SVG，渲染出错时直接失败。再运行 `check DIR/NAME.svg GRAPH.json --expected EXPECTED.json --key NAME`，对照从来源独立整理的期望核对节点、有向边、虚线驳回、菱形、待确认标记和禁含文字。最后截图查看文字可读、连线不误导。找不到 Chrome 时只交付标为未渲染的源文本，不声称渲染通过。

## 交付边界

交付经确认的 graph JSON、Mermaid 源、SVG、检查 JSON、来源映射和未决问题。不得把历史输出或旧 GIF 当作本次结果。

## Available connectors

本包不需要连接器。渲染依赖本机 python3 和 Google Chrome，Mermaid 库随包提供，不需要 mmdc。

## Websites

不需要网站。流程、系统和参考图须由用户提供或明确授权。

## Alternatives for better results

若只需结构评审，可先交付带来源的节点与连接清单，让用户核对后再接入渲染器。若目标是复杂架构图并且本机 Archify 已由用户明确提供，可按其自身工作流生成和验证。本包或 Familiar 未集成该工具。
