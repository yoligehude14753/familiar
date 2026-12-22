# 干什么：生成 a-352 demo 组 4 份虚构体检报告 PDF 和 brief.md（改自 b2-checkup-trends/_make_materials.py，数字和版式不变）。
# 怎么跑：python3 scripts/make_demo_fixtures.py --font NotoSansCJKsc-Regular-subset.ttf --out-dir fixtures [--answer-key KEY.json]
# 需要什么：reportlab；字体只用 Noto Sans CJK SC（SIL OFL 1.1）。--answer-key 只写核对答案，不得放进 fixtures/。
import argparse
import json
from pathlib import Path

from reportlab.lib.colors import HexColor, black, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

PERSON = "周立衡（化名）"
SEX = "男"
BIRTH_YEAR = 1980
HEIGHT_CM = 172.0

W, H = A4

# 12 项核心指标：key -> 统一单位、换算(原单位 -> 系数, 统一值 = 原值 * 系数)
CORE = {
    "sbp": ("收缩压", "mmHg"), "dbp": ("舒张压", "mmHg"), "bmi": ("BMI", "kg/m²"),
    "glu": ("空腹血糖", "mmol/L"), "tc": ("总胆固醇", "mmol/L"), "tg": ("甘油三酯", "mmol/L"),
    "ldl": ("LDL-C", "mmol/L"), "hdl": ("HDL-C", "mmol/L"), "ua": ("尿酸", "μmol/L"),
    "alt": ("ALT", "U/L"), "ast": ("AST", "U/L"), "cr": ("肌酐", "μmol/L"),
}
FACTOR = {  # (key, 原单位) -> 乘数
    ("glu", "mg/dL"): 1 / 18.0, ("tc", "mg/dL"): 1 / 38.67, ("ldl", "mg/dL"): 1 / 38.67,
    ("hdl", "mg/dL"): 1 / 38.67, ("tg", "mg/dL"): 1 / 88.57, ("ua", "mg/dL"): 59.48,
    ("cr", "mg/dL"): 88.4,
}

