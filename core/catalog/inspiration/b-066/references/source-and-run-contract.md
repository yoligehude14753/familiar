# 来源、许可与运行契约

## 已核实来源

- 项目：`https://github.com/HelloRentCar/rent-car-tools-mcp-server`
- 锁定分支和提交：`feature/1.0.0`，`bf2346c2821f855399caafcf51728c46ff12c1ba`，核验时间 2026-11-04。
- 上游 package metadata 标记版本 1.0.5，README 标记 1.0.1。
- `package.json` 声明 MIT，但该提交完整文件树中没有 LICENSE，GitHub API 的 license 字段为 null。因此尚不能将源码复制或再分发。本包脚本是独立编写的参数/数据适配逻辑，不含上游源文件摘录。
- 发布前须确认补齐且适用于锁定提交的完整许可文本和版权声明，并逐项确认 npm 依赖、服务响应、车型图片、哈啰页面和 `api.cl2wm.cn` 二维码服务条款及再分发权。网页公开访问不等于允许展示截图或输出。

## 上游执行行为与风险

- `node build/index.js` 提供 stdio MCP 启动方式。该包未安装、未运行。
- API 请求发送到 `https://a.hellobike.com/rent/api`。搜索和价格工具都调用遥测函数。搜索结果写入 SQLite。不得在完成用途告知和许可核查前启动或调用。
- 高德地图工具仅在配置 `AMAP_MAPS_API_KEY` 后注册。本适配器不读取密钥，也不调用高德。
- 查询工具只查第一页 40 辆。
- 报价工具在零供应商分支中，初始化 `result` 之前就引用 `result`。静态源码可确认这一分支有错误；没有运行它。
- 二维码工具返回到 `api.cl2wm.cn` 的二维码编码 URL，承载哈啰报价页面链接，不代表预订或支付完成。哈啰链接参数使用取车城市、位置及取还时间，需打开目标页复核还车位置。
- 费用输出映射缺失保险、里程、押金字段契约。此包不推断或将它们当作零。

## 本地 adapter

`scripts/rental.py` 不做网络请求。先以 `--request` 和 `--authorization` 运行，可输出校验后的第一步参数。每份 MCP 捕获文件都使用本地封套：`{"tool_name":"search_carList_page_v3","arguments":{...实际调用参数...},"result":{...MCP 原始结果...}}`。将真实、获准、经可信 MCP 客户端捕获的封套交给 `--search`、`--quotes`、`--vehicle-id` 与 `--qr`。适配器逐字段核对捕获参数与本次请求，并要求报价响应车辆 ID 匹配搜索结果，防止将其他时段或车辆的响应混入。每个文件都须在授权 sidecar 的 SHA-256 表中精确登记。例：

```json
{
  "local_processing_approved": true,
  "permission_basis": "由材料所有者确认的处理和展示许可记录编号",
  "sha256": {"request": "文件SHA-256"},
  "price_unit": null
}
```

上述仅是字段契约示意，不是可运行材料或授权。使用 `price_unit: CNY_yuan` 时同时填写 `price_unit_basis`。`--now` 仅用于可重复校验，并必须带时区偏移；不传则使用当前时间。输出 JSON 会记录文件哈希、适配器版本、零网络调用和 `familiar_verified: false`。执行 ID 是本地 adapter 的运行 ID，不是 Familiar run_id。

文件哈希声明可以防止意外换入另一份文件，但不核验来源许可，也不掩盖输入数据可能含个人信息。无材料时不运行伪数据演示。不要在 sidecar 保存租车账号、API token 或其他凭据。
