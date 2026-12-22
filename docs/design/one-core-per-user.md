# 一个用户的设备只连一个 Familiar（one-core-per-user）

**状态：已确认（用户定「按推荐方案执行」），Q1–Q8 全部取推荐项，结论见 `decisions-log.md` #44–#51。** 实现按 #51 拆成 PR（Core / web / Windows / Android / Mac），逐个推 私有仓库，不合并、不发版。草稿的验证情况见「六」：Core、web 在 备用服务器 通过；Windows 的本机核退休在 备用服务器 跑过 `npm test`；Android 编译与 cn 单测通过；**Mac 写完未编译未测试**。
关联决定：`decisions-log.md` #39（用户已定：一个用户的多台设备不得连着不同 Core；Mac 已改连 备用服务器 同一个 Core，旧的本机开发 Core 已停并备份）。取舍结论在 #44–#51。
内部文档，用户可见文字一律按 `glossary.md`（本文里的 Core、中继、本机核只出现在这份内部文档里）。

## 一、要堵的事

原始需求：「把这个路径堵死，不要出现一个用户的多台设备使用不同 core 的情况」。

起因：用户的 Mac Familiar.app 连上了开发时留下的 `core_id=local`、`127.0.0.1:18810` 的 Core；手机和网页连 备用服务器 上的线上 Core。两个都是 primary，各有各的 epoch 和数据，互不同步，产品没有任何提示。#39 已把用户这台 Mac 手工处置掉；本文要做的是**产品上不再发生**。

根因不是某一行代码，而是**设备没有「我加入的是哪一台 Familiar」这个记忆**：登录、刷新令牌、选路、本机核回退都按「谁答话就用谁」，换到另一台只是悄悄多签一份令牌。

**线上 Core 不动**：线上 Core 已升到 0.3.9.80，本设计和草稿都不要求重启它，也没有对它做过任何写操作；Core 侧改动随下一次常规发版带上。基线代码里登录响应本来就带 `host_id`（`core/src/pam/identity/auth.py:278`），所以新客户端对现在的线上 Core 就能记住绑定、自己核对；Core 侧的 409 `wrong_core` 强制校验要等 Core 升级后才生效（线上实际版本以运维为准，这里没有探测）。

## 二、会产生第二个 Core 的路径

行号是集成线 `afac6b1d9` 的行号。「基线」= 不做任何改动现在是否已堵；「草稿」= 本设计的实现草稿（未合并）。符号：✅ 已堵 / ◐ 堵了一部分 / ☐ 不处理（原因写明）/ ？要拍板。

### A. 本机自带的 Core

| # | 路径 | 证据 | 基线 | 草稿与方案 |
|---|---|---|---|---|
| A1 | **Mac 独立核 `mac-solo`**：用户选「在这台 Mac 上运行」后是 launchd `RunAtLoad+KeepAlive`（`~/.pam-solo`，18820），之后即使又加入了别的 Familiar 也永不退休 | `macos/scripts/install_core.py:19,39`；`LocalCore.swift` 的 `SoloCore.installed` 只看 plist 在不在 | ☐ 两个 Core 并存 | ✅ P2：加入别的 Familiar 后停服务、plist 挪成 `.retired`、数据移进存档（不删）、写 `retired.json`；Core 端 `pam serve` 看到标记拒绝启动。Mac 未验证 |
| A2 | **Windows 独立核 `win-solo`**：看护常驻，只看 config 在不在 | `windows/src/local-core.ts:390`、`core-keeper.ts:45`、`main.ts:278`、`login-item.ts:2`（HKCU Run） | ☐ | ✅ P2：`retired.json` 在就当没装；会话 `host_id` 变了触发 `retireIfOther`。`npm test` 通过；没在真 Windows 上跑看护 |
| A3 | **Mac 旧 HA 本地核 `mac-local`**（`~/.pam-core` + `ha.toml`，18810）：主备层已删，`run_core.sh` 不带 `PAM_STANDALONE=1` 直接退出 4，安装器同样拒绝，所以**应用自己已经起不了它**；但机器上留下的老数据目录和老 launchd 项仍可能把它拉起来占着 18810 | `macos/scripts/run_core.sh:11`、`install_core.py:3`；`LocalCore.swift:20`（仍在找 `ha.toml`） | ☐ 占着端口的老核照样被当本机核 | ✅ P2 同样退休（只动「正在答话、host_id 不是绑定那台」的）；P4 不再把它当本机核。没在答话的不动 |
| A4 | **Mac 默认地址兜底 `127.0.0.1:18810`**：没配服务器、或服务器连不上时名册里并回 `defaultRoster`，谁答话连谁——**这次事故的直接路径** | `macos/Sources/PamMac/Store.swift:64,67,118`；`AppState.swift:204` | ☐ | ✅ P1/P4：名册里的回环项不再是回退依据；当回退要「设备绑的就是它」或「设备没有别的入口」。Mac 未验证；改变了旧回退，见 Q3 |
| A5 | **选路悄悄回退到本机核**：`pickTarget()` 云端都连不上时只看 `role==local && serving` | `AppState.swift:694–708` | ☐ | ✅ P4（`Binding.allowsLocal`），同 A4 |
| A6 | **启动应用就起本机核，加入服务器后也不停**：`startConnection` 里 `allowsLocalCore` 只看是否「接管过自有机器」 | `AppState.swift:495` | ☐ | ✅ P4：起之前看绑定，绑在别处或配了别的入口就不起 |
| A7 | **`desk_hybrid`**：Mac 本机核作为同一主人的本地执行器 | `AppState.swift` `shouldUseLocalHybrid()` | — | ✅ 不拦：它是同一台 Familiar 的执行器，不是另一个 Familiar |

