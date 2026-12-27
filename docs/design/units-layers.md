# 单元与分层

> **现行口径指针（2026-12-27）**：本页只作历史分层存档；当前单元登记以 `core/UNITS.toml` 为准，现行架构与决定边界见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) 与 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)。

> **2026-11-29：分层与同层依赖检查、`app.<属性>` 计数、资源路径棘轮已删除**（脚本 `gen_il_baseline.py`、`ratchet_app_access.py`、`ratchet_respath.py`、`core/.importlinter`、`UNITS.toml` 的 `[exceptions]`/`[shell]` 都已不存在）。本页下文涉及这些检查的段落仅作历史存档；`core/UNITS.toml` 现在只负责「每个 .py 恰好登记一次」，`layer` 只是归类标签。

`core/src/pam` 下每个 `.py` 恰好属于一个单元，单元在四层中的一层。登记表是 `core/UNITS.toml`，本页的单元数、模块数以它为准。

## 单元

24 个治理单元 + 1 个暂缓单元（U22）。

| 编号 | 名称 | 层 | 模块数 | 放什么 |
|---|---|---|---|---|
| U01 | 工具与注册表 | 0 | 24 | 纯工具与底座：design 注册表、提示词装载、文本 / 路径 / 时间与时区小件 |
| U02 | 配置与开关 | 0 | 12 | 配置与功能开关 |
| U03 | 存储底座 | 0 | 7 | db、事件总线、记账、工作区、保留期 |
| U04 | 安全与护栏 | 0 | 7 | 脱敏、出口、凭据、子进程限制 |
| U05 | LLM 管理器 | 1 | 19 | 模型调用、来源链、并发名额、kind 配置、接收朋友分享 |
| U06 | 身份与访问 | 1 | 7 | 登录、口令、访问控制、密钥 |
| U07 | 设备网络与中继 | 1 | 14 | 设备节点、中继、隧道、桌面混合执行 |
| U08 | 运行环境与执行 | 1 | 19 | 进程、运行环境、排空与冻结、退出 |
| U09 | 作业与运行账 | 1 | 29 | 作业、运行账、管线、准入 |
| U10 | 记忆与遗忘 | 2 | 21 | 记忆、遗忘、画像、日记 |
| U11 | 摄入 | 2 | 35 | 各来源的摄入、收件箱、上传 |
| U12 | 数据生命周期 | 2 | 13 | 导出与清除、安装、升级、卸载、冷启动 |
| U13 | 回合主循环 | 2 | 12 | Agent 主循环、回复、守卫、本轮执行环境 |
| U14 | 会话与人设 | 2 | 22 | 会话、人设、卡片、应用内搜索 |
| U15 | 工具框架 | 2 | 36 | 工具登记、技能 / MCP / 连接器 / hooks / 子 agent、通用工具与办公连接工具 |
| U16 | 产物与工作流 | 2 | 10 | 产物、项目、工作流 |
| U17 | 手机 | 2 | 15 | 手机操作、付款判定 |
| U18 | 云浏览器 | 2 | 18 | 云浏览器 |
| U19 | 主动管线 | 2 | 13 | 主动消息、推送 |
| U20 | 动态与灵感 | 2 | 11 | 动态、灵感 |
| U21 | 目标·任务·审批 | 2 | 14 | 目标、任务、循环、审批 |
| U22 | 会话协作（暂缓） | 2 | 3 | 多 Bot、群聊、跨会话通信；只登记、不治理 |
| U23 | 共享算力 | 2 | 7 | 分享算力（分享方） |
| U24 | 语音与硬件 | 2 | 5 | 语音输入 |
| U25 | 入口外壳 | 3 | 8 | app 容器、命令行、gateway、rpc 分发 |

`[excluded]` 待删清单现在是空的（渠道 8 个模块已随 N04 删除）。

## 四层

| 层 | 含义 | 模块数 |
|---|---|---|
| 3 | 入口 | 8 |
| 2 | 业务 | 241 |
| 1 | 基础设施 | 88 |
| 0 | 底座 | 50 |

- 高层可以 import 低层；低层不得 import 高层。文件顶层和函数内的 import 都算，`if TYPE_CHECKING:` 下的不算。
- 同一个顶层包里的文件必须同层。
- 同层单元之间的规则见下面「同层规则」。

