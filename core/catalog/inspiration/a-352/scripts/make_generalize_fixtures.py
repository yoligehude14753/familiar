# 干什么：生成 a-352 泛化组 5 份格式各异的虚构化验报告和请求.md（改自 b2-checkup-trends/generalize/_make_input.py，数字和版式不变）。
# 怎么跑：python3 scripts/make_generalize_fixtures.py --font NotoSansCJKsc-Regular-subset.ttf --out-dir fixtures/generalize [--truth TRUTH.json]
# 需要什么：reportlab；字体只用 Noto Sans CJK SC（SIL OFL 1.1）。--truth 只写核对答案，不得放进 fixtures/。
import argparse, csv, json
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

OUT = None
W, H = A4

# 每项：标准名 -> 每年 (印的名称, 原值文字, 原单位, 参考范围原文)；None 表示当年未查
DATA = {
    2021: {"空腹血糖": ("葡萄糖(空腹)", "5.8", "mmol/L", "3.9-6.1"),
           "糖化血红蛋白": ("糖化血红蛋白", "5.9", "%", "4.0-6.0"),
           "总胆固醇": ("总胆固醇", "5.6", "mmol/L", "<5.20"),
           "LDL-C": ("低密度脂蛋白", "3.6", "mmol/L", "<3.37"),
           "甘油三酯": ("甘油三脂", "1.9", "mmol/L", "0.45-1.70"),
           "肌酐": ("肌酐", "62", "umol/L", "44-133"),
           "eGFR": None,
           "尿酸": ("尿酸", "3OO", "umol/L", "155-357"),
           "血红蛋白": ("血红蛋白", "128", "g/L", "110-150"),
           "TSH": None},
    2022: {"空腹血糖": ("空腹血糖 GLU", "6.0", "mmol/L", "3.9-6.1"),
           "糖化血红蛋白": ("糖化血红蛋白 HbA1c", "6.0", "%", "4.0-6.0"),
           "总胆固醇": ("总胆固醇 TC", "5.40", "mmol/L", "2.80-5.17"),
           "LDL-C": ("低密度脂蛋白胆固醇 LDL-C", "3.50", "mmol/L", "<3.37"),
           "甘油三酯": ("甘油三酯 TG", "1.75", "mmol/L", "0.56-1.70"),
           "肌酐": ("肌酐 Cr（酶法）", "64", "μmol/L", "41-73"),
           "eGFR": ("估算肾小球滤过率 eGFR", "88", "mL/min/1.73m²", "≥90"),
           "尿酸": ("尿酸 UA", "318", "μmol/L", "155-357"),
           "血红蛋白": ("血红蛋白 HGB", "125", "g/L", "115-150"),
           "TSH": ("促甲状腺激素 TSH", "2.80", "mIU/L", "0.27-4.20")},
    2023: {"空腹血糖": ("GLU葡萄糖", "6.30", "mmol/L", "3.90--6.10"),
           "糖化血红蛋白": ("HbA1c糖化血红蛋白", "6.1", "%", "4.0--6.0"),
           "总胆固醇": ("TC总胆固醇", "5.20", "mmol/L", "3.10--5.70"),
           "LDL-C": ("LDL-C低密度脂蛋白胆固醇", "3.30", "mmol/L", "0.00--3.36"),
           "甘油三酯": ("TG甘油三酯", "2.10", "mmol/L", "0.40--1.88"),
           "肌酐": ("CREA肌酐", "68", "μmol/L", "45--84"),
           "eGFR": ("eGFR(CKD-EPI)", "84", "mL/min/1.73m2", ">90"),
           "尿酸": ("UA尿酸", "345", "μmol/L", "150--360"),
           "血红蛋白": ("HGB血红蛋白", "121", "g/L", "115--150"),
           "TSH": ("TSH促甲状腺激素", "3.40", "μIU/mL", "0.35--4.94")},
    2024: {"空腹血糖": ("Glucose (fasting)", "117", "mg/dL", "70-99"),
           "糖化血红蛋白": ("HbA1c (IFCC)", "45", "mmol/mol", "<39"),
           "总胆固醇": ("Total Cholesterol", "193", "mg/dL", "<200"),
           "LDL-C": ("LDL-Cholesterol", "124", "mg/dL", "<130"),
           "甘油三酯": ("Triglycerides", "168", "mg/dL", "<150"),
           "肌酐": ("Creatinine", "0.81", "mg/dL", "0.51-0.95"),
           "eGFR": ("eGFR", "79", "mL/min/1.73m2", ">60"),
           "尿酸": ("Uric Acid", "5.6", "mg/dL", "2.4-5.7"),
           "血红蛋白": ("Haemoglobin", "11.6", "g/dL", "12.0-15.5"),
           "TSH": ("TSH", "4.10", "mIU/L", "0.40-4.00")},
    2025: {"空腹血糖": ("空腹血糖 GLU", "6.6", "mmol/L", "3.9-6.1"),
           "糖化血红蛋白": ("糖化血红蛋白 HbA1c", "6.4", "%", "4.0-6.0"),
           "总胆固醇": ("总胆固醇 TC", "4.86", "mmol/L", "2.80-5.17"),
           "LDL-C": ("低密度脂蛋白胆固醇 LDL-C", "3.05", "mmol/L", "<3.37"),
           "甘油三酯": ("甘油三酯 TG", "1.82", "mmol/L", "0.56-1.70"),
           "肌酐": ("肌酐 Cr（酶法）", "74", "μmol/L", "41-73"),
           "eGFR": ("估算肾小球滤过率 eGFR", "76", "mL/min/1.73m²", "≥90"),
           "尿酸": ("尿酸 UA", "352", "μmol/L", "155-357"),
           "血红蛋白": ("血红蛋白 HGB", "112", "g/L", "115-150"),
           "TSH": ("促甲状腺激素 TSH", "4.90", "mIU/L", "0.27-4.20")},
}
# 真值：统一值、是否超当年范围、趋势（2022-2025 四次逐次升或降）
TRUTH_UNIFIED = {
    "空腹血糖": [5.80, 6.00, 6.30, 6.50, 6.60], "糖化血红蛋白": [5.9, 6.0, 6.1, 6.3, 6.4],
    "总胆固醇": [5.60, 5.40, 5.20, 4.99, 4.86], "LDL-C": [3.60, 3.50, 3.30, 3.21, 3.05],
    "甘油三酯": [1.90, 1.75, 2.10, 1.90, 1.82], "肌酐": [62, 64, 68, 71.6, 74],
    "eGFR": [None, 88, 84, 79, 76], "尿酸": [300, 318, 345, 333.1, 352],
    "血红蛋白": [128, 125, 121, 116, 112], "TSH": [None, 2.80, 3.40, 4.10, 4.90],
}
TRUTH_OUT = {
    "2021": ["总胆固醇", "LDL-C", "甘油三酯"],
    "2022": ["总胆固醇", "LDL-C", "甘油三酯", "eGFR"],
    "2023": ["空腹血糖", "糖化血红蛋白", "甘油三酯", "eGFR"],
    "2024": ["空腹血糖", "糖化血红蛋白", "甘油三酯", "血红蛋白", "TSH"],
    "2025": ["空腹血糖", "糖化血红蛋白", "甘油三酯", "肌酐", "eGFR", "血红蛋白", "TSH"],
}
TRUTH_TREND = {"空腹血糖": "连续上升", "糖化血红蛋白": "连续上升", "总胆固醇": "连续下降", "LDL-C": "连续下降",
               "甘油三酯": "", "肌酐": "连续上升", "eGFR": "连续下降", "尿酸": "", "血红蛋白": "连续下降", "TSH": "连续上升"}