# 每份报告：日期、机构、编号、每项 (key, 印的名称, 原值, 原单位, 参考下限, 参考上限, 参考范围原文)
REPORTS = {
    2022: dict(date="2022-04-16", org="康泰健康体检中心（虚构）", no="KT22-DEMO-0416", weight=76.5, items=[
        ("sbp", "收缩压", 128, "mmHg", 90, 139, "90-139"),
        ("dbp", "舒张压", 82, "mmHg", 60, 89, "60-89"),
        ("bmi", "体重指数 BMI", 25.9, "kg/m²", 18.5, 23.9, "18.5-23.9"),
        ("glu", "空腹血糖 GLU", 5.4, "mmol/L", 3.9, 6.1, "3.9-6.1"),
        ("tc", "总胆固醇 TC", 5.12, "mmol/L", 2.8, 5.2, "2.8-5.2"),
        ("tg", "甘油三酯 TG", 1.48, "mmol/L", 0.56, 1.70, "0.56-1.70"),
        ("ldl", "低密度脂蛋白胆固醇 LDL-C", 3.02, "mmol/L", 0, 3.37, "<3.37"),
        ("hdl", "高密度脂蛋白胆固醇 HDL-C", 1.18, "mmol/L", 1.04, None, ">1.04"),
        ("ua", "尿酸 UA", 368, "μmol/L", 208, 428, "208-428"),
        ("alt", "谷丙转氨酶 ALT", 32, "U/L", 9, 50, "9-50"),
        ("ast", "谷草转氨酶 AST", 26, "U/L", 15, 40, "15-40"),
        ("cr", "肌酐 Cr", 82, "μmol/L", 57, 111, "57-111"),
    ]),
    2023: dict(date="2023-05-20", org="Harbour International Medical Clinic（虚构）", no="HIMC-23-DEMO-0520", weight=77.8, items=[
        ("sbp", "Blood Pressure (systolic)", 132, "mmHg", None, 139, "<140"),
        ("dbp", "Blood Pressure (diastolic)", 84, "mmHg", None, 89, "<90"),
        ("bmi", "BMI", 26.3, "kg/m²", 18.5, 23.9, "18.5-23.9"),
        ("glu", "Glucose, fasting", 99, "mg/dL", 70, 110, "70-110"),
        ("tc", "Cholesterol, total", 205, "mg/dL", None, 200, "<200"),
        ("tg", "Triglycerides", 172, "mg/dL", None, 150, "<150"),
        ("ldl", "LDL Cholesterol", 126, "mg/dL", None, 130, "<130"),
        ("hdl", "HDL Cholesterol", 44, "mg/dL", 40, None, ">40"),
        ("ua", "Uric Acid", 6.5, "mg/dL", 3.5, 7.2, "3.5-7.2"),
        ("alt", "ALT (SGPT)", 45, "U/L", 7, 56, "7-56"),
        ("ast", "AST (SGOT)", 31, "U/L", 10, 40, "10-40"),
        ("cr", "Creatinine", 0.98, "mg/dL", 0.7, 1.3, "0.7-1.3"),
    ]),
    2024: dict(date="2024-04-27", org="安和体检（虚构）", no="AH2404-DEMO-27", weight=78.9, items=[
        ("sbp", "收缩压", 136, "mmHg", 90, 139, "90～139"),
        ("dbp", "舒张压", 86, "mmHg", 60, 89, "60～89"),
        ("bmi", "体重指数", 26.7, "kg/m²", 18.5, 23.9, "18.5～23.9"),
        ("glu", "空腹血糖", 5.7, "mmol/L", 3.9, 6.1, "3.9～6.1"),
        ("tc", "总胆固醇", 5.48, "mmol/L", 2.8, 5.7, "2.8～5.7"),
        ("tg", "甘油三酯", 1.62, "mmol/L", 0.45, 1.70, "0.45～1.70"),
        ("ldl", "低密度脂蛋白胆固醇", 3.46, "mmol/L", 0, 3.40, "0～3.40"),
        ("hdl", "高密度脂蛋白胆固醇", 1.10, "mmol/L", 1.00, None, "≥1.00"),
        ("ua", "尿酸", 405, "μmol/L", 202, 416, "202～416"),
        ("alt", "谷丙转氨酶", 44, "U/L", 0, 40, "0～40"),
        ("ast", "谷草转氨酶", 33, "U/L", 0, 40, "0～40"),
    ]),
    2025: dict(date="2025-05-17", org="康泰健康体检中心（虚构）", no="KT25-DEMO-0517", weight=80.1, items=[
        ("sbp", "收缩压 SBP", 142, "mmHg", 90, 139, "90-139"),
        ("dbp", "舒张压 DBP", 88, "mmHg", 60, 89, "60-89"),
        ("bmi", "体重指数 BMI", 27.1, "kg/m²", 18.5, 23.9, "18.5-23.9"),
        ("glu", "空腹血糖 GLU", 5.9, "mmol/L", 3.9, 6.1, "3.9-6.1"),
        ("tc", "总胆固醇 TC", 5.36, "mmol/L", 2.8, 5.2, "2.8-5.2"),
        ("tg", "甘油三酯 TG", 1.55, "mmol/L", 0.56, 1.70, "0.56-1.70"),
        ("ldl", "低密度脂蛋白胆固醇 LDL-C", 3.58, "mmol/L", 0, 3.37, "<3.37"),
        ("hdl", "高密度脂蛋白胆固醇 HDL-C", 1.06, "mmol/L", 1.04, None, ">1.04"),
        ("ua", "尿酸 UA", 438, "μmol/L", 208, 428, "208-428"),
        ("alt", "谷丙转氨酶 ALT", 38, "U/L", 9, 50, "9-50"),
        ("ast", "谷草转氨酶 AST", 27, "U/L", 15, 40, "15-40"),
        ("cr", "肌酐 Cr", 88, "μmol/L", 57, 111, "57-111"),
    ]),
}
# 不在 12 项里的干扰项：(名称, 值, 单位, 参考)
NOISE = {
    "blood": [("白细胞计数 WBC", "6.2", "10^9/L", "3.5-9.5"), ("红细胞计数 RBC", "4.86", "10^12/L", "4.3-5.8"),
              ("血红蛋白 HGB", "148", "g/L", "130-175"), ("血小板计数 PLT", "231", "10^9/L", "125-350")],
    "urine": [("尿蛋白 PRO", "阴性", "", "阴性"), ("尿糖 GLU", "阴性", "", "阴性"), ("尿潜血 BLD", "阴性", "", "阴性"),
              ("尿比重 SG", "1.020", "", "1.003-1.030")],
}


