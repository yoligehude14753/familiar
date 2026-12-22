# 归档核对清单

- 确认的计划 SHA256：`3271b23b4253d1abccb4c657dfa4e421d5732e18fea8a2074681e72371d9ad51`
- 文件数：整理前 11，整理后 11，移动 9
- 内容哈希守恒：是
- 撤销验证（在副本上执行，整理结果未动）：恢复 11 个文件，路径和哈希全部一致

| 原位置 | 新位置 | 理由 | SHA256 前 12 位 |
|---|---|---|---|
| ColorPick_mac.zip | 安装包/ColorPick_mac.zip | 取色器软件 ColorPick 的 mac 安装包 | ebad3e9e2314 |
| NDA_signed.docx | 合同协议/NDA_signed.docx | 正文是山岚茶饮与小禾工作室的保密协议 | c26ba8ff6881 |
| notes.txt | 留在原地 | 内容是图库会员账号信息，按确认回复留在原地由用户自己处理 | f379ee680d7f |
| 合同终版(2).docx | 合同协议/合同终版(2).docx | 正文是北枝烘焙包装设计服务合同（终版），与合同终版.docx 内容不同，两份都保留、不改名 | 4856ae68ec93 |
| 合同终版.docx | 合同协议/合同终版.docx | 正文是山岚茶饮品牌 VI 设计服务合同（终版），属合同类 | cc9d2c8e2580 |
| 新建 Microsoft Word 文档.docx | 项目资料/新建 Microsoft Word 文档.docx | 正文是竞品调研笔记（林间茶事、青柠研究所、白露茶铺） | 415f367d36f2 |
| 新建文本文档.txt | 留在原地 | 空文件（0 字节），按确认回复留在原地、不删除 | e3b0c44298fc |
| 未命名文档.docx | 报销与流水/未命名文档.docx | 正文是 9-10 月报销单（合计 601.50 元），名字看不出内容 | cefd14aa208a |
| 流水.xlsx | 报销与流水/流水.xlsx | 正文是银行账户交易流水 | 998f4dea2beb |
| 补充协议.docx | 合同协议/补充协议.docx | 正文是山岚茶饮 VI 合同的补充协议 | a6021076442f |
| 需求.docx | 项目资料/需求.docx | 正文是山岚茶饮品牌升级客户需求 | 38dc8859d7d6 |

## 整理后目录

```
notes.txt
合同协议/NDA_signed.docx
合同协议/合同终版(2).docx
合同协议/合同终版.docx
合同协议/补充协议.docx
安装包/ColorPick_mac.zip
报销与流水/未命名文档.docx
报销与流水/流水.xlsx
新建文本文档.txt
项目资料/新建 Microsoft Word 文档.docx
项目资料/需求.docx
```

撤销命令：`python3 -I scripts/archive.py undo --run <本次运行目录>`（按 moves.json 逆序还原，目标被改动时拒绝覆盖）。