DATES = {2021: "2021-03-12", 2022: "2022-06-08", 2023: "2023-06-21", 2024: "2024-07-15", 2025: "2025-06-10"}


def txt_2021():
    d = DATA[2021]
    lines = ["（手机拍照转文字，社区卫生服务中心化验单，有识别错误）", "",
             "XX市城东社区卫生服务中心  检验报告单", "姓 名:林秀珍(化名)   性别:女  年龄:58岁   门诊号:CD2103-DEMO-0457",
             "送检日期:2021.3.12  标本:血清   ", "项目            结果     单位      参考值",
             "-------------------------------------------"]
    for k in ["空腹血糖", "糖化血红蛋白", "总胆固醇", "甘油三酯", "LDL-C", "肌酐", "尿酸"]:
        n, v, u, r = d[k]
        flag = " ↑" if k in TRUTH_OUT["2021"] else ""
        lines.append(f"{n:<14}{v}{flag:<4}  {u:<9}{r}")
    lines.append("谷丙转氨酶      21       U/L      7-40")
    n, v, u, r = d["血红蛋白"]
    lines.append(f"{n:<14}{v}      {u:<9}{r}")
    lines += ["", "检验者:王**  审核者:李**   本结果仅对此标本负责", "（第2页甲功、肾小球滤过率本次未开单）"]
    (OUT / "2021-03-社区化验单-拍照转文字.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def pdf_table(c, y, rows, x=(50, 230, 320, 410, 500), size=10):
    for row in rows:
        for xi, cell in zip(x, row):
            c.drawString(xi, y, str(cell))
        y -= 18
    return y


def pdf_2022_2025(year, fname, summary):
    d = DATA[year]
    c = canvas.Canvas(str(OUT / fname), pagesize=A4, invariant=1, initialFontName="U")
    c.setTitle(f"市第一人民医院 健康体检报告 {DATES[year]}")
    page = 1
    if summary:
        c.setFont("U", 16); c.drawString(50, H - 60, "市第一人民医院健康管理中心  体检报告（2025 版）")
        c.setFont("U", 10); c.drawString(50, H - 85, f"姓名：林秀珍（化名）  性别：女  体检日期：{DATES[year]}  体检号：SY25-DEMO-0610")
        c.setFont("U", 13); c.drawString(50, H - 120, "一、异常结果汇总")
        c.setFont("U", 10)
        y = pdf_table(c, H - 145, [("项目", "结果", "单位", "参考范围", "提示")] +
                      [(d[k][0], d[k][1], d[k][2], d[k][3], "↓" if k in ("eGFR", "血红蛋白") else "↑")
                       for k in TRUTH_OUT["2025"]])
        c.setFont("U", 13); c.drawString(50, y - 20, "二、总检结论（医生原文）")
        c.setFont("U", 10)
        for i, s in enumerate(["1. 空腹血糖及糖化血红蛋白升高，考虑糖尿病前期，建议内分泌科就诊。",
                               "2. 促甲状腺激素升高，提示亚临床甲状腺功能减退可能，建议复查甲功。",
                               "3. 血红蛋白轻度降低，轻度贫血，建议查明原因。",
                               "4. 甘油三酯升高，建议低脂饮食、规律运动。"]):
            c.drawString(60, y - 45 - i * 18, s)
        c.drawString(50, 40, f"第 {page} 页 / 共 3 页"); c.showPage(); page += 1
    groups = [("血糖", ["空腹血糖", "糖化血红蛋白"]), ("血脂", ["总胆固醇", "甘油三酯", "LDL-C"]),
              ("肾功能", ["肌酐", "eGFR", "尿酸"]), ("血常规（节选）", ["血红蛋白"]), ("甲状腺功能", ["TSH"])]
    total = 3 if summary else 2
    for chunk in (groups[:3], groups[3:]):
        c.setFont("U", 14); c.drawString(50, H - 60, f"市第一人民医院  检验结果明细  {DATES[year]}")
        c.setFont("U", 10)
        y = H - 95
        for g, keys in chunk:
            c.setFont("U", 12); c.drawString(50, y, g); y -= 20; c.setFont("U", 10)
            rows = [("项目", "结果", "单位", "参考范围", "提示")]
            for k in keys:
                n, v, u, r = d[k]
                fl = ("↑" if k not in ("eGFR", "血红蛋白") else "↓") if k in TRUTH_OUT[str(year)] else ""
                rows.append((n, v, u, r, fl))
            y = pdf_table(c, y, rows) - 12
        if chunk is groups[3:]:
            c.drawString(50, y - 10, "注：eGFR 按 CKD-EPI 2021 公式由肌酐估算。")
        c.drawString(50, 40, f"第 {page} 页 / 共 {total} 页"); c.showPage(); page += 1
    c.save()


def csv_2023():
    d = DATA[2023]
    rows = [["报告单号", "检验项目", "项目代码", "结果", "单位", "参考区间", "异常提示", "采样时间", "科室"]]
    extra = [("ALT谷丙转氨酶", "ALT", "18", "U/L", "7--40", ""), ("WBC白细胞", "WBC", "5.6", "10^9/L", "3.5--9.5", "")]
    i = 0
    for k, (n, v, u, r) in d.items():
        code = {"空腹血糖": "GLU", "糖化血红蛋白": "HbA1c", "总胆固醇": "TC", "LDL-C": "LDL-C", "甘油三酯": "TG", "肌酐": "CREA",
                "eGFR": "eGFR", "尿酸": "UA", "血红蛋白": "HGB", "TSH": "TSH"}[k]
        fl = ("H" if k != "eGFR" else "L") if k in TRUTH_OUT["2023"] else ""
        rows.append([f"QZ23062100{31 + i // 4}", n, code, v, u, r, fl, "2023-06-21 08:12", "内分泌科门诊"]); i += 1
        if k == "甘油三酯":
            for e in extra:
                rows.append(["QZ2306210032", e[0], e[1], e[2], e[3], e[4], e[5], "2023-06-21 08:12", "内分泌科门诊"])
    with open(OUT / "2023-06-区中心医院App导出.csv", "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(rows)


def pdf_2024():
    d = DATA[2024]
    c = canvas.Canvas(str(OUT / "2024-07-HK-clinic-lab-report.pdf"), pagesize=A4, invariant=1, initialFontName="U")
    c.setFont("U", 15); c.drawString(50, H - 60, "Victoria Harbour Medical Laboratory (fictional)")
    c.setFont("U", 10)
    c.drawString(50, H - 82, f"Patient: LAM Sau-chun (alias)   Sex: F   Collected: 15 Jul 2024   Lab No: VH24-DEMO-0715")
    y = pdf_table(c, H - 115, [("Test", "Result", "Units", "Reference", "Flag")] +
                  [(d[k][0], d[k][1], d[k][2], d[k][3], ("H" if k not in ("血红蛋白",) else "L") if k in TRUTH_OUT["2024"] else "")
                   for k in d])
    c.drawString(50, y - 10, "HbA1c reported in IFCC units (mmol/mol). eGFR calculated by CKD-EPI 2021.")
    c.drawString(50, 40, "Page 1 of 1"); c.save()


def request():
    (OUT / "请求.md").write_text("""# 用户原话

帮我把我妈这几年的化验单整理一下，下个月去内分泌科复诊要带。

# 按 skill 追问后的答复

- 报告：5 份，2021 年社区医院化验单（只有手机拍照转的文字）、2022 和 2025 年市一院体检 PDF、2023 年区中心医院 App 导出的 CSV、2024 年在香港体检的英文 PDF。
- 本人：林秀珍（化名），1963 年生，女，退休。
- 想看的 10 项：空腹血糖、糖化血红蛋白、总胆固醇、LDL-C、甘油三酯、肌酐、eGFR、尿酸、血红蛋白、TSH。
- 「连续变化」规则：取 2022 到 2025 这 4 次，4 次都有且逐次升高记「连续上升」，逐次降低记「连续下降」，有一次没查记「数据不连续」。2021 年只进表和图，不参与趋势。
- 产出拿去做什么：内分泌科复诊，门诊约 10 分钟，要一张表、一张图、一页问题。
- 单位：不同单位不要换算，原样分开列，标出待我核对的项；报告没印检测方法的，我确认按「报告未注明方法」视为同一方法比较，印了方法的按原文。
- 拍照转文字里看不清的字（比如把 0 认成 O）不要猜，标出来等我对原单。
- 产出：`report.json`（逐项来源、同单位变化、超范围项、待核对项）和一页 `ask-doctor.md`。
- 不要诊断，不要提药。
""", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成 a-352 泛化组虚构化验报告")
    parser.add_argument("--font", required=True, type=Path, help="Noto Sans CJK SC 常规体 TTF")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--truth", type=Path, help="可选核对答案输出，不得在 out-dir 内")
    args = parser.parse_args()
    if "noto" not in args.font.name.lower():
        raise SystemExit("只允许 Noto Sans CJK SC 字体")
    pdfmetrics.registerFont(TTFont("U", str(args.font)))
    OUT = args.out_dir
    OUT.mkdir(parents=True, exist_ok=True)
    txt_2021(); pdf_2022_2025(2022, "2022-06-市一院体检.pdf", False); csv_2023(); pdf_2024()
    pdf_2022_2025(2025, "2025-06-市一院体检.pdf", True); request()
    truth = {"records": sum(1 for y in DATA.values() for v in y.values() if v), "unified": TRUTH_UNIFIED,
             "out_of_range": TRUTH_OUT, "trend": TRUTH_TREND, "not_tested": {"2021": ["eGFR", "TSH"]}}
    if args.truth:
        if args.truth.resolve().parent == OUT.resolve():
            raise SystemExit("真值不得写进 fixtures")
        args.truth.write_text(json.dumps(truth, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("records", truth["records"])
