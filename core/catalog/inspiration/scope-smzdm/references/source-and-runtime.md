# 来源与接入事实

固定方法来源为 https://github.com/terencefan/inority-comparison ，参考提交 8ce66ea1de3d0034882f76b4884b13920c995dec（2026-05-26）。研究已查阅 skills/inority-price-hunter/SKILL.md 和 scripts/jd-cdp-hunter.mjs，脚本最后变更 4fc97bb（2026-05-08）。完整文件树未发现 LICENSE，GitHub licenseInfo=null。公开可读不等于修改/分发授权，本包没有迁移来源代码。inority-smzdm 只是方法别名，没有独立采集 API。

上游 CLI 的方法形状为 `node SCRIPT search --query QUERY --key KEY --must REGEX --reject REGEX --port 9224 --out-dir DIR` 或 `node SCRIPT item --key KEY --url JD_URL --carousel-limit 8`。依赖 Chrome 登录态 CDP 和支持全局 fetch/WebSocket 的 Node，OCR 另需 rapidocr。它产候选/详情 JSON 和 top/mid/carousel 截图，只采京东，不自动采 SMZDM、淘天或完成同 SKU 判定与最终比价。搜索分块有家电品牌硬编码，不能未经复核推广到服饰。这里只记录方法接口，不运行或分发该脚本。

历史材料 under-sink-hot-ro-water-purifier/tmp/jd-price-hunter/colmo_rc119_self.json 记录 2026-05-08 京东 SKU100135346892、COLMO RC119、六张轮播和价格片段。多个金额不能直接取最低。它是净水器材料，与安踏候选不匹配，也不是 Familiar 运行记录，页面/图片再分发许可未知，故未复制。

研究曾实际打开 https://www.smzdm.com/p/184926490/ ，仅显示“安全检测中”。型号、日期、店铺和券价未核实。scope-search-smzdm-20261104.json 是搜索留档，只含原帖线索，“凑单200、返50红包”是第三方主张，不能作价格详情或抵现计算。指定京东示例 https://item.jd.com/100146079413.html 打开失败，方法把它用于凯度 TRpro，不得与安踏拼接。

以上外部查阅结果是本次工作分配中提供的研究记录，本次适配器实施未重新打开外部页面或重新审计远端许可。没有可公开的同 SKU 输入、截图或运行录像。代码许可、SMZDM 风控、当前同 SKU 页面、地区/会员/券资格、真实同版本 Familiar 输出与连续实录仍阻塞。没有安装依赖、修改网络或操作手机。

本包独立编写的本地适配器用标准库执行校验，不承诺取代上游采集器。现有研究材料只用于 audit-materials 边界实跑；其哈希证明读取的版本，不证明商品价格或授权。对应 runs/*.json 保留命令、脚本哈希和明确验证范围，fixture 和录像仍为 null。