### B. 开发与遗留进程

| # | 路径 | 证据 | 基线 | 草稿与方案 |
|---|---|---|---|---|
| B1 | **开发用的 launchd Core `dev.yoli.pam.local-core`**：不在仓库、发布包里也没有（`docs/design/install-uninstall.md:17`）；起的是 `core_id=local` 的 Core 占 18810。用户机器上 `~/Library/LaunchAgents/` 里现在是 `dev.yoli.pam.local-core.plist.disabled-20261116-104625`（11-16 已停用，#39） | 本机目录列表（只读查看，没动）；仓库内无该 label | ☐ 产品对它毫无办法 | ✅ P1/P4：不信任端口占用者；绑定对不上就明确拒绝，不再悄悄接上。**不替用户卸载仓库外的 launchd 配置**（那是用户自己的开发环境）；改名成 `.disabled-*` 的做法已够，重新启用它等于重新造出第二个 Core，要拍板的见 Q3 的回退选项 |
| B2 | **手动/测试起的 Core**（`pam serve`、`uv run`、脚本）：数据目录锁只防「同一个数据目录」两个进程，不防不同 `PAM_HOME`；不同目录各是各的 Familiar（`host_id` 不同） | `core/src/pam/runtime/core_lock.py`、`cli.py:974` | ◐ 同目录已堵 | ✅ P1/P4 兜住「连到哪个」；起 Core 这件事本身不拦（开发需要）。开发约定：别用 18810/18820 和 `core_id=local`，见「七」 |
| B3 | **端口被占用时把占用者当成自己的本机核**：`startAndWait` 只要端口有人答话就返回 | `LocalCore.swift:44–48`；Windows `local-core.ts:229` 只核 `core_id` | ☐ | ✅ P4：Mac 对 host_id，对不上报「端口被另一个 Familiar 占着」；◐ Windows 原有 core_id 核对，host_id 靠登录/握手的 `bound` 兜 |

### C. 加入码 / 换入口把设备带到另一个 Core

