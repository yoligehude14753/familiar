# 配置表

<!-- 由 core/src/pam/data/config_table.json 生成：uv run python -m pam.conf.config_table md --write；test_config_table.py 核对它是最新的。别手改。 -->

可配置的地址和口令都登记在这里（机器可读的唯一清单）。docs/config-table.md、各端的内置默认、打包进安装包的默认配置文件都从它生成或由测试对照它，没有登记的地址变量不允许出现。

## 怎么用

- **一个文件，没有优先级。** 运行时读 `<数据目录>/familiar.env`（`.env` 格式，一行一个 `KEY=值`，`#` 开头是注释）：写了就用，没写就用下表的默认值。进程环境变量不是地址或口令的来源，没有「谁覆盖谁」。
- **改完不用重装。** 本机服务每次连接都重新读，改完保存即可；Mac / Windows 应用下次启动读到。设置 › 设备 › 高级里的「自建连接地址」（网页）改的就是这个文件里的 `PAM_RELAY_URL`。
- **打包注入就是生成这个文件的默认内容。** 官方发布时从私有覆盖层里的构建配置文件（不入库）取值，打包脚本把它写进安装包里的 `familiar.env`；第一次启动数据目录里还没有时拷过去，之后只读数据目录里这份。Android、网页没法改文件，用的是构建时写进去的值。
- **安装时的输入也是改这个文件。** `npx @yoliyoli/familiar install` / `install_core.sh` 的命令行参数（如连接地址的那一个）和 `PAM_*` 环境变量只是这一次安装的输入：装的时候写进 `familiar.env`，之后只读文件。
- **默认值里的 `${NAME}`** 指另一个变量现在的值：只改了 `PAM_SITE_URL`，没写的 `PAM_DIST_URL` 等跟着变。

读取方式：

- **运行时**：运行时读 <数据目录>/familiar.env（Mac / Windows 默认数据目录是 ~/.pam-solo，自己的服务器默认 ~/.pam-own，Core 的数据目录由 PAM_HOME 指定，默认 ~/.pam）；写了就用，没写用默认值
- **构建时**：构建时读构建配置文件（FAMILIAR_ENV_FILE 指向的文件，或覆盖层 secrets/familiar.env，或配置档编译出的 profiles/out/<档>.env）写进安装包 / 页面；运行时不能改，要换得重新打包

## 官方地址

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `PAM_SITE_URL` | 公开站点：下载页、安装脚本与安装包清单、口令页、给 AI 助手的说明里的地址 npx @yoliyoli/familiar install / install_core.sh 的命令行环境变量只是这一次安装的输入：装的时候写进 familiar.env，之后只读文件。 | `https://familiar.yoliyoli.uk` | 安装脚本 install_core.sh、npx @yoliyoli/familiar（命令行）、Mac 应用、Windows 应用、网页、Android 应用、站点页面（site/）、构建脚本与配置档（scripts/、profiles/） | `<数据目录>/familiar.env`（安装脚本 install_core.sh、npx @yoliyoli/familiar（命令行）、Mac 应用、Windows 应用）；构建时的构建配置文件（网页、Android 应用、站点页面（site/）、构建脚本与配置档（scripts/、profiles/）） |
| `PAM_RELAY_URL` | 连接服务（中继）：电脑和手机不在同一个网络时的转接地址，设置 › 设备 › 高级里的「自建连接地址」改的就是它 写了不合格的地址时不会悄悄改用默认，设备页会提示地址不对，也不会自动连。 | `https://relay.yoliyoli.uk` | Core（本机服务）、安装脚本 install_core.sh、npx @yoliyoli/familiar（命令行）、Mac 应用、网页、Android 应用、构建脚本与配置档（scripts/、profiles/） | `<数据目录>/familiar.env`（Core（本机服务）、安装脚本 install_core.sh、npx @yoliyoli/familiar（命令行）、Mac 应用）；构建时的构建配置文件（网页、Android 应用、构建脚本与配置档（scripts/、profiles/）） |
| `PAM_RELAY_BACKUP_URLS` | 连接服务（中继）的备用地址：同一个中继的另一个域名，空格分隔可写多个。手机在名册里多拿到几条入口，哪条连得最快用哪条；本机服务不为它们另开连接 不合格的地址和重复的地址会被跳过，不影响主地址；没有备用域名就留空。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_SHARE_RELAY_URL` | 共享算力通道（朋友分享额度用）；空格分隔可写多个备用，兑换方只用第一个 没写时分享方不连通道（设置 › 模型 › 共享算力里点「采用」才写进来），兑换口令用默认值；写成空 = 明确不用通道。 | `https://share.yoliyoli.uk` | Core（本机服务）、安装脚本 install_core.sh、Windows 应用、网页、构建脚本与配置档（scripts/、profiles/） | `<数据目录>/familiar.env`（Core（本机服务）、安装脚本 install_core.sh、Windows 应用）；构建时的构建配置文件（网页、构建脚本与配置档（scripts/、profiles/）） |
| `PAM_FREE_COMPUTE_RELAY_URL` | 官方免费算力来源用的通道地址 | `https://share.yoliyoli.uk` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_DIST_URL` | 安装包分发地址（下载 Core 安装包与清单），空格分隔，依次试 | `${PAM_SITE_URL}/v1/app` | Core（本机服务）、安装脚本 install_core.sh | `<数据目录>/familiar.env`（Core（本机服务）、安装脚本 install_core.sh） |
| `PAM_INSPIRATION_URL` | 灵感库目录地址（index.json）：Familiar 启动后马上从这里同步灵感，之后定时更新；连不上时先用安装包自带的和上次同步下来的 写成空 = 不联网同步，只用安装包自带的灵感。目录地址要指向一个站点的 index.json，格式见 docs/design/inspiration-external.md。 | `${PAM_SITE_URL}/v1/app/inspiration/index.json` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_MCP_CATALOG_URL` | 设置 › 服务里 MCP 服务推荐清单的同步地址，空格分隔，依次试，只收 https；离线或都连不上时用随安装包带的基础清单 | `${PAM_SITE_URL}/v1/mcp/catalog` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_UPDATE_SITES` | Windows 应用查更新的公开下载站，空格或逗号分隔，依次试 | `${PAM_SITE_URL}` | Windows 应用 | `<数据目录>/familiar.env`（Windows 应用） |
| `PAM_BOOTSTRAP` | 出厂入口：安装包里带的首次连接地址（逗号或空白分隔）；空 = 不带，首次打开走分流页 构建选项：发版流程在构建时用同名环境变量传入（私有发版流程算出），不读构建配置文件、不写进 familiar.env；open 档 / 公开包（pamPublic）恒为空。 | （空） | Mac 应用、Android 应用、Windows 应用 | 构建时的同名环境变量 `PAM_BOOTSTRAP`（不读文件） |
| `PAM_REPORT_UPLOAD_URL` | 问题报告上传入口（阿里云 FC 预签发地址，不带 /presign）。开源档留空 = 报告只脱敏存本机、不外发；官方档由覆盖层注入 Core 只经 familiar_env.get("PAM_REPORT_UPLOAD_URL") 读，零静态 AK/SK；客户端不直连 OSS。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_RUNTIME_DIR` | 本机运行时（cpython + site-packages）落在哪：不跟数据目录走，换数据目录不用重装运行时 空 = 按平台默认（macOS ~/Library/Application Support/Familiar/runtime、Windows %LOCALAPPDATA%\Familiar\runtime、Linux ${XDG_DATA_HOME:-~/.local/share}/familiar/runtime）。 | （空） | Mac 应用、Windows 应用 | `<数据目录>/familiar.env`（Mac 应用、Windows 应用） |
| `PAM_PUBLIC_BASE` | 公开分发基址（由 PAM_SITE_URL 派生的 /v1/app），发版脚本与 build_get 用来拼安装包地址 旧版还拼过第二条 ECS 备用口，那条已下线（D4 切流），这里只剩派生主址。 | `${PAM_SITE_URL}/v1/app` | 构建脚本与配置档（scripts/、profiles/） | 构建时的构建配置文件（构建脚本与配置档（scripts/、profiles/）） |

