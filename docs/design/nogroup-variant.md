# 无 Group 版（PAM_GROUP=0）变体契约

一句话：**同一套代码，构建期定死「这一份构建里有没有整组 Group 功能」**。有（默认）就是现在的 Familiar；没有就是「只做个人使用」的 Familiar —— 团队 / 项目 / 迭代 / 检视 / 上传与只读链接这五块在装配层就不存在，端上整组入口不出现，深链只画一页固定说明。

与运行期「功能模块」开关（[modules.md](modules.md)、`core/src/pam/modules/REGISTRY.toml`）的分工：模块开关是**用户偏好**（同一份安装里可以反复开关，数据保留、回 `module_disabled`）；本变体是**这份安装装了什么**（不可在运行期改，改要重新打包）。为什么不用运行期关模块见文末。

## 1. 拿掉的是什么（契约集合）

唯一真源是 `core/src/pam/modules/REGISTRY.toml` 里这五个模块的 `[module.owns]`，不手抄名单：

| 模块 id | 名称 | 拿掉的 RPC |
|---|---|---|
| `team` | 团队 | `team.` 3 + `member.` 8 + `audit.` 1 = 12 |
| `project` | 项目 | 精确 10 条（`projects.page/get/create/update/delete/doctor/members.*`） |
| `iteration` | 迭代记录 | `iterations.` 6 + `sessions.read` = 7 |
| `review` | 检视 | `reviews.` 9 |
| `share_sync` | 上传与只读链接 | `shares.` 3 + `sync.` 4 = 7 |

- **RPC：45 个方法**（`proto/methods.json` 466 → `proto/methods.nogroup.json` 421）。调用它们一律回 `unknown_method`（不是 `module_disabled`、不是 403 —— 那两种都等于承认「这里本来有个方法」）。
  - 不收 `projects.list` / `projects.rekey` / `projects.versions`：这三条 owner 是 `U16-artifacts-office`，是 0.6.1 云电脑页的（`REGISTRY.toml` project 段的注释专门写了「不能用 `projects.` 前缀」）。
  - 收 `audit.list`、`sessions.read`：它们 owner 是 `U26-group-*`，随上面的域一起消失。
- **事件：6 条**（`proto/events.json` 120 → `proto/events.nogroup.json` 114）：`project.updated`、`iteration.recorded`、`review.started`、`review.updated`、`review.done`、`sync.state`（= 五个模块 `owns.events` 的全部）。
- **HTTP：0 条**（`proto/http.nogroup.json` 与 `proto/http.json` 逐字相同，59 条）。见下面第 3 节，这一条是防坑重点。

产物由 `ops/ci/gen_nogroup_contract.py` 现算（从 `REGISTRY.toml` + `proto/*.json` 读，不抄任何名字）；`--check` 过期即非零退出，接在 `ops/ci/check_ratchets.sh` 的「无 Group 契约产物」一项里。守卫测试 `core/tests/test_nogroup_contract.py` 逐项对账：

1. `nogroup == 全集 − group`（三份产物各查，不等时报出两边各多什么）；
2. group 集合非空、每个方法 / 事件都能在 `proto/*.json` 里找到、五个模块每个都有贡献（防规则写空）；
3. `PAM_GROUP=0` 时 Core 实际装配出来的方法集合 == `methods.nogroup.json`（与装配层交叉验证；域级还查「被拿掉的域恰好是这五个」）；
4. 反向：默认档装配集合 == 全集。

## 2. 开关怎么传（构建期，一个值贯穿四端）