| # | 路径 | 证据 | 基线 | 草稿与方案 |
|---|---|---|---|---|
| C1 | **加入码/加入链接指向另一个 Core（设备已经登录）** | Mac `AppState.swift:388–396`（`guard firstRun` 否则提示「这台电脑已经连接了 Familiar」）；Android `JoinLink.kt:28,37`（`deepLinkAllowed = !hasSession \|\| removed`）；web 首次页 `lib/join.ts:76–83`（`joinWithLink` 直接 `saveSession`，只有没会话时才走得到首次页） | ✅ Mac、Android 已登录的拒绝并提示 | ✅ 保持：已登录的拒绝（Q6 问是否改成选择页）。**例外**：Android「被移除」的设备允许加入任意 Core（`|| removed`）——这是明确动作，P1 把绑定改成新的那台，P2 退休本机核 |
| C2 | **未登录/新设备的加入码**：第一次绑定，正常；若这台电脑本机有自己的独立核（A1/A2），加入后就成了两个 | Windows `bridge.ts:140,158`（`firstopen.login/entry`）；Android `App.kt:173`（扫码加入）、`:466`（首开页填入口 + 口令） | ☐ | ✅ P1 改绑 + P2 退休本机核 |
| C3 | **设置里「自选入口」**：已登录的设备把入口改成另一个 Core | Mac `AppState.swift:686`（`setCustomEntry`）；web `bridge.ts:62`（`entry.custom.set`）；Android `App.kt:356`（`useOwnFamiliar`） | ☐ 入口变了、旧会话留着，下一次登录/刷新悄悄换成新 Core 的令牌 | ✅ P1/P3：登录带 `bound`，新入口的 Core 不是绑定那台 → 409 → 选择页，用户选「换到这个 Familiar」才改绑 |
| C4 | **接管自有机器**：手机/Mac 用安装流程在用户自己的服务器上装一个新 Familiar，装完设备登录它 | Android `OwnMachineNet.kt:149`；Mac `OwnMachineEntry.swift` | ☐ | ✅ 这是明确动作：P1 改绑；旧 Familiar（服务器端）我们碰不到，没有账号，不处理 |
| C5 | **首次页并排给「我没有服务器」和「已有 Familiar，添加这台设备」**：用户选错一次就多出一个空间 | web `FirstOpen.tsx:2,370,554`；Android `ui/FirstOpenScreen.kt:113` | ☐ | ？P5/Q2：浏览器探不了局域网，没有账号无从知道「已有 Familiar」，本次不改页面 |
| C6 | **家人/朋友共享的口令**：分享的是算力来源，对方用的是自己的 Familiar | `decisions-log.md` #17、#23；`web/src/lib/shareCode.ts` | — | ✅ 不处理：绑定只约束「这台设备连哪台 Familiar」 |

### D. Core 一侧

| # | 路径 | 证据 | 基线 | 草稿与方案 |
|---|---|---|---|---|
| D1 | **同一个数据目录起两个 Core** | `core/src/pam/runtime/core_lock.py`；`cli.py:974` | ✅ 已有数据目录锁 | ✅ 不动 |
| D2 | **服务器重装/换数据目录**（新 host_id）：对旧绑定就是另一台 Familiar | — | ☐ | ？Q1：走选择页（推荐） |
| D3 | **备份恢复/迁移到另一台机器**：密钥一起走，`host_id` 相同；新旧两台同时在跑就是同一身份的两个 Core，**绑定查不出来** | — | ☐ | ☐ 已知缺口：host_id 相同、`epoch` 不同，要靠运维约定「迁移后旧机停服」，本设计不处理 |
| D4 | **名册把 Core 自己的回环地址发给别的机器**：手机拿到的名册里有 `127.0.0.1:18810`，选路时去连手机自己的回环 | `core/src/pam/identity/auth.py:280` | ☐ | ✅ 发给远端的名册去掉 `kind:"local"`（已测） |
| D5 | **回环请求免口令签令牌**：打到这台 Core 的回环请求都被当主人，设备没有绑定 | `gateway.py:635`（`h_login`）、`:1227`（`auto_ok`） | ☐ | ◐ 绑定设备带 `bound`，不是这台就 409；**没带 `bound` 的老端、新装设备照旧**（兼容，见「七」） |
| D6 | **多处中继登记**：每台 Core 自己在中继登记 `/h/<host_id>`，同一用户的两台 Core 是两条登记 | `core/src/pam/mesh/self_relay.py:6`、`config.py:252` | ☐ | ☐ 退休的 Core 不再启动自然不再登记；中继侧不做「同一用户」判断（没有账号，中继地址可被任何人替换，#31/#32）；不主动注销 |

### E. 客户端静默换 Core

