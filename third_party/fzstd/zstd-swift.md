# fzstd → PUSE：Mac 上解压 Codex 的 .jsonl.zst 归档

来源：fzstd（https://github.com/101arrowz/fzstd），commit `4527daeb1fd8e5c3cff89262fc0d779593e5f2fd`，MIT（Copyright (c) 2020 Arjun Barrett；本目录 `LICENSE` 原样保留）。
macOS 系统库（Compression、libarchive）没有 zstd，Mac App 又不带第三方原生库，所以把 fzstd 的纯 TypeScript 解码器逐段翻成 Swift。

| PUSE（`macos/Sources/PamMac/Zstd.swift`） | fzstd `src/index.ts` | 改动 |
|---|---|---|
| `rzfh` | `rzfh`（帧头） | 窗口上限 1<<28 |
| `rfse` / `rhu` / `dhu` / `dhu4` | 同名（FSE 表、Huffman 表与解码） | 越界读按 0（同 JS 类型数组越界） |
| `rzb` | `rzb`（块解码、序列执行） | 偏移额外位按 5 字节读；长度 / 距离越界报错，不写飞 |
| `ZstdStream.push` | `Decompress.push` | 窗口挪动用 memmove；只译流式那条路 |

验证：`macos/scripts/test_agent_ingest.sh`（内嵌样本逐字节喂、坏数据报错不崩；有 `zstd` 命令时 -1 / -3 --check / -19 / --long=27 与多帧拼接，输出与 `zstd -dc` 一致）。
