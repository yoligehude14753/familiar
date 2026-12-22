# magpie 融合方案（Familiar / remote-ai / model-gateway）

状态：方案留档，未实施。日期：2026-11-30。

## 0. 结论

| 目标 | 做不做 | 接法 | 工作量 | 优先级 |
|---|---|---|---|---|
| remote-ai | 做 | 宿主机上的 magpie 当 sidecar，profile 指向 `127.0.0.1:3425` | 1～2 天 | 1 |
| 本仓（Familiar147） | 做 | 加一个 `magpie` 模型来源预设，仅本机 Core 可见 | 1 天 | 2 |
| model-gateway | 先验证再定 | New API 旁挂 magpie，只接 Anthropic / Gemini 入口，且只用 API key | 2～3 天 | 3 |

三处都按 sidecar 接：单独运行 `magpie serve`，通过 HTTP 调用。不 fork magpie 代码，也不把它打包进自家安装包。理由见 §1.3。

不做的事：
- 不把个人订阅（Claude Max、ChatGPT Pro、Copilot）放进多用户服务（§5.1）。
- 不把 magpie 的协议转换代码抽出来改写成 Python 或 JS（§1.3）。

## 1. magpie 是什么（依据：yetone/magpie @ `008b7200`，2026-11-30）

源码路径相对 magpie 仓库根目录。

### 1.1 能力

- Go 1.26.8（`go.mod:3`），MIT 协议。
- 本地网关默认监听 `127.0.0.1:3425`（`internal/gateway/gateway.go:50`），`MAGPIE_ADDR` 可以覆盖（`gateway.go:376-378`）。
- 入口协议：
  - OpenAI：`/v1/chat/completions`、`/v1/responses`（含 WebSocket 与 compact）
  - Anthropic：`/v1/messages`、`/v1/messages/count_tokens`
  - Gemini：`/v1beta/models/{model}:generateContent` 与 `:streamGenerateContent`
  - Ollama：`/api/chat`、`/api/generate`、`/api/tags`
  - 路由表见 `gateway.go:1172-1258`，完整列表见 `key_surface.go:28-71`。
- 协议转换采用中间表示（IR）：`internal/gateway/ir.go` 定义 `Part / Message / Tool / Request / Event`。
  - 每种协议有一组解析器、构建器和流式编解码器，分别在 `chat.go`、`responses.go`、`anthropic.go`、`gemini.go`。
  - 向上游一律发流式请求，回给客户端的形式跟客户端请求一致（`gateway.go:10606-10625`）。
- 结构化输出：Chat 的 `response_format` 与 Anthropic 的 `output_config.format`（json_schema）可以互转（`chat.go:79,768`，`anthropic.go:189,1208`）。
- 思考签名：Anthropic 的 thinking signature 和 Gemini 的 thoughtSignature 只回放给生成它的那家 API（`ir.go:85-123`）。
- 失败切换（`internal/gateway/fallback.go`）：
  - 每个 key 或账号是一个候选。
  - 只有还没向客户端发出任何内容时才切换（`fallback.go:1-14`）。
  - 失败的候选休息 1 分钟（`:42`），路由组串行尝试的总预算 540 秒（`:47`）。
  - 会重试的状态码：401、402、403、404、408、429、451 和所有 5xx；上下文超长不重试（`fallback.go:2213+`）。
  - 额度用完的 key 按 30 分钟到 1 周的阶梯休息，写进 `rests.json`（`rest_store.go:15-34`）。
- 路由组：模型 id 写成 `group/<id>`，默认策略是 smart，按额度档位、续期时间和剩余量排序（`internal/routes/strategies.go:159`）。另有 order、rotate、cheap、fast 等策略。
- 模型 id 的解析顺序（`internal/provider/models.go:4316-4378`）：精确 id → `provider/model` → 不带前缀的模型名（取第一个提供它的 provider）。
- 无界面运行：`magpie serve`（`internal/cli/main.go:733`）。Docker 镜像用 `-tags nogui` 编译，`/config` 是卷，暴露 3425 端口，带 `magpie healthcheck`（`Dockerfile:13,66-87`）。
- 配置目录：`$XDG_CONFIG_HOME/magpie` 或 `~/.config/magpie`（`internal/appdir/appdir.go:262-271`）。主要文件有 `providers.json`（0600）、`settings.json`、`caller-keys.json`、`usage.jsonl`、`rests.json`。
- CLI 可以脚本化：`magpie provider add`、`magpie group add`、`magpie accounts --json`、`magpie status --json`（`internal/cli/main.go:94-114`）。

