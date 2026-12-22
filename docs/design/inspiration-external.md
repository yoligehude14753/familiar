# 灵感库外置：站点、index 契约与 Core 拉取

用户 11-05 定：灵感内容独立维护，增删改只在内容仓库和站点上做，不走主仓库合并闸门和整包发版。三端保留原生界面，接口仍是 `/v1/inspiration`，数据由 Core 从站点拉。

- 内容仓库：`familiar-inspiration-catalog`（私有），本机 `<WORKDIR>`。
- 完整版站点：主服务器 的 `~/.pam/inspiration-site/`，由 Core 以 `/inspiration/` 托管，走 Core 现有鉴权，经三条公网入口都能访问。
- 公开版站点：内容仓库 `dist-public/`，部署到 Cloudflare Pages，只读、无鉴权。
- 切换步骤见 `docs/design/inspiration-external-cutover.md`。

## 1. 站点目录

两个版本的根目录结构相同，公开版少 `packages/` 且条目和字段更少。

```
<site>/
  index.html, assets/…     展示网页（Vite 构建产物）
  index.json               目录索引，唯一的入口文件，最后上传
  packages/<id>-<sha16>.tar.gz   单包（不含媒体），文件名带内容哈希；仅完整版
  media/<id>/<相对路径>    媒体文件，路径与包内 catalog.json 里写的一致
  skills/<id>/SKILL.md     技能正文，给网页「复制指令」引用（公开版只有公开条目，私有路径已打码）
  roadmap.json             还没做成包的调研条目，网页用；仅完整版，Core 不读
```

- 包文件名带 sha256 前 16 位，同一路径的内容不会变。发布时先传包和媒体，最后传 `index.json`，再删旧包，所以读到新 index 时它引用的包都已就位。
- 媒体按原路径放。发布中途改了同名媒体时，Core 可能读到 sha 不符，这次下载失败、下次重试，不缓存坏文件。

## 2. index.json

```json
{
  "schema_version": 1,
  "variant": "full",
  "catalog_version": "<sha256，见下>",
  "generated_at": "2026-11-05T12:00:00Z",
  "packages": [
    {
      "id": "a-004",
      "version": "0.1.0",
      "publish_state": "published",
      "public": true,
      "package": {"url": "packages/a-004-0123456789abcdef.tar.gz", "sha256": "<64 位>", "bytes": 81234},
      "files": {
        "media/demo.gif": {"url": "media/a-004/media/demo.gif", "sha256": "<64 位>", "bytes": 1234567}
      },
      "skill": {"url": "skills/a-004/SKILL.md", "sha256": "<64 位>"},
      "texts": {"intro_zh": "…", "intro_en": "…", "description": "…"},
      "document": { "...": "该包 catalog.json 的完整内容" }
    }
  ]
}
```

| 字段 | 含义 |
|---|---|
| `schema_version` | 只能是 1。Core 遇到别的值拒收整份 index，继续用缓存。 |
| `variant` | `full`（完整版）或 `public`（公开版）。Core 只接受 `full`。 |
| `catalog_version` | 全部条目 `id`、`package.sha256`、`files[*].sha256` 按 id 排序后的 sha256。三端用它判断目录有没有变，等价于现在 `/v1/inspiration/catalog` 返回的 `catalog_version`。 |
| `packages[].public` | `publish_state` 属于 `showcase`、`published` 时为 true。不新增可写的公开/私有字段，由状态推出，避免两处不一致。 |
| `packages[].package` | 单包 tar.gz：包目录下除 `files` 里媒体外的全部文件（catalog.json、skill.yaml、SKILL.md、references、scripts、fixtures、evidence 等），根目录就是包目录本身。公开版没有这个字段。 |
| `packages[].files` | 键是 catalog.json `media` 里 `gif`、`poster`、`icon`、`source_video` 写的相对路径，值是站点上的地址和 sha256。`url` 相对 index.json 所在目录。 |
| `packages[].skill` | 技能正文地址，给网页用；Core 不读（安装用包里的 SKILL.md）。 |
| `packages[].texts` | 发布时预先算好的卡片文案：`intro_zh`、`intro_en` 取自 skill.yaml 的 `ui_summary_zh`、`ui_summary_en`，`description` 取 SKILL.md 第一个正文段（规则同 Core `Inspiration._texts`）。缺的字段不写，Core 回落 `entry.summary`。这样列表不用下载包。 |
| `packages[].document` | 包内 catalog.json 原文。完整版原样放；公开版按第 6 节去掉字段。 |

## 3. 单包格式