| 端 | 怎么传 | 落在哪 | 默认 / 写错时 |
|---|---|---|---|
| Core | 环境变量 `PAM_GROUP=0\|1` | `core/src/pam/conf/group_variant.py`（唯一判定处；`current()` 每次现读，不落库、不读 `config.toml`） | 不写 = `1`；写错 → 启动即按退出码 `2` 退出（`cli.py` 在装配之前就问） |
| Web / H5 | 构建环境 `VITE_GROUP=0\|1` | `web/vite.config.ts` 的 `groupOf()` → `define` 成字面量 → `web/src/config/group.ts` 的 `GROUP` / `groupEnabled` | 不写 = `1`；写错 → 构建期 `throw`（不产出没人预期的包）。产物另加 `version.json` 的 `group` 布尔并落到 `dist-nogroup` 目录 |
| Android | Gradle 属性 `-PpamGroup=false`（`false/0/no/off` 都算关） | `android/app/build.gradle.kts:28-32,179` → `BuildConfig.GROUP_ENABLED`（构建期常量） | 不传 = `true`；端上唯一分叉点是 `ui/GroupFeature.enabled` |
| Windows | 构建环境 `PAM_GROUP=0\|1` | `windows/scripts/build_win.mjs:110-163` 写进 `resources/build-info.json` 的 `"group"` → `windows/src/features.ts` 的 `GROUP_ENABLED`（**运行期不看 env**） | 缺文件 / 缺字段 / 认不出 = 有团队功能；写错 → 构建退出码 `2` |

Core 侧同一个值还会随 `/v1/health` 的 `features.group` 与 `hello_ok.client_config.features.group` 下发（登录前选路 / 首屏兜底要能问）。必须另给这个字段：模块表里没有的 id 端上按「开着」处理（兼容没有模块表的旧 Core），所以「这份构建根本没有 Group」只能靠它说清楚。

装配层因此是四处硬门控（口径一致：不注册 = `unknown_method` / 404，不是 403、也不是 `module_disabled`）：

1. 模块清单 `modules.load_registry()` → `group_variant.filter_specs()`：五个 id 整条不进清单；
2. RPC 域 `entry/rpc.py` 的 `domains()` → `closed_modules()`：`team.rpc` / `project.rpc` / `iteration.rpc` / `review.rpc` / `share_sync.rpc` 一个都不登记；
3. 事件 `modules.Modules.event_ok()` → `group_variant.silent()`：这五个模块 `owns.events` 里的事件不发；
4. 端上：导航 / 设置行 / 设置子页 / 深链入口整组不出现（web 用 `@group-pages` / `@group-settings` 别名指空壳，页面代码连 chunk 都不产出；Android 用 `GroupFeature.entries()` 空表 + 路由落固定屏）。

## 3. HTTP：一条路由都不减（给后来人防坑）

无 Group 版的路由表与全集**完全相同**。三个 `/v1/shared/` 访客路由仍然注册：

```
GET /v1/shared/{token}
GET /v1/shared/{token}/
GET /v1/shared/{token}/{tail}
```

原因：这三条是「Group 项目级只读链接」与「0.6.1 产物分享」**共用的入口**（`core/src/pam/entry/shared_router.py`：按 token 查一次 `share_links`，命中且 `share_sync` 开着才交给 Group 的 `entry/shared_http.py`，否则原样交回 `files_http.h_shared` 的产物分享）。所以：

- 这些路由在 nogroup 下**仍注册**，但 `is_group_link()` 恒为 `false`（`share_sync` 整组不在清单里）—— 效果是「Group 只读链接不存在、产物分享照旧」；
- **删了它们 = 无 Group 版的产物分享链接一起 404**。`REGISTRY.toml` 里 `share_sync` 的 `owns.http` 故意留空就是这么来的（前缀裁决会把两个功能绑在同一个开关上）；
- 如果要在 nogroup 里不 import `share_sync.links`，正确做法是**直接**把 `h.h_shared`（0.6.1 处理器）挂到这三条路径上，而不是不挂。

`GET /v1/artifacts/{id}/member`、`GET /v1/files/{id}/member` 与团队无关：它们是**压缩包内单个成员的流式解出**（`files_http.py` 的 `h_member`，`?path=<条目路径>`；web `src/lib/artifactNav.ts:35`、`ArtifactView.tsx:141`（MF-04）、Android `FilePackages.kt:396` 都在用），个人功能，任何变体都要留。

## 4. 深链统一口径（端上照抄，不许各写一套）

两个 host 的语义完全不同，**先分清语义，再谈变体**：