### 1.2 鉴权

- 本机来源的请求，任意 token 都放行（`lan.go:556-558`）。
- `magpie-<agent>` 形式的 token 只用来标注是哪个客户端发的请求，不起鉴权作用（`gateway.go:56-70`）。
- 从别的机器来的请求必须带网关 key，并且要先开启 LAN 共享（`lan.go:591-605`）。可以叠加 IP 白名单（`MAGPIE_ALLOW_IPS`）和 mTLS。
- 前面有反向代理时，要设 `MAGPIE_TRUST_PROXY=1`（`lan.go:993-1003`）。
- 网关 key 可以限定能用哪些模型、账号，以及并发数（`internal/access/`），存在 `caller-keys.json`。

### 1.3 为什么只能当 sidecar 用

- 网关代码在 `internal/` 下，Go 不允许外部模块 import。
- 仅 `gateway.go` 一个文件就依赖 15 个内部包（`gateway.go:30-46`），并且绑着全局 settings 和 provider 目录。
- `netproxy.Install()` 会改写整个进程的 `http.DefaultTransport`（`netproxy.go:30-40`）。
- IR 与 Claude 适配、MCP、额度代码混在同一个包里，没有可以单独拿出来的转换库。
- 结论：抽代码等于长期维护一个 fork，收益抵不过成本。

### 1.4 可供外部调用的接口

| 接口 | 用途 |
|---|---|
| `GET /api/hello` | 返回 `{name, version}`，用于探测 magpie 是否在运行 |
| `GET /v1/models` | 模型列表，含 `provider/model` 与 `group/*` |
| `GET /v1/magpie/quotas` | 各套餐的剩余额度 |
| `GET /v1/magpie/accounts` | 账号列表 |
| `GET /v1/magpie/usage`、`/usage/requests` | 用量统计 |
| `GET /v1/magpie/route`、`/trace` | 本次请求的路由诊断 |

`/v1/magpie/admin/*` 需要带管理权限的 key，handler 由 GUI 注入。用 `serve` 无界面启动时，这组接口很可能返回 503（未验证）。

## 2. 方案 A：remote-ai 接 magpie

基线是 `~/Documents/remote-ai-wt-0.1.31` 的 `release/0.1.31` 分支。主仓是公司 GitLab `remote-ai/remote-ai.git`。

### 2.1 现状

- remote-ai 是 Node 22 写的远程启动器，在宿主机上拉起 Claude Code、Codex、OpenCode、DeepSeek Harness、Kimi Code，可以从手机或浏览器经 Tailscale 操作。
- 每个 profile 可以带自己的 env（`src/profiles.js:19-35` 的 `RUNNERS` 和 `legacyClaudeEnv`），profile 存在 `<dataDir>/profiles.json`。
- 它已经会从 `ANTHROPIC_BASE_URL` 拉 `/v1/models`，再合并进 Claude 的模型选择器（`src/claudeGatewayModels.js:27-40`，合并逻辑在 `profiles.js:310-311`）。
- 它会把 `ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` 的主机名加进 `NO_PROXY`（`src/childEnv.js:111-122`），所以 127.0.0.1 不会被系统代理劫持。
- 它已经有一个 Codex 专用的改模型名代理（`src/profileProxyServer.js`），这一层与 magpie 的功能有重叠。

### 2.2 目标

- 用户在宿主机装好 magpie 之后，remote-ai 的新会话菜单里出现「Claude Code · magpie」和「Codex · magpie」。
- 两个 profile 都能选到 magpie 里的任意模型，包括 `group/*`。
- 设置页能看到 magpie 的状态和各套餐剩余额度。

### 2.3 改动清单

