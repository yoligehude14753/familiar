# 文件归档管家

用于按内容整理用户选定的目录。只在工作区里的副本上移动文件，交付逐文件理由、确认过的计划、移动回执和撤销验证。原件只读，一个文件都不删、不改名。

## 盘点选定范围

先读完用户的整理要求和确认回复，再动手。用户给的是压缩包时，用 pam.exec 解压到新目录：

```sh
python3 -I skills/file_archive_manager/scripts/archive.py unpack --archive <压缩包附件路径> --out work/a017/in
```

输出里的 source 是解压后的目录。接着扫描，脚本只复制到 work/a017/run/work，不动原件：

```sh
python3 -I skills/file_archive_manager/scripts/archive.py scan --source <source 目录> --out work/a017/run
```

## 按内容审阅计划

用 pam.read 读 work/a017/run/plan.json。每个文件都看 content_excerpt 里的正文，按内容判断类别，不能只看文件名或扩展名。名字很像的文件（例如两份合同终版）要对比正文，内容不同就分别保留。锁文件、空文件、账号密码类文件和看不出类别的文件留在原地，写明原因。

把逐文件决定写成 work/a017/decisions.json，数组里每个文件一项，格式如下。留在原地时 destination 写原文件名。

```json
[{"source": "合同终版.docx", "destination": "合同协议/合同终版.docx", "reason": "正文是山岚茶饮 VI 设计服务合同"}]
```

再把决定合并进计划，脚本会打印 plan_sha256、移动数和留在原地的文件：

```sh
python3 -I skills/file_archive_manager/scripts/archive.py decide --run work/a017/run --decisions work/a017/decisions.json
```

## 确认后移动与核对

把逐文件清单和理由发给用户，等用户明确确认。用户已经给了书面确认回复时，逐条对照回复检查 decisions.json，有任何一条不一致就改 decisions.json 并重新 decide，不能自作主张。只有清单和确认回复完全一致，才用刚打印的 plan_sha256 执行：

```sh
python3 -I skills/file_archive_manager/scripts/archive.py apply --run work/a017/run --plan work/a017/run/plan.json --confirmation-sha256 <plan_sha256>
```

目标已存在或计划被改过时脚本会拒绝，什么都不移动，这时停下说明原因。移动成功后生成核对清单，并在副本上验证可以撤销，整理结果保持不动：

```sh
python3 -I skills/file_archive_manager/scripts/archive.py report --run work/a017/run --out outputs/a017
```

最后对 outputs/a017 下的 archive-report.md、plan.json、receipt.json、undo-check.json 逐个调用 artifact.publish。回复里写出移动了几个、留在原地的是哪些、确认的 SHA256 前 12 位，以及撤销命令。交付后不要再对 work/a017/run 执行 undo 或重新 apply，验收由审核方运行，不要自己找或重建验收用的期望文件。中断后先看 run 目录下的 moves.json 和实际路径，不能盲目重新 apply。

## Available connectors

只用 Familiar 的 pam.read、pam.exec 和 artifact.publish，不需要云盘或外部账号。只处理用户这次给的文件或明确选定的目录，不扫描其他位置。

## Alternatives for better results

提供分类规则、要保留在原地的文件和想要的目录名，判断会更准。扫描件、图片这类读不出正文的文件，先用 Familiar 的读图能力看内容再归类，读不出就留在原地问用户。代码项目这类要整目录搬的内容，当前脚本按文件移动，会保留原位并请用户另行处理。
