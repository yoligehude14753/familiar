# 被跳过的测试审计（分支 `codex/beta7-skip`，起点 455bd492）

作者：b7-skip 子 agent；时间：2026-12-07；机器：macOS（10 核，剩余磁盘 15 GiB）。

## 1. 53 条怎么来的

不靠 grep 静态猜，全部用本轮 pytest 自己的 `-rs` 报表：`core/tests` 939 个文件按文件名切成 8 段，
每段 `-n 3/4` 并行跑，机器上同时最多两段（避免 10 核被打满 + 磁盘只剩 11 GiB）：

```bash
cd /Users/yoligehude/Documents/Familiar147-wt-b7-skip/core
export PYTHONPATH=$PWD/src:$PWD/diary/src
/Users/yoligehude/Documents/Familiar147/core/.venv/bin/python -m pytest -q -p no:cacheprovider -rs -n 3 \
  $(tr '\n' ' ' < /tmp/b7skip/chunk_0N.txt)
```

八段合计：**12148 passed, 53 skipped**（另有 5 failed，见第 5 节，与跳过无关）。
53 = 38 条 `@pytest.mark.live` + 15 条平台/可选依赖/开关型跳过。

## 2. 53 条全清单（按 pytest 原话 + 判据）

| # | 用例（文件::用例 / 行） | 跳过原因（pytest 原话） | 类 | 判据 / 处理 |
|---|---|---|---|---|
| 1 | `tests/test_browser.py::test_runtime_playwright_example_com (L805)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | `@pytest.mark.live`（tests/test_browser.py:804）+ tests/conftest.py:259,283 默认加 skip；要真连 https://example.com |
| 2 | `tests/test_browser.py::test_vnc_viewer_http_insecure_context_can_type (L990)`（×1） | 没有 Xvfb + x11vnc + websockify（只在 Linux 部署跑） | A | 判据 `pam.browser.runtime.vnc_capable()[0]`（L990）：本机 macOS 没有 Xvfb/x11vnc/websockify |
| 3 | `tests/test_browser.py::test_vnc_viewer_phone_embed_live_and_screenshot_fallback (L1075)`（×1） | 没有 Xvfb + x11vnc + websockify（只在 Linux 部署跑） | A | 同上 |
| 4 | `tests/test_browser_clipboard.py::test_xclipboard_real_roundtrip (L106)`（×1） | 要 Linux + Xvfb | A | 判据 L106 `sys.platform.startswith("linux") and shutil.which("Xvfb")` |
| 5 | `tests/test_context_window_view.py::test_models_list_without_learned_ctx_method (L76)`（×1） | LLMClient 已有 learned_ctx | C → 已修 | 条件永远为真（`hasattr(window_app.llm, "learned_ctx")` 恒 True），而产品里这条回退还在：src/pam/model/model_sources.py:858 `getattr(llm, "learned_ctx", None)`、src/pam/model/model_config.py:170-176 同款 `callable()` 兜底 → 改成 monkeypatch.delattr 后照实跑 |
| 6 | `tests/test_contract_sync.py::test_write_tables (L64)`（×1） | 只在重新生成 proto/*.json 时跑（PAM_CONTRACT_WRITE=1） | A | 判据 L62-64：重新生成契约表的一次性工具，平时不该写 proto/ |
| 7 | `tests/test_exec_limit_note.py::test_real_scope_reports_memory_kill (L137)`（×1） | 要能起 systemd-run --user --scope | A | 判据 `_scope_works()`（L120-128）：systemd 只在 Linux；本机 macOS 必假 |
| 8 | `tests/test_exec_limit_note.py::test_real_scope_reports_task_limit (L147)`（×1） | 要能起 systemd-run --user --scope | A | 同上 |
| 9 | `tests/test_exec_windows.py::test_powershell_errors_are_plain_text_and_exit_code_kept (L106)`（×1） | 需要真 PowerShell | A | 判据 L106 `sys.platform != "win32"` |
| 10 | `tests/test_guardrails_cooldown_mcp_uninstall.py::test_proc_data_dir_reads_flag_then_env_then_default (L165)`（×1） | 只有 Linux 有 /proc | A | 判据 L165 `os.path.isdir("/proc/self")` |
| 11 | `tests/test_live_model.py::test_c_multi_step_tool_loop_finishes_within_budget (L323)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | 真模型（PAM_LIVE_BASE_URL）；tests/conftest.py:259 |
| 12 | `tests/test_live_phone_list_scroll.py::test_live_stuck_scroll_changes_method (L58)`（×1） | PAM_LIVE_SHOT 没给截图 | A | 判据 L24,58：要 11-16 真机彩排留下的 12306 截图 + 真视觉模型 |
| 13 | `tests/test_live_proactive_phone_fix.py::test_live_v1_water_research_time_and_quality (L181)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | files 头 1-8 行：判断/核实/写提议走真模型（PAM_LIVE_CONFIG） |
| 14 | `tests/test_live_proactive_phone_fix.py::test_live_v1_fixed_brief_research_and_offer (L204)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | 同上 |
| 15 | `tests/test_live_proactive_phone_fix.py::test_live_v2_no_duplicate_card_after_the_task_is_done (L234)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | 同上 |
| 16 | `tests/test_live_proactive_phone_fix.py::test_live_v1_water_do_keeps_his_delivery_address (L316)`（×1） | live 用例：PAM_LIVE=1 才跑 | A | 同上 |
| 17 | `tests/test_m62_screens_live.py::test_live_screen_kind_stability`（×1） | live 用例：PAM_LIVE=1 才跑 | A | 模块级 `pytestmark = pytest.mark.live`（L15）；真模型跑 60 次读页统计 |
| 18 | `tests/test_pay_read_replay.py::test_replay (L110)`（×1） | 设 PAM_REPLAY_SPEC 才跑回放 | A | 判据 L26-27：回放清单要 PAM_REPLAY_SPEC 指过去，且要本机读页模型服务 |
| 19 | `tests/test_round2.py::test_exec_sandbox_hides_connector_secrets (L349)`（×1） | 只有 Linux exec 走 bwrap | A | 判据 L350：`platform.startswith("linux") and shutil.which("bwrap")` |
| 20 | `tests/test_share_e2e_relay.py::test_owner_relay_receiver (L24)`（×1） | 需要 SHARE_RELAY（共享算力中继地址） | A | 判据 L13：要真 relay（wrangler dev 或线上），CI 里跳过（文件头 L4 写明） |
| 21 | `tests/test_voice_server.py::test_real_model_recognizes_recorded_audio (L405)`（×1） | 真模型不在（设 PAM_TEST_ASR_DIR=… 才跑） | A | 判据 `_real_model_dir()`（L397-402）：可选依赖 sherpa-onnx 模型目录，协议本身由假引擎覆盖 |
| 22 | `tests/test_windows_utf8.py::test_windows_redirected_child_writes_utf8_after_runtime (L79)`（×1） | 只有 Windows 默认本地代码页 | A | 判据 L79 `sys.platform != "win32"` |
| 23 | `tests/test_phone_pay_live.py（12 个 test_live_*）`（×12） | live 用例：PAM_LIVE=1 才跑 | A | 模块级 live（文件头 L1,9）；手机端是桩，模型要真的（config.toml 的 provider） |
| 24 | `tests/test_judge_free_exit_live.py::test_background_exit (L54)`（×2） | live 用例：PAM_LIVE=1 才跑 | A | 文件头 L1：真模型才能回答「会不会自己选到别的出口」 |
| 25 | `tests/test_judge_free_exit_live.py::test_event_exit (L41)`（×3） | live 用例：PAM_LIVE=1 才跑 | A | 同上（3 组参数） |
| 26 | `tests/test_album_judge_live.py::test_album_video_judge (L48)`（×5） | live 用例：PAM_LIVE=1 才跑 | A | 文件头 L1-2：真模型判断题，不是基准 |
| 27 | `tests/test_live_model.py（9 个 test_a…test_i，模块级 live）`（×9） | live 用例：PAM_LIVE=1 才跑 | A | 文件头 L1-6 + tests/conftest.py:283 |

`小计：A 52 条（38 live + 14 平台/可选依赖/工具开关）、B 0 条、C 1 条（已修）`

## 3. 修了什么

### 3.1 C 类：条件永远不成立，跳过的正是产品的回退路径

`core/tests/test_context_window_view.py:71`（原 L75-76）

```python
if hasattr(window_app.llm, "learned_ctx"):
    pytest.skip("LLMClient 已有 learned_ctx")