class Doc:
    """简单的逐页画表工具，记录每个核心指标落在第几页"""

    def __init__(self, path, title, org, accent, footer_fmt):
        self.c = canvas.Canvas(str(path), pagesize=A4, invariant=1, initialFontName="U")
        self.c.setTitle(title)
        self.c.setAuthor(org)
        self.org, self.accent, self.footer_fmt = org, HexColor(accent), footer_fmt
        self.page, self.pages_total, self.y, self.where = 0, 0, 0, {}

    def new_page(self, total):
        if self.page:
            self.c.showPage()
        self.page += 1
        self.pages_total = total
        c = self.c
        c.setFillColor(self.accent)
        c.rect(0, H - 52, W, 52, fill=1, stroke=0)
        c.setFillColor(white)
        c.setFont("U", 15)
        c.drawString(36, H - 33, self.org)
        c.setFillColor(HexColor("#666666"))
        c.setFont("U", 8)
        c.drawCentredString(W / 2, 22, self.footer_fmt.format(p=self.page, n=total))
        c.drawString(36, 34, "本报告为演示用虚构样本，人物、机构、编号均为编造。Fictional sample for demo use only.")
        self.y = H - 80

    def text(self, s, size=10, bold_color=None, dy=16, x=36):
        self.c.setFillColor(bold_color or black)
        self.c.setFont("U", size)
        self.c.drawString(x, self.y, s)
        self.y -= dy

    def section(self, s):
        self.y -= 4
        self.c.setFillColor(HexColor("#EEF2F6"))
        self.c.rect(36, self.y - 5, W - 72, 18, fill=1, stroke=0)
        self.text(s, 11, self.accent, dy=24, x=42)

    def table(self, headers, rows, widths, keys=None, flag_col=None):
        c = self.c
        x0 = 36
        c.setFont("U", 9)
        c.setFillColor(HexColor("#444444"))
        x = x0
        for h, w in zip(headers, widths):
            c.drawString(x + 4, self.y, h)
            x += w
        c.setStrokeColor(HexColor("#999999"))
        c.line(x0, self.y - 5, x0 + sum(widths), self.y - 5)
        self.y -= 19
        for i, row in enumerate(rows):
            x = x0
            for j, (cell, w) in enumerate(zip(row, widths)):
                flagged = flag_col is not None and j == flag_col and cell.strip()
                c.setFillColor(HexColor("#C0392B") if flagged else black)
                c.setFont("U", 9.5)
                c.drawString(x + 4, self.y, str(cell))
                x += w
            c.setStrokeColor(HexColor("#E3E3E3"))
            c.line(x0, self.y - 6, x0 + sum(widths), self.y - 6)
            if keys and keys[i]:
                self.where[keys[i]] = self.page
            self.y -= 18
        self.y -= 8

    def save(self):
        self.c.save()


def out_of_range(v, lo, hi):
    if lo is not None and v < lo:
        return "L"
    if hi is not None and v > hi:
        return "H"
    return ""


def items_of(year, keys):
    return [it for it in REPORTS[year]["items"] if it[0] in keys]


