# 问题报告上传预签名网关（ops/report_intake）

Familiar 的「生成问题报告」原本只在本地留档。这个目录是**服务端那半边**：阿里云函数计算
FC 3.0 上的一个 HTTP 函数，只干一件事——校验报告元信息，然后用 **RAM 角色临时凭证**签一个
**60 秒有效**的 OSS `PUT` 预签名 URL 给客户端。函数本身不接收、不落盘、不转发报告正文。

| 文件 | 作用 |
|---|---|
| `handler.py` | FC 3.0 HTTP 函数入口 `handler.handler`，纯标准库（V4 签名用 `hashlib`/`hmac` 手写） |
| `s.yaml` | Serverless Devs 部署模板（`fc3` 组件） |
| `test_handler.py` | 本地单测（stdlib `unittest`，pytest 也能跑） |
| `.fcignore` | 部署时排除测试与缓存 |

客户端对接方是 Core（`reports.create` / `reports.upload`），入口地址从环境变量
`PAM_REPORT_UPLOAD_URL` 读，值为 `https://<触发器域名>/presign`。

---

## 1. 请求契约

`POST /presign`，`Content-Type: application/json`，请求体：

| 字段 | 类型 | 校验 |
|---|---|---|
| `report_id` | string | 必填。白名单 `rep_[0-9a-f]{12}`（Core 的 `new_id("rep")` 格式）。正则里不含 `/`、`\`、`.`，路径穿越进不来 |
| `app_version` | string | 必填。`[A-Za-z0-9][A-Za-z0-9._+-]{0,63}` |
| `platform` | string | 同上（现网取值 `macos` / `windows` / `android` / `ios` / `web` / `core`） |
| `size_bytes` | int | 必填。`0 < size_bytes <= 20 * 1024 * 1024`，即 20 MB 硬顶 |
| `sha256` | string | 必填。64 位**小写**十六进制，即 `report.zip` 的 sha256 |

响应 `200`：

```json
{
  "upload_url": "https://familiar-reports.oss-cn-hangzhou.aliyuncs.com/reports/2026/12/16/rep_0123456789ab.zip?x-oss-additional-headers=content-length&…&x-oss-signature=…",
  "expires_in": 60,
  "object_key": "reports/2026/12/16/rep_0123456789ab.zip"
}
```

对象键固定 `reports/YYYY/MM/DD/<report_id>.zip`（**UTC** 日期，与服务端 `x-oss-date` 同一天；
URL 签发和跨零点各只算一次，所以不会出现 `x-oss-date` 与路径不同天）。

错误码（HTTP 状态 + 稳定 `code`，`message` 只给开发看）：

| 状态 | `code` | 触发条件 |
|---|---|---|
| 400 | `invalid_event` | 事件本身不是 JSON 对象（本地 `s invoke` 手滑） |
| 400 | `invalid_json` | 请求体空 / 非 JSON / 非对象 / base64 解不开 |
| 400 | `missing_field` | 五个字段任一缺失或空串 |
| 400 | `invalid_report_id` | 不符 `rep_[0-9a-f]{12}`（含路径穿越、大写、超长） |
| 400 | `invalid_size` | 非正整数 / 布尔 / 字符串 |
| 413 | `size_too_large` | `size_bytes > 20 MiB` |
| 400 | `invalid_sha256` | 非 64 位小写十六进制 |
| 400 | `invalid_meta` | `app_version` / `platform` 含空白、控制字符或超 64 位 |
| 404 | `not_found` | 路径不是 `/presign` |
| 405 | `method_not_allowed` | 非 `POST`（带 `Allow: POST`） |
| 429 | `rate_limited` | 单 IP 60 秒窗口内超限（带 `Retry-After: 60`） |
| 500 | `server_not_configured` | 运行时缺凭证或 `OSS_BUCKET`/`OSS_REGION`（部署问题，绝不给客户端签发空签名 URL） |

### 钉死的两个头

预签名把 `content-type: application/zip` 与 `content-length: <size_bytes>` 一起签进
CanonicalRequest（`content-length` 还显式列进 `x-oss-additional-headers`）。所以客户端 PUT 时
必须：

- `Content-Type: application/zip`（多一个 `; charset=` 都会变 `SignatureDoesNotMatch`）；
- 实际发送的字节数**等于**声明过的 `size_bytes`（否则 OSS 侧签名校验直接失败）。

签名算法是 OSS V4（`OSS4-HMAC-SHA256`），实现与官方 `oss2` 2.19.1 的 `ProviderAuthV4` 逐字节一致，
`test_handler.py` 里的两条参考向量就是用 `oss2` 算出来后固化进来的（不引入 `oss2` 依赖）。

### 为什么没有 CORS

调用方是 Core（服务端，本机/常开主机上的 Python），不是浏览器；不加 CORS 头，避免多一条
可被任意网页跨域打通的入口。

---

## 2. 凭证：只用运行时环境变量 / RAM 角色，仓库里零密钥

`handler.py` 的 `_credentials()` 按顺序读**环境变量**，不读文件、不读配置、不接受请求里带凭证：

1. `ALIBABA_CLOUD_ACCESS_KEY_ID` / `ALIBABA_CLOUD_ACCESS_KEY_SECRET` / `ALIBABA_CLOUD_SECURITY_TOKEN`
   —— FC 给函数绑定**函数角色**后注入并自动轮换的 RAM 角色临时凭证，这是推荐路径；
2. `OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET` / `OSS_SECURITY_TOKEN` —— 只在没配角色时应急，
   需要手工在函数环境变量里设，且应尽快换回角色。

带 STS token 时函数会把 `x-oss-security-token` 放进签名 URL 的 query，客户端不需要额外带头。

### RAM 角色与最小权限

角色信任策略（让 FC 服务代角色）：

```json
{
  "Version": "1",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Service": "fc.aliyuncs.com"},
      "Action": "sts:AssumeRole"
    }
  ]
}
```

角色权限策略（只允许往 `reports/` 前缀写，不给读、不给删、不给列）：

```json
{
  "Version": "1",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["oss:PutObject"],
      "Resource": ["acs:oss:*:*:familiar-reports/reports/*"]
    }
  ]
}
```

> 单对象上传不需要 `oss:ListObjects` / `oss:GetBucketInfo`。预签名 PUT 走的是 OSS 自己的
> 签名校验，函数并不发起 OSS 调用，所以角色不需要任何读权限。

---

## 3. 对象键与 OSS 生命周期（30 天 / 90 天）

报告是用户数据，只保留有限期：**入库 30 天后转低频（IA）**降本，**90 天后自动删除**。一条规则
同时带 `Transition` 与 `Expiration`，作用域只到 `reports/` 前缀。

`ops/report_intake/lifecycle.xml`（放在本目录，只作部署输入，不影响函数代码）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<LifecycleConfiguration>
  <Rule>
    <ID>familiar-reports-30-90</ID>
    <Prefix>reports/</Prefix>
    <Status>Enabled</Status>
    <Transition>
      <Days>30</Days>
      <StorageClass>IA</StorageClass>
    </Transition>
    <Expiration>
      <Days>90</Days>
    </Expiration>
  </Rule>
</LifecycleConfiguration>
```