| # | 路径 | 证据 | 基线 | 草稿与方案 |
|---|---|---|---|---|
| E1 | **刷新令牌/自动登录换成另一台 Familiar 的**：`PIN_MISMATCH` 时重新登录，换到谁算谁 | web `lib/client.ts:589`；Mac `AppState.swift:649`；Android `App.kt:515`（`refresh`）、`:384`（`autoLogin`） | ☐ | ✅ 刷新/自动登录/握手都带 `bound`；对不上停在选择页（web、Core 已验证；Android 编译 + 单测；Mac 未验证） |
| E2 | **Mac 悄悄覆盖 Core 公钥**：`apply()` 收到任何登录结果就写 `corePub`、名册 | `AppState.swift:222–229` | ☐ | ✅ `apply()` 先核 `host_id`，对不上不收（Mac 未验证） |

**结论**：能把设备带到第二个 Core 的只有三类——（1）本机自己带起一个 Core（A、B）；（2）设备去连了另一个入口（C、E）；（3）Core 自己的身份变了或被复制（D2、D3）。前两类靠「设备记住 host_id + 本机 Core 退休 + 不信任端口占用者」堵死；第三类里 D2 要拍板，D3 是已知缺口。

## 三、怎么认出「同一个用户」

没有账号。主人身份是口令/恢复码，Core 从不把它交给别的 Core，也没有任何中心知道「这两台 Familiar 是同一个人的」。所以**全局地**判断「这个用户的另一台 Familiar 在哪」做不到，只能做**每台设备自己的记忆**。

| 信号 | 可靠？ | 说明 |
|---|---|---|
| **设备记住的 `host_id`**（Core 的 Noise 公钥指纹，16 位小写 base32，同一数据目录恒定，加入链接、中继地址里本来就有） | ✅ 采用 | 唯一能区分「这是不是我加入的那台」的稳定标识；不是秘密，登录/刷新/握手带上即可 |
| 本机事实：数据目录 `~/.pam-solo`、`~/.pam-core`、端口 18810/18820、launchd label、Windows 看护 | ✅ 采用（退休用） | 这是「本机上有几个 Core」的直接证据，不靠猜 |
| 明确的加入动作（加入链接、首次页填入口、web 选择页点「换到这个」） | ✅ 采用 | 用户亲手做的，才允许改绑定 |
| `core_id` | ✗ | 配置字符串，默认都是 `local`（两台 Core 在那次故障里都报 `local`），不唯一 |
| `epoch` | ✗ | reset/导入就变，是数据版本不是身份 |
| 同一个中继主机 | ✗ | 中继地址可被任何人替换（#31/#32），多个用户共用一个中继是正常的 |
| 口令指纹 | ✗ | 口令可以为空；存指纹等于多存一份可离线爆破的东西；两台独立 Familiar 也可能用同一个口令 |
| 局域网探测「附近有没有 Familiar」 | ✗ | 浏览器不能探局域网；没有 mDNS；探到的可能是邻居家的，也可能是用户有意独立的第二台 |
| 同一个 Wi-Fi / 同一个公网出口 | ✗ | 家人共用、公司共用 |

**会误伤的场景，设计上保留**：① 故意用两个独立的 Familiar（办公/家用）：设备绑定在其中一台，另一台出现时走选择页，用户点「换到这个」就能换，不是封死；② 朋友共享：不涉及绑定；③ 服务器重装（新 host_id）：同样走选择页（Q1）。

## 四、堵法（五条，P1–P5）

### P1：一台设备一个绑定

- **改哪端**：Core、web、Mac、Android；Windows 绑定存在 web 会话里（Electron 壳加载 web）。
- **行为**：设备第一次登录成功时记下响应里的 `host_id`（web：会话里的 `host_id`；Mac：`Store.boundHost`；Android：`SecureStore.boundHost`，重新登录不清）。之后 login / refresh / login_request / recover / 握手 hello 都带 `bound`。Core 发现不是自己就回 **409 `wrong_core`**（hello 是 error 帧 + close **4412**）：不签令牌、不登记设备、不留确认卡、不消耗刷新令牌或恢复码。加入链接（pairing_token）和 claim 是明确加入，不带也不查。`bound` 缺失或形状不对 = 不查（老端、新装设备照旧）。客户端另外自己核对登录响应和 `hello_ok` 里的 `host_id`（老 Core 不核对）。
- **测试**：`core/tests/test_one_core_per_user.py`（login/refresh/申请/恢复/hello 4412/名册）；`web/test/binding.test.ts`（10 个）；`web/test/wrong_core_e2e.mjs`（两个真 Core + 真 Chromium）；`WrongCoreTest.kt`（8 个）；Mac `LocalBindingTests`（脚本 `test_local_binding.sh`，未跑）。
- **对现有用户**：升级后第一次成功登录时自动绑定到「当时答话的那台」，不弹任何东西；已经在两台之间分裂的用户升级后**不会被自动合并**（没有账号，无从知道哪台才是「主」）：设备绑到哪台取决于升级后第一次登录到哪台。

