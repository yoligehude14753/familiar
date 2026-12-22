# scene-local-053：H3 推理性能实测汇总（gutenberg-1342-pride-and-prejudice）

被测服务：本机 OpenAI 兼容端点 http://127.0.0.1:18792/v1/chat/completions（heyi 隧道 127.0.0.1:18792，无鉴权，与其他会话共享），模型 `qwen3.8-flash-next-gyro-gyro-s`，版本未知（`/v1/models` 未报版本，n_ctx 262144）。运行时间 2026-11-04（UTC 11:18–11:19）。请求参数 max_tokens=96、temperature=0、enable_thinking=false，超时 300s。

工具：h3-inference-benchmark@1，每个档位单独运行一次，无自动重试。suite_sha256 202718246f38a617fb130480b1514bf5df819294205200d0376a3fb2993bded0。

## 逐次记录（每档位 measurement 3 条：cold + warm ×2；warmup 1 条不计入分母）

### pp-short_512（prompt_tokens 543，目标 512 ±32，差 +31，在容差内）
| 记录 | cached_prompt_tokens | 首 token 延迟 | 请求耗时 | 输出区间 | completion_tokens/s |
|---|---|---|---|---|---|
| cold | 0 | 1.339 s | 2.604 s | 1.256 s | 76.41 |
| warmup（不计入） | 536 | 0.088 s | 1.308 s | 1.217 s | 78.91 |
| warm_1 | 536 | 0.076 s | 1.309 s | 1.231 s | 77.99 |
| warm_2 | 536 | 0.056 s | 1.279 s | 1.219 s | 78.77 |

热态中位数：首 token 0.066 s，请求耗时 1.294 s，吞吐 78.38 tok/s。

### pp-medium_2048（prompt_tokens 2084，目标 2048 ±102，差 +36，在容差内）
| 记录 | cached_prompt_tokens | 首 token 延迟 | 请求耗时 | 输出区间 | completion_tokens/s |
|---|---|---|---|---|---|
| cold | 0 | 0.744 s | 1.818 s | 1.061 s | 90.52 |
| warmup（不计入） | 2077 | 0.202 s | 1.251 s | 1.049 s | 91.55 |
| warm_1 | 2077 | 0.064 s | 1.158 s | 1.082 s | 88.71 |
| warm_2 | 2077 | 0.060 s | 1.155 s | 1.079 s | 88.99 |

热态中位数：首 token 0.062 s，请求耗时 1.157 s，吞吐 88.85 tok/s。

### pp-long_6144（prompt_tokens 6101，目标 6144 ±307，差 −43，在容差内）
| 记录 | cached_prompt_tokens | 首 token 延迟 | 请求耗时 | 输出区间 | completion_tokens/s |
|---|---|---|---|---|---|
| cold | 0 | 1.193 s | 2.335 s | 1.143 s | 84.02 |
| warmup（不计入） | 6094 | 0.242 s | 2.750 s | 2.425 s | 39.59 |
| warm_1 | 6094 | 4.723 s | 9.948 s | 5.225 s | 18.37 |
| warm_2 | 0 | 16.967 s | 21.621 s | 4.654 s | 20.63 |

热态中位数：首 token 10.845 s，请求耗时 15.785 s，吞吐 19.50 tok/s。

## 失败与缺失

12 次请求全部 HTTP 200、status=completed，失败 0 次，completion_tokens 缺失 0 次，因此每档位的吞吐分母为 1（冷）+ 2（热）。所有 completion_tokens 均为服务返回的真实 usage（96），每条记录的 completion_tokens_per_second 可由记录内的 completion_tokens / generation_seconds 重算，数值一致。

## prompt_tokens 与独立判据

三档位的实际 prompt_tokens 分别为 543 / 2084 / 6101，与 independent_checks.json 的目标差值 +31 / +36 / −43，均不超过各自容差（32 / 102 / 307），报告里的 context_target_match 全部为 true。响应质量未评分（按 suite 规则）。

## 可比性与证据限制

- 冷态只是操作者声明：服务是共享的本机隧道（127.0.0.1:18792，无鉴权，与其他会话共用），本轮没有重启或单独隔离，脚本未验证服务或缓存已冷却（cold_state_verified_by_script=false）。冷态记录应理解为"该档位的第一次请求"，不是经过验证的冷启动。
- 前缀缓存：冷态 cached_prompt_tokens=0，热态接近整段命中（536 / 2077 / 6094），说明冷/热差异主要来自缓存而非模型本身。
- long_6144 的热态明显比 short 和 medium 慢（首 token 从 4.7 s 涨到 17 s，warm_2 的 cached_prompt_tokens 掉回 0），与共享服务上其他会话抢占、缓存被挤出的情况相符；这是观测到的现象，没有独立证据确认原因。
- 历史 H3 视频生成记录（MiniMax-H3 Ref2VA、ComfyUI 帧数与 RTF）没有文本 completion token usage，也没有上下文档位，不能和本轮文本 token 指标合并或排名，只作实验方法（预热与测量分离、逐次保存状态与耗时）的参考。
- 报告本身 publish_state 标为 blocked：运行元数据（耗时归属、token 费用等）缺失，且成功调用本机端点不等于 Familiar 集成验收。
