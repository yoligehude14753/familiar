# 桌面混合执行真机验证（N07）

验证「Mac 本机 Core（hybrid）+ 云端 Core」两个真实进程的混合执行：两端同时发、一端断线重连、遗忘、停止、睡眠唤醒。
只判确定的东西（条数、id、各库是否一致、执行次数），不判模型文字；模型是桩（`stub_llm.py`），全程零真实模型调用。

## 启用步骤（下面每一步都真的走过）

1. **云端 Core**（任一台 Linux/Mac 机器上的一份仓库副本）：数据目录里 `config.toml` 写
   `[modules] desk_hybrid = true`、`[gateway] hosts=["127.0.0.1"] port=<端口> relay_auto=false`；
   `hybrid-keys/<node_id>.key` 放一把 32 字节的节点密钥（hex）。`ctl.py new --role cloud` 一步做完。
2. **Mac 本地 Core**：`config.toml` 写 `[modules] desk_hybrid = true`、`[gateway] role="hybrid"`、
   `[desktop] runtime="local" node_id="<同一个 node_id>" mode="auto" cloud_urls=["http://127.0.0.1:<转发口>"]`；
   同一把密钥放 `hybrid.node-key`。`ctl.py new --role local` 一步做完。
3. **网络**：云端核只听回环，Mac 经 `ssh -N -L` 转发过去（脚本自己起、自己按 pid 收；断开这条转发 = 模拟 Mac 断网）。
4. **确认接通**：`POST /v1/desktop {"method":"desktop.status"}`（仅回环）→ `connected: true`。
5. **一次真调用**：在 Mac 的会话里发一句会触发云端工具的话，云端 `exec.jsonl` 出现一行 `exec`，Mac 侧 `exec.jsonl` 没有 `LOCAL_EXEC`。

测试 Core 一律用 `core/tests/support/temp_core.py` 的独立数据目录与假 `familiar.env`、随机端口、`relay_auto=false`，
并设 `PAM__ENGINES__AUTOSETUP=false`、`PAM_BROWSER_AUTOINSTALL=0`、`vet.DEFAULTS["enabled"]=False`（禁用本机引擎发现）。
不碰用户日常 Familiar、线上 Core、钥匙串；不向前台窗口发键鼠事件；不点付款 / 删除 / 发送给真人的最终动作。

## 文件

| 文件 | 作用 |
|---|---|
| `node.py` | 起一个测试 Core：装桩模型、登记 `test.cloud` / `test.cloud_ask` / `test.slow` 三个云端放置的工具（每次真执行写 `exec.jsonl`） |
| `stub_llm.py` | 桩模型。用户文本里的 `#CALL` / `#SLEEP` / `#FORGET` / `#CONFIRM` 是**测试驱动约定**（让桩去调哪个工具），不是产品里的自然语言理解 |
| `ctl.py` | 在某台机器上起停测试 Core、导出表、查 SQL、全库搜索某个词、清理 |
| `lab.py` | 编排两个 Core + 两条 ssh 转发 + 测试端客户端 |
| `run_scenarios.py` | 场景与承诺核对；结果逐行写 `out/results-*.jsonl` |
| `smoke.py` / `probe_card.py` | 冒烟与审批卡探针（调查用） |

## 跑法

```
# 先把核代码同步到云端机（只用 CPU，daheng）：
ops/release/tools/remote_test.sh core          # 或带 REMOTE_PYTEST_FILES 只跑相关文件，顺带同步
# 再在 core/ 下：
nice .venv/bin/python ../e2e/desk_hybrid/run_scenarios.py --cloud daheng --reps 10 S1 S2 S3s S3l M25 M16 SLEEP
```

长任务用后台方式跑（本机没有 `setsid`：用 python `subprocess.Popen(..., start_new_session=True)` 起，工具调用结束后才不会被连带终止）。Mac 一侧的节点用本工作区的 `core/src`（`ctl.py` 把它放进 `PYTHONPATH`），所以可以借别的 worktree 的虚拟环境（`N07_MAC_PYTHON=<python>`）。失败时 `out/fail-*.log.json` 带两端节点的 `serve.log`。收尾脚本会按 pid 停掉两个 Core、删临时目录、断开转发。

## 没走通 / 没做的（如实记）

- Windows（sunny）：没跑。见 REPORT.md。
- 审批卡「两端同时点」（竞态 2）：被 REPORT.md 里的缺陷 2 挡住，没有确定性的点法，见报告。