1. 新增 `src/magpie.js`：
   - `probeMagpie()`：请求 `GET http://127.0.0.1:3425/api/hello`，超时 2 秒，结果缓存 10 秒，返回 `{installed, version}`。失败时返回 `installed:false`，不抛异常。
   - `magpieQuotas()`：请求 `GET /v1/magpie/quotas`，超时 4 秒，只传给设置页用。
   - 地址读取 `REMOTE_AI_MAGPIE_URL` 环境变量，没设时用默认值。
2. `src/profiles.js`：在 `defaultProfiles()` 返回之前，如果 `probeMagpie().installed` 为真，追加两条 profile：

```json
{ "id": "claude-magpie", "label": "Claude Code · magpie", "runner": "claude", "modes": ["terminal", "chat"],
  "env": { "ANTHROPIC_BASE_URL": "http://127.0.0.1:3425", "ANTHROPIC_AUTH_TOKEN": "magpie-claude",
           "CLAUDE_CODE_USE_GATEWAY": "1" } }
{ "id": "codex-magpie", "label": "Codex · magpie", "runner": "codex", "modes": ["terminal", "chat"],
  "env": { "OPENAI_BASE_URL": "http://127.0.0.1:3425/v1", "OPENAI_API_KEY": "magpie-codex" } }
```

   - `profiles.json` 里已经有同 id 的 profile 时，以用户的为准，不覆盖。
   - Claude 的模型列表不用另外写代码，由 `claudeGatewayModels.js` 从 magpie 拉取。
   - `CLAUDE_CODE_USE_GATEWAY` 的含义见 `claudeGatewayModels.js:3-7` 的注释。实现时要确认它在当前 Claude Code 版本里仍然有效。
3. Codex 的 base URL：
   - Codex CLI 主要读 `~/.codex/config.toml` 里的 `model_provider`，只设 `OPENAI_BASE_URL` 不一定生效。
   - 先实测。不生效的话，就在启动 Codex 时追加参数：`-c model_provider=magpie -c model_providers.magpie.base_url=http://127.0.0.1:3425/v1 -c model_providers.magpie.wire_api=responses`。参数拼接放在现有的 `codexWorkModeOverrides` 链路里（`src/workModes.js`）。
   - 不要写用户全局的 `config.toml`。magpie 自己也会改这个文件，两边都写会冲突。
4. `src/profileProxyServer.js`：profile 是 `codex-magpie` 时不再套改名代理，改名交给 magpie。
5. 设置页（`public/` 下的设置组件）：
   - 新增「模型网关」卡片，显示状态、版本，以及各套餐剩余额度和重置时间（取自 quotas 接口）。
   - 未安装时显示安装命令 `curl -fsSL https://usemagpie.ai/install.sh | sh` 和官网链接。
   - Windows 分支显示 Windows 的安装方式（见 usemagpie.ai）。
6. 冲突提示：
   - 如果检测到 CC Switch 也在管 `~/.claude/settings.json`，设置页提示用户只保留一个工具管理配置。
   - remote-ai 的 magpie profile 只通过 env 生效，不改配置文件，所以不会跟 magpie 抢写。
7. 文档：在 `docs/` 新增 `magpie.md`，写清楚安装、两个 profile 的用途和常见问题；`CHANGELOG.md` 记一条。

### 2.4 验收

| 用例 | 预期 |
|---|---|
| 未装 magpie 启动 | 不出现 magpie profile，日志无报错 |
| 装好后新建会话 | 出现两条 magpie profile；Claude 模型菜单能看到 `deepseek/*`、`group/*` |
| Claude Code 选 `deepseek/deepseek-v4-pro` | 流式输出正常，能调工具，思考过程能显示 |
| Codex 选 `moonshot/kimi-k2.5` | Responses 协议能正常完成一轮对话和一次工具调用 |
| 路由组里的第一个账号额度打满 | 会话不中断，magpie 的 `/v1/magpie/route` 显示已切到下一个账号 |
| 手机经 Tailscale 发起会话 | 宿主机抓包确认请求只发往 127.0.0.1:3425，magpie 不需要开 LAN 共享 |
| 跑 `npm test` | 全部通过，并新增 `test/magpie.test.js` 覆盖探测失败、缓存、profile 不覆盖用户配置 |

### 2.5 风险