## 口令

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `PAM_RELAY_JOIN_TOKEN` | 向连接服务（中继）登记时的口令（/join）；连接服务那边设同一个值才会放行 默认值是历史口令 familiar-join-v1（兼容口令）：旧版本一直带它，官方中继一直放行它，所以没有 familiar.env、没写、写成空时各端照旧发它，旧中继和新中继都认。官方发布时可在覆盖层的 secrets/familiar.env 里写别的值注入；自建连接服务的人自己定一个，写在自己的 familiar.env 和中继的 PLATFORM_TOKEN 里。中继在 ALLOW_DEFAULT_JOIN_TOKEN=1 时除了 PLATFORM_TOKEN 也认这个兼容口令（ops/deploy_relay.sh 默认带上）。 | `familiar-join-v1`（公开的历史口令） | Core（本机服务）、安装脚本 install_core.sh、Mac 应用、网页、Android 应用、构建脚本与配置档（scripts/、profiles/） | `<数据目录>/familiar.env`（Core（本机服务）、安装脚本 install_core.sh、Mac 应用）；构建时的构建配置文件（网页、Android 应用、构建脚本与配置档（scripts/、profiles/）） |

## 搜索后端（可选，运维给）

grok 原生 HTTP 与 searxng / tavily / brave 是可选通道：地址和 key 由部署方给，没给就零开销跳过（不报错、不算故障、不进冷却）。读法和其他地址 / 口令一样：写在这份 familiar.env 里；进程环境变量只作运维 / 容器的一次性覆盖（文件里没写才看）；key 也可以写 config.toml `[search] *_token_file` 指向 0600 的文件，**不落 config.toml 明文**。

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `PAM_GROK_SEARCH_URL` | grok 原生 HTTP 的交任务地址（Grok2API 的 POST /v1/search/jobs）；写了它并且读到 key 就走原生 HTTP，否则退回本机脚本 自建实例可以写 http://（局域网），也可以写在 config.toml [search] grok_url。写成空 = 不走 HTTP（退回本机脚本，脚本也没有就跳过 grok）。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_GROK_API_KEY` | grok 原生 HTTP 的 API key（请求头 Authorization: Bearer） 和 grok_url 一起才能走原生 HTTP。也认写成 key 文件的路径；不落 config.toml 明文。写成空 = grok 跳过 HTTP。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_SEARXNG_URL` | SearXNG 实例地址（实例要在 settings.yml 的 search.formats 里开 json） 自建实例常在局域网，可以写 http://host:8080；也可以写在 config.toml [search] searxng_url。写成空 = 不用 searxng。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_TAVILY_API_KEY` | Tavily 搜索 API 的 key（POST https://api.tavily.com/search） 也认写成 key 文件的路径（config.toml [search] tavily_token_file）；不落 config.toml 明文。写成空 = 该后端跳过。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BRAVE_API_KEY` | Brave Search API 的 key（GET https://api.search.brave.com/res/v1/web/search） 也认写成 key 文件的路径（config.toml [search] brave_token_file）；不落 config.toml 明文。写成空 = 该后端跳过。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_EXA_API_KEY` | Exa 搜索的 API Key（设置 › 服务 › Exa 卡片里填，填了就自动参与多源竞速） Inset 在服务卡片里填，写入 familiar.env（0600）；留空则该后端零开销跳过。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |

## 下载来源

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `PAM_ASR_MIRRORS` | 语音识别模型的下载地址模板，逗号分隔，含 {repo} 和 {file}；空 = 用内置的镜像顺序 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_MCP_PYPI_INDEX` | 从推荐清单连上的 uvx 类 MCP 服务下载 Python 包的备用索引：官方 pypi.org 连不上时才用；空 = 不换 | `https://mirrors.aliyun.com/pypi/simple/` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_MCP_NPM_REGISTRY` | 从推荐清单连上的 npx 类 MCP 服务下载 npm 包的备用源：官方 registry.npmjs.org 连不上时才用；空 = 不换 | `https://registry.npmmirror.com` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_MIRROR` | 安装依赖时用不用国内镜像：auto（探测）/ cn / off | `auto` | 安装脚本 install_core.sh | `<数据目录>/familiar.env`（安装脚本 install_core.sh） |
| `PAM_REPO_URL` | 开发联调：设了就 git clone / pull 这个仓库地址，不走安装包 | （空） | 安装脚本 install_core.sh | `<数据目录>/familiar.env`（安装脚本 install_core.sh） |

## 资源上限