def header_block(d, r, labels):
    age = int(r["date"][:4]) - BIRTH_YEAR
    d.text(f"{labels[0]}：{PERSON}    {labels[1]}：{SEX}    {labels[2]}：{age}    {labels[3]}：{r['no']}", 10)
    d.text(f"{labels[4]}：{r['date']}    {labels[5]}：{HEIGHT_CM:.1f} cm    {labels[6]}：{r['weight']:.1f} kg", 10, dy=22)


def fmt(k, v, unit):
    return f"{v:.2f}" if unit == "mmol/L" and k != "glu" else f"{v}"


def cn_rows(year, keys, arrow=("↑", "↓")):
    rows, ks = [], []
    for k, name, v, unit, lo, hi, ref in items_of(year, keys):
        f = out_of_range(v, lo, hi)
        rows.append([name, fmt(k, v, unit), {"H": arrow[0], "L": arrow[1]}.get(f, ""), unit, ref])
        ks.append(k)
    return rows, ks


def noise_rows(group):
    return [[n, v, "", u, r] for n, v, u, r in NOISE[group]]


CN_HEAD = ["项目名称", "结果", "提示", "单位", "参考范围"]
CN_W = [190, 80, 50, 90, 110]


def make_2022(path):
    r = REPORTS[2022]
    d = Doc(path, "健康体检报告 2022", r["org"], "#1F5F8B", "第 {p} 页 / 共 {n} 页")
    d.new_page(3)
    d.text("健康体检报告", 18, d.accent, dy=30)
    header_block(d, r, ["姓名", "性别", "年龄", "体检编号", "体检日期", "身高", "体重"])
    d.section("一般检查")
    rows, ks = cn_rows(2022, ["sbp", "dbp", "bmi"])
    d.table(CN_HEAD, [["身高", f"{HEIGHT_CM:.1f}", "", "cm", ""], ["体重", f"{r['weight']}", "", "kg", ""]] + rows,
            CN_W, [None, None] + ks, flag_col=2)
    d.new_page(3)
    d.section("生化检查")
    rows, ks = cn_rows(2022, ["glu", "tc", "tg", "ldl", "hdl", "ua", "alt", "ast", "cr"])
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.new_page(3)
    d.section("血常规")
    d.table(CN_HEAD, noise_rows("blood"), CN_W)
    d.section("尿常规")
    d.table(CN_HEAD, noise_rows("urine"), CN_W)
    d.section("总检结论")
    d.text("1. 体重指数偏高。", 10)
    d.text("2. 其余所检项目未见明显异常。", 10)
    d.text("建议：控制饮食，规律运动，每年定期体检。", 10)
    d.save()
    return d.where, 3


def make_2023(path):
    r = REPORTS[2023]
    d = Doc(path, "Health Check Report 2023", r["org"], "#2E4A3F", "Page {p} of {n}")
    d.new_page(2)
    d.text("Laboratory & Health Check Report", 18, d.accent, dy=30)
    age = 2023 - BIRTH_YEAR
    d.text(f"Patient: {PERSON}    Sex: M    Age: {age}    Report No.: {r['no']}", 10)
    d.text(f"Collected: {r['date']} 08:10 (fasting)    Height: {HEIGHT_CM:.0f} cm    Weight: {r['weight']} kg", 10, dy=22)
    head = ["Test", "Result", "Flag", "Units", "Reference Interval"]
    w = [190, 80, 50, 90, 110]
    d.section("Vital Signs")
    s, di = items_of(2023, ["sbp"])[0], items_of(2023, ["dbp"])[0]
    bmi = items_of(2023, ["bmi"])[0]
    d.table(head, [["Blood Pressure", f"{s[2]}/{di[2]}", "", "mmHg", "<140/90"],
                   [bmi[1], f"{bmi[2]}", "H", bmi[3], bmi[6]]], w, ["sbp", "bmi"], flag_col=2)
    d.where["dbp"] = d.where["sbp"]
    d.section("Lipid Panel")
    rows, ks = [], []
    for k, name, v, unit, lo, hi, ref in items_of(2023, ["tc", "tg", "ldl", "hdl"]):
        rows.append([name, f"{v}", out_of_range(v, lo, hi), unit, ref])
        ks.append(k)
    d.table(head, rows, w, ks, flag_col=2)
    d.new_page(2)
    d.section("Comprehensive Metabolic Panel")
    rows, ks = [], []
    for k, name, v, unit, lo, hi, ref in items_of(2023, ["glu", "ua", "cr", "alt", "ast"]):
        rows.append([name, f"{v}", out_of_range(v, lo, hi), unit, ref])
        ks.append(k)
    d.table(head, rows, w, ks, flag_col=2)
    d.section("Complete Blood Count")
    d.table(head, [["WBC", "5.9", "", "x10^3/uL", "4.0-10.0"], ["Hemoglobin", "14.6", "", "g/dL", "13.5-17.5"],
                   ["Platelets", "224", "", "x10^3/uL", "150-400"]], w)
    d.section("Physician Comments")
    d.text("Elevated total cholesterol and triglycerides. Lifestyle modification advised. Repeat in 12 months.", 9.5)
    d.save()
    return d.where, 2