- 用户如果在 magpie 里把 Claude 订阅分给 Codex 用，会触碰服务条款，magpie 自己也这么提醒（`internal/agent/agent.go:97-98`）。设置页要写一句提示，不替用户做选择。
- magpie 进程没在跑时，magpie profile 会直接报连接失败。启动会话前再探测一次，失败就提示「magpie 未运行」，不要显示成模型错误。

## 3. 方案 B：Familiar 接 magpie

基线是本仓 Familiar147（`f48eba8`）。旧仓 `personal-ai-muse` 只读存档，不在旧仓改。

### 3.1 现状

- Core 调模型只走 OpenAI Chat：`url = f"{base}/chat/completions"`（`core/src/pam/model/llm.py:1500`），用 httpx 直接发请求，固定开流式，鉴权头是 `Authorization: Bearer`。
- 兜底链：`candidates()` 在 `llm.py:680`，`chat()` 在 `llm.py:893`。首字超时只在还有备用路时生效（`llm.py:1040`）。
- 用户模型来源：`core/src/pam/model/model_sources.py`。预设从 `core/src/pam/model/providers.json` 读（`model_config.py:233` 的 `preset_catalogue()`），现有 openai、deepseek、openrouter、custom 等（`providers.json:2-14`）。每个来源的别名是 `src:<id>`，key 加密保存。
- 平台 provider：`core/src/pam/conf/config.py:51` 的 `model-relay`（18790），`Provider` 类在 `config.py:347`。
- 出口代理：`guard/egress.py:45-47` 的 `is_direct_host()` 对本机地址返回 True，所以 127.0.0.1 不会被套代理。
- 部署位置：生产 Core 跑在 heyi。macOS App 也能在本机单独跑 Core（这一条依据旧仓 `macos/scripts/run_core.sh`，新仓实施时要再确认）。

### 3.2 目标

- Core 跑在用户自己的 Mac 上、且本机装了 magpie 时，「设置 › 模型 › 添加来源」里出现「magpie（本机）」。
- 选它之后，Familiar 能用 magpie 里的任意模型，包括 Anthropic、Gemini、订阅账号和 `group/*`。
- 额度用完由 magpie 切账号，magpie 整体不可用时再由 Familiar 切到下一个来源。

### 3.3 改动清单

1. `core/src/pam/model/providers.json`：在 `custom` 之前加一条：

```json
{"id": "magpie", "name": "magpie（本机）", "name_en": "magpie (local)", "base_url": "http://127.0.0.1:3425/v1",
 "model": "", "key_url": "https://usemagpie.ai/zh/", "capability": "chat", "region": "", "local_only": true}
```

2. 预设过滤：在 `models.list` 返回预设之前（`model_sources.py` 的 RPC 方法里），带 `local_only` 的预设要先探测一次 `GET http://127.0.0.1:3425/api/hello`。
   - 超时 1 秒，结果缓存 30 秒。
   - 探测失败就不返回这条预设。
   - 这样跑在 heyi 上的 Core 永远看不到它，客户端也不用改。
3. key 的默认值：
   - 这条预设的 key 允许留空，留空时按 `magpie-familiar` 保存。magpie 在本机接受任意 token，这个值只用来在 magpie 的观测页把 Familiar 的请求单独标出来。
   - 要确认 `models.set` 现有的「key 必填」校验在哪里，给 magpie 开例外。
4. 模型名：
   - 默认模型留空，前端引导用户从 magpie 的 `/v1/models` 里选。可以复用 `models.test` 的探测链路，也可以单独加一个 `models.remote_list`。
   - 推荐用户选 `group/<名字>`，账号切换由 magpie 负责。
5. `models.test` 的校验口径：现有测试会真实请求一次回复、一次 tool_calls 和一次 json_schema。经 magpie 转到非 OpenAI 上游时：
   - json_schema 有转换路径（§1.1），预期能通过。
   - 如果某家上游不支持，测试会失败，界面要给出「该模型不支持结构化输出」，而不是笼统的「测试失败」。
   - `chat_json` 原有的「解析失败重试一次」逻辑不动。
6. 错误分类（新仓里 `model_errors` 对应的模块，实施时定位）：
   - magpie 的「全部候选都在休息」或「路由组预算耗尽」归为 `quota`，这样 Familiar 会冷却这条来源并切到下一条。
   - 连接 127.0.0.1:3425 被拒归为 `connect`，提示文案改成「本机 magpie 未运行」。
