# 灵感库外置：切换计划

前提是契约 `docs/design/inspiration-external.md` 已定，以下三项已经完成：

- Core remote 来源：分支 `claude/insp-external`（`[inspiration] source` 默认 `local`，合入后线上行为不变）。
- 内容仓库：`yoligehude14753/familiar-inspiration`，本机 `~/Documents/familiar-inspiration-showcase`，`scripts/publish.sh` 本地能跑通。
- 公开版构建：`dist-public/`。

本文写的是切换步骤。没有标「已完成」的都还没执行。第 2、3、4 步会改共享环境（heyi 线上、Cloudflare），每步执行前都要用户确认。

## 0. 前置（已完成）

1. `claude/insp-external` 经合并会话的 merge_gate 进 main，并随正常发版部署到 heyi。部署后 heyi 仍是 `local`，不变。
2. 内容仓库已从 origin/main 导入 96 个包，并通过闸门（`scripts/check.py` 和 `tests/test_invariants.py`），各包测试 393 项全过。

## 1. 冻结 `core/catalog/inspiration`

时机：等正在往 `core/catalog/inspiration` 里加包的灵感补做会话（COORDINATION.md 里的「灵光灵感库」及其补做子会话）报完最后一个「可合」，并且合并会话已经合进 main。项目管理会话负责确认没有别的会话再往这个目录提交。

做法：

1. 项目管理会话在 COORDINATION.md「灵感库外置」一条写上冻结时间，并通知各灵感会话：从这一刻起，新包和改包都去内容仓库的 `packages/<id>/`，实跑、录屏、升级也改用内容仓库 `scripts/` 里的三个工具。按内容仓库 README 的流程：改完跑 `scripts/check.py`，提交，再 `scripts/publish.sh --to-heyi`。各会话不再报「可合」。
2. 合并会话在 merge_gate 里加一条：拒收改 `core/catalog/inspiration/**` 的分支。这一步在第 5 步的 PR 里一并删掉。
3. 在内容仓库跑 `python3 scripts/import_from_core.py --force`，把冻结时 main 上的最终版本同步过来，再跑 `python3 scripts/check.py`。新出现的历史私有路径文件要逐个看：确实是历史证据才用 `--update-baseline` 收进 baseline，否则先修。然后提交。
4. 在内容仓库跑 `python3 scripts/sync_validator.py`，把 Core 新版 `Catalog.validate`（带 `external` 参数）同步进 `tools/pam/`，然后提交。

## 2. 首次发布到 heyi（共享环境，需用户确认）

影响面：只在 heyi 新建 `~/.pam/inspiration-site/`，约 230 MB。不改 pam-core.service，不改 config.toml，不重启。此时 heyi 仍是 `local`，三端看到的内容不变。`/inspiration/` 网页从这一步起就能打开，局域网免令牌，公网入口要令牌。

```bash
cd ~/Documents/familiar-inspiration-showcase && scripts/publish.sh --to-heyi
```

检查：在 heyi 上 `curl -s http://127.0.0.1:18810/inspiration/index.json | head -c 200` 能看到 `"variant":"full"`；从公网入口带令牌打开 `/inspiration/` 能看到网页。

恢复方式：在 heyi 上删掉 `~/.pam/inspiration-site/`。

## 3. heyi 切到 remote（共享环境，需用户确认）

影响面：heyi 的 Core 改为从 `~/.pam/inspiration-site/index.json` 读目录。三端灵感列表、详情、添加、跑示例都改走缓存（`~/.pam/inspiration-cache/`）。接口不变，三端不用发版。已添加的技能装在 `workspace/skills/` 下，不受影响。

1. 在 heyi 的 `~/.pam/config.toml` 末尾加：

   ```toml
   [inspiration]
   source = "remote"
   ```

   `deploy_core.sh` 只改 providers 和 locale，会保留这一段。