一键下发（ossutil 2.x）：

```bash
ossutil api put-bucket-lifecycle \
  --bucket familiar-reports \
  --lifecycle-configuration file://ops/report_intake/lifecycle.xml
# 核对
ossutil api get-bucket-lifecycle --bucket familiar-reports
```

ossutil 1.x 等价命令：`ossutil lifecycle --method put oss://familiar-reports ./lifecycle.xml`。

两点约定：

- 生命周期按对象的**最后修改时间**算，报告写完就不再动，所以 30/90 天就是「从上传起算」；
- 想改保留期只改这里的数字并重跑上面一条命令，不要改 `handler.py`。

---

## 4. 部署（一键）

```bash
# 0) 前置：npm i -g @serverless-devs/s；本机配好 RAM 用户（只给 FC 部署权限，别给 OSS 读写）
cd ops/report_intake
s config add --AccessKeyID "$ALIYUN_DEPLOY_AK" --AccessKeySecret "$ALIYUN_DEPLOY_SK" -a default

# 1) 改 s.yaml 里的 bucket 与 role（role 换成 acs:ram::<账号ID>:role/familiar-report-intake）
# 2) 部署
s deploy -y
```

部署输出里有 HTTP 触发器的公网地址（形如
`https://familiar-report-intake-xxxxxx.cn-hangzhou.fcapp.run`）。核心侧只需在服务环境里写：