7. 来源顺序：magpie 排第一，`platform` 排在它后面兜底。两层切换的顺序是：magpie 内部先换账号，全部失败后返回错误，Familiar 再换来源。
8. 脱敏只保留 Familiar 的 Redactor，magpie 的脱敏保持默认关闭，避免同一个值被替换两次。在 magpie 文档页写明这一点。
9. 文档与契约：
   - `proto/CONTRACT.md` 的 `models.list` 小节补充 `local_only` 字段说明。
   - `docs/design/model-config.md` 加一节说明 magpie 来源。
   - `CHANGELOG.md` 的 `[Unreleased]` 记一条。
10. 测试：
    - `core/tests/test_model_sources.py` 新增用例：探测成功时出现预设、失败时不出现；留空 key 按 `magpie-familiar` 保存；预设能正常序列化和加密。
    - 用本地 fake server 模拟 magpie 的 `/api/hello` 和 `/v1/chat/completions`，参照 `e2e/proactive/fake_model.py` 的写法。
    - 按本仓约定，测试在 daheng 上跑。

### 3.4 验收

| 用例 | 预期 |
|---|---|
| heyi 上的 Core | 预设列表里没有 magpie |
| 本机 Core、未装 magpie | 预设列表里没有 magpie |
| 本机 Core、装了 magpie | 出现 magpie 预设；key 留空能保存；`models.test` 三项结果与上游实际能力一致 |
| 聊天角色选 `group/*` | 流式输出正常，工具调用正常，`reasoning_content` 兜底逻辑照常 |
| 停掉 magpie | 这条来源冷却，自动切到 `platform`，界面提示「本机 magpie 未运行」 |
| 日志、记忆、导出 | 不出现 magpie key 和上游 key（Redactor 照常登记 token_file） |

### 3.5 不做

- 不在 `llm.py` 里新增 Anthropic 或 Responses 协议的调用路径。magpie 已经负责转换，Core 继续只讲 OpenAI Chat。
- 不把 magpie 二进制打进 macOS App。打进去意味着要跟进它的签名、公证、自动更新和版本兼容。等 A、B 跑稳、确实有用户要求「一键装好」时再评估，届时可以参照 App 现有的打包 `bin/uv` 的方式。

## 4. 方案 C：model-gateway 接 magpie（有条件）

基线是 `~/Desktop/all/model-gateway`（`f31c57a`）。

### 4.1 现状

- 链路是 Nginx Edge → Metering（13004）→ New API v0.13.2（13000），外加注册 broker（13002）。对外地址是 `agent.yoliyoli.uk/v1`（`compose.yaml:4-80`）。
- 鉴权、用户 key 和计费都由 New API 负责。broker 直接调 New API 的用户和 token 接口。
- Nginx 只给 `/v1/chat/completions`、`/v1/completions`、`/v1/responses`、音频、视频单独配了 location（`configs/nginx.conf.template:58-174`），其余路径都走 `location /`（`:193`）。所以 `/v1/messages` 和 Gemini 路径现在不经过 Metering，没有计量。
- Metering 写死了四个模型（`metering/modality_meter.py:51-60`）。台账写的是四模型，但 2026-08-04 的事件记录显示公网目录只剩三个，两者对不上。
- 仓库里没有 CI，也没有自己的协议转换或失败切换代码。

### 4.2 第 0 步：先验证 New API 能不能处理 Anthropic 格式（几分钟，决定 C 做不做）

```bash
curl -sS http://127.0.0.1:13000/v1/messages \
  -H "x-api-key: $TEST_KEY" -H "anthropic-version: 2023-06-01" -H "content-type: application/json" \
  -d '{"model":"qwen3.5-35b-a3b","max_tokens":64,"stream":true,"messages":[{"role":"user","content":"ping"}]}'
```

- 能正常返回 Anthropic 格式的 SSE：不需要 magpie。只要在 Nginx 给 `/v1/messages` 加一个走 Metering 的 location，再让 Metering 认识这个路径，就结束。
- 不支持或流式输出有问题：进入 §4.3。

### 4.3 接入设计（第 0 步失败时才做）

1. compose 新增服务：

