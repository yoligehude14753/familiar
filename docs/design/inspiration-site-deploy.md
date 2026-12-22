# 官方站点的灵感目录：内容产出与部署

新装用户的灵感库靠 `${PAM_SITE_URL}/v1/app/inspiration/index.json` 联网同步（`PAM_INSPIRATION_URL` 默认值，见 `inspiration-external.md` 第 9 节）。官方站点以前没有这个路径，同步不到东西，只能用安装包自带的小目录（公开条目的目录项、卡片图、压缩后 ≤100 KB 的包，约 9 MB）。本文是把完整目录放上站点的做法。

## 1. 为什么能只改站点静态内容

站点是 Cloudflare Worker `familiar-site`，`wrangler.jsonc` 里 `assets.directory = ./public`，**没有** `run_worker_first`：每个请求先找 `site/public/` 里有没有这个文件，有就由边缘直接给（不经过 `worker.js`），没有才跑 `worker.js`，`/v1/*` 再转回 Core。所以 `site/public/v1/app/inspiration/…` 下的文件会被直接给出，`worker.js`、`wrangler.jsonc`、DNS、relay、Core 都不用改。
本机用 `wrangler dev --local` 验证过：`/v1/app/inspiration/index.json`、`packages/*`、`media/*` 都由静态资源回 200，`_headers` 规则生效，`/download` 不受影响；不存在的路径仍走 Worker → Core（线上现状：`/v1/app/inspiration/index.json` 回 404，`/v1/health` 回 200）。

两个后果：

- **整体替换式发布**：每次 `wrangler deploy` 都用 `site/public/` 里的全部文件替换线上静态资源集合。目录是生成物（约 225 MB，不入库），所以 `publish_public.sh` 在部署站点前会调 `inspiration_site.sh build` 把它放回去（`site/inspiration-site.enabled` 存在，或 `PAM_INSPIRATION_SITE=1`；`=0` 强制不放）。**不带这个钩子的提交发的站点会把线上的灵感目录抹掉**（用户端退回自带目录和本地缓存，不会变空，但新用户又拿不到大包）。发版流程（`release_ota.sh` → `publish_public.sh --site-only`）从哪个提交跑，那个提交就必须带这个钩子。
- `index.json` 引用的地址相对 index 所在目录；Core 只允许落在同主机同前缀下（`inspiration_remote._url`），所以全部文件都放在 `/v1/app/inspiration/` 下。

## 2. 内容产出

```
cd core && uv run python scripts/build_inspiration_seed.py --site --out ../site/public/v1/app/inspiration --report ../build/inspiration-site-report.json
# 或者 inspiration_site.sh build（自己找带 pam 依赖的 python，输出同上）
```

`--site` 和默认模式（自带目录）的区别：

| | 自带目录（默认） | 站点（`--site`） |
|---|---|---|
| 包 | 压缩后 ≤100 KB 的 | 全部公开条目的完整包 |
| 媒体 | 只有卡片图（图标，没有的用海报） | 全部（gif、海报、图标、视频） |
| 媒体地址 | `media/<id>/<相对路径>` | `media/<id>/<sha16>-<文件名>`（内容寻址，可以 immutable 缓存） |
| 包地址 | `packages/<id>-<sha16>.tar.gz` | 同 |
| 输出扫描 | 无 | 疑似密钥 → 失败；工作机路径、内部主机名只报数量 |

默认模式的输出逐字节没变（`test_seed_mode_output_is_unchanged` 核对已提交的那份）。两者条目相同时 `catalog_version` 相同（端上不会误判有更新）；站点的 `generated_at` 是生成时间，比自带的新，Core 取新的当起点。

实测（75 个公开条目，内置目录 `core/catalog/inspiration` 268 MB 里只有这 75 条的公开媒体和包会出站）：

| | 文件数 | 体积 |
|---|---|---|
| index.json | 1 | 360 KB（gzip 149 KB，brotli 114 KB） |
| packages/ | 75 | 36 MB（中位数 163 KB，最大 4.4 MB） |
| media/ | 259 | 189 MB（mp4 97 MB、gif 82 MB、png 10 MB；单文件最大 7.7 MB，远低于静态资源 25 MiB 上限） |
| 合计 | 335 | 225 MB（235.6 MB 十进制） |

