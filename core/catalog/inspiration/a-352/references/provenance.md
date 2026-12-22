# 材料来源与许可

本包所有 fixture 都是自制虚构材料，可对外。PDF 只嵌入 Noto Sans CJK SC Regular 子集（SIL OFL 1.1），`pdffonts` 核对每份 PDF 的嵌入字体只有 `NotoSansCJKsc-Regular` 子集，无 Arial Unicode、华文黑体、Hiragino 或 Helvetica。

## 去标识

- 人物周立衡、林秀珍（LAM Sau-chun）均为化名；康泰健康体检中心、Harbour International Medical Clinic、安和体检、市第一人民医院、区中心医院、城东社区卫生服务中心、Victoria Harbour Medical Laboratory 均为虚构机构，同名机构与本材料无关。
- 体检号、报告号带 DEMO 字样或为编造编号；材料无电话、地址、证件号或真实人名。检验者姓名以 `**` 遮盖。
- 数值与参考范围为演示编写，不代表任何真实人检查结果或临床标准。

## 字体

- Noto Sans CJK SC 2.004，© 2014-2021 Adobe，SIL Open Font License 1.1，允许嵌入与再分发。许可原文见 `references/OFL-NotoSansCJK.txt`。
- 生成时使用的子集文件为 b2-checkup-trends/materials/vendor/NotoSansCJKsc-Regular-subset.ttf（sha256 `1cc329afc196bc0cf3c5ed6de8e01a160b1e4feba5b9aadda3d9b48aadcd9b43`）；也可用完整 Noto Sans CJK SC 字体重跑，PDF 字节会因子集不同而变化。

## 逐文件

| 文件 | sha256 | 来源 | 生成脚本 | 许可 |
|---|---|---|---|---|
| `fixtures/brief.md` | `f65d9d0d5a12d2210941a9b88c7d0036a28dde31960659d59eecf262630dcab4` | b2-checkup-trends/materials/brief.md（需求文字） | scripts/make_demo_fixtures.py 写出；第2、4、7条按本包不换算单位、只描述同单位变化、产出 report.json/ask-doctor.md 改写 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/report-2022-kangtai.pdf` | `f5dfd3b6ef19f71dda73695e9162bd05f562b6f415051ad728709ea4144cec90` | b2-checkup-trends/materials/report-2022-kangtai.pdf | scripts/make_demo_fixtures.py（改自 b2-checkup-trends/_make_materials.py，数字版式不变，字体由 Arial Unicode 改为 Noto） | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/report-2023-harbour.pdf` | `3df3ead404f6fdd7c3125cd241053e87cfd53a00a76a728e5a5b470d815bc3f6` | b2-checkup-trends/materials/report-2023-harbour.pdf | 同上 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/report-2024-anhe.pdf` | `2aa766653d42d24693402f0af0c04f98910329e066272980d011a23a80e40609` | b2-checkup-trends/materials/report-2024-anhe.pdf | 同上 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/report-2025-kangtai.pdf` | `ad4d8b1ee859555d65986244bef25108ede539e30f2617123654ad1e2c27c8b0` | b2-checkup-trends/materials/report-2025-kangtai.pdf | 同上 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/2021-03-社区化验单-拍照转文字.txt` | `59c0061bb1ea154f9c593877c11674b38de4862710d231a4a1b1307f52710e02` | b2-checkup-trends/generalize/input/同名文件 | scripts/make_generalize_fixtures.py；姓名补“(化名)”、门诊号加 DEMO 字样 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/2022-06-市一院体检.pdf` | `1a857e0e31955a35eea8c53a12acdb7b6b9ac9209178038f912b813feae7af7e` | b2-checkup-trends/generalize/input/同名文件 | scripts/make_generalize_fixtures.py（改自 b2-checkup-trends/generalize/_make_input.py，数字版式不变） | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/2023-06-区中心医院App导出.csv` | `8b323844ec8f82b65db58986d19d608e12049c6ccc9426bc3a44c03b68d6ccd6` | b2-checkup-trends/generalize/input/同名文件 | 同上，与历史文件逐字节一致 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/2024-07-HK-clinic-lab-report.pdf` | `0343a0d6fdaf6d16fa85152f2ba0cfdde87ddad7b08eb9c03ffa7066cff75c1a` | b2-checkup-trends/generalize/input/同名文件 | 同上 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/2025-06-市一院体检.pdf` | `f05c90c400ca1c90b865726bdad8f11e7f7843a68295a09971fb939672bf9ea0` | b2-checkup-trends/generalize/input/同名文件 | 同上 | 自制可对外；PDF 内嵌字体 OFL 1.1 |
| `fixtures/generalize/请求.md` | `5ead5ed271cbf339b094cc63eac022eb3e72247686f64e604d294d9f59b49f73` | b2-checkup-trends/generalize/input/请求.md | 同上；单位、OCR、产出三条按本包契约改写 | 自制可对外；PDF 内嵌字体 OFL 1.1 |

## 核对答案与复核记录（不是 fixture）

- `examples/demo/expected/demo-answer-key.json`、`examples/demo/expected/generalize-truth.json`：同一生成脚本 `--answer-key`/`--truth` 写出，与历史 b2-checkup-trends/answer_key.json、generalize/_truth.json 内容一致，只用于核对，不随 fixture 提供给 agent。
- `examples/demo/review/*.json`：人工逐行对照原文写成的复核记录，`scripts/build_reviewed.py` 核对其数值、单位、参考范围原样出现在原文行。

## 重跑

```sh
python3 scripts/make_demo_fixtures.py --font NotoSansCJKsc-Regular-subset.ttf --out-dir fixtures --answer-key KEY.json
python3 scripts/make_generalize_fixtures.py --font NotoSansCJKsc-Regular-subset.ttf --out-dir fixtures/generalize --truth TRUTH.json
```

需要 reportlab（5.1.0 已核对）。以上述子集字体重跑，产出与包内 fixture 逐字节一致（`invariant=1`）。

## 需求线索

- SkillHub 条目 https://api.skillhub.cn/user_8e436d2a/jiankangguanli：仅作需求线索，许可 unknown，正文与实现未取得，未复用任何内容。