沿用现有格式，不改 schema：`packages/<id>/` 下必须有 `catalog.json`（`schema_version: 1`）、`skill.yaml`、`SKILL.md`，校验规则就是 Core `pam.inspiration_catalog.Catalog.validate`。`entry.id` 必须等于目录名。`publish_state` 七个值的语义不变：只有 `showcase`、`published` 进灵感库列表；`package_ready`、`demo_verified` 可以跑示例但不公开；`draft`、`blocked`、`retired` 只留在仓库里。

## 4. Core 拉取

配置（`<PAM_HOME>/config.toml`，不写就是 `local`，行为与现在完全一样）：

```toml
[inspiration]
source = "local"        # local = 读仓库内 core/catalog/inspiration；remote = 按本节从站点拉
index_url = ""          # 留空 = <PAM_HOME>/inspiration-site/index.json（主服务器 本机，rsync 落地的目录）；也可写 https://…/inspiration/index.json
token_file = ""         # index_url 是 https 时带的 Bearer 令牌文件；留空不带
refresh_s = 300         # index 多久重新拉一次
timeout_s = 10          # 单次请求超时
```

remote 模式的规则：

1. 只拉 index。距上次成功拉取超过 `refresh_s` 时，读目录或列表的请求会顺带重拉一次。拉到的 index 必须是合法 JSON、`schema_version == 1`、`variant == "full"`，条目的 `id`、`publish_state`、`market_category`、`document.entry.id` 等基本字段要对得上，对不上的条目丢掉。通过的 index 原子写入 `<PAM_HOME>/inspiration-cache/index.json`。
2. 拉取失败（离线、超时、HTTP 错误、格式不合法）时继续用上次缓存的 index，并记一条警告；从没拉成功过就是空目录。
3. 列表和详情只用 index 里的 `document` 和 `texts`，不下载包。公开条件与 local 相同（`showcase`、`published`，`published` 还要过 `verify_run`）。
4. 包按需下载：添加（安装技能）、准备和跑示例时才下载 `package.url`，sha256 不对就丢弃并报 `package_invalid`。校验通过后安全解压（拒绝绝对路径、`..`、链接和设备文件）到 `<PAM_HOME>/inspiration-cache/packages/<sha256>/<id>/`，再跑一遍 `Catalog.validate`（媒体按 index 的 `files` 视为存在），并要求包内 catalog.json 与 index 的 `document` 完全相同。同一 sha 已解压过就直接用。
5. 媒体按需下载：三端请求 `/v1/inspiration/assets/{id}/{path}` 时，`path` 必须是该条目公开的媒体或公开 fixture。媒体从 `files[path].url` 下载，sha256 对上后存 `<PAM_HOME>/inspiration-cache/files/<sha256><扩展名>`；fixture 从已解压的包里取。
6. 下载和解压都先写临时文件再改名，中途失败不留半截。缓存按 sha 命名，旧条目不会被覆盖；目前不自动清理旧 sha 的缓存。
7. 下载在 RPC 处理里同步进行，包一般几十 KB 到几 MB，局域网内耗时可以忽略；跨公网时添加按钮会慢几秒。

## 5. 三端

接口不变：`/v1/inspiration/catalog`、`/v1/inspiration/catalog/{id}`、`/v1/inspiration/assets/{id}/{path}` 和 `inspiration.*` RPC 的入参、出参都不改。媒体地址仍是 `/v1/inspiration/assets/...`，由 Core 代为下载和缓存，三端不直接访问站点，不需要改代码。

Core 另外把 `<PAM_HOME>/inspiration-site/` 以 `/inspiration/` 托管出来，给浏览器看完整版网页：

- 鉴权：`Authorization: Bearer <access token>`、`?access_token=`，或同路径下的 `pam_insp` cookie（首次用 `?access_token=` 打开时设，HttpOnly、SameSite=Strict、Path=/inspiration/，有效期同令牌）。免令牌的情况同免口令登录（`auto_login = true` 时只有 Core 本机发起的、还没有主人时直连的），局域网、tailnet、公网都要令牌（与 APK 下载以外的其他文件接口一致）。
- 归 `inspiration` 模块：模块关着时回 404 `module_disabled`。
- 只读：只接受 GET/HEAD，路径不能越出站点目录；不存在的文件回 404，`index.html` 不缓存。
- 网页与 Familiar web 前端同源。站点内容来自用户自己的内容仓库，按可信内容处理；内容仓库不得加入第三方脚本。

## 6. 公开版与完整版

