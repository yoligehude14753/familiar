# 项目进度管家

把用户提供的目标、现有任务和反馈组织成可追溯的任务图。负责人、日期和状态只取自用户材料。状态更新追加事件，不改写此前事实。本技能目录下的 `scripts/run.py` 是唯一的状态账本工具，路径相对本 SKILL.md 所在目录。

## 导入项目事实

逐行读取用户的任务表，每个任务记录 id、title、owner、due、status、depends_on 和 source。source 写成 `tasks.csv 第N行` 这类可回查的位置，N 为表头之后的数据行号。负责人或日期为空时写 `未明确`，不要猜测或补写。标题、负责人、日期和依赖都相同的行视为重复导入，只保留最先出现的一行，把重复行记为问题。没有实际业务输入时停止，不以命令示例或剧情素材代替。

## 校验依赖图

只保留指向已导入任务的依赖。指向不存在任务的依赖从 depends_on 移除并记为问题。发现有向环时不要猜哪条方向正确，把环上的每条边都从 depends_on 移除并记为问题，交给项目负责人确认。不要自行重排负责人承诺或日期。整理后的状态文件写成 JSON，顶层包含 tasks、events 和 issues 三个数组，events 初始为空数组。先运行 `python3 -I scripts/run.py STATE.json validate`，输出 valid 才继续。

## 记录状态变更

先逐条判断全部反馈，再动状态。只对能对应到已导入任务且没有冲突的反馈改状态。反馈声明的状态与当前状态相同时不追加事件。两条反馈对同一任务给出不同状态时不改状态，在 issues 追加一条 status_conflict 并列出两条反馈编号。反馈提到不存在的任务时不新建任务，在 issues 追加一条 unknown_task。这些反馈问题必须在运行任何 set-status 之前写进状态文件的 issues，并再跑一次 validate。每次改状态都用 `python3 -I scripts/run.py STATE.json set-status TASK_ID STATUS --source SOURCE --note NOTE`，SOURCE 写反馈编号和出处，例如 `status-feedback.md F1-2`。不要手写 events 或手改 status，也不要在 set-status 之后再改写状态文件。

## 生成进度报告

再次运行 validate，然后把 `python3 -I scripts/run.py STATE.json report` 的完整输出原样放进报告的任务清单部分，不要改写其中的行。在报告里另写问题清单，逐条列出 issues 中的重复导入、未知依赖、依赖环、缺失字段、状态冲突和未知任务，每条写明任务编号、来源位置和需要谁确认。issues 的每一项包含 type、task_ids、source 和 detail，type 取 duplicate、unknown_dependency、dependency_cycle、missing_field、status_conflict、unknown_task 之一，task_ids 同时列出涉及的全部编号，例如重复行写被去掉的编号和保留的编号。报告里的每条问题都必须在状态文件 issues 中有对应项。最后把状态文件和报告文件都用 artifact.publish 登记为产物。

## Available connectors

本包本地读写用户明确指定的状态文件。读取 Linear、GitHub 或其他项目源需用户提供并授权对应 connector。不会安装或远程调用 Task Master，也不会写入任何外部项目系统。

## Alternatives for better results

提供实际项目目标、任务清单、负责人、日期、依赖和反馈来源。缺少的字段留空，先确认依赖含义再更新状态。
