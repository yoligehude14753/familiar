#!/usr/bin/env python3
"""从真实 RTL 抽出主控状态机，并用项目 testbench 仿真出的 VCD 核对每条实际走过的状态转移。
Run: python3 -I extract_fsm.py --rtl picorv32.v --testbench testbench_ez.v --top testbench --out work/fsm.json [--cycles 200]
Needs: iverilog、vvp（Icarus Verilog）。只用标准库；不臆造模块或连线，所有状态和转移都带 RTL 行号。
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SIGNALS = ("cpu_state", "reg_pc", "mem_valid", "mem_instr", "mem_ready", "mem_addr", "mem_rdata", "mem_wstrb", "mem_wdata", "trap")


def fsm_from_rtl(text):
    lines = text.splitlines()
    states = {}
    for i, line in enumerate(lines, 1):
        m = re.match(r"\s*localparam\s+cpu_state_(\w+)\s*=\s*8'b([01]{8})\s*;", line)
        if m:
            states[m.group(1)] = {"encoding": int(m.group(2), 2), "line": i}
    case_line = next(i for i, l in enumerate(lines, 1) if re.match(r"\s*case\s*\(cpu_state\)\s*$", l))
    label_indent = None
    current, edges = None, {}
    for i in range(case_line + 1, len(lines) + 1):
        line = lines[i - 1]
        m = re.match(r"^(\s*)cpu_state_(\w+)\s*:\s*begin", line)
        if m and (label_indent is None or m.group(1) == label_indent):
            label_indent, current = m.group(1), m.group(2)
            continue
        if label_indent is not None and re.match(rf"^{label_indent[:-1]}endcase\b", line) and len(label_indent) > 0:
            break
        for target in re.findall(r"cpu_state\s*<=\s*cpu_state_(\w+)", line):
            if current:
                edges.setdefault((current, target), []).append(i)
    unknown = {s for e in edges for s in e} - set(states)
    if unknown:
        raise SystemExit(f"RTL 里出现未声明的状态: {sorted(unknown)}")
    return states, [{"from": a, "to": b, "rtl_lines": ls} for (a, b), ls in sorted(edges.items())], case_line


def simulate(rtl, tb, top, tmp):
    image = Path(tmp) / "sim.vvp"
    for cmd in (["iverilog", "-g2012", "-s", top, "-o", str(image), str(rtl), str(tb)], ["vvp", "-n", str(image), "+vcd"]):
        r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        if r.returncode:
            raise SystemExit(f"{cmd[0]} 失败: {r.stderr[-500:]}")
    vcd = next(Path(tmp).glob("*.vcd"), None)
    if not vcd:
        raise SystemExit("仿真没有写出 VCD（testbench 需要 +vcd）")
    return vcd, r.stdout


def read_vcd(path, scope_tail):
    ids, scope, values, changes = {}, [], {}, []
    t = 0
    with open(path, encoding="utf-8") as f:
        header = True
        for line in f:
            tok = line.split()
            if not tok:
                continue
            if header:
                if tok[0] == "$scope":
                    scope.append(tok[2])
                elif tok[0] == "$upscope":
                    scope.pop()
                elif tok[0] == "$var":
                    name = tok[4]
                    if ".".join(scope).endswith(scope_tail) and name in SIGNALS and name not in ids.values():
                        ids[tok[3]] = name
                    if len(scope) == 1 and name in ("clk", "resetn"):
                        ids.setdefault(tok[3], name)
                elif tok[0] == "$enddefinitions":
                    header = False
                continue
            c = tok[0][0]
            if c == "#":
                t = int(tok[0][1:])
            elif c == "b" and len(tok) == 2 and tok[1] in ids:
                changes.append((t, ids[tok[1]], tok[0][1:]))
            elif c in "01xz" and tok[0][1:] in ids:
                changes.append((t, ids[tok[0][1:]], c))
    return changes, set(ids.values())


def sample(changes, period_ps, first_ps, cycles):
    # 在时钟下降沿采样：上升沿寄存器刚更新完，值已稳定，不会和同一时刻的更新混在一起
    out, cur, k = [], {}, 0
    times = [first_ps + period_ps // 2 + n * period_ps for n in range(cycles)]
    for at in times:
        while k < len(changes) and changes[k][0] <= at:
            cur[changes[k][1]] = changes[k][2]
            k += 1
        out.append(dict(cur))
    return out


def as_int(v):
    return int(v, 2) if v and set(v) <= {"0", "1"} else None


def decode(word):
    op, rd, f3, rs1, rs2 = word & 0x7F, (word >> 7) & 31, (word >> 12) & 7, (word >> 15) & 31, (word >> 20) & 31
    imm_i = (word >> 20) - (1 << 12) if word >> 31 else word >> 20
    if op == 0x13 and f3 == 0:
        return "addi" if rs1 else "li"
    if op == 0x03:
        return "lw" if f3 == 2 else "load"
    if op == 0x23:
        return "sw" if f3 == 2 else "store"
    if op == 0x6F:
        return "jal" if rd else "j"
    if op == 0x37:
        return "lui"
    return f"op{op:02x}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rtl", type=Path, required=True)
    ap.add_argument("--testbench", type=Path, required=True)
    ap.add_argument("--top", default="testbench")
    ap.add_argument("--instance", default="uut")
    ap.add_argument("--cycles", type=int, default=200, help="复位释放后采样的时钟周期数")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.rtl, a.testbench = a.rtl.resolve(), a.testbench.resolve()
    for tool in ("iverilog", "vvp"):
        if not shutil.which(tool):
            print(json.dumps({"status": "error", "error": f"缺 {tool}"}, ensure_ascii=False))
            return 2
    rtl_text = a.rtl.read_text(encoding="utf-8")
    states, static_edges, case_line = fsm_from_rtl(rtl_text)
    with tempfile.TemporaryDirectory(prefix="microarch-") as tmp:
        vcd, stdout = simulate(a.rtl, a.testbench, a.top, tmp)
        changes, found = read_vcd(vcd, a.instance)
        vcd_sha = hashlib.sha256(vcd.read_bytes()).hexdigest()
    missing = set(SIGNALS) - found
    if missing:
        print(json.dumps({"status": "error", "error": f"VCD 里找不到 {a.instance} 的信号 {sorted(missing)}"}, ensure_ascii=False))
        return 2
    clk = [t for t, n, v in changes if n == "clk" and v == "1"]
    period = clk[1] - clk[0]
    by_code = {v["encoding"]: k for k, v in states.items()}
    # 复位释放后第一个 fetch 开始计
    raw = sample(changes, period, clk[0], (clk[-1] - clk[0]) // period)
    start = next(i for i, s in enumerate(raw) if s.get("resetn") == "1")
    trace = []
    for n, s in enumerate(raw[start:start + a.cycles]):
        st = by_code.get(as_int(s.get("cpu_state")))
        if st is None:
            print(json.dumps({"status": "error", "error": f"第 {n} 拍 cpu_state={s.get('cpu_state')} 不是声明过的编码"}, ensure_ascii=False))
            return 2
        hs = s.get("mem_valid") == "1" and s.get("mem_ready") == "1"
        bus = None
        if hs:
            kind = "ifetch" if s.get("mem_instr") == "1" else ("write" if as_int(s.get("mem_wstrb")) else "read")
            data = as_int(s.get("mem_rdata") if kind != "write" else s.get("mem_wdata"))
            bus = {"kind": kind, "addr": as_int(s.get("mem_addr")), "data": data}
            if kind == "ifetch" and data is not None:
                bus["insn"] = decode(data)
        trace.append({"cycle": n, "state": st, "pc": as_int(s.get("reg_pc")), "bus": bus})
    observed = {}
    for x, y in zip(trace, trace[1:]):
        if x["state"] != y["state"]:
            observed[(x["state"], y["state"])] = observed.get((x["state"], y["state"]), 0) + 1
    static = {(e["from"], e["to"]) for e in static_edges}
    # 每条指令：从进入 fetch 起到下一次进入 fetch 前算一段；段内 ld_rs1 时的 reg_pc 是这条指令的地址，
    # 指令字取该地址最近一次取指握手读到的数据（PicoRV32 会在上一条指令的访存态里提前取指，不能按握手切段）
    paths, fetched, seg = {}, {}, []
    def close(seg):
        pcs = [r["pc"] for r in seg if r["state"] == "ld_rs1"]
        # 跳转（JAL）在 fetch 态里就改写 PC 并重新取指（RTL 1566–1569 行），不进 ld_rs1：fetch 段内新出现的 PC 记为只走 fetch
        lead = [r["pc"] for r in seg if r["state"] == "fetch"]
        for pc in dict.fromkeys(lead[1:]):
            if pc != lead[0] and pc not in pcs and pc in fetched:
                paths.setdefault(decode(fetched[pc]), set()).add(("fetch",))
        if pcs and pcs[0] in fetched:
            states = [r["state"] for i, r in enumerate(seg) if i == 0 or seg[i - 1]["state"] != r["state"]]
            paths.setdefault(decode(fetched[pcs[0]]), set()).add(tuple(states))
    for i, row in enumerate(trace):
        if row["bus"] and row["bus"]["kind"] == "ifetch" and row["bus"]["data"] is not None:
            fetched[row["bus"]["addr"]] = row["bus"]["data"]
        if row["state"] == "fetch" and i and trace[i - 1]["state"] != "fetch":
            close(seg)
            seg = []
        seg.append(row)
    report = {
        "status": "ok" if set(observed) <= static else "mismatch",
        "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (a.rtl, a.testbench)},
        "tool": subprocess.run(["iverilog", "-V"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.splitlines()[0],
        "fsm": {"register": f"{a.instance}.cpu_state", "case_line": case_line,
                "states": [{"name": k, **v} for k, v in sorted(states.items(), key=lambda kv: -kv[1]["encoding"])],
                "transitions": static_edges},
        "simulation": {"vcd_sha256": vcd_sha, "clock_period_ps": period, "cycles": len(trace),
                       "observed_transitions": [{"from": x, "to": y, "count": c, "in_rtl": (x, y) in static} for (x, y), c in sorted(observed.items())],
                       "unobserved_rtl_transitions": [f"{x}->{y}" for x, y in sorted(static - set(observed))],
                       "instruction_paths": {k: [list(p) for p in sorted(v)] for k, v in sorted(paths.items(), key=lambda kv: str(kv[0]))},
                       "bus_events": sum(1 for r in trace if r["bus"]),
                       "bus_log_tail": [l for l in stdout.strip().splitlines() if l.startswith(("ifetch", "read", "write"))][-3:]},
        "trace": trace,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "states": len(states), "rtl_transitions": len(static_edges),
                      "observed_transitions": len(observed), "not_in_rtl": [f"{x}->{y}" for x, y in observed if (x, y) not in static],
                      "instruction_paths": report["simulation"]["instruction_paths"]}, ensure_ascii=False))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
