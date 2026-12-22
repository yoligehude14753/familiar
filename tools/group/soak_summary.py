#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长稳（soak）产物只读汇总：从 soak.jsonl 出发、用 soak.csv 交叉校验，产出一份 summary.md。

为什么单独存在：
  wake_soak.py 的 Soak.summary() 依赖内存 stats，进程一退出（或崩溃、被 kill）就拿不到
  重连数、失败数；而且它只输出轮次/唤醒耗时的零星几个数，没有 PSS/电量/温度区间、没有失败
  明细、没有数据自检。本脚本只读 jsonl/csv，不依赖进程，可在长稳结束、文件不再增长后独立跑。

用法：
  python3 tools/group/soak_summary.py --data ~/Documents/group-soak2 --out ~/Documents/fg-verify/soak-dryrun

崩溃口径（FIX-08）：
  soak.jsonl 里 crash 仍是老语义（本轮 logcat 窗口命中 FATAL，会重复计）；wake_soak.py 另外落了
  crash_real（真崩：签名没见过且 app_pid 变了）/ crash_dup（同一段日志在滑动窗口里重复读到，pid 没变）。
  本脚本按这两个字段分别给数；没有这两个字段的老文件按老口径单独列一行，不混算。

约定：
  --data  只读输入目录（含 soak.jsonl / soak.csv）；脚本从不写入该目录。
  --out   输出目录（写 summary.md）；缺省等于 --data，但显式传更安全。
退出码：0 正常；1 数据缺失或无法解析；2 校验有问题（仍会写 summary.md）。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

# 老字段（语义不变，老 jsonl/csv 一定有）
BASE_FIELDS = ("ts", "cycle", "gap_s", "wake_ms", "awake", "action", "app_pid",
               "pss_mb", "battery_pct", "temp_c", "anr", "crash", "ok", "note")
# FIX-08 新增（只加字段，不改老字段语义）：去重后的崩溃口径 —— crash_real / crash_dup / crash_sig。
# 老 run 的文件里没有这三列，逐字段校验时自动跳过，汇总里按「老口径」单独标一行，不假装它们统计过。
EXTRA_FIELDS = ("crash_real", "crash_dup", "crash_sig")
FIELDS = BASE_FIELDS + EXTRA_FIELDS

# wake_soak.py 里所有可能写进 note 的原因（汇总表里连同 0 计数一起列出：证明"没出现"，而不是"没统计"）
KNOWN_FAIL_KINDS = ("device_unavailable", "wake_failed", "stuck_connecting",
                    "anr", "crash", "crash_real", "crash_dup", "relaunch_failed")


# ---------- 读取 ----------
def read_jsonl(path: Path) -> tuple[list[dict], list[int]]:
    rows, bad = [], []
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                bad.append(i)
    return rows, bad