命令、浏览器窗口、磁盘线等运行环境的上限与保留时长都登记在这里；改它们只改这个文件，没有别的入口、没有优先级。旧的入口（config.toml 的 [exec] / [browser]、各种 PAM_BROWSER_* 环境变量、policies 里的磁盘线）在打开「变量归并」开关后读一次、迁进这里，之后不再读。设计见 docs/design/runtime-environment.md §6。

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `PAM_BG_COMMANDS_MAX` | 同时在后台跑的命令条数上限（整个 Core 合计）；0 = 不限 | `8` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_UPLOAD_SESSIONS_MAX` | 同时在传的文件数上限（10 分钟内还在收字节的上传会话）；超过的新上传先回 429，等前面的传完 | `4` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_HOOK_COOLDOWN_MIN_S` | 事件触发（hooks）两次触发之间最短隔多久；新建或修改时填得更短会被拒，以前建的更短的也按这个算。事件触发跑一轮会发新事件，间隔太短会自己触发自己 | `30` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_GOAL_PROMPT_DEDUP_S` | 一句话建目标的去重窗口：同一句话、同一个父目标在这段时间内再来一次，直接回已建好的那个；0 = 不去重 | `60` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_WINDOWS_MAX` | 同时开着的浏览器窗口数上限（满了排队，不拒绝）；0 = 按主机内存和显示槽位推算 | `0` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_EXEC_MEMORY_MAX` | 每条命令的内存上限（systemd MemoryMax，如 2G）。留空 = 这一项不限 | `2G` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_EXEC_CPU_QUOTA` | 每条命令的 CPU 上限（100% = 一个核）。留空 = 这一项不限 | `100%` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_EXEC_TASKS_MAX` | 每条命令最多多少个进程 / 线程。留空 = 这一项不限 | `256` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_MEMORY_MAX` | 每个浏览器窗口的内存上限（含它起的全部进程）。留空 = 这一项不限 | `2G` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_CPU_QUOTA` | 每个浏览器窗口的 CPU 上限（200% = 两个核）。留空 = 这一项不限 | `200%` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_TASKS_MAX` | 每个浏览器窗口最多多少个进程 / 线程。留空 = 这一项不限 | `200` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_DISK_LOW` | 磁盘「偏紧」线：数据目录所在的盘剩余低于它，停备份、重写、新的大批读取，也不再开新的浏览器窗口、不起新命令 留空 = 按机器类型：服务器 20G，用户电脑 10G。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_DISK_CRITICAL` | 磁盘「很紧」线：再停所有读取和后台整理 留空 = 服务器 5G，用户电脑 3G。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_DISK_READONLY` | 磁盘「只读」线：Familiar 只读（聊天照常，不记新东西），已经开着的窗口和命令暂停；上传、写大文件前至少要留这么多 留空 = 服务器 2G，用户电脑 1G。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_LEASE_S` | 浏览器窗口空闲多久后关闭（任何操作都会续期） | `2h` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_CONTROL_S` | 你接管浏览器窗口后，多久没有任何操作就自动交还给 AI | `120` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_RESTORE_S` | 重启 Familiar 后，只把这段时间内用过的浏览器窗口列回来 | `48h` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_CLOSED_KEEP_S` | 关掉的浏览器窗口还能看最后一张截图的时长，之后自动移除 | `24h` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_JOB_WAIT_EXPIRE_S` | 任务停在「等你回话」「已暂停」「等你接管」这类状态多久后自动收成「已过期」；0 = 不过期 | `7d` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_PHONE_MODEL_BUDGET_S` | 手机做事时，每一步想怎么做最多等多久（含读页面、核对结果）；到点就按没读到处理，不会重复发起 要比手机端的 120 秒短，手机才不会先超时重发。 | `90` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_DISPLAY_BASE` | 浏览器窗口用的虚拟显示编号从几号起（一次最多占 64 个）。同一台机器上再跑一个测试用的 Familiar 时要和线上错开 | `90` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_VNC_BASE` | 浏览器窗口画面的 VNC 端口起点（一次最多占 64 个） | `5990` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_WS_BASE` | 浏览器窗口画面的网页端口起点（一次最多占 64 个） | `6990` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BROWSER_AUTOINSTALL` | 第一次用浏览器时要不要自动下载（卸载时一并删除）；0 = 不自动下载 | `1` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_HISTORY_TIMELINE_DEDUP` | 「跟上你在做的事」往已开工目标的时间线记新发现时，和最近多少条更新的标题比，完全相同的不再记；0 = 不比 | `30` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_STUDY_GOALS_PER_NIGHT` | 夜间学习一晚最多学几个目标（到期最久的先学，余下的留到下一晚）；0 = 不限 | `8` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BG_JSON_TIMEOUT_S` | 后台整理历史对话、目标分组这类只要模型回 JSON 的调用，一次请求最多等多久（只会比「总时限」更紧，不会更松）；不限制输出长度 | `10m` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_BG_JSON_TIMEOUT_SKIP` | 后台整理历史对话时，同一个项目连续超时几次就先跳过它（不再每圈重读同一批烧模型）；成功一次就重新数 | `3` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_PROACTIVE_WAIT_CARD_S` | 主动卡派出去的手机或浏览器任务停在「等你接手」后，多久没等到你就把卡收成「没等到你，已放下」（点主按钮可以重来） | `6h` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_PROACTIVE_STASH_MAX_AGE_S` | 暂停或关闭主动消息期间先存着的事件卡，恢复后超过这么久就不再补发（你答应过的提醒不受影响） | `12h` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_PROACTIVE_LOG_DAYS` | 主动消息的判断记录留多少天，更早的整行删（每件事最近一条、还在等复看的永远留）；0 = 不删 | `90` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_TASK_RUNS_DAYS` | 定时任务每次运行的记录留多少天，更早的整行删（每个任务最近一次永远留）；0 = 不删 | `180` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_MEMORY_RECALL_DAYS` | 记忆注入留痕（哪一轮把哪条记忆带进了 prompt）留多少天，更早的整行删；0 = 不删 | `30` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_TASK_RUNS_TEXT_DAYS` | 定时任务每次运行的结果正文留多少天，更早的清掉正文、只留一行「跑过」（每个任务最近一次永远留全）；0 = 不清 | `30` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_WORKFLOW_RUNS_DAYS` | 后台流程每次运行的记录留多少天，更早的整行删（每个流程最近一次永远留）；0 = 不删 | `180` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_WORKFLOW_STEPS_DAYS` | 后台流程每一步的记录留多少天，更早的整行删；0 = 不删 | `180` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_KEEP_WORKFLOW_STEPS_TEXT_DAYS` | 后台流程每一步的输出正文留多少天，更早的清掉正文、只留一行「做过这一步」；0 = 不清 | `30` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_PHONE_RUN_KEEP` | 手机任务的过程文件（最后一屏截图、逐步轨迹）最多留最近几次，更早的自动删；手机端本机那份固定按同样的默认值（5 次） 付款类任务（建任务时 intent=buy，或出过付款卡）做完就删截图，不受这一项影响。 | `5` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_PHONE_RUN_KEEP_S` | 手机任务的过程文件最多留多久，超过的自动删；手机端本机那份固定按同样的默认值（3 天） | `3d` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_CONTEXT_TIER` | 模型上下文窗口档位：256k / 1m。实际按「档位、引擎自报的窗口、撞过超长后学到的上限」三者取小 对所有模型来源生效；引擎只支持 256K 时选 1m 也按 256K 算。 | `256k` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |

## 发布

（空）

## 版本与企业版（部署方设定）

装的是哪一版、企业策略和治理面听哪个地址、这一份构建里有没有整组 Group：由部署方写进 familiar.env（或安装时的输入 / 构建时的同名环境变量），用户在设置里改不了。

| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |
|---|---|---|---|---|
| `FAMILIAR_EDITION` | 装的是哪一版：standard（标准版）/ enterprise（企业版）。写错直接按退出码 2 报错退出，不静默降级——企业版掉回标准版会让审计、只读巡检、全局策略整片消失 装配的第一件事就问它（pam/edition.py，唯一判定处）：standard 下连 pam.enterprise 都不 import，admin.* 一律 unknown_method、/v1/admin/* 一律 404。 | `standard` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `FAMILIAR_ENTERPRISE_POLICY` | 企业全局策略文件的路径（allow_cloud_review / force_disable_cloud_review / revoked_devices / max_bundle_bytes）。文件不存在 = 这台电脑没有企业策略，一切按本地配置走 文件存在时优先级高于用户 / 项目本地配置（属主 Admin/Root、标准用户 0444）；标准版也认它（读与判定在 pam/conf/enterprise_policy.py，不在 pam.enterprise）。 | `/etc/familiar/enterprise_policy.toml` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_ENTERPRISE_POLICY` | 旧名字，和 FAMILIAR_ENTERPRISE_POLICY 同义（两个都认，前者优先） WP-05 时代的老变量名，只为已经按老文档写过的机器留着；新装一律写 FAMILIAR_ENTERPRISE_POLICY。 | （空） | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `FAMILIAR_ADMIN_HOST` | 企业版管理面（pam admin / admin_daemon）的监听地址：只接受回环或 Tailnet 段内的地址，别的写进来起不来（退出码 78） 管理面用自己的端口，不碰 18810 / 18811 / 18840（标准用户实例与网关）。 | `127.0.0.1` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `FAMILIAR_ADMIN_PORT` | 企业版管理面的端口 | `18860` | Core（本机服务） | `<数据目录>/familiar.env`（Core（本机服务）） |
| `PAM_GROUP` | 构建变体：这一份构建里有没有整组 Group 功能（团队、项目、迭代、检视、上传与只读链接）。0 = 无 Group 版；1 = 有；不写 = 1 构建级，决定 Group 整组是否装配：0 时 Core 不登记 team.rpc / project.rpc / iteration.rpc / review.rpc / share_sync.rpc 五个域（这 45 个方法一律 unknown_method）、不发它们 owns.events 里的事件、模块清单里没有这五个 id，访客只读路由的 Group 分支不可达；端上同样的值走 web 的 VITE_GROUP / Android 的 -PpamGroup（BuildConfig.GROUP_ENABLED）/ Windows 的 build-info.json.group。写错（既不是 0 也不是 1）启动即报错，不静默降级成带 Group 的构建。见 docs/design/nogroup-variant.md | `1` | Core（本机服务）、Windows 应用、构建脚本与配置档（scripts/、profiles/） | 构建时的同名环境变量 `PAM_GROUP`（不读文件） |

