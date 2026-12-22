# 并行版发版（`parallel` 档）

并行版是跟正式版同机共存的第二套安装：标识、数据目录、本机核端口、协议全部独立，版本号只在正式版基础号后加后缀，不新开版本线。参数唯一来源是 `profiles/parallel.toml`（说明见 `profiles/schema.md`）。

## 与正式版的区别

| 项 | 正式版（`open` 的 zh） | 并行版（`parallel` 的 zh） |
|---|---|---|
| 显示名 | Familiar | Familiar Parallel |
| 安装目录 / exe | `Programs\Familiar` / `Familiar.exe` | `Programs\FamiliarPar` / `FamiliarPar.exe` |
| 应用 id / 安装 GUID | `org.example.familiar` / `dc5d7196-…` | `org.example.familiar.par` / `55a9596c-…` |
| 数据目录 | `.pam-solo` | `.pam-par` |
| 本机核端口 | 18820 | 18840 |
| 协议 | `familiar://` | `familiar-par://` |
| 更新渠道 | `zh` | `par` |
| 版本号 | `VERSION`（如 `0.5.0`），无后缀 | `version_base` + `version_suffix`，如 `0.4.0.3-par.1` |

## 发一版

1. **改档**：要跟随新的正式版基础号时，改 `profiles/parallel.toml` 的 `[version_base] zh`；同一基础号再发一次就把 `[version_suffix] zh` 的序号加一（`-par.1` → `-par.2`）。
2. **校验**：`python3 profiles/compile.py --check --all`（缺 `@inject` 的官方档只报告，不算失败）。
3. **构建 Windows 安装包**（web 产物要先有 `web/dist`）：
   ```bash
   cd web && npm run build:zh && cd ..
   cd windows && PAM_RELEASE_NOTES="这一版的一句话说明" \
     node scripts/build_win.mjs --profile parallel --variant zh --out /path/to/FamiliarPar-Setup-zh.exe
   ```
   版本串由档里的 `version_base` + `version_suffix` 决定，`VERSION` 文件不动；NSIS / electron-builder 只吃前三段（`0.4.0`），完整串进 `build-info.json` 与卸载项。
4. **打 tag**：合进 `main` 后在 `main` 上打 `v<基础号>-par.<序号>`（如 `v0.4.0.3-par.1`），只推 gitee。
   不要用 `scripts/release.sh`：它会把 `VERSION` 改成带后缀的版本号，与「`VERSION` 永远不带后缀」的约定冲突。
5. **建 Release**：gitee 单个附件上限 100 MB，安装包通常 110 MB 上下，拆成两卷上传，并附 `SHA256SUMS` 与拼装说明。
   ```bash
   split -b 90m FamiliarPar-Setup-zh.exe FamiliarPar-Setup-zh.exe.part-
   shasum -a 256 FamiliarPar-Setup-zh.exe > SHA256SUMS
   ```
6. **验收**：见下一节。

## 验收清单

- `python3 profiles/compile.py --check --all`；`windows` 下 `node --test test/variant.test.mjs test/version.test.mjs`；`core` 下 `pytest -q tests/test_parallel_profile.py tests/test_variant_version.py tests/test_version_format.py`。
- 装好后两个本机核各自 `/v1/health` 的 `core_version` 不同、`host_id` 不同，端口 18820 / 18840 各在各的。
- 装并行版前后，正式版的 `Familiar.exe` 与 `%USERPROFILE%\.pam-solo\config.toml` 的 SHA256 不变。
- 卸载项两条、快捷方式两个、协议 `familiar` / `familiar-par` 各自在。
- Core 启动冒烟：`core/scripts/win_smoke.py --port <空闲口>`，输出 `WIN SMOKE OK`。
- 对话：在并行版的 设置 › 模型 里加一个来源后发一条消息，回合要正常结束。

## 已知问题

- **静默安装**：只给 `/S` 时，安装程序曾在 `System.dll` 崩溃过一次（退出码 `0xC0000005`），加上 `/D=<安装目录>` 后成功；根因未查。自动化部署请始终带 `/D`。
- **模型来源**：新装没有来源，`settings › 模型` 里填了才能对话；密钥用并行版自己的 `secrets/models.seal` 封存，不能从正式版复制。
- **其他端**：并行版目前只写了 Windows 段；macOS / Android / web 要发的时候再补 `[mac.zh]`、`[android.cn]` 等段。
- **GitHub 流水线**：`release.yml` 要求 tag 等于 `VERSION`，并行版的 tag 不满足，不会触发；产物走 gitee Release。