| 入口 | 是什么 | 归谁 |
|---|---|---|
| `familiar://join#…`、`https://…/h/<host_id>#join=<b64u>`、任意地址栏 `#join=` | **配对加入一台 Core**（扫码登录：`MainActivity → Graph.join`、`lib/join.ts → joinWithLink`） | core 的登录 / 配对，**不是 Group** |
| `familiar://invite#…`、`#invite=<token>` | **团队邀请**（`member.join`、`JoinTeam` 页、「待确认邀请」） | Group |
| 其它（`share` 之类的 host、普通 `https` 地址、空 host） | 与团队无关 | 各自的模块 |

所以无 Group 版的规则是**按语义分**，不是按变体一刀切：

1. **`join`（配对加入一台核）：两版行为完全一致**。nogroup **不许**拦、不许换成固定页、不许跳过兑换 —— 拦了就等于「无 Group 版装不上手机、连不上这台核」，那是把产品做废。地址栏的 `#join=` 照既有做法**先擦再兑换**（令牌不留在地址栏 / 历史 / 后端日志；`web/src/main.tsx` 的 `watchHashJoin` / `takeHashJoinLink`），擦除与兑换两版都做。Windows 壳把加入链接转成 `app://familiar/index.html#join=…` 的那条路同理，照常兑换。
2. **`invite`（团队邀请）：nogroup 下只画一页固定说明**。不解析载荷（`#` 后面是什么都不看，链接残缺也一样）；不发任何 RPC（不 `member.join`）；不建 WebSocket；不写「待确认邀请」(`PendingTeamInvite`)；不记 join 失败日志、不弹 toast、不进「正在重试」、不弹 native 对话框。
3. **其它入口（`share` / 普通 `https` / 空 host）两版一致**，不受本变体影响。
4. 固定页只有一页：三句文案 + 一个「返回首页」按钮，页面本体不联网（Web 在 nogroup 下出这一页时连 `/v1/health` 都不探）。绝不允许：空白页、崩溃 / 白屏、`unknown_method` 之类的报错弹窗、把这次「没兑换」记成 join 失败。

端内状态：**`group_disabled`**（端内枚举 / 状态位，**不是 RPC 错误码**，不进 `proto/codes.json`、不作为 `RpcError` 的 code），**只标记 `invite` 这一条路**：

| 端 | invite 在 nogroup 下的落点 |
|---|---|
| Web / H5 | `lib/join.ts` 的 `takeInviteLink()` 取到邀请 → `lib/groupJoin.ts` 判成 `{ kind: 'no_group' }` → `components/NoGroupJoin.tsx`；`#join=` **不参与**这个判定 |
| Android | `ui/GroupLinks.kt` 的 `GroupLink.NoGroup` 只在 host = `invite` 时给出；`ui/GroupFeature.kt` 的 `NO_GROUP_PAGE = "no-group"` → `ui/NoGroupScreen.kt`；host = `join` 照旧走 `Graph.join` |
| Windows | `src/features.ts` 的 `GROUP_DISABLED_URL = app://familiar/group-disabled.html`（包内页，地址里不带载荷），只在 host = `invite` 时打开 |
| macOS / iOS | 同 Windows：只读构建期注入的 group 布尔，`invite` 落同一组 key 的说明页（本轮未接入） |

文案 key 统一 `group.disabled.*`（Android 资源名按平台惯例写 `group_disabled_*`，**同一句话**），**只给 `invite` 用** —— 配对（`join`）成功 / 失败的文案是登录那一套（`JoinError`），别混：

| key | Android 资源 | 中文（原文，web 的 i18n key） | 英文（en 构建） |
|---|---|---|---|
| `group.disabled.title` | `group_disabled_title` | 这个 Familiar 版本没有团队功能 | This Familiar build has no team features |
| `group.disabled.body` | `group_disabled_body` | 当前版本只做个人使用；如需团队协作，请安装团队版 | This build is for personal use only. To work with a team, install the Team edition. |
| `group.disabled.back` | `group_disabled_back` | 返回首页 | Back to home |