## 附录：没有进表的变量

下面是全仓里出现过的其他环境变量，分清了为什么不进表（不是用户要改的地址或口令）。`test_config_table.py` 会扫描全仓的 `PAM_*` / `HA_*` / `FAMILIAR_*` 名字，任何一个既不在表里也不在这里就报错，所以新增变量必须先归类。

### 部署脚本的调用方输入

core/scripts/deploy_core.sh 重启 pam-core 后等 /v1/health 的上限秒数；只在发版部署时由调用方传，不是产品运行配置。

`PAM_HEALTH_WAIT_S`

### 部署脚本自己找 pam 可执行文件

ops/deploy/deploy.sh、ops/deploy/lib/profile.sh 要先知道用哪个 pam 二进制（默认取部署目录里的那个）；只是脚本内部的定位输入，不是产品运行配置。

`PAM_BIN`

### Core pytest 包装器与部署器共用的互斥锁

ops/run_core_pytest.sh 与 ops/deploy/deploy.sh 之间约定「同一台机器同时只跑一轮」的锁路径（默认 /tmp/heyi-core-pytest.lock，包装器拿不到锁就 exit 2、部署器被占时默认拒绝）；只在这两条脚本之间传，不是产品运行配置。

`PAM_PYTEST_LOCK`

### 开发期基准脚本的输入

core/scripts/bench_memory_search.py 手动跑 memory.search 基准时可以指一个已有快照目录、不再起临时 Core；只在开发期手动跑，不是产品运行配置。

`PAM_BENCH_SNAPSHOT`

### 真实模型冒烟脚本的调用方输入

scripts/smoke_live.sh、pipeline_quality_live.sh 由调用方自己给模型源和运行方式（不再默认指向开发机隧道）；只在手动跑冒烟时读，不是产品运行配置。

`PAM_SMOKE_BASE_URL`、`PAM_SMOKE_MODEL`、`PAM_SMOKE_TOKEN_FILE`、`PAM_SMOKE_CONCURRENCY`、`PAM_SMOKE_RUNNER`

### 定位配置文件本身（不能放进 familiar.env）

要先知道数据目录在哪，才找得到 familiar.env；构建脚本同理要先知道读哪个文件。

`PAM_HOME`、`FAMILIAR_ENV_FILE`、`FAMILIAR_OVERLAY_DIR`、`FAMILIAR_PROFILE`、`FAMILIAR_PROFILE_JSON`、`PAM_PROFILE`、`PAM_PROFILE_SEED`、`PAM_LOCAL_HOME`、`PAM_HOME_DIR`、`PAM_HOME_R`、`PAM_REMOTE_HOME`、`PAM_DATA_DIR`

### 传给浏览器子进程的环境变量前缀

browser/runtime.py 的 Chromium 子进程环境白名单按前缀放行 PAM_BROWSER_*：这里登记的是前缀本身，不是一个具体变量；具体的 PAM_BROWSER_* 变量各自在表里或在上面的附录里归类。

`PAM_BROWSER_*`

### 安装包下载前的引导地址

首次下载发生在包内配置可用之前，由发布入口或 CLI 提供临时下载地址；长期下载设置使用 PAM_DIST_URL。

`PAM_BOOTSTRAP_DIST_URL`

### 安装脚本 / 本机服务的一次性输入与运行参数

每次安装的命令行输入（端口、节点名、服务名、一次性 claim 等），装完不再读；不是地址或口令。

`PAM_PORT`、`FAMILIAR_PORT`、`FAMILIAR_DATA_DIR`、`FAMILIAR_PROTOCOL`、`FAMILIAR_UPDATER_DIR`、`PAM_NODE_ID`、`PAM_UNIT`、`PAM_CLAIM`、`PAM_REPO_DIR`、`PAM_SKIP_BROWSER`、`PAM_INSTALL_MIN_FREE_MB`、`PAM_SEARCH_SCRIPT`、`PAM_EXTRA_HOSTS`、`PAM_NO_TUNNEL`、`PAM_STANDALONE`、`PAM_START_ARGS`、`PAM_CORE_RUNTIME`、`PAM_CORE_LABEL`、`PAM_CORE`、`PAM_PID_FILE`、`PAM_CORE_LOG`、`PAM_SELF_RESTART`、`PAM_RENEW_WAIT_S`、`PAM_INSTALL_ENGINE_SCRIPT`、`PAM_SELF_HOST_INSTALLER`、`PAM_LOCAL_COMMAND`、`PAM_KEEPER_EXE`、`PAM_KEEPER_ARGS`、`PAM_KEEP_AWAKE_PID`、`PAM_KEEP_AWAKE_POLL_S`、`PAM_CAFFEINATE`、`PAM_DEPS_STATUS`、`PAM_DEPS_POLICY_OVERRIDE`、`PAM_DEPS_PREFER_MIRROR`、`PAM_BUNDLE_WHEELS`、`PAM_WHEEL_PLATFORM`、`PAM_UV`、`PAM_UV_BIN`、`PAM_PYTHON`、`PAM_REMOTE_PY`、`PAM_DEPLOY_PYTHON`、`FAMILIAR_HEALTH_WAIT_S`、`FAMILIAR_LOCAL_PORT`、`FAMILIAR_APP_DIR`、`FAMILIAR_LANG`、`FAMILIAR_SYS_TMP`、`FAMILIAR_SYS_APPS`、`FAMILIAR_T`、`FAMILIAR_IPHONE_VENV`、`FAMILIAR_HOOK_URL`、`FAMILIAR_HOOK_TOKEN`、`FAMILIAR_AGENT_TEXT`