## 同层规则

- 模块 A 属于单元 X、模块 B 属于单元 Y，X ≠ Y 且两个单元层号相同，A import B（含函数内 import；`if TYPE_CHECKING:` 下的不算）：这是一条同层跨单元依赖。L0、L1、L2、L3 都管（L3 只有一个单元，实际不会出现）。
- 本规则不定「层内允许方向」，也不在层内再分小层：现有的一律记成例外（`same_layer` 类），新增即失败。同单元内部互相 import 不算；待删清单里的模块不参与。
- 例外放在 `core/UNITS.toml` 末尾 `[exceptions]` 的 `same_layer`，按「模块 -> 模块」一行一条、排序稳定，和 `upward` 同一套代码路径，分开计数、分开报错。import-linter 的 `layers` 合同表达不了「同一层里两个单元之间」（单元不是 Python 包，是一组模块），所以同层规则只由 `gen_il_baseline.py` 的 AST 检查负责，不写进 `core/.importlinter`。
- 新增时报 `文件:行 单元X.模块A -> 单元Y.模块B（新增同层依赖）`。改代码，不加例外。
- U22（会话协作，暂缓）照常参与：它与别的 L2 单元之间的现有依赖记例外，新增照样失败。后面各波不安排包去拔它的依赖，这部分例外会一直留着，不是漏做。
- 只记账、不拔依赖；拔依赖是后面各波的事。

### 搬文件、拆文件时

纯搬家会让「同一条依赖换了模块名」：旧边消失、新边出现。`--check` 在新增项后面会附上「同一对单元的例外边已消失：…」，方便判断两者是不是同一对单元之间。合并人确认是搬家后，不手工改清单，用 `--init --budget upward=…,private=…,via_excluded=…,same_layer=<原条数>` 重生成：预算写原条数，净增就拒绝。各包里拔掉依赖后用 `--prune` 减。

## 暂缓单元

只有 U22 带 `status = "deferred"`，含义只有一条：各波治理包不改它的文件，搬家时也不搬。它的向上依赖、`app.<属性>`、私有名引用照常记进例外和基线，照常只减不增；别的单元不许因为它暂缓就往里加新依赖。

## 例外清单：只减不增

`core/UNITS.toml` 末尾的 `[exceptions]` 由脚本生成，不手改。按类别分开记：

| 类别 | 记什么 | 口径 | 现有 |
|---|---|---|---|
| `upward` | 低层模块 import 高层模块 | 按「模块 -> 模块」，同一对出现多次算一条 | 55 |
| `private` | `from 别的单元 import _xxx` | 只数 `from … import` 取的下划线名，出现几次算几条；不数 `模块._xxx` 属性访问；双下划线名不算；待删清单整体算一个单元 | 24 |

| `same_layer` | 同层跨单元 import（见上面「同层规则」） | 按「模块 -> 模块」，同一对出现多次算一条 | 419（合并 M01 时的代码实扫；折成 122 对单元） |
| `via_excluded` | 待删清单里的模块 import 已登记模块，且目标层高于 import 这个待删包的最低层（已登记模块经待删模块绕到高层） | 按「模块 -> 模块」 | 0；有的话随渠道删除（N05）消失 |

- 出现清单之外的项：检查失败，逐条打印 `文件:行 模块A -> 模块B`。改代码，不加例外。
- 清单里的项已经不存在：检查也失败，跑 `--prune` 删掉后一并提交。
- 两个分支都动了例外清单或 `core/.importlinter`、合并冲突：不手工合并，任取一边后跑 `--prune` 重新生成。

## 新增文件怎么登记

1. 在 `core/UNITS.toml` 对应单元的 `modules` 里加模块名（相对 `pam`；包的 `__init__.py` 写包名）。
2. `python3 ci/gen_il_baseline.py`（新增顶层名时 `core/.importlinter` 会变）。
3. `python3 ci/gen_il_baseline.py --check`。

删文件、搬文件同样改登记后跑第 2、3 步。

## 脚本

都在仓库任意目录可跑；分层检查只用标准库。

