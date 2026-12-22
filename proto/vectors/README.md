# 三端共用的规则用例

同一条规则 Core、web、Android（以后还有 macOS）各写一份时，用例只写一份，放在这里；各端单测直接读这个文件逐条断言。三端以后谁改分叉了，谁的单测就红。

## 文件

每条规则一个文件：`proto/vectors/<规则名>.json`。规则名用小写加下划线，和契约里那条规则说的是同一件事。

```json
{
  "rule": "规则名",
  "contract": "proto/CONTRACT.md 里对应小节的标题",
  "cases": [
    {"name": "这一条在验什么", "input": {"...": "..."}, "expect": "..."}
  ]
}
```

- `input` 是被测纯函数的输入，`expect` 是期望输出。两者的形状由这条规则自己定，在规则文件里保持一致。
- 被测的规则要先抽成纯函数（不读网络、不读界面状态），各端读取器只做三件事：读 JSON、调函数、比较结果。不另写通用读取框架。
- 契约里这条规则旁边写一行「用例：`proto/vectors/<规则名>.json`」。

## 各端怎么读

- web：测试从 `web/` 下跑，读 `../proto/vectors/<规则名>.json`。
- Android：JVM 单测的工作目录是 `android/app`，读 `../../proto/vectors/<规则名>.json`（同 `CredentialHintTest` 的写法，两个相对路径都试一下）。
- Core：`Path(__file__).resolve().parents[2] / "proto" / "vectors" / "<规则名>.json"`。

## 现有规则

| 文件 | 规则 | 哪些端在读 |
|---|---|---|
| `error_text_raw_shown.json` | 错误码的 `message` 哪些直接显示给用户（契约「通用错误码」） | web `test/errors.test.ts`、Android `ErrorTextTest` |