### 关保护开关与不属于运行环境的开关

有的是一次性运维开关（关掉沙箱 / 限额等保护，关了会被 sandbox_off() 统一上报），有的不是运行环境（算力、语音模型分发），有的待退役（PAM_PRIVATE_NETS）。都不是要用户改的地址，也不进「资源上限」。

`PAM_RESOURCE_LIMITS`、`PAM_EXEC_BWRAP`、`PAM_BROWSER_MODE`、`PAM_BROWSER_BWRAP`、`PAM_BROWSER_SANDBOX`、`PAM_BROWSER_LAN_GUARD`、`PAM_BROWSER_STATUS`、`PAM_BROWSER_LIVE`、`PAM_QUEUE_SLOT`、`PAM_ASR_AUTOSTAGE`、`PAM_FREE_COMPUTE`、`PAM_PRIVATE_NETS`、`PAM_BROWSER_*`

### 已并入「资源上限」或策略文件的旧入口

打开 runtime.toml 的 vars.* 开关后，这些旧入口只在启动时读一次：迁进 familiar.env（或策略文件）、日志里警告，之后不再读。开关关着时照旧生效。

`PAM_MIN_DISK_GB`、`PAM_BROWSER_RESTORE_WINDOW_S`、`PAM_BROWSER_LEASE_TTL_S`、`PAM_BROWSER_CONTROL_TTL_S`、`PAM_BROWSER_MAX_STEPS`、`PAM_BROWSER_SPECIALIST_STEPS`、`PAM_BROWSER_FILE_CHOOSER_WAIT_S`、`PAM_BROWSER_TAKEOVER_WAIT_S`

### 测试与联调钩子

只在测试、联调、演示里设；用户不会也不该改。（FAMILIAR_TEST_*：测试 Familiar 助手 core/tests/support/temp_core.py 的状态目录、临时根、host_id 日志、额外的线上口）（含死代码检查与接口表对账的测试夹具：PAM_ALSO_UNREAD / PAM_GONE / PAM_NOBODY_READS / PAM_READ_ME 是 test_dead_ratchet 里造的假变量名；PAM_CONTRACT_WRITE / PAM_SRC 只给 ops/ci/contract_export.py 和 test_contract_sync 重新生成接口表用）（PAM_REPLAY_*：test_pay_read_replay.py 用本机模型回放付款页读数的开关，平时跳过）（PAM_TOKEN：test_hardening_paths_b29.py 里造的名字，验证浏览器环境变量白名单会滤掉 token 类变量，产品不读）（PAM_TEST_NO_WEB：评测沙箱不挂 web 静态站；FAMILIAR_GROUP_RUNTIME：eval/team 的 golden 真跑管线的开关——两个都只在测试进程里设）

`PAM_DICTATION_ASK`、`PAM_TOKEN`、`PAM_SWIFT_SRC`、`FAMILIAR_TEST_STATE`、`FAMILIAR_TIMEOUTS`、`FAMILIAR_TEST_TMP`、`FAMILIAR_TEST_HOST_LOG`、`FAMILIAR_TEST_ONLINE_PORTS`、`PAM_DISK_TIERS`、`PAM_TEST_LAT_SCALE`、`PAM_TEST_ASR_DIR`、`PAM_MIRROR_PROBE_PAUSE`、`PAM_DEV_PROVIDERS`、`PAM_DEV_EVENTS`、`PAM_DEV_TEST_FILTER`、`PAM_E2E_KEEP_DEVICES`、`PAM_E2E_DAHENG_BASE`、`PAM_LIVE`、`PAM_LIVE_BASE_URL`、`PAM_LIVE_MODEL`、`PAM_LIVE_MAX_REQUESTS`、`PAM_LIVE_MODE`、`PAM_LIVE_CAP`、`PAM_LIVE_OLD_PROMPT`、`PAM_LIVE_CONFIG`、`PAM_LIVE_EXPECT_FIX`、`PAM_LIVE_LABEL`、`PAM_LIVE_NEEDED_STEPS`、`PAM_LIVE_OUT`、`PAM_LIVE_RUNS`、`PAM_LIVE_SHOT`、`PAM_LIVE_STEP_S`、`PAM_SMOKE`、`PAM_MVP_PROFILE`、`PAM_DEMO_MODEL`、`PAM_DEMO_BASE_URL`、`PAM_DEMO_WEB_DIR`、`PAM_DEMO_CATALOG_FROM`、`PAM_DEMO_PASSPHRASE`、`PAM_DEMO_URL`、`PAM_DEMO_SSH`、`PAM_PROMPT`、`PAM_PASS`、`PAM_EVENT_SOURCE`、`PAM_HOTCFG_LOG`、`PAM_HOTCFG_WHO`、`PAM_AGENT_HOME`、`PAM_EGRESS_RELAY`、`PAM_REMOTION_RENDER`、`PAM_MODEL_TOKEN`、`PAM_WEB_URL`、`PAM_URL`、`PAM_WORKSPACE`、`PAM_TAILNET_IP`、`PAM_TOOLS_DIR`、`PAM_CONNECTOR_TOKEN`、`PAM_CONNECTOR_PROXY`、`PAM_CONNECTOR_DIRECT`、`PAM_CONNECTORS_CONFIG`、`PAM_CONNECTORS_DISCONNECTED`、`PAM_GROK_SEARCH_SCRIPT`、`PAM_EGRESS_SOCK`、`PAM_EGRESS_PORT`、`PAM_EGRESS_PY`、`PAM_BWRAP_DIR`、`PAM_TEST_`、`PAM_BOOTSTRAP_URLS`、`PYTEST_CURRENT_TEST`、`PAM_ALSO_UNREAD`、`PAM_GONE`、`PAM_NOBODY_READS`、`PAM_READ_ME`、`PAM_CONTRACT_WRITE`、`PAM_SRC`、`PAM_REPLAY_MODEL`、`PAM_REPLAY_MODEL_URL`、`PAM_REPLAY_OUT`、`PAM_REPLAY_SPEC`、`PAM_TEST_NO_WEB`、`PAM_TEST_PARTICIPANT_WEB`、`FAMILIAR_GROUP_RUNTIME`

### 桌面壳与 E2E 验收脚本的测试参数（仅验收脚本读，不是产品配置）