```yaml
  magpie:
    image: ghcr.io/yetone/magpie:<固定版本号>
    restart: unless-stopped
    network_mode: host
    environment:
      MAGPIE_ADDR: "127.0.0.1:3425"
      MAGPIE_NO_ACCOUNTS: "1"
      MAGPIE_TRUST_PROXY: "1"
    volumes:
      - magpie_config:/config
    read_only: true
    tmpfs: ["/tmp:size=16m,mode=1777"]
    security_opt: ["no-new-privileges:true"]
```

   - 镜像名和 tag 以 magpie-releases 实际发布的为准。不要用 `latest`。
   - `MAGPIE_NO_ACCOUNTS=1` 关闭订阅账号发现，服务器上只用 API key。
   - 启动前先确认宿主机 3425 端口空闲。
2. 上游配置：用 CLI 加一个自定义 provider，指向 Metering：

```bash
magpie provider add mg url=http://127.0.0.1:13004/v1 key=<New API 服务 token> models=qwen3.5-35b-a3b
```

   token 从 secrets 文件注入，不写进仓库，也不写进 compose。
3. Nginx：新增 `location = /v1/messages`、`location = /v1/messages/count_tokens`、`location ~ ^/v1beta/models/`，`proxy_pass` 指向 `127.0.0.1:3425`，`proxy_buffering off`，读超时 600 秒，跟现有流式 location 保持一致。
4. Metering：取消写死的四个模型，改成从 New API 的模型表或环境变量读取。这件事不管 C 做不做都该修。

### 4.4 硬阻塞：按用户计费

- 按 §4.3 接入后，magpie 会用同一个服务 token 访问上游。New API 里所有 Anthropic 和 Gemini 流量都会记到这个服务用户名下，按用户鉴权和计费随之失效。
- 我在 magpie 源码里没找到「把客户端 key 原样转给上游」的配置项（只 grep 过 passthrough 和 forward authorization 等关键词，没有逐个文件读完）。
- 上线前必须二选一：
  1. 确认 magpie 支持按请求透传 `Authorization`（看 `internal/gateway` 里 provider 请求头的构造，或者去 issue 区问作者）。支持就把 provider 配成透传，计费不受影响。
  2. 不支持就放弃 C。改为跟进 New API 新版本的原生 Claude 格式支持，或者在 Metering 里自己写一个只做 Anthropic Messages 到 Chat 转换的小模块（只需非流式、流式文本和工具调用三种情况）。
- 不接受「Nginx 先用 auth_request 验 key、再交给 magpie」的折中方案：它只能拦住无效 key，计费仍然记在服务用户名下。

### 4.5 验收

| 用例 | 预期 |
|---|---|
| 不带 key 的外部 `/v1/messages` 请求 | 401 |
| 用户 A 的 key 调 `/v1/messages` | New API 和 Metering 都记在用户 A 名下 |
| 流式请求跑满 10 分钟 | 不被 Nginx、magpie 或 Metering 任何一层提前断开 |
| magpie 容器停掉 | `/v1/chat/completions` 不受影响，`/v1/messages` 返回 502，看板显示 magpie 不可用 |
| 审计件 | 不包含 Authorization、key 或 Cookie |

## 5. 风险与边界

### 5.1 订阅账号与服务条款

- magpie 会读取官方客户端保存在磁盘和钥匙串里的 OAuth 凭据，把订阅额度提供给别的 Agent 用。例如 Codex 用的是 Codex CLI 自己的 client id，访问的是 `chatgpt.com/backend-api/codex`（`internal/provider/account.go:1148-1162`）。
- Claude、ChatGPT、Copilot 的个人订阅条款通常只允许在官方客户端里使用，禁止共享和转售。Anthropic 已经封过第三方使用 Claude 订阅 OAuth 的做法。
- 执行边界：
  - remote-ai 和 Familiar：用户在自己电脑上自行决定用不用，产品里只做提示，不默认开启任何订阅共享。
  - model-gateway：禁止使用订阅账号，`MAGPIE_NO_ACCOUNTS=1` 写死在 compose 里。
- refresh token 会轮换。magpie 刷新 token 时写回的是官方客户端的凭据文件（`account.go:1166-1169`），出 bug 时可能把用户的官方 CLI 登出。这一点要写进 remote-ai 的 FAQ。