def read_csv(path: Path) -> tuple[list[dict], list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        rd = csv.DictReader(f)
        return list(rd), list(rd.fieldnames or [])


# ---------- 取值工具（长稳数据里数字大多是字符串，且可能为空串/None） ----------
def num(v):
    """可解析成 float 就返回 float，否则 None。空串、'-'、None 都算 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "1", "yes")


def crash_kind(r: dict) -> tuple[int | None, int | None]:
    """一行的 (crash_real, crash_dup)。老数据（FIX-08 之前的文件）没有这两个字段 → (None, None)。

    crash 字段的老语义是「本轮 logcat 窗口里命中了 FATAL」，会被滑动窗口重复计数，所以新口径单列：
    crash_real = 真崩（pid 变了），crash_dup = 同一段日志被重复读到（pid 没变，不计崩溃）。
    """
    real, dup = num(r.get("crash_real")), num(r.get("crash_dup"))
    if real is None and dup is None:
        return None, None
    return int(real or 0), int(dup or 0)


def fmt_csv(v) -> str:
    """把 jsonl 的值按 csv.writer 的落盘方式归一，用于逐字段比对。"""
    if isinstance(v, bool):
        return "True" if v else "False"
    if v is None:
        return ""
    return str(v)


# ---------- 分位 ----------
def percentile_nearest_rank(sorted_vals: list[float], p: float):
    """最近秩（nearest-rank）：秩 = ceil(p*n)，取第秩个（1 基）。返回 (值, 0 基下标)。"""
    n = len(sorted_vals)
    if n == 0:
        return None, None
    rank = max(1, min(n, math.ceil(p * n)))
    return sorted_vals[rank - 1], rank - 1


def percentile_wake_soak_style(sorted_vals: list[float], p: float):
    """wake_soak.py:287 的老写法 int(n*p)，用于展示偏差。"""
    n = len(sorted_vals)
    if n == 0:
        return None, None
    idx = min(n - 1, int(n * p))
    return sorted_vals[idx], idx


def median_upper(sorted_vals: list[float]):
    """上中位：偶数样本取第 n/2+1 个（wake_soak.py 用的就是它）。"""
    n = len(sorted_vals)
    if n == 0:
        return None, None
    return sorted_vals[n // 2], n // 2


# ---------- 统计 ----------
def summarize(rows: list[dict], csv_rows: list[dict]) -> dict:
    st: dict = {}
    cycles = [int(r.get("cycle") or 0) for r in rows]
    st["cycles"] = len(rows)
    st["first_cycle"], st["last_cycle"] = (min(cycles), max(cycles)) if cycles else (None, None)

    gaps = [num(r.get("gap_s")) for r in rows]
    st["gaps"] = [g for g in gaps if g is not None]
    st["gap_avg"] = sum(st["gaps"]) / len(st["gaps"]) if st["gaps"] else None
    st["gap_min"] = min(st["gaps"]) if st["gaps"] else None
    st["gap_max"] = max(st["gaps"]) if st["gaps"] else None

    ts = []
    st["ts_bad"] = []
    for r in rows:
        try:
            ts.append(datetime.fromisoformat(str(r["ts"])))
        except (KeyError, ValueError):
            st["ts_bad"].append(r.get("cycle"))
    st["ts_first"] = ts[0].isoformat() if ts else None
    st["ts_last"] = ts[-1].isoformat() if ts else None
    st["window_h"] = ((ts[-1] - ts[0]).total_seconds() / 3600.0) if len(ts) >= 2 else None
    deltas = [(ts[i] - ts[i - 1]).total_seconds() for i in range(1, len(ts))]
    st["delta_avg"] = sum(deltas) / len(deltas) if deltas else None
    st["delta_min"] = min(deltas) if deltas else None
    st["delta_max"] = max(deltas) if deltas else None

    # 唤醒耗时
    st["wm_bad"] = [r.get("cycle") for r in rows if num(r.get("wake_ms")) is None]
    wm = sorted(num(r["wake_ms"]) for r in rows if num(r.get("wake_ms")) is not None)
    st["wm"] = wm
    st["wm_n"] = len(wm)
    if wm:
        v, i = median_upper(wm)
        st["p50"], st["p50_idx"] = v, i
        st["p50_true"] = statistics.median(wm)          # 偶数时为两中位平均
        st["p50_lo"] = wm[(len(wm) - 1) // 2]
        st["p95"], st["p95_idx"] = percentile_nearest_rank(wm, 0.95)
        st["p95_old"], st["p95_old_idx"] = percentile_wake_soak_style(wm, 0.95)
        st["wm_min"], st["wm_max"] = wm[0], wm[-1]
        st["wm_mean"] = sum(wm) / len(wm)
    else:
        for k in ("p50", "p50_idx", "p50_true", "p50_lo", "p95", "p95_idx",
                  "p95_old", "p95_old_idx", "wm_min", "wm_max", "wm_mean"):
            st[k] = None

    # 资源区间
    for key, name in (("pss_mb", "pss"), ("battery_pct", "bat"), ("temp_c", "temp")):
        vals = sorted(v for v in (num(r.get(key)) for r in rows) if v is not None)
        st[name + "_vals"] = vals
        st[name + "_empty"] = [r.get("cycle") for r in rows if num(r.get(key)) is None]
        st[name + "_min"] = vals[0] if vals else None
        st[name + "_max"] = vals[-1] if vals else None
        st[name + "_med"] = median_upper(vals)[0] if vals else None
        st[name + "_mean"] = sum(vals) / len(vals) if vals else None

    # 失败 / 异常
    fails = [r for r in rows if not as_bool(r.get("ok", True))]
    st["fails"] = fails
    st["fails_n"] = len(fails)
    st["fail_kinds"] = Counter()
    for r in fails:
        note = (r.get("note") or "").strip()
        kinds = [k for k in note.split("+") if k] or ["unspecified"]
        for k in kinds:
            st["fail_kinds"][k] += 1
    st["anr_cycles"] = [r.get("cycle") for r in rows if as_bool(r.get("anr"))]
    # 老口径：本轮窗口里命中过 FATAL（会被滑动窗口重复计，保留只为跟历史数字对得上）
    st["crash_cycles"] = [r.get("cycle") for r in rows if as_bool(r.get("crash"))]
    # 新口径（FIX-08）：真崩 / 重复命中分开；老文件没有这两列 → 归到 legacy，不猜它们是真崩还是重复
    st["crash_real_cycles"] = [r.get("cycle") for r in rows if (crash_kind(r)[0] or 0) > 0]
    st["crash_dup_cycles"] = [r.get("cycle") for r in rows if (crash_kind(r)[1] or 0) > 0]
    st["crash_legacy_cycles"] = [r.get("cycle") for r in rows
                                 if crash_kind(r) == (None, None) and as_bool(r.get("crash"))]
    st["crash_real_n"] = sum(crash_kind(r)[0] or 0 for r in rows)
    st["crash_dup_n"] = sum(crash_kind(r)[1] or 0 for r in rows)
    st["crash_dedup_on"] = any(crash_kind(r) != (None, None) for r in rows)
    st["actions"] = Counter((r.get("action") or "(空)") for r in rows)
    st["relaunch_failed"] = [r.get("cycle") for r in rows
                             if "relaunch_failed" in str(r.get("note") or "")]
    st["ui_stuck"] = [r.get("cycle") for r in rows
                      if "stuck_connecting" in str(r.get("note") or "")]

    # ---- 校验 ----
    checks: list[tuple[str, bool, str]] = []

    n_j = len(rows)
    n_c = len(csv_rows)
    checks.append(("jsonl 行数 vs csv 数据行数", n_j == n_c, f"jsonl={n_j}, csv={n_c}"))

    # 逐字段比对
    diff = []
    header = list(csv_rows[0].keys()) if csv_rows else []
    for i, (jr, cr) in enumerate(zip(rows, csv_rows)):
        for k in FIELDS:
            if k not in header:
                if k in EXTRA_FIELDS:
                    continue  # FIX-08 新增列：老 run 的 csv 没有这三列，不算差异
                diff.append((jr.get("cycle"), k, "缺失列", ""))
                continue
            if fmt_csv(jr.get(k, "")) != cr.get(k, ""):
                diff.append((jr.get("cycle"), k, fmt_csv(jr.get(k, "")), cr.get(k, "")))
    st["csv_diff"] = diff
    checks.append(("jsonl/csv 逐字段一致", not diff, f"差异 {len(diff)} 处"))
    st["csv_extra_fields"] = [k for k in header if k not in FIELDS]

    # cycle 连续
    miss = [i for i in range(1, (max(cycles) if cycles else 0) + 1) if i not in set(cycles)]
    dup = sorted(k for k, v in Counter(cycles).items() if v > 1)
    checks.append(("cycle 1..N 连续无缺号/重号", not miss and not dup and cycles == sorted(cycles),
                   f"缺号={miss or '无'}；重号={dup or '无'}；顺序={'升序' if cycles == sorted(cycles) else '乱序'}"))

    # ok=false 与失败项列表一一对应（同源，这里校验 note 与 anr/crash 标志是否自洽）
    mismatch = []
    for r in fails:
        note = str(r.get("note") or "")
        tokens = note.split("+")
        real, dup = crash_kind(r)
        if "anr" in tokens and not as_bool(r.get("anr")):
            mismatch.append((r.get("cycle"), "note 标 anr 但 anr=false"))
        if "crash" in tokens and not as_bool(r.get("crash")):
            mismatch.append((r.get("cycle"), "note 标 crash 但 crash=false"))
        if "crash_real" in tokens and not (real or 0):
            mismatch.append((r.get("cycle"), "note 标 crash_real 但 crash_real=0"))
        if dup and real == 0:  # 只有重复命中的轮：ok 应为 true，不能被算成失败轮
            mismatch.append((r.get("cycle"), "只有 crash_dup 却被标成失败轮（ok=false）"))
    for r in rows:
        # 老文件按 crash 判；带新字段的按 crash_real 判 —— crash_dup（同一段日志重复读到）本来就是 ok=true
        real, _dup = crash_kind(r)
        bad_crash = as_bool(r.get("crash")) if real is None else (real > 0)
        if (as_bool(r.get("anr")) or bad_crash) and as_bool(r.get("ok", True)):
            mismatch.append((r.get("cycle"), "anr/crash_real 为 true 但 ok=true"))
    checks.append(("失败项与 ok=false / anr / crash 自洽", not mismatch,
                   f"不一致 {len(mismatch)} 处 {mismatch[:5] if mismatch else ''}"))

    # 数值列可用性
    checks.append(("wake_ms 无空值/非数字", not st["wm_bad"],
                   f"坏行 cycle={st['wm_bad'] or '无'}（总数 {st['wm_n']}）"))
    checks.append(("pss_mb / battery_pct / temp_c 无空串",
                   not (st["pss_empty"] or st["bat_empty"] or st["temp_empty"]),
                   f"pss={st['pss_empty'] or '无'} battery={st['bat_empty'] or '无'} temp={st['temp_empty'] or '无'}"))

    # ANR / 崩溃
    checks.append(("ANR / 崩溃计数（去重后的口径）", True,
                   f"ANR={len(st['anr_cycles'])} cycle={st['anr_cycles'] or '无'}；"
                   f"真崩 crash_real={st['crash_real_n']} cycle={st['crash_real_cycles'] or '无'}；"
                   f"重复命中 crash_dup={st['crash_dup_n']} cycle={st['crash_dup_cycles'] or '无'}；"
                   f"老口径命中 FATAL 的轮数={len(st['crash_cycles'])}"
                   + ("" if st["crash_dedup_on"] else "（本文件没有 crash_real/crash_dup 字段：全部落在老口径）")))

    st["checks"] = checks
    st["all_ok"] = all(ok for _, ok, _ in checks)
    st["ts_bad_n"] = len(st["ts_bad"])
    return st


# ---------- 渲染 ----------
def ms(v):
    return "-" if v is None else f"{v:.0f} ms"


def one(v, unit="", nd=0):
    if v is None:
        return "-"
    return f"{v:.{nd}f}{unit}"


def render(data_dir: Path, out_dir: Path, rows, st) -> str:
    L: list[str] = []
    A = L.append
    A("# Familiar Group 长稳（soak）汇总")
    A("")
    A(f"- 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}")
    A(f"- 数据源（只读）：`{data_dir}`")
    A(f"- 输出目录：`{out_dir}`")
    A(f"- 生成脚本：`{Path(__file__).resolve()}`（独立只读，不依赖运行中进程的内存 stats）")
    A("")
    A("## 概览")
    A("")
    A(f"- 轮次：**{st['cycles']}**（cycle {st['first_cycle']} → {st['last_cycle']}）")
    A(f"- 覆盖时间窗：`{st['ts_first']}` → `{st['ts_last']}`，跨度 **{one(st['window_h'], ' h', 2)}**")
    A(f"- 计划间隔 gap_s：平均 **{one(st['gap_avg'], ' s', 1)}**，最短 {one(st['gap_min'], ' s', 1)}，"
      f"最长 {one(st['gap_max'], ' s', 1)}（n={len(st['gaps'])}，来自每轮记录的计划值）")
    A(f"- 实际落盘间隔（相邻 ts 差）：平均 **{one(st['delta_avg'], ' s', 1)}**，最短 {one(st['delta_min'], ' s', 1)}，"
      f"最长 {one(st['delta_max'], ' s', 1)}（n={max(0, st['cycles'] - 1)}；含该轮 adb 操作与 sleep 的真实节拍）")
    A("")
    A("## 失败轮次明细")
    A("")
    if not st["fails"]:
        A("无失败轮次（`ok=false` 计 0）。")
    else:
        A(f"`ok=false` 共 **{st['fails_n']}** 轮。按 note 原因分类计数：")
        A("")
        A("| 原因 | 计数 |")
        A("| --- | --- |")
        extra = tuple(sorted(set(st["fail_kinds"]) - set(KNOWN_FAIL_KINDS)))
        for k in KNOWN_FAIL_KINDS + extra:
            A(f"| `{k}` | {st['fail_kinds'].get(k, 0)} |")
        A("")
        A("| cycle | ts | note | 动作 | PSS(MB) | 温度(℃) |")
        A("| --- | --- | --- | --- | --- | --- |")
        for r in st["fails"]:
            A(f"| {r.get('cycle')} | {r.get('ts')} | `{r.get('note') or ''}` | "
              f"{r.get('action') or '-'} | {r.get('pss_mb') or '-'} | {r.get('temp_c') or '-'} |")
    A("")
    A("## 唤醒耗时")
    A("")
    A(f"- 样本数 n = **{st['wm_n']}**（有 `wake_ms` 的轮次；跳过 `device_unavailable` 这类没走唤醒流程的轮）")
    A(f"- P50（中位）= **{ms(st['p50'])}**")
    A(f"- P95 = **{ms(st['p95'])}**")
    A(f"- 最大 = **{ms(st['wm_max'])}**，最小 {ms(st['wm_min'])}，均值 {ms(st['wm_mean'])}")
    A(f"- 分位算法：**nearest-rank（最近秩）**，秩 = ⌈p·n⌉，取升序第 ⌈p·n⌉ 个。"
      f"P95 → ⌈0.95×{st['wm_n']}⌉ = {math.ceil(0.95 * st['wm_n']) if st['wm_n'] else '-'}，"
      f"即 0 基下标 {st['p95_idx']}，值 {ms(st['p95'])}。")
    A(f"- 中位数：取升序第 n//2+1 个（**上中位**）；n 为偶数时它与下中位可能不同，"
      f"本次 n={st['wm_n']}（{'奇数，无歧义' if st['wm_n'] % 2 else '偶数，已按上中位'}）："
      f"上中位 {ms(st['p50'])}，下中位 {ms(st['p50_lo'])}，"
      f"严格中位（两中位平均）{ms(st['p50_true'])}。")
    if st["p95_idx"] is not None and st["p95_old_idx"] is not None and st["p95_idx"] != st["p95_old_idx"]:
        A(f"- 与 `wake_soak.py` 老写法 `int(n*0.95)` 的差异：老写法取下标 {st['p95_old_idx']}"
          f"={ms(st['p95_old'])}，本脚本取 {st['p95_idx']}={ms(st['p95'])}。")
    else:
        A(f"- 与 `wake_soak.py` 老写法 `int(n*0.95)` 的下标一致（都取 {st['p95_idx']}）："
          f"n={st['wm_n']} 时 0.95n={0.95 * st['wm_n']:.2f} 非整数，两种写法同值。"
          f"但 n 为 20 的整数倍时老写法会偏高一位（详见 bug 报告）。")
    A("")
    A("## 资源区间")
    A("")
    A("| 指标 | 最小 | 中位（上中位） | 最大 | 均值 | 空值轮次 |")
    A("| --- | --- | --- | --- | --- | --- |")
    A(f"| PSS (MB) | {one(st['pss_min'])} | {one(st['pss_med'])} | {one(st['pss_max'])} | "
      f"{one(st['pss_mean'], '', 1)} | {st['pss_empty'] or '无'} |")
    A(f"| 电量 (%) | {one(st['bat_min'])} | {one(st['bat_med'])} | {one(st['bat_max'])} | "
      f"{one(st['bat_mean'], '', 1)} | {st['bat_empty'] or '无'} |")
    A(f"| 温度 (℃) | {one(st['temp_min'], '', 1)} | {one(st['temp_med'], '', 1)} | "
      f"{one(st['temp_max'], '', 1)} | {one(st['temp_mean'], '', 1)} | {st['temp_empty'] or '无'} |")
    A("")
    A("## 异常计数")
    A("")
    A(f"- ANR：**{len(st['anr_cycles'])}**（cycle {st['anr_cycles'] or '无'}）")
    A(f"- 崩溃（真崩 `crash_real`，同一段 FATAL 只计一次、且进程号变过）：**{st['crash_real_n']}**"
      f"（cycle {st['crash_real_cycles'] or '无'}）")
    A(f"- 崩溃重复命中（`crash_dup`，同一段日志在滑动窗口里被重复读到，pid 没变，**不计入崩溃**）："
      f"**{st['crash_dup_n']}**（cycle {st['crash_dup_cycles'] or '无'}）")
    A(f"- 老口径（`crash` 字段：本轮窗口里命中过 FATAL，含重复）：{len(st['crash_cycles'])} 轮"
      f"（cycle {st['crash_cycles'] or '无'}）")
    if st["crash_legacy_cycles"]:
        A(f"- ⚠️ 这些轮次来自没有 `crash_real`/`crash_dup` 字段的老文件，分不出真崩还是重复命中，"
          f"只能按老口径计：cycle {st['crash_legacy_cycles']}")
    A(f"- `ok=false`：**{st['fails_n']}**")
    A(f"- 崩溃后重拉仍失败（note 带 `relaunch_failed`）：{st['relaunch_failed'] or '无'}")
    A(f"- 卡在连接态（note 带 `stuck_connecting`）：{st['ui_stuck'] or '无'}")
    A("- 掉线重连次数：**jsonl/csv 均未落盘**，运行中只在进程内存 `stats['reconnects']` 里；"
      "进程退出后无法回溯（见 bug 报告 B6）。")
    A("")
    A("## 动作分布")
    A("")
    A("| 动作 | 次数 | 占比 |")
    A("| --- | --- | --- |")
    for k, v in st["actions"].most_common():
        A(f"| `{k}` | {v} | {v / st['cycles'] * 100:.1f}% |")
    A("")
    A("## 校验")
    A("")
    A("| 检查项 | 结论 | 证据 |")
    A("| --- | --- | --- |")
    for name, ok, ev in st["checks"]:
        A(f"| {name} | {'✅ 通过' if ok else '❌ 有问题'} | {ev} |")
    A("")
    if st["csv_diff"]:
        A(f"jsonl/csv 逐字段差异（全部 {len(st['csv_diff'])} 处，前 20 条）：")
        A("")
        A("| cycle | 字段 | jsonl | csv |")
        A("| --- | --- | --- | --- |")
        for row in st["csv_diff"][:20]:
            A(f"| {row[0]} | `{row[1]}` | `{row[2]}` | `{row[3]}` |")
        A("")
    if st["csv_extra_fields"]:
        A(f"- csv 独有列（jsonl 没有）：{st['csv_extra_fields']}")
    if st["ts_bad_n"]:
        A(f"- ts 无法解析的轮次：{st['ts_bad']}")
    A("")
    A("## 一键命令")
    A("")
    A("长稳结束（10:07 之后进程已退出、jsonl 不再增长）后，在仓库 worktree 根目录执行：")
    A("")
    A("```bash")
    A(f"cd /Users/yoligehude/Documents/familiar-group-wt && \\")
    A(f"/opt/homebrew/bin/python3.15 tools/group/soak_summary.py \\")
    A("  --data /Users/yoligehude/Documents/group-soak2 \\")
    A("  --out /Users/yoligehude/Documents/fg-verify/soak-dryrun")
    A("```")
    A("")
    A(f"（本次就是用它生成的；`--data` 目录全程只读，脚本只往 `--out` 写 summary.md。）")
    A("")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="soak 产物只读汇总")
    ap.add_argument("--data", default="", help="输入目录（含 soak.jsonl / soak.csv），只读")
    ap.add_argument("--out", default="", help="输出目录（写 summary.md），缺省等于 --data")
    a = ap.parse_args()

    data = Path(os.path.expanduser(a.data or "~/Documents/group-soak2")).resolve()
    out = Path(os.path.expanduser(a.out)).resolve() if a.out else data
    jl, cv = data / "soak.jsonl", data / "soak.csv"

    if not jl.exists():
        print(f"缺少 {jl}", file=sys.stderr)
        return 1
    rows, bad_lines = read_jsonl(jl)
    if not rows:
        print(f"{jl} 没有可用记录", file=sys.stderr)
        return 1
    csv_rows, header = read_csv(cv) if cv.exists() else ([], [])
    if bad_lines:
        print(f"警告：jsonl 第 {bad_lines} 行不是合法 JSON，已跳过（通常是进程正在写的最后一行）",
              file=sys.stderr)

    st = summarize(rows, csv_rows)
    out.mkdir(parents=True, exist_ok=True)
    text = render(data, out, rows, st)
    (out / "summary.md").write_text(text, encoding="utf-8")

    print(f"cycles={st['cycles']} fails={st['fails_n']} anr={len(st['anr_cycles'])} "
          f"crash_real={st['crash_real_n']} crash_dup={st['crash_dup_n']} "
          f"crash_legacy_rows={len(st['crash_legacy_cycles'])} p50={ms(st['p50'])} p95={ms(st['p95'])} "
          f"max={ms(st['wm_max'])} pss={st['pss_min']}-{st['pss_max']}MB "
          f"temp={one(st['temp_min'], '', 1)}-{one(st['temp_max'], '', 1)}C")
    print(f"summary -> {out / 'summary.md'}")
    if not st["all_ok"]:
        for name, ok, ev in st["checks"]:
            if not ok:
                print(f"校验未通过：{name} — {ev}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