e2e/own_machine/shell_transport.py、windows/acceptance/{shell,keeper}.cjs、macos/scripts/smoke_shell_webview.{sh,swift} 在本地 / CI 验收时传测试目录、构建产物、截图目录、启动时间戳与协议名；产品运行时不读，也不进 familiar.env。

`FAMILIAR_E2E_CORE`、`FAMILIAR_E2E_JOIN`、`FAMILIAR_E2E_RELAY`、`FAMILIAR_E2E_SESSION`、`FAMILIAR_ELECTRON`、`FAMILIAR_PYTHON`、`FAMILIAR_SHOTS`、`FAMILIAR_VARIANT`、`FAMILIAR_WEB_DIST`、`PAM_WK_DIST`、`PAM_WK_EVIDENCE`、`PAM_WK_SCHEME`、`PAM_WK_START`

### macOS 安装器 / 续期脚本的测试钩子

macos/scripts/install_core.py 与 macos/scripts/renew_core.sh 在测试里把真 launchd 换掉：PAM_USER_HOME 把 HOME 指到临时目录（绝不读写真用户的 ~/Library/LaunchAgents），PAM_LAUNCHCTL / PAM_PLUTIL 换成桩命令（macos/scripts/test_core_renew.sh 造的假 launchctl / 真 plutil）。只在测试里设，产品运行时不读，也不进 familiar.env。

`PAM_USER_HOME`、`PAM_LAUNCHCTL`、`PAM_PLUTIL`

### config.toml 的环境变量覆盖（PAM__<段>__<键>）

测试 / CI / 容器临时改 config.toml 里一个值的机制，只针对 config.toml 里的运行参数；地址与口令不再放 config.toml，所以不适用。

`PAM__*`

### 构建与发版脚本参数

仅由构建和发版脚本读取，不写入 familiar.env。PAM_COMMIT 指定打包源码的提交号，PAM_DIST 指定待核验的分发目录。Android 发布签名使用密钥库路径、密钥别名和两项口令。macOS 公证使用钥匙串配置或 API 密钥文件及其标识，可设置等待时间或跳过公证。PAM_SEED_CHECK 控制 macOS 离线种子检查，PAM_SEED_BUDGET_S 指定桌面打包脚本的离线检查时限（秒）。

`PAM_BUILD`、`PAM_DISPLAY_VERSION`、`FAMILIAR_DISPLAY_VERSION`、`PAM_RELEASE_NOTES`、`PAM_RELEASE_TARGETS`、`PAM_RELEASE_LOCKED`、`PAM_RELEASE_STATE`、`PAM_RELEASE_SEQ`、`PAM_RELEASE_CORE_URL`、`PAM_RELEASE_T0`、`PAM_RELEASE_MAC_WAIT`、`PAM_RELEASE_ENV`、`PAM_RELEASE_LOG`、`PAM_RELEASE_ATTEMPTS`、`PAM_BUILD_FROM_HEAD`、`PAM_BUILD_LOCK`、`PAM_GOV_ALLOW_DIRTY`、`PAM_WIN_BUILD`、`PAM_WIN_REMOTE`、`PAM_ANDROID_REMOTE`、`PAM_APK_REMOTE`、`PAM_APK_BUILD`、`PAM_DIST`、`PAM_OTA_DIR`、`PAM_OTA_NOTES`、`PAM_OTA_MANIFEST`、`PAM_NOTES_OVERRIDE`、`PAM_SIGN_IDENTITY`、`PAM_NOTARY_PROFILE`、`PAM_NOTARY_KEY`、`PAM_NOTARY_KEY_ID`、`PAM_NOTARY_ISSUER`、`PAM_NOTARY_SKIP`、`PAM_NOTARY_TIMEOUT`、`PAM_SIG_FILE`、`PAM_RELEASE_STORE_FILE`、`PAM_RELEASE_STORE_PASSWORD`、`PAM_RELEASE_KEY_ALIAS`、`PAM_RELEASE_KEY_PASSWORD`、`PAM_KEYSTORE`、`PAM_KEYSTORE_PASSWORD`、`PAM_KEY_ALIAS`、`PAM_KEY_PASSWORD`、`PAM_MAC_PRECOMPILE`、`PAM_MAC_BIN_CACHE`、`PAM_PREBUILT`、`PAM_VERSION_FILE`、`PAM_FREEZE_FILE`、`PAM_VERIFIED_DIR`、`PAM_VERIFY_LOCKED`、`PAM_MERGE_LOCKED`、`PAM_MERGE_GATE`、`PAM_MERGE_HOST`、`PAM_MERGER_TMP`、`PAM_ROLLBACK_LOCKED`、`PAM_SKIP_PREPUSH`、`PAM_NO_GITHUB`、`PAM_PUBLIC_READY`、`PAM_SITE_SEED_GATE`、`PAM_SITE_SEED_FETCH`、`PAM_SEED_GATE_DIRS`、`PAM_SEED_CHECK`、`PAM_SEED_BUDGET_S`、`PAM_LOCALE`、`PAM_OUT_DIR`、`PAM_RECORD_DIR`、`PAM_DAHENG_STATE`、`PAM_DEPLOY_PULL`、`PAM_LOCAL_REPO`、`PAM_REMOTE_DIR`、`PAM_SSH_OPTIONS`、`PAM_SSH_PASSWORD`、`PAM_MONITOR_ENV`、`PAM_BUILD_LOCK_TRIES`、`PAM_BUILD_LOCK_SLEEP`、`PAM_STATE_DIR`、`FAMILIAR_NPM_PACKAGE`、`PAM_COMMIT`

### 运维主备组配置（ops/secrets/ha_group.env，官方机器自己的拓扑）

官方服务器集群的主机、端口、隧道、域名配置，只有官方运维用；自己部署的人不需要。其中 HA_RELAY_URL / HA_SHARE_RELAY_URL 只是部署输入（部署脚本据此挂域名、给各节点写 familiar.env），运行时地址的来源是上面的 PAM_RELAY_URL / PAM_SHARE_RELAY_URL。

`PAM_HA_GROUP`、`PAM_HA_TOKEN`、`PAM_HA_CONFIG`、`PAM_DEPLOY_GROUP`、`PAM_UV_INDEX`、`HA_*`、`PAM_HA_*`、`PAM_DEPLOY_*`、`PAM_UV_INDEX*`、`PAM_EGRESS_*`

### 第三方约定的变量

别的软件定义的变量名，只是被我们透传或读取。

`PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST`、`PLAYWRIGHT_DOWNLOAD_HOST`、`XDG_RUNTIME_DIR`、`SYSTEMROOT`、`TMPDIR`、`TZ`、`INVOCATION_ID`、`BACKUP_DIR`、`KEEP_DAYS`、`CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_ACCOUNT_ID`、`RELAY_SECRET`

### 已移除的旧变量名（不再是来源）

旧版里地址靠这些环境变量，现在不读了（只读 familiar.env）；留在这里是为了测试里能写「旧名不再生效」，也让搜到旧名的人知道去哪找。

`PAM_SHARE_RELAY`、`PAM_RELAY_SUGGEST`、`PAM_PHONE_TURN_BUDGET`、`PAM_PHONE_SESSION_BUDGET`

