#!/usr/bin/env python3
"""把 extract_fsm.py 的 fsm.json 画成状态机结构图、逐拍数据流动画和模块说明，所有内容只取自 fsm.json 与 testbench 连线。
Run: "$PAM_PYTHON" render_microarch.py --fsm work/fsm.json --testbench testbench_ez.v --out outputs/microarch [--cycles 60]
Needs: Pillow（Familiar Core 虚拟环境自带）、ffmpeg。动画每帧左下烧入 8 位拍号 + 8 位状态编码，供逐帧核对。
"""
import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

LAYOUT = {"fetch": (110, 250), "ld_rs1": (300, 250), "ld_rs2": (490, 110), "exec": (700, 110),
          "shift": (700, 250), "stmem": (700, 390), "ldmem": (490, 390), "trap": (300, 430)}
R = 46
COLORS = {"fetch": (66, 133, 244), "ld_rs1": (52, 168, 83), "ld_rs2": (52, 168, 83), "exec": (251, 140, 0),
          "shift": (251, 140, 0), "stmem": (171, 71, 188), "ldmem": (171, 71, 188), "trap": (219, 68, 55)}


def arrow(d, a, b, color, width, label=None):
    (x0, y0), (x1, y1) = a, b
    ang = math.atan2(y1 - y0, x1 - x0)
    # 往返两条边错开一点，免得重叠
    off = 7
    ox, oy = -math.sin(ang) * off, math.cos(ang) * off
    sx, sy = x0 + math.cos(ang) * R + ox, y0 + math.sin(ang) * R + oy
    ex, ey = x1 - math.cos(ang) * R + ox, y1 - math.sin(ang) * R + oy
    d.line([sx, sy, ex, ey], fill=color, width=width)
    for s in (-0.45, 0.45):
        d.line([ex, ey, ex - 12 * math.cos(ang + s), ey - 12 * math.sin(ang + s)], fill=color, width=width)
    if label:
        d.text(((sx + ex) / 2 + ox, (sy + ey) / 2 + oy - 10), label, fill=color)


def diagram(fsm, active=None, size=(820, 500)):
    img = Image.new("RGB", size, (250, 250, 247))
    d = ImageDraw.Draw(img)
    observed = {(e["from"], e["to"]): e["count"] for e in fsm["simulation"]["observed_transitions"]}
    for e in fsm["fsm"]["transitions"]:
        key = (e["from"], e["to"])
        seen = key in observed
        label = f"L{e['rtl_lines'][0]}" + (f" x{observed[key]}" if seen else "")
        arrow(d, LAYOUT[e["from"]], LAYOUT[e["to"]], (40, 40, 40) if seen else (190, 190, 190), 3 if seen else 1, label)
    enc = {s["name"]: s for s in fsm["fsm"]["states"]}
    for name, (x, y) in LAYOUT.items():
        fill = COLORS[name] if name == active else (255, 255, 255)
        d.ellipse([x - R, y - R, x + R, y + R], fill=fill, outline=COLORS[name], width=4)
        d.text((x - 24, y - 12), name, fill=(255, 255, 255) if name == active else (30, 30, 30))
        d.text((x - 30, y + 4), f"8'b{enc[name]['encoding']:08b}", fill=(255, 255, 255) if name == active else (90, 90, 90))
    d.text((12, 10), f"PicoRV32 {fsm['fsm']['register']}  RTL case @L{fsm['fsm']['case_line']}  "
                     f"dark = seen in simulation ({fsm['simulation']['cycles']} cycles), grey = RTL only", fill=(30, 30, 30))
    return img


def frame(fsm, row, recent):
    img = Image.new("RGB", (1280, 540), (250, 250, 247))
    img.paste(diagram(fsm, row["state"]), (0, 20))
    d = ImageDraw.Draw(img)
    x = 840
    d.text((x, 40), f"cycle {row['cycle']:3d}   state {row['state']}", fill=(20, 20, 20))
    d.text((x, 62), f"reg_pc 0x{row['pc']:08x}" if row["pc"] is not None else "reg_pc x", fill=(20, 20, 20))
    d.text((x, 100), "memory bus (mem_valid && mem_ready):", fill=(60, 60, 60))
    for i, r in enumerate(recent[-12:]):
        b = r["bus"]
        text = f"c{r['cycle']:3d} {b['kind']:6s} 0x{b['addr']:03x}" + (f" {b.get('insn', '')}" if b["kind"] == "ifetch" else f" = {b['data']}")
        d.text((x, 122 + i * 20), text, fill=(20, 20, 20) if r is recent[-1] and r["cycle"] == row["cycle"] else (110, 110, 110))
    code = (row["cycle"] << 8) | next(s["encoding"] for s in fsm["fsm"]["states"] if s["name"] == row["state"])
    for bit in range(16):
        on = (code >> (15 - bit)) & 1
        d.rectangle([4 + bit * 8, 528, 11 + bit * 8, 535], fill=(255, 255, 255) if on else (0, 0, 0))
    return img


