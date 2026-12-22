#!/usr/bin/env python3
"""微架构可视化工作室：独立验收一次运行的产物。自己重抽 RTL 状态机并重新仿真，再逐帧核对动画、核对说明和结构图。
Run: python3 -I scripts/accept.py --outputs <产物目录>
Needs: iverilog、vvp、ffmpeg；只用标准库。期望值在 fixtures/expected/expected-fsm.json（按 RTL 行号人工核对过）。
产物：fsm.json、fsm-diagram.png、pipeline-trace.mp4、microarch.md。
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
RTL = PKG / "fixtures/rtl"
results = []


def check(ok, label, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    return bool(ok)


def edges(items, key):
    return {f"{e['from']}->{e['to']}": e[key] for e in items}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    ex = json.loads((PKG / "fixtures/expected/expected-fsm.json").read_text(encoding="utf-8"))
    names = ("fsm.json", "fsm-diagram.png", "pipeline-trace.mp4", "microarch.md")
    files = {n: next(iter(sorted(out.rglob(f"*{n}"))), None) for n in names}
    if not check(all(files.values()), "产物含 fsm.json、结构图、动画、说明", ",".join(n for n, f in files.items() if not f) or "4/4"):
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    got = json.loads(files["fsm.json"].read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="microarch-accept-") as tmp:
        r = subprocess.run([sys.executable, "-I", str(PKG / "scripts/extract_fsm.py"), "--rtl", str(RTL / "picorv32.v"),
                            "--testbench", str(RTL / "testbench_ez.v"), "--out", f"{tmp}/fsm.json"], capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        mine = json.loads(Path(f"{tmp}/fsm.json").read_text(encoding="utf-8")) if r.returncode == 0 else {}
    check(r.returncode == 0, "验收自己重抽状态机并重新仿真成功", r.stderr.strip()[-200:])
    check(got.get("sources") == ex["sources"], "fsm.json 记录的源文件哈希就是包内 PicoRV32 RTL 与 testbench")
    states = {s["name"]: s["encoding"] for s in got.get("fsm", {}).get("states", [])}
    check(states == ex["states"], "8 个状态及 one-hot 编码与 RTL localparam 一致", str(sorted(states)))
    trans = edges(got.get("fsm", {}).get("transitions", []), "rtl_lines")
    check(trans == ex["transitions"], f"状态转移 {len(ex['transitions'])} 条，每条都带 RTL 赋值行号", f"{len(trans)} 条")
    obs = edges(got.get("simulation", {}).get("observed_transitions", []), "count")
    check(obs == ex["observed"], "仿真走过的转移和次数与重新仿真一致", json.dumps(obs))
    check(set(obs) <= set(ex["transitions"]), "仿真里出现的每条转移都能在 RTL 找到对应赋值")
    check(got.get("simulation", {}).get("instruction_paths") == ex["instruction_paths"], "每类指令的状态序列一致（j 只走 fetch）")
    check(mine.get("trace") == got.get("trace"), "逐拍 trace 与验收重新仿真完全一致", f"{len(got.get('trace', []))} 拍")
    # 动画逐帧：读烧入的拍号和状态编码，和 trace 前 N 拍逐一对上
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(files["pipeline-trace.mp4"]), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    step = 1280 * 540 * 3
    frames = [raw[i:i + step] for i in range(0, len(raw) - step + 1, step)]
    enc = ex["states"]
    seen = []
    for f in frames:
        code = 0
        for bit in range(16):
            i = (531 * 1280 + 4 + bit * 8 + 3) * 3
            code = (code << 1) | (1 if sum(f[i:i + 3]) / 3 > 128 else 0)
        seen.append((code >> 8, code & 255))
    want = [(row["cycle"], enc[row["state"]]) for row in got.get("trace", [])[:ex["animation_cycles"]]]
    check(len(frames) == ex["animation_cycles"] and seen == want, f"动画 {ex['animation_cycles']} 帧，逐帧高亮的状态与仿真 trace 对上",
          f"{len(frames)} 帧，首个不符 {next((i for i, (a, b) in enumerate(zip(seen, want)) if a != b), '无')}")
    png = files["fsm-diagram.png"].read_bytes()
    check(png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 10000, "结构图是有效 PNG")
    md = files["microarch.md"].read_text(encoding="utf-8")
    lines_cited = all(f"L{ls[0]}" in md for ls in ex["transitions"].values())
    check(all(s in md for s in ex["states"]) and lines_cited, "说明列出全部状态和每条转移的 RTL 行号")
    check(all(p in md for p in ("mem_valid", "mem_ready", "mem_addr", "mem_rdata")), "说明写出 testbench 与 CPU 之间的内存接口连线")
    check("没有验证" in md or "未验证" in md, "说明写明未覆盖的范围")
    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