### 源码里的局部变量与标识符（不是环境变量）

长得像环境变量，实际是 shell 脚本的局部变量（FAMILIAR_ENV / FAMILIAR_VAL）或 iOS 工程里的常量名，不从环境读。（FAMILIAR_FRONT / FAMILIAR_SCANS 是 HandoffWatch.kt 的枚举与常量名）（FAMILIAR_DIR 是 core/src/pam/project/service.py 里 .familiar 目录名的常量，不是环境变量）（PAM_WRAPPED_COPY 是 core/src/pam/annual_report/templates/wrapped.html 里 `window.PAM_WRAPPED_COPY` 的浏览器全局文案对象名，由 render.py 把占位符 __PAM_WRAPPED_COPY__ 替换成本地化文案 JSON 注入；不是环境变量，也不进 familiar.env）

`FAMILIAR_ENV`、`FAMILIAR_VAL`、`FAMILIAR_CONTROL`、`FAMILIAR_CONTROL_APP_GROUP`、`FAMILIAR_SHARE_APP_GROUP`、`FAMILIAR_FRONT`、`FAMILIAR_SCANS`、`FAMILIAR_DIR`、`PAM_FILE`、`PAM_HOME_EXPECT`、`PAM_WRAPPED_COPY`、`PAM_WRAPPED_ASSETS`

### 灵感库站点部署脚本的开关（ops 脚本用，不是 Core 配置）

只在发版/部署灵感站点的脚本里读，Core 不读；PAM_INSPIRATION_SITE 控制 publish_public.sh 是否带上灵感目录，PAM_PY 指定脚本用的 Python。

`PAM_INSPIRATION_SITE`、`PAM_PY`

### 手机连接保活 / 授权保留脚本（ops/phone_*.sh|py）的运维参数

只在开发机 Mac 上由运维脚本读（设备序列号、端口、远端主机、状态目录、间隔、授权账本），不是产品配置，也不是地址或口令，不进用户可见的配置表。 PAM_PHONE_PAY_LATCH=0/1 一次性关掉付款闩（pay_latch.py 的评测开关，平时读 policies/runs.toml [phone] pay_latch）。

`PAM_PHONE_SERIAL`、`PAM_PHONE_PORTS`、`PAM_PHONE_PKG`、`PAM_PHONE_REMOTE`、`PAM_KA_DIR`、`PAM_KA_HELPER`、`PAM_KA_HELPER_GAP`、`PAM_KA_INTERVAL`、`PAM_GRANT_LEDGER`、`PAM_PHONE_PAY_LATCH`

### 站点脚本里的全局对象名

site/public/_site/identity.js 生成的 `window.FAMILIAR_IDENTITY`：站点脚本读深链 scheme 用的浏览器全局；site/public/_site/codes.generated.js（ops/ci/gen_codes.py 生成）的 `window.FAMILIAR_CODES` 是口令页 /s 认口令用的浏览器全局：本档前缀和历史前缀都在里面，所以 s.html 不写第二处前缀（test_codes_vectors.py 守着）。两个都不是环境变量，也不进 familiar.env。

`FAMILIAR_IDENTITY`、`FAMILIAR_CODES`

### Windows 打包的显式逃生门

windows/src/variant.ts：没读到 resources/build-info.json 时，只有显式设 FAMILIAR_VARIANT_STRICT=0 才允许按 open 档兜底并 warn；开发/测试用，不进产品运行配置。 同为显式逃生门：FAMILIAR_FIREWALL_DROP_BLOCK=1 时只删指向我们自己 python 的入站 Block 规则（默认关，不碰用户规则）。

`FAMILIAR_VARIANT_STRICT`、`FAMILIAR_FIREWALL_DROP_BLOCK`

### 评测冻结时钟与沙箱开关（仅沙箱，不是产品配置）

**仅沙箱**：这一组只在评测核 / 测试进程里由 run_quick 注入，产品进程（桌面应用、`pam serve`）两个变量都没有，普通用户不需要设、也不该设。PAM_TEST_MODE=1 是评测沙箱的执行闸：入口 entry/runtime_rpc.py 的 test.reset_case / test.world_seed / test.set_clock 只在它（或 PAM_EVAL_SANDBOX）为 1 时才注册进方法表，且 handler 里的 forbidden 只认它；配合 PAM_TEST_NOW=<ISO> 冻结「现在」，让写死日期的用例可复现。PAM_EVAL_SANDBOX=1 是**注册闸**（与执行闸分开）：评测侧只想拿到那三条路由、不想把整个核切进测试模式（PAM_TEST_MODE 还会连带冻结时钟、改能力表、摘掉 web 与出网工具）时用；只开它不开 PAM_TEST_MODE，调用回 forbidden。PAM_TEST_PHONE_SYNC=1（值域 1 / 0，默认 0）让 phone.use 派出去之后照样等结果——评测核要求 phone.use 同步返回屏幕 / 反馈，仅测试模式生效（缺 PAM_TEST_MODE=1 时不起作用）。另有 PAM_TEST_NOTIFY_SNAPSHOT_DIR：test_notification_route.py 的取证用例把渲染出的指令 / 工具清单写进这个目录，只在手动取证时设，不设就 skip。

`PAM_EVAL_SANDBOX`、`PAM_TEST_MODE`、`PAM_TEST_NOW`、`PAM_TEST_PHONE_SYNC`、`PAM_TEST_NOTIFY_SNAPSHOT_DIR`

### 运行期密钥的环境变量前缀家族

密钥只经 oscompat.secret_env_scope 在租约作用域内以 PAM_SECRET_<随机串> 的形式传给子进程 / 作用域内的 task，进程退出即消失；名字是运行期生成的，不是用户配置，也不该写进 familiar.env（写进去就落盘了）。登记的是前缀本身：具体变量名每次都不一样，测试里也用这个前缀检查「用户话术 / 崩溃栈里不出现技术名」。

`PAM_SECRET*`

### 评测沙箱与用例的运行期覆盖（不是用户配置）

只有评测核 / 联调用例按需注入，产品默认值在策略文件里，用户不该改：PAM_TEST_NO_WEB 的定义见 test_hooks；它与 PAM_TEST_MODE=1 同时打开时摘掉 web UI 与出网类工具（entry/test_sandbox.py）；PAM_CAPABILITY_PROFILE 是显式通道 profile 的 JSON（runtime/capabilities.py，只在沙箱里请求通道，越不过运行时夹紧）；PAM_PHONE_VISION_DEDUPE=0 一次性关掉截图模式的同屏去重三条（W1 / W2 / W3，默认读 policies/runs.toml [phone.vision]），改动前后对照才设。PAM_PHONE_SEGMENT_STEPS / PAM_PHONE_SEGMENT_INHERIT 覆盖手机分段步数（单段上限默认 6；续跑继承已走步数默认开，0 = 每段重新按调用方预算开账），平时读 policies/runs.toml [phone] segment_steps / segment_inherit，做「一键回到 9M 口径（一段 3 步、不继承）」的对照 / 回退时才设（PAM_PHONE_SEGMENT_STEPS=3 + PAM_PHONE_SEGMENT_INHERIT=0）。PAM_PHONE_ENDED_TTL_HOURS 覆盖「已收尾（infeasible）的同一件同屏同签名就不再重派」这条记录在 store.db 里留多久（默认 24 小时，0 = 一律当过期、等于不落盘），平时读 policies/runs.toml [phone] ended_ttl_hours；只在验证「TTL 到期之后放行」这条口径时才设。只有测试核同时设置 PAM_TEST_MODE=1 和 PAM_EVIDENCE_TARGETS=1 才接受本轮诊断参考值。常规评测与生产环境均关闭，policies/reply.toml 的 [land] targets=0 可额外禁用诊断补写。