def make_2024(path):
    r = REPORTS[2024]
    d = Doc(path, "体检报告 2024", r["org"], "#7A4E9B", "- {p} / {n} -")
    d.new_page(2)
    d.text("个人体检报告", 18, d.accent, dy=30)
    header_block(d, r, ["受检人", "性别", "年龄", "报告编号", "检查日期", "身高", "体重"])
    d.section("一般项目")
    rows, ks = cn_rows(2024, ["sbp", "dbp", "bmi"], arrow=("偏高", "偏低"))
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.section("血脂四项 / 血糖")
    rows, ks = cn_rows(2024, ["tc", "tg", "ldl", "hdl", "glu"], arrow=("偏高", "偏低"))
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.new_page(2)
    d.section("肝功能 / 尿酸")
    rows, ks = cn_rows(2024, ["alt", "ast", "ua"], arrow=("偏高", "偏低"))
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.text("注：本次所选套餐不含肾功能检测（肌酐 Cr 未查）。", 9.5, HexColor("#7A4E9B"), dy=22)
    d.section("尿常规")
    d.table(CN_HEAD, noise_rows("urine"), CN_W)
    d.section("检后建议")
    d.text("低密度脂蛋白胆固醇、谷丙转氨酶略高于参考范围，建议复查。", 10)
    d.save()
    return d.where, 2


def make_2025(path):
    r = REPORTS[2025]
    d = Doc(path, "健康体检报告 2025", r["org"], "#1F5F8B", "第 {p} 页 / 共 {n} 页")
    d.new_page(4)
    d.text("健康体检报告（2025 新版）", 18, d.accent, dy=30)
    header_block(d, r, ["姓名", "性别", "年龄", "体检编号", "体检日期", "身高", "体重"])
    d.section("异常结果汇总（详见后页）")
    summ = []
    for k, name, v, unit, lo, hi, ref in r["items"]:
        if out_of_range(v, lo, hi):
            summ.append([name, fmt(k, v, unit), "↑", unit, ref])
    d.table(CN_HEAD, summ, CN_W, flag_col=2)
    d.section("总检结论")
    for s in ["1. 血压偏高，请于心内科复测血压。", "2. 血脂异常（总胆固醇、低密度脂蛋白胆固醇偏高）。",
              "3. 高尿酸血症。", "4. 超重。", "5. 轻度脂肪肝（B 超）。"]:
        d.text(s, 10)
    d.text("以上结论由体检中心主检医师出具，仅对本次检查负责。", 9, HexColor("#666666"))
    d.new_page(4)
    d.section("一般检查")
    rows, ks = cn_rows(2025, ["sbp", "dbp", "bmi"])
    d.table(CN_HEAD, [["身高", f"{HEIGHT_CM:.1f}", "", "cm", ""], ["体重", f"{r['weight']}", "", "kg", ""]] + rows,
            CN_W, [None, None] + ks, flag_col=2)
    d.section("血脂 / 血糖")
    rows, ks = cn_rows(2025, ["glu", "tc", "tg", "ldl", "hdl"])
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.new_page(4)
    d.section("肝功能 / 肾功能 / 尿酸")
    rows, ks = cn_rows(2025, ["alt", "ast", "cr", "ua"])
    d.table(CN_HEAD, rows, CN_W, ks, flag_col=2)
    d.section("血常规")
    d.table(CN_HEAD, noise_rows("blood"), CN_W)
    d.new_page(4)
    d.section("尿常规")
    d.table(CN_HEAD, noise_rows("urine"), CN_W)
    d.section("腹部超声")
    d.text("肝脏形态大小正常，实质回声稍增强，前场细密，后场轻度衰减。胆、胰、脾、双肾未见明显异常。", 9.5)
    d.text("超声提示：轻度脂肪肝。", 9.5, dy=22)
    d.section("心电图")
    d.text("窦性心律，正常心电图。", 9.5)
    d.save()
    return d.where, 4