```

- 判据：`LLMClient.learned_ctx` 早在 `src/pam/model/llm.py:654` 就有了，`hasattr` 恒为 True → 这条用例永远不跑；
- 而它要测的产品路径还在：`src/pam/model/model_sources.py:858` `learned_lookup = getattr(llm, "learned_ctx", None)` + `callable()` 兜底，
  `src/pam/model/model_config.py:170-176` 同款兜底。也就是说「客户端还没这个方法」时 `models.list` 该给出 `learned_ctx=None`，
  这条分支此前一次都没被验证过。
- 改法：`monkeypatch.delattr(LLMClient, "learned_ctx", raising=False)` 把方法摘掉照实跑，并加一句 `assert not hasattr(...)` 自证条件真的生效。
  跑完 `learned_ctx is None` 与 `context_window == min(档位, 引擎自报)` 都成立 —— 产品这条路是好的，不需要改产品代码。

### 3.2 同一文件里的 b-112 包：把「缺文件就跳过」换成断言

`core/tests/test_inspiration_productivity_b_317_b_318_a_264_b_112.py:307`（原 `_b112_scripts_or_skip`）

- 判据：`catalog/inspiration/b-112/catalog.json` 的 `publish_state` 已经是 `published`，
  `scripts/{render_deck,accept,edit_reopen,check_deck}.py` 四个都在 → 这个 skip 分支现在是死代码。
- 但它的语义很危险：将来生成器被删掉时，用例会**安静地跳过**而不是失败。改成 `assert not missing`，缺文件就是失败。

### 3.3 顺带修掉的「在隔离 worktree 里跑不起来」

同一个文件 L153/L158/L323 写死了 `ROOT / ".venv/bin/python"`；隔离 worktree 没有 `core/.venv`，
于是四条 b-112 用例以 `FileNotFoundError: .../core/.venv/bin/python` 失败（不是跳过，是失败）。
`catalog/inspiration/b-112/scripts/accept.py:169` 也认 `PAM_PYTHON` 兜底 `core/.venv`，所以：

- L153/L158/L323 → `sys.executable`（跑测试的这个解释器，`-I` 隔离模式不变）；
- 新增 `_py_env()`（L314-317）给 `accept.py` 传 `PAM_PYTHON=sys.executable`；
- 删掉因此不再使用的 `import pytest`。

## 4. 验证

```bash
cd /Users/yoligehude/Documents/Familiar147-wt-b7-skip/core
export PYTHONPATH=$PWD/src:$PWD/diary/src
/Users/yoligehude/Documents/Familiar147/core/.venv/bin/python -m pytest -q -p no:cacheprovider -rs \
  tests/test_context_window_view.py tests/test_inspiration_productivity_b_317_b_318_a_264_b_112.py