`PAM_CAPABILITY_PROFILE`、`PAM_PHONE_VISION_DEDUPE`、`PAM_PHONE_SEGMENT_STEPS`、`PAM_PHONE_SEGMENT_INHERIT`、`PAM_PHONE_ENDED_TTL_HOURS`、`PAM_EVIDENCE_TARGETS`

### 显式诊断协助闸（仅测试核，不是用户配置）

phone/phone_use.py 的 diagnostic_mode() 与 turn/fact_targets.py 的 enabled() 都要求显式设置 PAM_DIAGNOSTIC_ASSIST=1：前者还须同时 PAM_TEST_MODE=1 才认评测注入的 target_screens，后者还须同时 PAM_TEST_MODE=1 与 PAM_EVIDENCE_TARGETS=1 才消费 fact_targets 参考值。生产、真机与标准评测沙箱都不设，普通用户不需要也不该设，所以不放进地址/口令表。

`PAM_DIAGNOSTIC_ASSIST`

### RC6 验证脚本与 Web 测试脚本的隔离变量（只在测试子进程里设）

scripts/check_annual_followup.sh 与 scripts/run_rc6_rendering.sh 在临时 run dir 里搭隔离环境（HOME / TMPDIR / XDG_* / PAM_HOME）时把 PAM_RC6_RUN_ROOT 一起导给子进程，标明本轮运行目录；web/test/run_all.sh 为每个 Web 测试用例分配空闲端口后，把 PAM_TEST_PORT 连同 PORT / WEB_TEST_PORT 传进 node 测试子进程。两者都只在测试脚本里生成，产品运行时不读，也不该写进 familiar.env。

`PAM_RC6_RUN_ROOT`、`PAM_TEST_PORT`

### 部署器与测试包装器共用的 pytest 互斥锁

ops/deploy/deploy.sh 与 ops/run_core_pytest.sh 共用 /tmp/heyi-core-pytest.lock，避免「部署换 checkout」与「正在跑的一轮全量」互相打断（后者会产出几千个 ERROR 且没有 summary）。这两个变量只调等待/持有上限，由运维在命令行临时给，不改产品行为，也不是产品运行配置。

`PAM_LOCK_WAIT_S`、`PAM_LOCK_HOLD_MAX_S`

### 中继引导页 / 变体构建的深链协议名

ops/deploy_relay.sh 与 relay/e2e_pairing.sh 只在部署治理版等变体时把它作为 wrangler --var JOIN_SCHEME 传入；默认空 = 用各端内置的 familiar，不是产品运行配置。

`PAM_URL_SCHEME`

### 评测 / 压测的调用方输入（eval/team）

eval/team/test_soak_tools.py 只在手动跑工具压测时由调用方给开关与时长；评测脚本读取，不是产品运行配置，也不进 familiar.env。

`FAMILIAR_BENCH_SOAK`、`FAMILIAR_BENCH_SOAK_SECONDS`

### 发版 / 构建 / 巡检脚本的机器拓扑（ops/ 的主机 profile）

ops/release/tools/release_env.sh 与 ops/inspiration_site.sh、ops/monitor/health-check.sh 读这几条决定用哪台构建机（ssh 别名）、国内核对机是哪几台、只取 profile 而不覆盖本进程 PATH / ERR trap、用哪份主机 profile。只给发版和运维的人用，产品运行时不读。

`PAM_BUILD_HOST`、`PAM_CN_HOSTS`、`PAM_ENV_PROFILE_ONLY`、`PAM_BUILD_PROFILE`

### 安装脚本的一次性输入（装完不落盘）

install_core.sh 只在这一次安装里读、装完不写进 familiar.env：PAM_SHARE_CODE 是装远程主机时带下来的算力链接码，只编进装完打印的那条终端加入链接（载荷可选键 s，见 proto/CONTRACT.md「扫码加入」与 `pam pair --share-code`），不是运行配置，也不该被备份 / 导出带走。

`PAM_SHARE_CODE`

### 发版与分发脚本的构建期变量（不进 familiar.env，运维/CI 用）

ops/publish_dist.py、ops/publish_public.sh、ops/mirror_probe.py、windows/scripts/build_linux.mjs 与它们的单测用：发版机上一层层传进来的临时输入（.deb 维护者邮箱、分发表单路径、GitHub 仓名、魔搭端点、R2 公共域名、是否顺带发 GitHub、测试夹具里的假 key）。产品运行时不读，用户不该改，所以不进熟悉的地址/口令表。

`PAM_DEB_MAINTAINER`、`PAM_DIST_MANIFEST`、`PAM_GH_REPO`、`PAM_MS_ENDPOINT`、`PAM_MS_REPO`、`PAM_PUBLISH_GITHUB`、`PAM_R2_BASE`、`PAM_X_KEY`

### build 防撞号校验的记录来源与 git tag 开关（只给单测 / CI 隔离用）

ops/ci/check_manifest_version.py 的 --check-unique 要在一个干净假仓库里把「已发布记录」整份换掉、把 git tag 关掉，才构造得出「无冲突」与「真撞号」两种确定场景；只在单测与 CI 隔离时设，产品运行时不读，也不是用户能改的配置。

`PAM_MANIFEST_GIT`、`PAM_MANIFEST_RECORDS`

### 真实模型冒烟脚本的拒绝名单（不进源码，由调用方给）

core/scripts/live_config.py 拒绝某些地址，是为了防止冒烟脚本连到开发机的内网/隧道入口。这些地址属于本机拓扑，不能写进仓库（下个版本会公开），所以改成由调用方用环境变量给。只在手工跑冒烟时用，不是产品运行配置。

`PAM_SMOKE_FORBIDDEN_HOSTS`、`PAM_SMOKE_FORBIDDEN_PORTS`

### launchd 拉起的标志（macOS 安装器与启动脚本之间）

macos/scripts/install_core.py 写 plist 时给 EnvironmentVariables 放 PAM_UNDER_LAUNCHD=1，run-core.sh 据此把「配置错误」按 exit 0 处理（plist 是 KeepAlive={SuccessfulExit:false}，非零退出会让 launchd 每 ThrottleInterval 重拉一次）。只在 launchd 这一层传，不是产品运行配置。

`PAM_UNDER_LAUNCHD`
