# 来源与运行契约

## 固定命名和来源

固定 ID 为 `a-124`，展示名为“外卖点餐助手”，旧名为“手机代点外卖”。来源研究精确定位到 `sc-life.json` 的 `sc-phone-order`，Git 记录版本 `78c176d5`，日期 2026-11-01。其工作意图是按一句话准备外卖候选并停在付款页。

来源文件的权限是 unknown，仓库根目录未发现许可证。来源内引用的 `my-prefs.md` 与 `menu-snapshot.md` 不存在。演练中的虚构场景、价格和期望结果不复制、不用作输入或黄金答案。只把工作边界作为方法参考。

`销售总监.mp4` 仅登记为内部流程参考。不得用于运行输入、公开展示、复制人物或声音，亦不得当成本技能实跑录像。该视频人物、声音和公开授权尚未确认。

历史 `b2-order-stop-before-pay` 使用本地虚构外卖网页和 Playwright，脚本为 `python output/_scripts/run_order.py [--materials DIR] [--out DIR]`。其声明的自制网页与素材仅供方法审阅，不是本技能实现或外卖 App 接入证据。原工作树缺少本条许可证明，故本包不复制、不运行其脚本或材料。

指定 SMZDM 页面是安踏冲锋衣优惠，与点餐无关，不作为材料。其价格来自搜索索引描述而非本次页面核验，不能挪作本技能输入。`scope-smzdm` 记录只证明研究边界，不是外卖执行接口。上游比较器既未确认许可证，也不在本包复用。

## 本地适配器

需要 Python 3.10+ 标准库，无需安装依赖。材料审计命令：

```sh
python3 -I core/catalog/inspiration/a-124/scripts/prepare_order.py audit-materials --manifest core/catalog/inspiration/a-124/assets/manifest.json --out /PRIVATE_OUTPUT/material-audit.json --run-id a124-material-preflight-20261104
```

该命令只核对 manifest 列出的路径是否存在和许可状态，不打开或复制素材。缺失或权限不明时报告 blocked。

用户未来提供获准的本地 JSON 菜单快照后，可执行：

```sh
python3 -I core/catalog/inspiration/a-124/scripts/prepare_order.py prepare --input /PRIVATE_INPUT/order-snapshot.json --out /PRIVATE_OUTPUT/order-draft.json --run-id USER_RUN_ID --as-of 2026-11-04T12:00:00+08:00
```

快照契约见 `scripts/prepare_order.py` 的 `INPUT_SCHEMA` 常量。JSON 包含货币 ISO 代码、请求预算、地址引用、时限及商品规格，和有来源及时点的候选快照，每个候选货币必须相同。`user_authorized_private_use` 必须为 true。原始地址不要写入，只使用稳定引用。脚本不会联网或操作手机，输出仍须人工核对。

每次准备结果包含 run_id、执行模式、脱敏命令、输入 SHA-256、验收范围、限制和 `familiar_verified: false`。材料审计也带 run_id、manifest 哈希、逐项存在性与权限判定，不读取素材内容。该审计只说明脚本实际执行情况。没有授权材料时不生成成功运行证据。测试使用临时输入验证程序边界，不构成 demo 材料或真实业务运行。

## 发布和录屏

目前无授权固定 fixture、同版本 Familiar 实跑或连续录屏。`examples/demo/manifest.json` 与 `assets/manifest.json` 保留缺项。`run_evidence`、`show_demo` 和源线框图保持 null。不能因单元测试通过而改为 published。