### P2：加入已有 Familiar 后，本机的另一个 Core 自动退休

- **改哪端**：Core（标记 + 命令）、Mac、Windows。
- **行为**：加入链接 / web 选择页「换到这个」/ 首次页登录之后，本机上还在答话、但 `host_id` 不是绑定那台的 Core（Mac 的 `mac-solo`、旧 `pam-core`；Windows 的 `win-solo`）：停服务 → 数据移进 `<数据目录>/archive/retired-<时间>/`（**不删**）→ 写 `retired.json`（`{v,at,to,why,archive,moved}`）→ 不再随登录启动（Mac plist 挪成 `.retired`；Windows 看护看到标记退出）。`pam serve` / `pam daemon` 看到标记退出码 4 拒绝启动；`pam retire [--to HOST_ID] [--undo]` 可手动退休/恢复（要持有数据目录锁，Core 在跑时退出码 3）。认不出的（老核没有 host_id、没在跑、不是我们起的开发进程）**不动**，宁可留着数据。用户之后又明确点「在这台电脑上运行」，安装流程会先清掉标记（旧数据仍在存档里）。
- **和卸载的关系**：存档在数据目录里，`core/src/pam/data/uninstall_manifest.json` 本来就删数据目录，所以卸载会一起删（安装/卸载对称）；`retired.json` 不需要新增清单项。
- **测试**：Core `test_one_core_per_user.py`（retire/undo/serve 拒绝/CLI）；Windows `windows/test/local-core.test.mjs`（`retireDir`、`retireIfOther`、重装清标记，`npm test` 在 备用服务器 通过）；Mac `LocalBindingTests`（`RetireMarker`、退休目标挑选，未跑）。
- **对现有用户**：只有「加入了别处的 Familiar」且本机还有另一个答话的 Core 才会退休；数据在存档里，随时能 `pam retire --undo` 或手动移回。

### P3：应用启动时发现本机 Core 与绑定的不一样，明确选择

- **改哪端**：web（含 Mac/Windows 壳里的网页）、Android。
- **行为**：整屏，**固定控件文本、无说明文案**：标题「要换到另一个 Familiar 吗？」，按钮「继续用原来的 Familiar」「换到这个 Familiar」。「继续用原来的」回到绑定的那台（绕开刚连到的地址）；「换到这个」清掉原来的登录和绑定，以刚连到的地址为入口重新登录并绑到它（中继地址换不了，不给这个按钮）。选之前不再自动重连、不换绑定。原生层（Mac/Android）命中不一致时停在离线，页面落在那台 Core 上时由这一屏接管。
- **测试**：web 单测 + 真浏览器脚本（A/B 两个真 Core：落到 B 显示这一屏、不覆盖会话、「继续用原来的」回到 A、「换到这个」绑到 B）；Android `WrongCoreTest`；Mac 未验证。
- **对现有用户**：未绑定的老设备不会看到；绑定后遇到「另一台答话」才看到，且之前这种情况是悄悄换掉。

### P4：起本机 Core 之前先看端口占用者

- **改哪端**：Mac（`LocalCore.startAndWait`）；Windows 已有 core_id 核对（`healthServing`）。
- **行为**：端口上有人答话：host_id 和绑定的对不上就报「端口被另一个 Familiar 占着，没有接上它」，不接、不再起；没绑定时按「设备有没有别的入口」决定能不能把它当本机核（见路径 A4/A5）。
- **测试**：Mac `LocalBindingTests`（`allowsLocal` / `allowsStartingLocal` 的真值表，未跑）。
- **对现有用户**：配了服务器的设备不再在服务器连不上时悄悄改连本机 18810 的核（见 Q3）。

### P5：新建空间之前先探测有没有已有的 Familiar

- **状态**：☐ **没做**，见 Q2。浏览器探不了局域网，中继不能代为回答「这个用户有没有 Familiar」，没有账号也无从问起；唯一不靠猜的做法是首次页上多一个固定控件让用户自己说（「我在别的设备上用过 Familiar」），这是产品流程改动，不由实现者决定。