```
PAM_REPORT_UPLOAD_URL=https://familiar-report-intake-xxxxxx.cn-hangzhou.fcapp.run/presign
```

只改代码不动配置时用 `s deploy --function code -y`（秒级），只改环境变量/触发器用
`s deploy --function config -y`。

### 上线验收（三条，全部要过）

```bash
BASE=https://familiar-report-intake-xxxxxx.cn-hangzhou.fcapp.run
SIZE=$(head -c 1024 /dev/zero > /tmp/probe.zip; stat -f%z /tmp/probe.zip)
SHA=$(shasum -a 256 /tmp/probe.zip | cut -d' ' -f1)

# 1) 正常签发
RESP=$(curl -sS -X POST "$BASE/presign" -H 'content-type: application/json' -d "{
  \"report_id\":\"rep_0123456789ab\",\"app_version\":\"0.6.2\",\"platform\":\"macos\",
  \"size_bytes\":$SIZE,\"sha256\":\"$SHA\"}")
echo "$RESP"
URL=$(python3 -c 'import json,sys;print(json.load(sys.stdin)["upload_url"])' <<<"$RESP")

# 2) 用返回的 URL 真传一次（200 且 Content-Type / Content-Length 与签名一致）
curl -sS -X PUT "$URL" -H 'Content-Type: application/zip' --data-binary @/tmp/probe.zip -o /dev/null -w '%{http_code}\n'

# 3) 超 20 MB 必须被拒（413），路径穿越必须被拒（400 invalid_report_id）
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/presign" -H 'content-type: application/json' \
  -d '{"report_id":"rep_0123456789ab","app_version":"0.6.2","platform":"macos","size_bytes":20971521,"sha256":"'"$SHA"'"}'
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/presign" -H 'content-type: application/json' \
  -d '{"report_id":"rep_0123456789ab/../../x","app_version":"0.6.2","platform":"macos","size_bytes":1024,"sha256":"'"$SHA"'"}'
```

`upload_url` 有效期 60 秒，验收脚本里签发完要马上 PUT；过期后 OSS 回
`RequestTimeTooSkewed` / `AccessDenied`，重新打一次 `/presign` 即可（客户端契约也是失败可重试）。

---

## 5. 本地测试

```bash
cd ops/report_intake && python3 -m pytest test_handler.py -q   # 需要 pytest
cd ops/report_intake && python3 -m unittest test_handler -v     # 零依赖，只有标准库
```

覆盖：签发成功（域名/路径/对象键/`expires_in=60`/两个钉死的头）、V4 签名与 `oss2` 参考向量
逐字节一致、20 MB 边界放行与 21 MB 拦截、18 种非法 `report_id`（含路径穿越）拦截、`sha256`
与 `app_version`/`platform` 拦截、缺字段/空体/非法 JSON 拦截、404/405 路由、单 IP 限速与
`Retry-After`、缺凭证返回 500、以及「源码里没有 AK 字面量」的扫描用例。

---

## 6. 运维须知

- **限速是每实例的**：计数在函数进程内存里（`_rate_hits`），FC 多实例/冷启动各自一份，所以
  它是「挡住把接口当免费签名机刷」的底线，不是精确配额。要严格配额，在自定义域名上挂 WAF
  限流规则或 API 网关流控，别改函数里的阈值去凑。环境变量 `REPORT_RATE_LIMIT_PER_MINUTE`
  （默认 10，窗口固定 60 秒）只为临时调宽/收紧。
- **日志**：每次签发打一行 `签发预签名 URL report_id=… platform=… app_version=… size=… object_key=…`，
  不含任何凭证与报告内容。报错走 `log.error`，按 `code` 分类统计即可（`server_not_configured`
  应该恒为 0，出现就是角色或环境变量被改坏）。
- **超时 10 秒**：函数只做纯计算（一次 HMAC 链），正常 <10 ms。真慢到超时一般是 FC 拉不到
  角色凭证，看日志里的 `server_not_configured`。
- **扩容**：`instanceConcurrency: 20`；报告是低频事件，不要开预留实例。
- **不要**把 `size_bytes` 上限抬到 20 MB 以上就完事——客户端的打包上限、OSS 生命周期、
  这层的硬顶是同一组数字，改一处就要三处一起改。
