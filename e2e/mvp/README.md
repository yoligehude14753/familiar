# MVP 测试（核心集 + 场景库）

设计文档：内部规格文档（未随仓库发布）。

- `core_a.toml`：核心集-甲。每项对应 MVP 要交付的一项能力，登记判它的 pytest 节点（临时 Core + 假模型）；还没法判的写 `missing`。
- `run_core.py`：跑核心集并按能力项汇总成「过 / 不过 / 未到位」，写 `build/verify/mvp-core.md`。不过的项数是退出码；未到位只列出、不拦。被跳过的用例按不过算。
- `scenarios.toml`：场景库。端到端测试和冒烟里交给模型的话只从这里取。
- `core/tests/test_mvp_core_manifest.py`：清单里的节点必须存在，测试改名时先红。
- `core_b.toml` + `run_core_b.py`：核心集-乙（要真实部署、真模型）。对一个已部署 Core 的入口跑，出「过 / 不过 / 未到位 / 跳过」表，写 `build/verify/mvp-core-b.md`；
  不过的项数是退出码。只开旁聊、内容中性，internal 登录不进设备表，结束删本次会话、吊销本次令牌；不碰主聊天和模型配置。只依赖 aiohttp。
- `core_c.toml` + `run_core_c.py`：核心集-丙（要真实安装或设备）。`s1` 在一台 Linux 机器上用假 HOME 模拟新用户装 Core 并计时（公网一键命令 / 仓库内
  `self_host.sh`、`--mode app` 照 Mac App 经 SSH 跑的命令三种），顺带判 S2 引擎探测与自检；其余项（S0、S3–S5、装完首屏、只有手机的用户、扫码接入）输出人工步骤和条件。

```bash
python3 e2e/mvp/run_core.py                                   # 本机
DT_PYTEST="-rA $(python3 e2e/mvp/run_core.py --list)" 内部规格文档 core   # 备用服务器
python3 e2e/mvp/run_core.py --from-log <拉回的 core-pytest.log>

# 核心集-乙：在 备用服务器 上对线上 Core（本机回环免口令）；公网入口要 --pass-file
~/personal-ai-muse/core/.venv/bin/python e2e/mvp/run_core_b.py --url http://127.0.0.1:18810 \
  --engine-url http://127.0.0.1:18099/v1 --engine-model <config.toml 里的模型>
# 会改设置、让后台做产出的项（D5-replay-level）只对临时 Core：加 --temp-core，对线上 Core 自动跳过
~/personal-ai-muse/core/.venv/bin/python e2e/mvp/run_core_b.py --url http://127.0.0.1:<临时端口> --temp-core --only D5-replay-level

# 核心集-丙：在被装的 Linux 机器上
python3 e2e/mvp/run_core_c.py s1 --mode oneliner --work ~/mvp-s1 --port 18837
python3 e2e/mvp/run_core_c.py s1 --mode selfhost --src <仓库根> --work ~/mvp-s1 --port 18838
python3 e2e/mvp/run_core_c.py report ~/mvp-s1/s1-*.json --out core_c.md   # 合成整张表 + 人工步骤
```