| | 完整版（主服务器） | 公开版（CF Pages） |
|---|---|---|
| 条目 | 全部状态 | 只有 `public: true` |
| `document.evidence` | 原样 | 删除 |
| `prerequisites[].command`、`connector_id`、`capability` | 原样 | 删除 |
| `fixture.files[]` | 原样 | 只留 `name`（文件名），`path`、`source` 改为 null |
| 非 catalog.json 标准字段（顶层 `execution_requirements`、`blockers`、`validation`，`entry.execution`、`fixture.execution` 等） | 原样 | 删除 |
| `packages/`（含 scripts、references、fixtures、evidence） | 有 | 没有 |
| `media` | 全部 | 只有 `media.public == true` 的 |

公开版构建后会再扫一遍输出目录，出现 `evidence`、`scripts/`、私有路径（见第 7 节）就构建失败。

## 7. 内容仓库的校验

`scripts/check.py`，`publish.sh` 第一步就跑，失败不出任何产物。只校验格式和不变量，不写死某个包现在是什么状态：

1. 结构：每个 `packages/<id>/` 过 `Catalog.validate`（内容仓库带一份同步过来的校验器，见仓库 README）。
2. 许可：`published` 的 source 和 fixture 许可必须已知（不是空或 `unknown`），`showcase` 的来源必须是公开 URL 或包内相对路径。这两条已在 `Catalog.validate` 里。
3. 不得声称实跑：`media.recording_kind == "actual_run"` 必须带 `run_id` 且与 `evidence.run_id` 一致；`demo_verified`、`published` 必须有 `evidence.verified == true` 和 `acceptance_result`；`illustrative` 只能用于 `showcase`。前两条也在 `Catalog.validate`，`check.py` 额外要求 `actual_run` 的条目 `evidence.verified == true`。
4. 私有路径：包内所有文本文件（含 catalog.json、SKILL.md、scripts、references、evidence）不得出现 `~/Desktop`、`~/Documents`、`/Users/<名字>`、`/home/<名字>`。迁移时已有 324 个历史文件带这类路径（多在 references、evidence 的来源记录里，少数是第三方数据集原文），改它们会让包内 sha256 清单和各包测试失效，所以记进 `checks/private-paths.baseline.json`（路径 + sha256）：内容不变就放行，改了或新文件出现就失败。公开版生成时对 catalog.json 字段和 SKILL.md 打码，并对输出目录做一次全量扫描。
5. 体积：单个媒体文件不超过 25 MB（Cloudflare Pages 单文件上限）。

## 8. 发布

内容仓库 `scripts/publish.sh`：校验 → 生成 `site/`（完整版：index.json、packages、media、网页）→ 生成 `dist-public/`（公开版）→ 可选 rsync 到 主服务器。rsync 和 Cloudflare 部署默认不执行，要显式传参；它们改的是共享环境，首次执行前要经用户确认。

## 9. 新装的灵感库：自带目录、首次同步、地址

安装包（`core-src.zip`、Mac / Windows 应用）不带 `core/catalog/inspiration`（240 MB），以前 `source` 默认 `local`，新装的灵感库因此是空的；线上服务器有内容，是因为部署时整份 `core/` 一起同步过去。

- `[inspiration] source` 默认 `auto`：源码目录里有 `core/catalog/inspiration`（开发、服务器部署）照旧读它；没有（安装包）走 remote。`local`、`remote` 仍可显式指定。
- 站点地址：config.toml `index_url` 写了就用它；`auto` 没写时读 `<数据目录>/familiar.env` 的 `PAM_INSPIRATION_URL`（配置表，默认 `${PAM_SITE_URL}/v1/app/inspiration/index.json`，写成空 = 不联网同步）；显式 `remote` 且没写，仍读 `<数据目录>/inspiration-site/index.json`。官方域名只在配置表和构建配置里，不进代码。
- 自带目录 `core/src/pam/data/inspiration-seed/`：同站点格式（index.json + 卡片图（图标，没有图标的用海报）+ 压缩后不超过 100 KB 的包，约 9 MB），由 `core/scripts/build_inspiration_seed.py` 从内置目录生成并提交；测试核对它和内置目录的条目一致。条目多的大包、gif、视频不带。
- 启动：缓存和自带目录里取 `generated_at` 新的当起点，马上能列出来；同时后台同步站点。成功换成站点的目录并写缓存；失败（离线、超时、HTTP 错误、格式不对、站点给了空目录）继续用手上的，隔 `retry_s`（默认 30 秒）再试，成功后隔 `refresh_s`（默认 300 秒）。
- 包和媒体按 sha256 寻址：依次试这条目录来的地址、现在配置的站点、自带目录。自带目录里没有的大包，同步前添加会报「下载失败」，同步后恢复。
- 站点侧：把内容仓库 `site/`（完整版）放到 `PAM_INSPIRATION_URL` 指向的地址即可；这一步在共享环境，需要用户确认。