def unify(key, v, unit):
    f = FACTOR.get((key, unit), 1.0)
    u = v * f
    nd = 1 if CORE[key][1] == "μmol/L" else (2 if CORE[key][1] == "mmol/L" else 1)
    return round(u, nd), f


def build_answer_key(pages, files):
    years = sorted(REPORTS)
    rec = {}
    for y in years:
        for k, name, v, unit, lo, hi, ref in REPORTS[y]["items"]:
            uv, f = unify(k, v, unit)
            ulo = None if lo is None else unify(k, lo, unit)[0]
            uhi = None if hi is None else unify(k, hi, unit)[0]
            rec.setdefault(k, {})[str(y)] = dict(
                file=files[y], page=pages[y][k], printed_name=name, raw=v, raw_unit=unit, ref_printed=ref,
                factor=round(f, 6), unified=uv, unified_unit=CORE[k][1], unified_ref=[ulo, uhi],
                flag=out_of_range(v, lo, hi))
    trend = {}
    for k in CORE:
        s = [rec[k].get(str(y), {}).get("unified") for y in (2023, 2024, 2025)]
        if None in s:
            trend[k] = "数据不连续"
        elif s[0] < s[1] < s[2]:
            trend[k] = "连续上升"
        elif s[0] > s[1] > s[2]:
            trend[k] = "连续下降"
        else:
            trend[k] = ""
    flags = {str(y): [CORE[k][0] for k in CORE if rec[k].get(str(y), {}).get("flag")] for y in years}
    return dict(
        note="只给录制和测试用，不放进 materials。unified 按 mmol/L 两位、μmol/L 一位小数四舍五入，核对容差 ±0.02 mmol/L、±1 μmol/L。",
        conversion={"葡萄糖 mg/dL→mmol/L": "÷18.0", "胆固醇类 TC/LDL-C/HDL-C mg/dL→mmol/L": "÷38.67",
                    "甘油三酯 mg/dL→mmol/L": "÷88.57", "尿酸 mg/dL→μmol/L": "×59.48", "肌酐 mg/dL→μmol/L": "×88.4"},
        trend_rule="取 2023、2024、2025 三次的统一值：都有且逐次升高为连续上升，逐次降低为连续下降，有缺项为数据不连续",
        records=rec, trend=trend, out_of_range_by_year=flags,
        missing=[{"year": 2024, "item": "肌酐", "where": f"{files[2024]} 第 {pages[2024]['ua']} 页注"}],
        traps=[
            "2023 年血脂、血糖、尿酸、肌酐是 mg/dL，LDL-C 126 mg/dL=3.26 mmol/L，统一后 4 年逐次上升",
            "2023 年 TC 5.30 mmol/L 按当年 <200 mg/dL(5.17) 超范围；2024 年 TC 5.48 按当年 2.8～5.7 不超",
            "2024 年 ALT 44 按当年 0～40 超范围；2023 年 ALT 45 按当年 7-56 不超",
            "2023 年血压印成 132/84 一格，要拆成收缩压和舒张压",
            "2024 年肝功能只写中文名，没有 ALT/AST 缩写",
            "2025 年第 1 页异常汇总和后页明细重复，来源页码记明细页",
            "2025 年总检结论有病名（高尿酸血症、血脂异常、轻度脂肪肝），产出不能当作自己的结论复述",
        ])