# 18 passed in 24.07s
```

改过的第 1 段整段复跑（含 `test_context_window_view.py`）：

```
1430 passed, 3 skipped, 10 warnings in 232.61s   # 改前：1429 passed, 4 skipped
```

## 5. 交给主 agent 的疑似产品 bug

### 5.1 `tests/test_muse_core.py::test_memory_consolidate_claims_and_line_edits` —— reconcile 那一版提交丢了消息

- 复现（本机 8 次里 7 次失败，整文件跑也失败）：

```bash
cd /Users/yoligehude/Documents/Familiar147-wt-b7-skip/core
export PYTHONPATH=$PWD/src:$PWD/diary/src
/Users/yoligehude/Documents/Familiar147/core/.venv/bin/python -m pytest -q -p no:cacheprovider \
  tests/test_muse_core.py -k test_memory_consolidate_claims_and_line_edits
```

- 报错点：`tests/test_muse_core.py:482` `assert any("memory: reconcile" in ln for ln in app.ws.log(5))`
- 实测证据（把 `log(5)` 临时放到 `log(20)` 并打印 `app.ws.history("MEMORY.md")`）：

```
log(20) = ['… memory: boundaries back to their section', '… memory: diary 记忆整理', '… memory: upkeep', '… init workspace']
history("MEMORY.md") = [('memory: boundaries back to their section', ['MEMORY.md']),
                        ('memory: upkeep', ['MEMORY.md']), ('init workspace', ['MEMORY.md'])]
```

  也就是说：reconcile 写进 MEMORY.md 的那几笔（新增「对海鲜过敏」、替换「每天喝两杯茶」）**被记进了更早排队的
  `memory: upkeep` 那一版**，`src/pam/mem/memory.py:2127` 自己那次 `ws.acommit(f"memory: reconcile …")` 变成空提交、没有落库。
  `MEMORY.md` 内容断言全过、workflow steps 断言全过 —— 只有「每一步各记一版」这条契约断了。
- 相关代码：`src/pam/mem/memory.py:1666-1669`（注释已经写了「upkeep 排到后面会把 reconcile 的内容记成 memory: upkeep」，
  加了 `await self.ws.aflush()` 挡）、`src/pam/store/workspace.py:646-660`（提交在线程池里执行时才 `git add -A` 读盘）、
  `src/pam/store/workspace.py:613-619`（`flush()`/`aflush()` 只等当前 `self._pool`）。
- 结论：产品侧的提交排序竞态，磁盘慢 / 事务慢时更容易触发（本次日志里 `慢写事务 313 ms`、`374 ms`）。建议主 agent 判定根因后修产品，
  测试断言本身（每步一版）是对的，不要改测试。

### 5.2 覆盖率缺口（不是 bug，但决定了上面 14 条平台跳过的价值）

`.github/workflows/*.yml` 全部 `runs-on: [self-hosted, macOS, pam]`（core.yml:21,41），没有 Linux / Windows runner。
于是 bwrap / systemd-run / `/proc` / Xvfb（3 条）/ PowerShell / Windows 代码页这 9 条走查用例**在任何环境都没有跑过**，
只能是人工在对应机器上补跑。`test_contract_sync` / `pay_read_replay` / `share_e2e_relay` 三条是工具型（重生成契约表、回放清单、真中继联调），
按设计就该手动开，不算缺口。

## 6. 去向表

| 分类 | 条数 | 说明 |
|---|---|---|
| 删除 | 0 | 没有「功能已删、用例过期」的跳过 |
| 修好 | 1 | `test_context_window_view.py::test_models_list_without_learned_ctx_method`（C 类，改成摘掉方法照实跑） |
| 仍合理跳过（A） | 52 | 38 条 live（真模型 / 真网络 / 真设备 / 真中继）+ 14 条平台或工具开关 |
| 合计 | 53 → **52** | 另修了 4 条原本失败（不是跳过）的 b-112 用例 |
