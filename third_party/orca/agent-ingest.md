# Orca → PUSE：读其他 AI 工具的会话（客户端那一半，0.3.9.3）

来源：Orca（https://github.com/stablyai/orca），commit `2bb20586ebc39d605e16d95f57420e20a16e7485`，MIT（Copyright (c) 2026 Lovecast Inc.；本目录 `LICENSE` 原样保留）。
许可证允许复用，所以 Windows 壳里能直接用的几段原样搬，文件头写明出处和改动；Mac 是 Swift，按同一套步骤重写，不算拷贝。

| PUSE | Orca 原文件 | 改动 |
|---|---|---|
| `windows/src/agent-ingest.ts` `forEachSessionFile` | `src/main/ai-vault/session-scanner-discovery.ts` | 谓词换成 Core 下发的 `match`（扩展名 / 目录段 / 文件名 / 前缀 / 跳过的目录），去掉 WSL 闸门和 issues 收集 |
| 同上 `NewestFiles` | `src/main/ai-vault/session-newest-files.ts`（`SessionNewestFiles`） | 改名，逻辑原样 |
| 同上 `createConcurrencyGate` | `src/main/ai-vault/remote-session-scan-concurrency.ts` | 原样 |
| 同上 `readRange` | `src/main/ai-vault/local-log-tail-reader.ts`（`readLocalLogTailRange`） | 只读到最后一个换行；单行超过一块继续往后找；文件比偏移短时让 Core 从头读 |
| 同上 `runQuery` | `src/main/ai-vault/session-scanner-opencode-sqlite-open.ts` | 换成 `node:sqlite` 的 `DatabaseSync`，只读打开 + `query_only` |
| 同上 `zstdTranscriptStream` | `src/main/native-chat/transcript-zstd-decompression.ts`（commit `0184d8187de369349ac447bb50fa0b7f9c68a4f2`） | 原样；Electron 升到 43（Node 24，和 Orca 同版本）后 `node:zlib` 自带 zstd、`node:sqlite` 可用，不带原生模块 |

没有搬的：Orca 的解析器（`session-scanner-*.ts`）。解析在 Core（`core/src/pam/agent_ingest/parse.py`，早先按 Orca AI Vault 的会话格式自写），客户端不解析。

Multica（`multica-ai/multica`）也有类似的读取和密钥脱敏（`pkg/redact`），但它的许可证是 Apache-2.0 外加限制条款（不许嵌进对外分发的产品，要商业授权），所以一行没拷；
入库前的密钥脱敏用的是 PUSE 自己写的规则（`core/src/pam/credentials.py` 的 `SECRET_PATTERNS`）。

Mac 没有系统自带的 zstd 解码，`macos/Sources/PamMac/Zstd.swift` 是 fzstd 的逐项翻译，出处见 `third_party/fzstd/`。