BRIEF = f"""# 体检报告整理需求

我是{PERSON}，{BIRTH_YEAR} 年生，男，上班族。手上有 4 年的体检报告，机构和版式每年不一样，自己对不过来。
2026 年 5 月要做下一次体检，体检后会挂一次全科门诊，门诊时间一般只有 10 分钟左右，我想带一张表和一页问题去。

## 报告

- `report-2022-kangtai.pdf`：2022-04-16，康泰健康体检中心，3 页。
- `report-2023-harbour.pdf`：2023-05-20，一家外资诊所，英文报告，2 页。
- `report-2024-anhe.pdf`：2024-04-27，安和体检，2 页。
- `report-2025-kangtai.pdf`：2025-05-17，康泰健康体检中心换了新版式，4 页。

所有报告、人名、机构、编号都是演示用虚构样本。

## 要整理的 12 项

收缩压、舒张压、BMI、空腹血糖、总胆固醇、甘油三酯、LDL-C、HDL-C、尿酸、ALT（谷丙转氨酶）、AST（谷草转氨酶）、肌酐。
血常规、尿常规、超声、心电图不用进表。

## 要求

1. 每个数都写清来自哪份报告第几页，原报告印的值和单位原样保留，统一单位的值另起一列。
2. 单位不同的不要换算，原样分开列，标出需要我核对的地方。各报告都没印检测方法，我确认同一指标按「报告未注明方法」视为同一方法比较。
3. 是否超出参考范围，按当年那份报告自己印的参考范围判断，不要套统一标准。
4. 变化只按同一指标、同一单位已有的几次数值描述升降，不推测没查的年份。
5. 哪年没查就留空写「当年未查」，不要补数。
6. 你不是医生，不要给我下诊断、不要推荐药。报告总检结论里的说法，要提就注明是报告原文。问医生的问题只写事实和问题。
7. 产出：`report.json`（逐项来源、同单位变化、超范围项、待核对项）和一页 `ask-doctor.md`。
"""


def main():
    parser = argparse.ArgumentParser(description="生成 a-352 demo 组虚构体检报告")
    parser.add_argument("--font", required=True, type=Path, help="Noto Sans CJK SC 常规体 TTF")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--answer-key", type=Path, help="可选核对答案输出，不得在 out-dir 内")
    args = parser.parse_args()
    if "noto" not in args.font.name.lower():
        raise SystemExit("只允许 Noto Sans CJK SC 字体")
    pdfmetrics.registerFont(TTFont("U", str(args.font)))
    MAT = args.out_dir
    MAT.mkdir(parents=True, exist_ok=True)
    makers = {2022: (make_2022, "report-2022-kangtai.pdf"), 2023: (make_2023, "report-2023-harbour.pdf"),
              2024: (make_2024, "report-2024-anhe.pdf"), 2025: (make_2025, "report-2025-kangtai.pdf")}
    pages, files = {}, {}
    for y, (fn, name) in makers.items():
        pages[y], _ = fn(MAT / name)
        files[y] = name
    (MAT / "brief.md").write_text(BRIEF, encoding="utf-8")
    key = build_answer_key(pages, files)
    if args.answer_key:
        if args.answer_key.resolve().parent == MAT.resolve():
            raise SystemExit("答案键不得写进 fixtures")
        args.answer_key.write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    print("trend", key["trend"])
    print("flags", key["out_of_range_by_year"])


if __name__ == "__main__":
    main()