Cloudflare 静态资源限制：单文件 25 MiB、免费 20 000 个文件，都远没到。生成约 10 秒，部署时 wrangler 只上传变化的文件。

## 3. 缓存头（`site/public/_headers`，已加入）

```
/v1/app/inspiration/index.json     Cache-Control: public, max-age=60
/v1/app/inspiration/packages/*     Cache-Control: public, max-age=31536000, immutable
/v1/app/inspiration/media/*        Cache-Control: public, max-age=31536000, immutable
```

包和媒体的地址带内容哈希，同一地址的内容永远不变，所以可以长期缓存；index 只缓存 1 分钟，发新目录后最多 1 分钟内旧 index 还会被给出（它引用的旧包在新部署后不存在了 → Core 那次下载 404，下次同步换成新 index 恢复，不会缓存坏文件）。

## 4. 部署

```
inspiration_site.sh deploy --base-ref <已发版的提交或 tag>            # dry-run：检查 + 生成 + 打印将做的事
inspiration_site.sh deploy --base-ref <已发版的提交或 tag> --apply    # 部署：publish_public.sh --site-only，之后 verify + cn
```

`--base-ref` 用来核对「这次部署站点相对已发版的只多了灵感静态内容」：`site/` 相对它只能多 `_headers`、`inspiration-site.enabled`（`dl.json` 由 `publish_public.sh` 自己刷新、生成的目录是 untracked），别的有差（页面、`worker.js`、`wrangler.jsonc`）就拒绝。发版在跑时（本机有 `release_now.sh` / `release_ota.sh`）拒绝部署。
`publish_public.sh --site-only` 本身会：刷新 `dl.json`（读本轮 manifest / 线上 manifest）、过种子闸门（`dl.json` 里的安装包不得带服务器入口）、`wrangler deploy`（Cloudflare token 读 `secrets/cf_api_token`；该 token 没有改路由的权限，wrangler 最后一步会报错非零，脚本改为核对线上 `/_site/site.js` 的 SHA256 才算成功——这是既有行为）。部署后会改写已跟踪的 `site/public/_site/dl.json`，用完 `git checkout -- site/public/_site/dl.json`。

## 5. 核对

```
inspiration_site.sh verify               # 本机：index（200、schema、variant、catalog_version 重算、缓存头、gzip）、抽样 12 个文件（sha256、字节数、地址含内容哈希、immutable）、不存在的路径回 404
inspiration_site.sh verify --full        # 全部 335 个文件
inspiration_site.sh cn                   # 备用服务器（python3）、办公网测试机（Windows，py -3）上跑同一个检查，报耗时和吞吐
python3 inspiration_site_check.py --base https://<站点>/v1/app/inspiration --json
```

`core/tests/test_inspiration_site_build.py` 用真实目录生成一份站点、起本机 http，让 `RemoteCatalog` 像新装用户那样同步：75 条都列得出，自带目录里没有的大包能下载、校验、安装，媒体按内容寻址地址取到且 sha256 对。

## 6. 回滚

- 撤掉灵感内容、站点其它部分不变：删掉 `site/inspiration-site.enabled`（或设 `PAM_INSPIRATION_SITE=0`），`rm -rf site/public/v1/app/inspiration`，再跑 `publish_public.sh --site-only`。线上回到部署前的样子（`/v1/app/inspiration/` → Worker → Core 404）。
- 整个站点退回上一个 Worker 版本：`cd site && npx wrangler@4 deployments list`，`npx wrangler@4 rollback <version-id>`。
- 用户端不需要动：同步失败、站点没有 index 都继续用本地缓存和自带目录，空目录不会覆盖手上的。

## 7. 预期流量

- 一次同步 = 一次 `index.json`：360 KB（Core 的 `urllib` 不带 `Accept-Encoding`，边缘给原文；要走 gzip 约 149 KB / brotli 114 KB 需要客户端加请求头，下一版可以顺手做）。启动后同步一次，之后只在读目录 / 列表且距上次成功超过 `refresh_s`（300 秒）时顺带重拉，不是后台轮询。
- 添加一个灵感 = 一个包 + 它的媒体：平均约 1.8 MB（不含视频），最大 6.5 MB；看卡片大图 / demo 才下 gif 和视频。
- 新装用户首次打开灵感库并添加 3 个条目约 5～6 MB。静态资源的请求和带宽在 Cloudflare 上不计费，也不回源到 Core / 隧道（`cf-cache-status` 命中后边缘直给）。