## 五、新增的接口

- `/v1/health` 加 `host_id`；名册发给远端时去掉 `kind:"local"` 项（`core/src/pam/entry/gateway.py`、`auth.py`）。
- `core.status` 加 `host_id`。
- 登录类请求体可带 `bound`；响应 409 `wrong_core`（`{error:{code,message,host_id}}`）；hello 带 `bound`，错误帧 `wrong_core` + close 4412；`hello_ok` 加 `host_id`。
- 数据目录标记 `retired.json`、`archive/`。
- 契约写在 `proto/CONTRACT.md`「设备绑定」「退休的数据目录」。
- **config_table**：没有新增环境变量/配置名，不需要登记（web 的 `localStorage` 键 `pam.rejected` 不是配置表项）。

## 六、实现范围与验证

| 端 | 内容 | 验证 |
|---|---|---|
| Core | `host_id` 暴露、`bound` 校验（login/refresh/login_request/recover/hello）、名册过滤、`retire.py` + `pam retire`、serve/daemon 拒绝 | 备用服务器：`remote_test.sh core` 57 个相关文件 704 passed, 1 skipped |
| web | 带 bound、核对 host_id、选择页、`pam.rejected` | 备用服务器：`REMOTE_WEB_BUILD=1 remote_test.sh web` PASS；真浏览器 `wrong_core_e2e.mjs` 12/12 |
| Windows | `retired.json` 当没装、`retireDir`、`retireIfOther`、会话 host_id 变化时触发、重装清标记 | 备用服务器：`npm test` 150 个，149 通过、1 个 win32 专用用例跳过；`tsc` 通过。**没有**在真 Windows 上跑看护和注册表登录项 |
| Android | `Session.hostId`、`boundHost`、login/refresh/申请/hello 带 bound、`ConnState.WrongCore` + 选择页、扫码加入/首开登录改绑 | 备用服务器：cn/global 两渠道 Kotlin 编译通过；cn 单测 1457 个 0 失败（新增 `WrongCoreTest` 8 个）。**没有**真机、没有 UI 截图 |
| Mac | `Store.boundHost`、login/refresh/hello 带 bound、`wrongCore` 状态、`apply()` 守卫、本机核回退/启动/端口占用核对、退休（launchctl + 存档）、`LocalBinding.swift`、`test_local_binding.sh` | **未验证**：备用服务器 没有 Swift；本机 `swiftc -parse` 逐文件语法通过，但本机 Swift 工具链编不了整个包（`module.modulemap` 重复定义），测试脚本没有运行 |

## 七、兼容与风险

- 老端不带 `bound`：Core 不查，行为同前。老 Core 没有 `host_id`：新端不拦（任何一边没有都不算不一致）。
- `desk_hybrid` 不受影响。
- 退休只动「确实在答话、host_id 确实对不上」的 Core；不杀不是 launchd/看护管的进程，端口停不下来就不动数据。
- Mac/Windows 加入别的 Familiar 后，旧本机核的数据在存档里不会出现在新 Familiar 里（本来就不会）；界面不加说明（用户已定：不写解释文案）。
- 退休后的 Core 若曾在中继登记，登记不会主动注销，随中继侧超时消失；没做主动注销。
- 开发约定（建议，不由产品强制）：开发起的 Core 不用 18810/18820 和 `core_id=local`，给自己单独的 `PAM_HOME` 和端口；开发用 launchd 项不要放进用户登录自启。绑定能兜住「连错」，但兜不住「开发核一直占着端口」。

## 八、拍板记录（原选择题，已按推荐项定）

每题的 **推荐** 项即结论：Q1→#45，Q2→#46，Q3→#47，Q4→#48，Q5→#44，Q6→#49，Q7→#50，Q8→#51。Q2 的落点：「我没有服务器」页「在这台电脑上运行」上方的固定控件（首次页本来就有「已有 Familiar，添加这台设备」）。