英文以 web 的 `src/i18n/en.ts` 为准（各端同一句；Android `global` 的 `strings_group_disabled.xml` 现有措辞与它不一致，按本表对齐）。

### 防坑：不要用 host 字符串前缀 / 通配来判断 Group

不许写 `isGroupHost(host)`、`host.startsWith("join")`、正则 `/(join|invit|team)/` 这类判定。理由：`join` 与 `invite` 同属「深链 host 集合」，长得像、语义相反（一个是配对、一个是团队邀请）；历史别名的 scheme 还会随时间增加；判错的后果是**把配对入口当团队功能摘掉**（无 Group 版直接连不上核），或者反过来把团队邀请漏给已装配的 Group 域（`member.join` 不存在 → `unknown_method` 弹窗）。

做法：scheme 走既有白名单（`JoinLink.ACCEPTED_SCHEMES` / 历史别名），host 归一化后**精确等值**只比 `invite`；`join`、`share`、空 host 各按自己的语义走，一个都不要进 Group 分支。

### 现状（四端已按本口径实现，改的时候别改回去）

- Web / H5：`web/src/lib/groupJoin.ts` 的 `bootJoinOf()` —— `if (!enabled && inviteLink) return { kind: 'no_group' }`，`join` 不看开关；`takeBootJoin()` 只在无团队版才 `takeInviteLink()`（有团队版的 invite 归 `pages/JoinTeam.tsx`，不能顺手擦地址）；`#join=` 照旧 `joinWithLink` 兑换。
- Android：`ui/GroupLinks.kt` 的 `resolve()` 里 `when (host) { "join" -> Join(...) ; else -> if (!enabled) NoGroup ... }` —— `join` 分支**不看** `GroupFeature.enabled`。
- Windows：`src/entry.ts` 有两条路 —— `joinLoadUrl`（设备配对，两种构建完全一致）与 `teamInviteLoadUrl`（`GROUP_ENABLED=false` 时只给 `GROUP_DISABLED_URL` 包内页，地址里不带 token）。
- macOS / iOS：本轮未接入，接的时候照本表，别照搬某一端的旧写法。

**两条链接同时出现**（`?invite=` + `#join=` 这种，实际不会出现）时以 `join` 为准：配对丢了就没法用这台核；团队邀请丢了只是下一次再点。现状 web 是「有 invite 就判 no_group、join 被丢」，属于已知小出入，改的时候顺手按本条收口。

参考实现位置：`web/src/lib/groupDisabled.ts`（key → 文案）、`web/src/lib/groupJoin.ts`（该走哪条）、`web/src/components/NoGroupJoin.tsx`（固定页）、`android/.../ui/{GroupLinks,NoGroupScreen,GroupFeature}.kt`、`windows/src/features.ts`。

## 5. 为什么不用「运行期关模块」

`modules` 那套（`config.toml [modules]` / `modules.set`）看起来能省事，但它是**用户偏好**，不是变体：

1. **语义不对**：模块开关的语义是「暂时不用，数据留着，随时打开」；变体的语义是「这份安装里没有这个能力」。混用会让用户看到「功能被关掉、可以去设置里打开」——点开只会得到一堆 `module_disabled`，等于骗人。
2. **拿不掉代码和面**：模块关着时 RPC 仍登记（回 `module_disabled` ＝ 承认方法存在）、事件常量仍在、端上页面仍在包里。无 Group 版要的是**方法不存在**（`unknown_method`）、404、端上整组代码不进包。
3. **关不干净**：模块开关是运行期的，用户可以 `modules.set` 打开；而这份构建里根本没有 `team.rpc` 这些域，打开了也只有 `unknown_method`。两套开关叠加会出现「开关是开的、调用报未知方法」这种自相矛盾的状态。
4. **端上要能整块剪掉**：只有构建期常量才能让打包器把 Group 页面 / 字符串 / 依赖从图里删掉（web 的 `@group-pages` 别名、Android 的 `BuildConfig.GROUP_ENABLED`）；运行期布尔剪不掉，体积和攻击面都还在。
5. **与 edition 同一套做法**：企业版（`FAMILIAR_EDITION`）已经是「构建期定死、不注册域、404 / `unknown_method`」；本变体按同一套口径实现，两处判定都在装配层，可核验、可测试。

