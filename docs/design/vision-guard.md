# 读图防护：图片尺寸规整、视觉服务端出错的降级、本机模型服务看守

## 起因（一次线上事故的通用教训）

自建推理服务常把视觉编码器和主引擎放在同一张卡上。主引擎按「留一小段余量、其余全拿来做专家缓存和 CUDA graph」分显存，余量往往不到编码器自己的大小。于是：

1. 编码器碰到一张需要新申请显存的图（比之前编过的大、或第一次出现的矩阵形状，cuBLAS 要新的工作区），卡上已无余量，CUDA 报错、进程 abort。服务端把「编码器没回 OK」当成请求错误回 400，看起来像是这张图有问题，其实同一张图在有余量的卡上编码正常。
2. 编码器一退出，它的显存马上被主引擎的自适应缓存吃回去；之后每次重启编码器都在预热时 OOM。崩溃时 ggml 用 gdb 打回溯，第一行输出是 `[New LWP …]`，服务端读到的不是 READY 就把它 kill 掉，所以报的是 `killed by signal 9`，并不是内核 OOM 或内存不够。
3. 这类服务每个请求（包括纯文字）都先确认编码器活着、不在就先重启它，重启失败就整条请求 503。于是一张图之后连文字也全挂，只有重启整个服务（编码器先占好显存、主引擎再按剩下的分）才恢复。

Core 管不了服务端怎么分显存，能做的是：别发零碎尺寸的图、出错时别拿同一张图来回打、并且换路；服务端由看守兜底重启。

## Core：发图前按模型能力表规整（core/src/pam/base/image_fit.py）

- 入口只有一处：`LLMClient._once_body` 发请求前，消息里有 `image_url` 就调 `image_fit.fit_messages`。聊天附件、手机截图模式、`file.read` 看图、画像读截图、浏览器截图、共享算力转发全走这里；各路径原来的缩图（`uploads.scaled_image` 等）照旧，这一步只保证最后发出去的图对这个模型安全。
- 规则（`target_size`）：长宽比超 `max_aspect` 时短边方向补白（不裁内容）；等比缩到 `max_pixels`、`max_side` 以内，短边不小于 `min_side`；宽高都取 `patch` 的整数倍（四舍五入，上限优先）。已经合规的图原样发、不重压；不是 data URL、解不开的原样发。带透明的存 PNG，其余 JPEG q85。按 (URL, 上限) 缓存，工具循环每步重发不重算。
- 坐标：截图模式的坐标是 0–999 归一化，等比缩放不影响；补白只在长宽比超上限时发生，手机截图（约 1:2.2）和浏览器截图碰不到。
- 能力表 `policies/vision.toml`（可在 `<data_dir>/design/policies/vision.toml` 覆盖）：`[default]` + 按上游模型名 glob 的 `[[model]]`。用户来源可在 `config.toml` 里按模型名或别名再覆盖：

```toml
[image_limits."src:abc123"]
patch = 28
max_pixels = 1003520
```

- 三类用户：只有云端 API key 的，默认上限（长边 1568、200 万像素）和原来的上传缩图一致，只是宽高对齐到 32 的倍数，几乎无感；用朋友分享算力的，转发前同样规整，分享方的服务端收到的已是安全尺寸；自己有服务器的，按引擎的读图上限在能力表或 `[image_limits]` 里写 patch 和像素数。

## Core：视觉服务端出错时

- 认法：`model_errors.classify` 在 HTTP ≥ 400 / 流内错误里看到 `policies/vision.toml [errors] patterns` 的关键词（vision encoder、image could not be read、mmproj……）就归为 `vision`。
- `LLMClient.chat`：`vision` 错误不在同一条路上退避重试（同一张图重发多半一样），冷却这条「来源 × 模型」`errors.cool_s` 秒（默认 120），立即换下一条路 / 下一个模型；冷却中的路在没有别的模型可换时仍排在最后照试，服务恢复后自然用回来。
- 都失败时本轮报 `error_kind:"vision"`，`error_message`：「模型服务的看图部分出错了（服务端的图片编码器没起来），这一轮没做成。有别的模型来源时会自动改用；没有的话先不带图发，或等模型服务恢复」。手机截图模式和 `file.read` 看图的失败说明也用这句，不再把原始回包丢给手机端。

## Core：读资料里的图片不走朋友的机器（ingest/images.py）
- 相册、截图这类资料里的图是用户的私人内容，读图调用带 `no_share`：`LLMClient.candidates` 只留非分享（无 `sign`）的提供方，自己的来源排在前面；没有别的来源就报 `no_source`，这张图先不读。
- 「谁的算力读图」按整条链的 compute_kind 定：链里有自己的就 own，没有再看付费云端（cloud），只剩朋友分享的就是 shared 并且不读。平台组按 provider_kind 算自己的，不因地址是公网就当成云端去要同意。

## 服务端：本机模型服务看守（model_guard.py、install_model_guard.sh）

- systemd --user 定时器 `familiar-model-guard.timer` 每分钟跑一轮：一个 1 token 的文字请求 + 一张 64×64 的小图（每轮换颜色，服务端按图缓存编码结果，同一张图测不到编码器）。任一失败算这一轮失败，连续 `GUARD_FAILS`（3）轮失败就 `systemctl --user restart <单元>`，两次重启至少隔 `GUARD_GAP_S`（600）秒。
- 忙不算坏：探测请求超时时先看引擎里在跑的请求数（Strata `/v1/status` 的 `activity.in_flight`、llama.cpp `/slots` 的 `is_processing`、vLLM `/metrics` 的 `num_requests_running`，和 `core/src/pam/engine_probe.busy` 同一套）。发探测之前就有请求在跑、或超时后还有探测之外的请求，这一轮记「不计」、计数不加也不清；回 429（排队满）同样不计。只有空闲还超时（编码器卡死那类）、明确的服务端错误（HTTP 非 200）、连不上才计数。看不到在跑请求数的引擎，超时照旧计数。
- 不误伤：单元不在 active 不拉起（有人有意停的）；端口没开且单元启动不到 `GUARD_GRACE_S`（2400）秒算在加载模型、不计失败；健康时不写日志。
- 每次重启在 `~/.pam/monitor/logs/model-guard.log` 记一行，并照 `~/.pam/monitor` 的格式在同目录 `alerts.log` 追加一行 ALERT。
- 安装 / 回滚：`install_model_guard.sh <ssh 目标>|--local [--apply|--remove]`（默认只打印）。参数见脚本开头。

## 没做、要服务端改的

看守只能事后重启（最坏约 3–4 分钟不可用）。要从根上避免，得让编码器的显存不被主引擎吃掉，三选一，都会动推理服务的启动配置：

1. 加大主引擎的显存余量（`--vram-reserve-mib` 从几百 MiB 提到能装下编码器 + 预热，约 2.5 GiB）：编码器挂了能原地重启；代价是专家缓存少约 2 GiB，解码命中率略降。
2. 编码器用 elastic 模式（读图时主引擎先让出 elastic_mib 再起编码器）：要引擎支持 `--vram-elastic`；每次读图多几秒启动。
3. 编码器放到另一张卡：彻底隔离；前提是那张卡稳定，且要和卡上其他服务（如 TTS）共用显存。