2. `systemctl --user restart pam-core`。
3. 检查：
   - `/v1/inspiration/catalog` 的条目数与切换前一致。切换前先记下数字。
   - 任选一个已发布条目，打开详情，看 GIF 能否加载（这会触发媒体下载并缓存）。
   - 任选一个没添加过的条目点「添加」，看能否安装（这会触发包下载、sha256 校验和解压）。
   - 关掉站点再查一次列表，应该仍能用缓存显示（可以临时把 `index.json` 改名来模拟，查完改回）。

恢复方式：删掉这一段（或改成 `source = "local"`），再重启 pam-core，就回到随版本的目录。缓存目录不用删。

## 4. 公开版上 Cloudflare Pages（共享环境，需用户确认）

影响面：在用户的 Cloudflare 账号下新建 Pages 项目 `familiar-inspiration`，公开展示 74 个 showcase/published 条目（约 195 MB，没有单个文件超过 25 MB），不带 evidence、脚本、fixture 路径和私有路径。只读，无鉴权，任何人都能访问。

```bash
cd ~/Documents/familiar-inspiration-showcase && scripts/publish.sh --to-cf
```

需要先 `npx wrangler login`，这一步由用户在终端做。域名是否绑定、绑哪个，由用户决定。

恢复方式：在 Cloudflare 后台删掉这个 Pages 项目，或者 `npx wrangler pages project delete familiar-inspiration`。

## 5. 从主仓库删除内置目录（一个 PR，heyi 在 remote 上稳定运行至少一天后）

分支 `claude/insp-remove-bundled`，经 merge_gate 合入：

1. 删除 `core/catalog/inspiration/`（2500 多个文件，约 240 MB）。
2. 删除迁到内容仓库的 35 个各包测试（`core/tests/test_inspiration_*.py` 里，清单与内容仓库 `tests/packages/` 相同）和 `core/tests/inspiration_state.py`。留下测 Core 代码本身的（用临时包）：`test_inspiration.py`、`test_inspiration_catalog.py`、`test_inspiration_ideas.py`、`test_inspiration_showcase.py`、`test_inspiration_remote.py`、`test_inspiration_cards.py`。其中 `test_inspiration_cards.py` 的 `test_bundled_showcase_packages_all_have_icon_and_texts` 读的是内置目录，改成在 remote 夹具上测。
3. `[inspiration] source` 的默认值改成 `remote`。`local` 保留给开发时用 `index_url` 指向本机内容仓库的 `site/`，同时把 `Inspiration` 里的内置路径换成「没配置就是空目录」。
4. 删除已搬进内容仓库 `scripts/` 的作者工具：`core/scripts/inspiration_demo_run.py`、`core/scripts/inspiration_demo_record.mjs`、`core/scripts/inspiration_promote.py`（来自 a152ce73、69974586、ee905697）。内容仓库里的副本已把包目录改成 `packages/`，demo_run 用 `PAM_CORE_DIR` 指向主仓库 core/ 的运行环境；冻结时 `import_from_core.py` 会按 main 最新版重新搬一次。另外几个也只读写 `core/catalog/inspiration/<id>` 的旧工具（`ops/inspiration_publish.py`、`ops/inspiration_record.py`、`core/scripts/inspiration_showcase.py`）先确认还有没有人用：没人用就删；有人用就照上面的方式搬进内容仓库。
5. merge_gate 去掉第 1 步加的拒收规则。
6. 更新 COORDINATION.md：灵感内容只在内容仓库，删掉「切换完成前……」那半句。

合入后：发版包和每次部署都不再带这 240 MB；Core 全量 pytest 少 35 个文件（在 main 上约 291 项、40 秒）。

## 已知限制

- 历史私有路径：迁移时有 314 个文件带 `~/Documents` 这类路径（来源记录、证据和少数第三方数据集原文），由 baseline 放行，没有改写。改写会让包内 sha256 清单和各包测试失效。公开版已打码并扫描。完整版（heyi，需要登录）保留原文。要彻底清理，可以另开一次内容整理。
- 各包测试（`tests/packages/`）有一部分把包的当前状态写死，所以不挡发布，只在 `publish.sh --package-tests` 时跑。改了某个包的状态，要顺手改它的测试。
- 包和媒体在 RPC 里同步下载，跨公网时「添加」会慢几秒。旧 sha 的缓存不会自动清理。