## 6. 改动这一层时要一起动的东西

| 改了什么 | 还要做什么 |
|---|---|
| `REGISTRY.toml` 里这五个模块的 `owns.rpc` / `owns.events` | 重跑 `python3 ops/ci/gen_nogroup_contract.py`（忘了由 `--check` 与 `test_products_on_disk_are_fresh` 拦住） |
| `proto/methods.json` / `events.json` / `http.json` 主产物 | 同上（先重生成主产物，再重生成 nogroup 产物） |
| 新增一个 Group 域模块或删掉其中一个 | 改 `GROUP_MODULES`（`conf/group_variant.py` 与 `ops/ci/gen_nogroup_contract.py` 两处，`core/tests/test_nogroup_contract.py` 的「五个模块每个都有贡献」会拦） |
| 深链行为 / 文案 | 四端同一份 key 与同一句话，按第 4 节的表改；不许某端单独加一句 |
| 深链的 host 集合 | 先分清语义（`invite` = 团队邀请、`join` = 配对），**不要用 host 前缀 / 通配判断 Group**（第 4 节末「防坑」）；`join` 在任何变体里都必须能用 |

## 8. 装配纯度与测试口径（2026-12-14 补）

- **pam 包纯度**：`PAM_GROUP=0` 时构造出的 App 里，`pam.{team,project,iteration,review,share_sync}.*` **一条都不进 `sys.modules`**。为此 `core/src/pam/turn/project_binding.py` 是「项目旁聊绑定」的唯一绑定点（`bind_if_project`），`turn/agent.py` 的 `submit_project_writes` 必须走**调用点局部 import**——任何在 `turn/`、`entry/` 顶层 import 这 5 个包的写法都会让 `tests/test_group_variant.py::test_nogroup_build_imports_no_group_package` 变红。
- **老数据**：数据目录里已有 `context.project_chat` 的会话，在无 Group 版按**普通会话**处理（不绑定项目、不写 `meta.project_member`、不做项目授权）；默认档行为不变。
- **测试口径**：`PAM_GROUP=0` 时 `tests/group` 整目录 skip（`core/tests/conftest.py` 的 `_skip_group_variant`，理由写在 fixture 里）——那批测的是 Group 5 个模块，这份构建里它们不存在。无 Group 版的正经证据是 `core/tests/test_group_variant.py`（29 case / 39 用例）与 `core/tests/test_nogroup_contract.py`（10 条），两者都要求 `PAM_GROUP=0` 能真跑而不是靠 skip 变绿。
- **两种错误码别混淆**：`PAM_GROUP=0` → 45 个 Group 方法 **`unknown_method`**（域没注册）；`PAM_GROUP=1` 且用户在设置里关掉某模块 → **`module_disabled`**（域在、模块关）。端上据此区分"这个版本没有该功能"与"你把它关了"。

## 9. 三端文案的守卫（改了就要三端一起改）

固定页三句文案是**跨端契约**，key 与原文：

| key | zh | en |
| :--- | :--- | :--- |
| `group.disabled.title` / `group_disabled_title` | 这个 Familiar 版本没有团队功能 | This Familiar build has no team features |
| `group.disabled.body` / `group_disabled_body` | 当前版本只做个人使用；如需团队协作，请安装团队版 | This build is for personal use only. To work with a team, install the Team edition. |
| `group.disabled.back` / `group_disabled_back` | 返回首页 | Back to home |

守卫：`android/app/src/test/java/dev/yoli/pam/GroupFeatureTest.kt::groupDisabledCopyMatchesTheSharedContract` 逐字钉死这六句（上一轮就是英文 body 各写各的没被抓到）；web / windows 各自的 nogroup 测试同样校逐字。改文案请三端一起改，否则三处测试会同时红。