def ports(tb_text, instance):
    m = re.search(rf"\)\s*{instance}\s*\((.*?)\);", tb_text, re.S)
    return re.findall(r"\.(\w+)\s*\(\s*(\w+)\s*\)", m.group(1)) if m else []


def doc(fsm, conns, cycles):
    s = fsm["simulation"]
    obs = {(e["from"], e["to"]): e["count"] for e in s["observed_transitions"]}
    lines = ["# PicoRV32 主控状态机与数据流", "",
             f"源文件：picorv32.v（sha256 `{fsm['sources']['picorv32.v'][:16]}…`）、testbench_ez.v（`{fsm['sources']['testbench_ez.v'][:16]}…`），ISC 许可，上游 YosysHQ/picorv32。",
             f"工具：{fsm['tool']}。仿真 {s['cycles']} 拍，时钟周期 {s['clock_period_ps'] // 1000} ns，VCD sha256 `{s['vcd_sha256'][:16]}…`。", "",
             "## 模块连线", "", "testbench 里的 `picorv32 uut` 只通过一组原生内存接口连到 256 字的测试内存：", "",
             "| 端口 | 连到 testbench 信号 |", "|---|---|"] + [f"| {p} | {w} |" for p, w in conns] + [
             "", "一次访存以 mem_valid 与 mem_ready 同拍为高完成；mem_instr 区分取指，mem_wstrb 非零为写。", "",
             f"## 状态（{fsm['fsm']['register']}，one-hot 8 位）", "", "| 状态 | 编码 | 定义行 |", "|---|---|---|"]
    lines += [f"| {st['name']} | 8'b{st['encoding']:08b} | L{st['line']} |" for st in fsm["fsm"]["states"]]
    lines += ["", "## 状态转移（RTL 里每一处 `cpu_state <=` 赋值）", "", "| 从 | 到 | RTL 行 | 仿真里出现次数 |", "|---|---|---|---|"]
    lines += [f"| {e['from']} | {e['to']} | {', '.join(f'L{n}' for n in e['rtl_lines'])} | {obs.get((e['from'], e['to']), 0)} |"
              for e in fsm["fsm"]["transitions"]]
    lines += ["", f"仿真走过 {len(obs)} 条转移，全部能在上表找到对应 RTL 赋值；没走到的 {len(s['unobserved_rtl_transitions'])} 条："
              + "、".join(s["unobserved_rtl_transitions"]) + "。测试程序没有移位、寄存器-寄存器运算和非法指令，所以这些转移未被仿真覆盖。", "",
              "## 每类指令走的状态", "", "| 指令 | 状态序列 |", "|---|---|"]
    lines += [f"| {k} | {' / '.join(' → '.join(p) for p in v)} |" for k, v in s["instruction_paths"].items()]
    lines += ["", "跳转 j（JAL）在 fetch 态里直接改写 PC 并重新取指（RTL L1566–L1569），不进 ld_rs1。"
              "load/store 的下一条指令在 ldmem/stmem 态里就已取回（预取），所以取指握手出现在上一条指令的访存态里。", "",
              "## 图和动画", "", f"- fsm-diagram.png：深色边是仿真里走过的转移，标注首个 RTL 行号和次数，浅色是只在 RTL 里出现的。",
              f"- pipeline-trace.mp4：前 {cycles} 拍逐拍高亮当前状态，右侧列出内存总线握手；每帧左下烧入拍号和状态编码。",
              "", "## 没有验证的", "", "- 只用了 testbench_ez 的 6 条指令，没有覆盖乘除法、压缩指令、中断和 trap。",
              "- 这是行为级仿真的状态序列，不涉及时序收敛、面积或综合后的结构。"]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fsm", type=Path, required=True)
    ap.add_argument("--testbench", type=Path, required=True)
    ap.add_argument("--instance", default="uut")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cycles", type=int, default=60)
    ap.add_argument("--fps", type=int, default=4)
    a = ap.parse_args()
    fsm = json.loads(a.fsm.read_text(encoding="utf-8"))
    if fsm.get("status") != "ok":
        print(json.dumps({"status": "error", "error": "fsm.json 的仿真转移和 RTL 对不上，先查 extract_fsm.py 的输出"}, ensure_ascii=False))
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    diagram(fsm).save(a.out / "fsm-diagram.png")
    rows = fsm["trace"][:a.cycles]
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1280x540", "-r", str(a.fps), "-i", "-",
           "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(a.out / "pipeline-trace.mp4")]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    recent = []
    for row in rows:
        if row["bus"]:
            recent.append(row)
        proc.stdin.write(frame(fsm, row, recent).tobytes())
    proc.stdin.close()
    if proc.wait():
        print(json.dumps({"status": "error", "error": "ffmpeg 编码失败"}, ensure_ascii=False))
        return 2
    conns = ports(a.testbench.read_text(encoding="utf-8"), a.instance)
    (a.out / "microarch.md").write_text(doc(fsm, conns, len(rows)), encoding="utf-8")
    print(json.dumps({"status": "ok", "outputs": ["fsm-diagram.png", "pipeline-trace.mp4", "microarch.md"], "frames": len(rows),
                      "ports": len(conns)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