## 8. 公开内容：脱敏与零命中扫描（部署的硬条件）

站点公开、无鉴权，包是 `core/catalog/inspiration` 公开条目的完整包（含 `references/`、`evidence/`、`scripts/`、`runs/`），`index.json` 里每条 `document` 是完整的 `catalog.json`。源目录里这些文本带着工作机路径、内部主机名等，所以**生成时一律先脱敏**（站点模式和安装包自带目录同一套，规则只在 `core/scripts/inspiration_publish_rules.py` 一处定义）：

| 原文 | 替成 |
|---|---|
| `/Users/<名>`、`/home/<名>`、`C:\Users\<名>`（含 JSON 转义写法） | `<HOME>` |
| `~/Desktop`、`~/Documents`、`~/Downloads` | `<WORKDIR>` |
| `/private/var/`、`/private/tmp/` | `<TMP>/` |
| `*.sslip.io` | `<mirror-host>` |
| `主服务器`、`备用服务器`、`办公网测试机`（不分大小写，整词） | `server` |
| `10.x`、`192.168.x`、`172.16–31.x`、`100.64–127.x`（tailscale） | `<internal-ip>` |
| 账户名 `yoligehude…` | `user` |
| 非 `example.com/net/org` 的邮箱 | `contact@example.com` |

- 只改文本文件（UTF-8、无 NUL）；mp4 / 图片 / 其它二进制和媒体字节不动（站点媒体 sha256 与内容仓库一致，测试核对）。
- 包里的文本互相记着对方的 sha256（`catalog.json` / receipt / manifest / `scripts/accept.py` 对比的记录哈希）：改了某个文件，记它的哈希同步改成新哈希（不动点迭代），所以脱敏后的包自洽；`document` 取脱敏后包内的 `catalog.json`，和包内逐字相同（Core 要求）。文件集合不变，只改内容。
- 密钥（`sk-` / `pat_` / `gh*_` / `AKIA` / 私钥头 / 长 Bearer）**不替换**：命中就让生成失败。
- 生成后立即扫一遍输出（`rules.scan_dir`：index、包里每个文件、媒体字节；二进制只查密钥 / 路径 / 主机 / 账户名，不查邮箱以免随机字节误报）。**任何命中都不通过**。

可重复的检查：`inspiration_public_scan.py [--dir DIR] [--live BASE]`（默认扫 `core/src/pam/data/inspiration-seed`；`--live` 下载线上 index 和每个包再扫），零命中退出 0、否则 1。`inspiration_site.sh verify` 先做它（自带目录 + 本机已生成的站点目录 + 线上），不过就失败、后面的核对不再跑；`deploy` 在生成后、发布前也先扫一遍，不是零命中就不部署。改规则只改 `inspiration_publish_rules.py`，生成时的脱敏和检查同步生效。

内容仓库里源文本不改（仓库私有，证据保持原样）；对外分发的两份（站点、安装包自带目录）都是脱敏版，改了内置目录或规则后要重跑 `core/scripts/build_inspiration_seed.py` 更新自带目录（`test_shipped_seed_*` 会提醒）。

## 9. 国内访问

站点经 Cloudflare，国内机器到它的连接不稳（`smoke_entries.py` 头注释：一次连接常要 3～17 秒）。部署前从 备用服务器 取 `/_site/og.png`（29 KB）3 次：总耗时 0.8～1.2 秒；从 办公网测试机（Windows）取 3 次：一次 2.0 秒、一次 25 秒内连接都没建起来、一次在 40 秒内只收到 18 KB。Core 的单次读超时是 10 秒（`timeout_s`），拿不到就继续用自带目录并隔 `retry_s` 重试，不会坏，但大包和视频在 办公网测试机 这种线路上可能要重试很多次。国内专线 / 镜像（`public_cn_dl.sh` 那种）目前只给安装包用；要让灵感下载也走国内镜像需要 Core 在 `_bases` 里加一条镜像地址（代码改动，另议）。部署后用 `inspiration_site.sh cn --full` 实测。

## 10. 不做的

不改 `worker.js`、`wrangler.jsonc`、DNS、relay、Core；不改 `variant` / 客户端契约；不把生成的目录提交进仓库（225 MB）。
