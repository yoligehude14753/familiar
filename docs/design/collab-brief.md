# 协作类模块开发说明（给各分支的开发者）

设计信源：`docs/design/collab.md`（先通读 §0 和你负责的那一节，以及 §5 验收）。不在设计里的机制不要加；设计没写清的地方照抄对象（Claude Code / Grok Bot / Muse）的做法，写进提交说明。

## 仓库约定
- 读 `AGENTS.md`、`~/Documents/pam-muse-ref/README.md`（本机限流命令必须用）、`~/Documents/pam-muse-ref/COORDINATION.md` 的「规则」。
- 只在你的 worktree 和分支里改；只提交本次改动；提交信息 Conventional Commits，标题带 `[skip ci]`，结尾 `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`。**不 push、不开 PR、不部署、不连 heyi**，做完我来合。
- 共享文件只追加：`core/src/pam/app.py`（模块注册）、`core/src/pam/entry/rpc.py`（方法表）、`core/src/pam/store/db.py`（建表、迁移）、`core/src/pam/modules/REGISTRY.toml`（main 上还没有就新建，只写你这个模块的 `[[module]]` 条目，字段格式见 `~/Documents/pam-wt-modules/core/src/pam/modules/REGISTRY.toml` 文件头）、`proto/CONTRACT.md`（在末尾加你这个模块的一节）。
- 模块开关：模块框架还没合入 main。先用 `app.cfg` 读 `config.toml` 的 `[modules] <id>`，没配就是关；把判断收在你模块里一个函数 `enabled(app)`，框架合入后只改这一处。关着时：RPC 回错误码 `module_disabled`，模型工具不注册进下发列表，提示块不拼，事件不发，客户端入口不显示（客户端从 `modules.list` RPC 拿状态；main 上还没有就读 `config.get` 之类已有接口里的 modules 字段，拿不到当关）。
- 图标只用 `design/icons`（`docs/design/icons.md`）；字号只用 type token（`~/Documents/pam-typo-brief.md`）；中英文案都写（web `dist`/`dist-en`、Android `cn`/`global`）；文本居左。
- 前端只做 web 和 Android（macOS 是 WKWebView 套 web）。
- Figma：Familiar 文件 `UmuhRkGShhFgNfXJaKD1ag`。`use_figma` 参数 `{"codeFile":"x.js","description":"..."}`。画法照现有页面：412×915 Android 帧，复用顶部栏/底栏实例和 Familiar 颜色变量。先画再写代码，帧要覆盖设计里列的每个状态和失败文案；脚本留在 `prototype/figma-js/collab/<模块>/`。
- 验证：Core `~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest <相关文件>`，最后跑一次全量；web `~/Documents/pam-muse-ref/tools/slot.sh web 4 npm run build:zh` 和 `build:en`；Android 在 `android/` 下 `~/Documents/pam-muse-ref/tools/gradle_slot.sh assembleCnDebug assembleGlobalDebug testCnDebugUnitTest`。不跑真模型冒烟（我来）。
- 上游模型接口 429 / 中断时从断点继续，不要重做已提交的部分。

## 完成后回复（8 行以内）
提交号列表；pytest 数（全量）；web/Android 构建结果；Figma 页 node id 和帧数；和设计不一致的地方及原因；没做完的项。
