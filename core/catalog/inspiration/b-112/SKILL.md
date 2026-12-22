# 演示文稿设计师

把用户给的工作记录和进展表整理成一份可编辑的管理层演示稿。页面用原生文本框，进度用原生折线图，每页带讲者备注并注明来源。只做叙事组织和数字核对，不宣称比通用PPT工具更高级。

## 抽取事实与决策

先读完附件里的周报和进展表，再动手写页面。从进展表找最后一个有实际值的周次，读出那一周的计划累计和实际累计，两者相减得到落后多少个百分点。实际值为空的周次保持未知，不补零、不预测、不写成实际完成率。缺陷、内测用户、订单和支付成功率按表里的原值写，百分比四舍五入到整数或保留表里的一位小数，不改写口径。从周报里找出要管理层拍板的事项、各方案的日期和代价、要批的预算和截止时间、风险及负责人。周报里明确说还没拿到的数（例如预算执行情况）写成待确认，不编数字。

## 组织汇报结构

用户没有指定页数时做 8 页，顺序是结论、计划与实际、质量与缺陷、风险、方案比较、需要的支持、下一步、附录来源。每页只讲一个结论，正文 2 到 5 条短句，数字写在页面正文里而不是只写在备注里。计划与实际这一页放唯一一张图表，图表直接引用进展表的周次列、计划累计列和实际累计列。每页备注写清这一页的数字来自哪个文件的哪一段或哪一行，并说明本页想让管理层做什么。名字、日期、金额只能来自用户材料。

## 生成与回读

把大纲写成 JSON 文件，放在工作区 `work/b112/outline.json`，格式如下。

```json
{"title": "演示稿标题",
 "slides": [
  {"title": "页标题", "bullets": ["要点一", "要点二"], "notes": "讲者备注与来源"},
  {"title": "计划与实际", "bullets": ["..."], "notes": "...",
   "chart": {"category_column": "周次", "percent": true,
             "series": [{"name": "计划累计", "column": "计划累计完成率"},
                        {"name": "实际累计", "column": "实际累计完成率"}]}}
 ]}
```

然后用 pam.exec 运行渲染脚本生成 PPTX，脚本只从进展表读图表数据，空单元格会保持空点。

```sh
"$PAM_PYTHON" skills/b_112/scripts/render_deck.py --outline work/b112/outline.json --csv <进展表附件路径> --out outputs/<文件名>.pptx
```

脚本返回 status 为 ok 才算生成成功，报错时按报错改大纲再跑。生成后用 pam.exec 回读一次，确认页数、图表数和关键数字都在。

```sh
"$PAM_PYTHON" -c "import sys;from pptx import Presentation;p=Presentation(sys.argv[1]);print(len(p.slides));[print(i+1,' | '.join(s.text_frame.text for s in sl.shapes if s.has_text_frame)) for i,sl in enumerate(p.slides)]" outputs/<文件名>.pptx
```

## 逐页视觉检查

用 pam.exec 把演示稿逐页渲染成图片，并量出空白页、贴边裁切和文本框溢出。

```sh
"$PAM_PYTHON" skills/b_112/scripts/check_deck.py --deck outputs/<文件名>.pptx --out work/b112/pages
```

status 为 problems 时按 visual-check.json 里列出的页和问题缩短文字或拆页，重新渲染再查，直到 status 为 ok。能看图时逐页读 work/b112/pages 下的 page-NN.png，确认标题、数字、图表标签和图例都看得清。把结论写进 outputs/review.md，第1页到第8页各一行，写清这一页看到了什么、有没有问题。

## 编辑后重开并交付

演示稿要能被继续改。选一页正文里的一处真实可改的文字（例如给一项下一步补上负责人），用脚本改动、在该页备注追加一句说明，另存为同名加 -edited 的文件，再用 python-pptx 和 LibreOffice 各重开一次：

```sh
"$PAM_PYTHON" skills/b_112/scripts/edit_reopen.py --deck outputs/<文件名>.pptx --slide <页码> --find "<原文字>" --replace "<新文字>" --note "<备注追加句>" --out outputs/<文件名>-edited.pptx
```

--find 必须是该页正文里原样存在的一段文字。结果 status 为 ok 才算通过，它会在 outputs 下写 edit-reopen.json。原稿不改。

最后用 artifact.publish 把 outputs 里的主稿 PPTX、-edited.pptx、edit-reopen.json 和 review.md 逐个登记成文件卡，回复里用两三句话说明结论、关键数字、待确认事项，以及逐页检查和编辑重开的结果。

## Available connectors

没有配置云盘、项目管理、演示软件或外部账号连接器。只读取用户这次给的附件，不扫描其他目录，不自动发布或发送演示稿。

## Alternatives for better results

材料缺少受众、决策事项或指标口径时，先输出带来源的提纲并标为草稿，问清后再生成正式演示稿。需要公司模板或品牌字体时，请用户提供模板文件，再在 PowerPoint 或 Keynote 里逐页检查版式、裁切和字体。