**Q1　服务器重装（`host_id` 变了）时，已绑定的设备怎么办？**（路径 D2）
- A. 走选择页，用户点「换到这个 Familiar」才换。**推荐**——新 Familiar 对旧绑定就是另一台，不走等于悄悄换掉。
- B. 自动跟随新的 `host_id`。重装后设备不用动，但「悄悄换到一个我没认过的 Core」又回来了。
- C. 只对同一个入口地址自动跟随，换了地址才走选择页。介于两者之间，规则多一条。

**Q2　要不要在首次页加一个固定控件，防止用户已经有 Familiar 却又新建一个空间？**（路径 C5，P5）
- A. 不做，保持现在的三选一。**不改产品流程**，但选错一次就多出一个空间。
- B. 首次页加一个固定控件（文本建议「我在别的设备上用过 Familiar」，不写原因），选了直接进「添加这台设备」。**推荐**——唯一不靠猜的办法，文字你定。
- C. 把「已有 Familiar，添加这台设备」放到「我没有服务器」前面并默认高亮。不加控件，但顺序也是产品决定。

**Q3　配了服务器的设备，服务器连不上时，还允许悄悄回退到本机 18810 的核吗？**（路径 A4/A5/B1）
- A. 不允许（除非设备绑的就是它，或设备根本没有别的入口）。**推荐**——这正是这次事故的路径。代价：改变了 `design.md` §5.1 的「云端挂了本地核接管」，但那层主备已经收缩掉。
- B. 允许，但先弹出选择页让用户确认。多一次打断，服务器断网时本机还能用。
- C. 保持现状（谁答话连谁）。不改，等于不堵这条路。

**Q4　加入别的 Familiar 之后，这台电脑上自己的 Core 怎么处理？**（路径 A1/A2/A3/C2）
- A. 自动退休：停服务、数据移进存档目录（不删）、不再自启。**推荐**——一个设备一个 Core，数据还在存档里，`pam retire --undo` 可恢复。
- B. 先问用户再退休。多一个弹窗，也要有固定文案。
- C. 只停服务、不动数据（不挪存档）。最保守，但数据还在原位，下次装/起 Core 时容易又接上。

**Q5　选择页（「要换到另一个 Familiar 吗？」）要不要加说明？**（P3）
- A. 只放标题和两个按钮「继续用原来的 Familiar」「换到这个 Familiar」，不加说明。**推荐**——符合「不写说明文案」的既定规则。
- B. 加一行「原来的聊天不会带过去」。更清楚，但和既定规则冲突，需要你放开。

**Q6　已经登录的设备打开了另一个 Familiar 的加入链接，怎么办？**（路径 C1）
- A. 保持现状：拒绝并提示「这台设备已经在用 Familiar 了」，要换去设置里改入口（会走选择页）。**推荐**——一次性令牌不会被误用，路径单一。
- B. 弹出选择页，用户确认就改绑并退休本机核。路径更短，但「误点别人发来的链接」的风险变大。
- C. 直接改绑。**不推荐**。

**Q7　已经分裂的用户（升级前设备就分别连着两台）升级后怎么办？**（P1 的兼容）
- A. 不合并：设备绑到升级后第一次登录到的那台，之后再碰到另一台才走选择页。**推荐**——没有账号，无从判断哪台是「主」；你这台 Mac 已按 #39 手工处置。
- B. 升级后第一次启动，发现本机还有另一个答话的 Core 就弹选择页。覆盖更全，但会对没出事的用户也弹。
- C. 提供手动工具（`pam retire`）让用户自己处理。现在就有，不用额外做。

**Q8　怎么合并实现？**（发布顺序）
- A. 设计确认后拆开合：先 Core + web + Windows + Android，Mac 单独一个 PR，**等在真 Mac 上编译并跑过 `test_local_binding.sh` 再合**。Core 随常规发版，不为此重启线上 Core。**推荐**。
- B. 全部一起合，Mac 部分未验证也合。**不推荐**（Mac 草稿从没编译过）。
- C. 只合 Core + web，原生端以后再说。最稳，但 Mac 的 18810 回退（A4/A5）这条主路径没堵。

## 九、没做的

- 中继侧「同一用户」判断、主动注销退休核的中继登记。
- 首次页的预探测（P5，见 Q2）。
- 对「已经分裂」的用户做自动合并（见 Q7）——没有账号，无从判断。
- D3（备份恢复/迁移后新旧两台同时在跑，host_id 相同）。
- 用户的开发 launchd 配置（仓库外，不替用户删）。