### 5.2 运维

- magpie 迭代很快，三处接入点都只依赖 §1.4 列出的接口和标准协议路径，不依赖它的内部文件格式。
- 版本升级前，在本机先跑一遍 §2.4 和 §3.4 的验收表。
- magpie 的 `usage.jsonl` 会记录账号邮箱（`internal/usage/usage.go:41-46`）。服务器部署时，日志保留期要跟 Metering 的审计保留期对齐，按 7 天处理。

## 6. 实施顺序

1. model-gateway 第 0 步的 curl（几分钟）：决定方案 C 做不做。
2. 方案 A（remote-ai，1～2 天）：在 GitLab 主仓开分支，按 §2.3 实施，按 §2.4 验收，然后发 0.1.32。
3. 方案 B（Familiar147，1 天）：按 §3.3 实施，在 daheng 跑测试，记入 CHANGELOG。
4. 方案 C（仅当第 0 步失败且 §4.4 选项 1 成立时，2～3 天）。

方案 A 和 B 互不依赖，可以并行。实施某个项目时，把本文对应章节复制到该项目的 `docs/` 下，作为那边的设计入口。

## 7. 未验证项

本方案只读过源码，没有安装 magpie，也没有发过任何请求。下面几项要在实施时先确认：

- `magpie serve` 无界面启动时 `/v1/magpie/quotas` 的返回结构，以及 admin 接口是否返回 503。
- Claude Code 当前版本里 `CLAUDE_CODE_USE_GATEWAY` 是否仍然有效。
- Codex CLI 只设 `OPENAI_BASE_URL` 时会不会用它。
- magpie 能否把客户端 `Authorization` 透传给上游（§4.4）。
- New API v0.13.2 是否支持 `/v1/messages`（§4.2）。
- Familiar147 里 `models.set` 的 key 必填校验在哪里，以及 `model_errors` 对应模块的位置。
- 新仓 macOS App 是否仍支持在本机单独跑 Core。

## 附录：补充调研

- **不改 Familiar 的代码也能先试。** 在「设置 › 模型」里加一个「自定义」来源，地址填 `http://127.0.0.1:3425/v1`，key 随便填（建议填 `magpie-familiar`），模型填 magpie 里的 `provider/model` 或 `group/*`。Core 的 Chat 请求、Bearer 鉴权、SSE 和 tool_calls 都与 magpie 兼容。前提是 Core 跑在同一台 Mac 上。方案 B 只是把这一步做成正式预设，再加上探测和错误提示。
- **两层失败切换互相看不见。** 只配一条 magpie 来源时，Familiar 认为没有备用路，不启用首字超时，只做退避重试。界面上显示的上游只有「magpie」，看不到 magpie 实际切到了哪家。需要排查时去 magpie 的 `/v1/magpie/route` 看。
- **model-gateway 里的 `gpt-5.6-luna`** 目前经 Codex CLI 调用，没有 API 上游。用 magpie 把它接成 New API 渠道在技术上可行，但用的是 ChatGPT 订阅，按 §5.1 不在多用户服务里做。
- **sub2api**（`~/Desktop/all/_tmp_sub2api_audit`，Go）也是订阅账号转发服务，与 magpie 的账号池功能重合，和 model-gateway 没有代码关系。如果以后真要在服务器侧做账号池，把它和 magpie 放在一起选型。llm-hub 只是 key 和账号的管理台，不转发请求，与本方案无关。
- **将来要打包进 macOS App 时的路径**（现在不做）：App 已经把 `uv` 放进 `Contents/Resources/Core/bin/`，用 `codesign --deep` 签名。magpie 可以照同样方式放进去，由 `run-core` 在 Core 之前拉起。它的配置目录要放到 Core 的数据目录下，例如 `~/.pam-solo/magpie/`，不能放进 App 包。现在的签名没有开 hardened runtime，本来就过不了公证，这个问题与 magpie 无关，要单独处理。
- **契约教训。** 旧仓 `retro.md:163` 记录过：EchoDesk 的 model-gateway 契约定得太严，因此整体失效过两次（BUG-149/161）。本方案只依赖标准协议路径和 §1.4 列出的少数几个接口，就是为了避开这个问题。