| 命令 | 做什么 |
|---|---|
| `python3 ci/gen_il_baseline.py` | 按登记表和例外清单重写 `core/.importlinter` |
| `python3 ci/gen_il_baseline.py --check` | 登记是否完整、有没有新增违规、例外清单有没有已消失的项、`core/.importlinter` 是否与登记表一致；有问题退出码 1 |
| `python3 ci/gen_il_baseline.py --prune` | 从例外清单删掉已消失的项（绝不新增），重写 `core/.importlinter` |
| `python3 ci/gen_il_baseline.py --init --budget upward=N,private=M,via_excluded=K` | 按现状重建例外清单；任何一类超过上限就失败、什么都不写。`--budget N` 等于 `upward=N`。只在改单元归属时用，上限写改之前的条数 |
| `cd core && uv run lint-imports` | import-linter 按 `core/.importlinter` 再查一遍（含经别的模块绕过去的间接依赖） |
| `cd core && uv run python ../ops/ci/ratchet_app_access.py` | 数业务代码直接拿 `app.<属性>` 的次数（`app.X`、`self.app.X`，规则在 `ci/sgrule_app_attr.yml`），和 `ci/app_access_baseline.json` 按属性比；任何一个属性变多退出码 1 |
| `… ratchet_app_access.py --update` | 把基线调小到现状；有任何一个属性变多就拒绝写 |

`app.<属性>` 现有 4261 处 / 95 个属性（含渠道文件）。找不到 ast-grep 时脚本退出码 2，不当作通过。

测试：`core/tests/test_units_registry.py`、`core/tests/test_layer_gate.py`。

## 搬家工具与 U06 试点

搬家 = 按映射表 `ci/move_map/*.toml` 确定性重算，不是手工改。工具是 `ci/move_all.py`（入口）和 `ci/move_module.py`（引擎）；在任何最新 tip 上重跑都得到同样结果，`--check` 退出 0 表示没有待搬的。重跑步骤见 `ci/README.md`。

- 用 `ast` 定位、按字节偏移改、先 `compile()` 再落盘；所有拒绝都发生在写盘之前（退出码 2）。
- 改 import（绝对、相对）、`mock.patch("pam.x…")` 等字符串、`-m pam.x`、`pam/x.py` 路径；`from pam import a, b` 混搬时按目标拆开；裸 `import pam.x` 无 `as` 直接拒绝。
- 裸文件名表（`"auth.py"`）只在 `_common.toml` 的 `bare_files` 里改，其余只告警。
- 同步改 `core/UNITS.toml`（模块名、新包容器、例外清单重排）并重新生成 `core/.importlinter`；`proto/events.json` 的 `files` 按导出约定重排。
- `--shim` 垫片（过渡用，默认不留）只用于被搬的文件；`-m` 入口（见 `ci/m_entrypoints.txt`）不能垫，会被拒绝。
- `--reverse` 可撤销；已知不精确：拆开的 `from pam import` 不会合回，固定过的 logger 名不会还原。

U06 试点（auth 系 8 个文件进 `pam/identity/`）：改写约 104 个文件，`--check` 为 0，例外条数不变，`compileall` 通过。

重跑耗时（在已搬家 tip 上合进行中分支后重跑）：5–8 秒；`gov-M59-clients-render-only`（直接改了被搬文件）合并 0 冲突；`gov-M44-e-runs` 的 4 个冲突文件与搬家无关。

资源路径：包内资源、`core/`、仓库根一律走 `pam.respath`（`pkg_file` / `core_dir` / `repo_root` / `module_file`），`core/src/pam` 里不再有用 `__file__` 或 `resources.files(__package__)` 拼路径的写法（棘轮 `ci/ratchet_respath.py`，基线 0；只有不搬、作为独立脚本运行的 `core_env.py` 豁免），搬家工具不会再因此拒绝。搬模块时带资源文件，只需把 `pkg_file(...)` 里的目录名改成新位置。
- 按模块名装载的表（`rpc.py` 的 `DOMAINS`）在 `_common.toml` 的 `name_tables` 里登记；`("旧名", …` 会跟着改。
- 已知：拆开 `from . import a, b` 会多一行，gateway.py 这类受行数基线约束的文件要手工在别处省一行（U06 试点删了一个空行）；`ratchet_misc.py` 会提示。
