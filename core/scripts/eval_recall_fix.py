#!/usr/bin/env python3
"""召回评测（10L recall fix）：对 world 快照的**副本**跑 memory.search，量 P@5 / MRR / 首条正确项排名 / 延迟。

为什么单独一支脚本：bench_memory_search.py 量的是耗时与候选 SQL 的代价，不判「检索对不对」。
这里判对错：8 条真实模糊查询，每条的金标准用**与检索排序无关的 SQL / 日历算术**直接对库算，
所以同一份库、同一组查询，改前改后可以直接比。

金标准（写死在这张表里；改它就是改评测，别顺手改）：
  q1 成都的行程   正文含「成都」                     —— 实体 + 多词
  q2 复诊          正文含「复诊」                     —— 两字词（LIKE 档）
  q3 球票          正文含「球票」                     —— 低频词
  q4 那个酒店      正文含「酒店」                     —— 模糊指代（宽口径：酒店这件事都算对）
      └ 窄口径（只看「那条」）：正文含「全季酒店」。宽口径修召回，窄口径判「指代有没有落到具体那条」
  q5 上次那个单    正文含「订单」                     —— 模糊指代（宽口径）
      └ 窄口径：正文含「美团月付」（最近那笔住宿订单）
  q6 房东          正文含「房东」或「周敏」            —— 两字词 + 同义实体
  q7 咖啡          正文含「咖啡」                     —— 两字词 / 偏好
  q8 上周          claims 落在上一个日历周（周一 00:00 起，七天）—— 纯时间窗，没有内容词
P@5 = 前 5 条里命中金标准的条数 / 5（按 (role, ref) 去重）；MRR = 1 / 首条命中的排名（没命中记 0）；
rank = 首条正确项的排名（没命中记 None）。窄口径单列「首条具体项排名」，不掺进 P@5。

怎么跑：
  cd core && uv run --frozen python scripts/eval_recall_fix.py --db SNAPSHOT_COPY.db --phase baseline
  cd core && uv run --frozen python scripts/eval_recall_fix.py --db SNAPSHOT_COPY.db --phase rebuilt --rebuild
  cd core && uv run --frozen python scripts/eval_recall_fix.py --db SNAPSHOT_COPY.db --phase after --repeat 10 --json out.json
只读快照原件：--db 必须指向副本（脚本不替你 copy，避免手滑写到 local_snapshot）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / "src"))

TZ = ZoneInfo("Asia/Shanghai")
TOP_K = 5  # P@5 的定义就是前 5
DAYS = 86400.0


# ---------------------------------------------------------------- 金标准
def gold_specs(now: datetime) -> list[dict]:
    """8 条查询 + 金标准 SQL（对 memory_claims / memory_items 直接判，不经过检索）。窗口用日历算，不用检索侧的代码。"""
    d = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week0 = d - timedelta(days=d.weekday())  # 本周一
    last_week = (week0 - timedelta(days=7), week0)  # 上一个日历周
    return [
        {"id": "q1", "q": "成都的行程", "why": "实体+多词",
         "claim": "text LIKE '%成都%'", "item": "text LIKE '%成都%'"},
        {"id": "q2", "q": "复诊", "why": "两字词",
         "claim": "text LIKE '%复诊%'", "item": "text LIKE '%复诊%'"},
        {"id": "q3", "q": "球票", "why": "低频词",
         "claim": "text LIKE '%球票%'", "item": "text LIKE '%球票%'"},
        {"id": "q4", "q": "那个酒店", "why": "模糊指代（宽口径）",
         "claim": "text LIKE '%酒店%'", "item": "text LIKE '%酒店%'",
         "narrow_claim": "text LIKE '%全季酒店%'", "narrow_item": "text LIKE '%全季%'"},
        {"id": "q5", "q": "上次那个单", "why": "模糊指代（宽口径）",
         "claim": "text LIKE '%订单%'", "item": "text LIKE '%订单%'",
         "narrow_claim": "text LIKE '%美团月付%'", "narrow_item": "text LIKE '%美团月付%'"},
        {"id": "q6", "q": "房东", "why": "两字词+同义实体",
         "claim": "text LIKE '%房东%' OR text LIKE '%周敏%'", "item": "text LIKE '%房东%' OR text LIKE '%周敏%'"},
        {"id": "q7", "q": "咖啡", "why": "两字词/偏好",
         "claim": "text LIKE '%咖啡%'", "item": "text LIKE '%咖啡%'"},
        {"id": "q8", "q": "上周", "why": "纯时间窗（无内容词）",
         "claim": f"created_at >= {last_week[0].timestamp()} AND created_at < {last_week[1].timestamp()}",
         "item": f"created_at >= {last_week[0].timestamp()} AND created_at < {last_week[1].timestamp()}"},
    ]


def gold_of(db, spec: dict, prefix: str = "") -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for role, table in (("claim", "memory_claims"), ("item", "memory_items")):
        cond = spec.get(prefix + role)
        if not cond:
            continue
        key = "claim_id" if role == "claim" else "item_id"
        for r in db.all(f"SELECT {key} AS ref FROM {table} WHERE ({cond})"):
            out.add((role, r["ref"]))
    return out


# ---------------------------------------------------------------- 检索器（产品自己的对象，最小装配）
class _Tasks:
    tz = TZ


class _Cfg:
    language = "zh"


class _App:
    tasks = _Tasks()
    cfg = _Cfg()


def build_memory(db_path: Path):
    from pam.mem.memory import Memory
    from pam.store.db import DB

    db = DB(db_path)
    mem = object.__new__(Memory)  # 不起 App（不连网关、不起后台任务）：search 只用到 db / tz / 自己的方法
    mem.db, mem.app, mem.cfg, mem.ws, mem.bus = db, _App(), None, None, None
    return db, mem


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = max(1, math.ceil(p / 100.0 * len(s)))
    return round(s[min(k, len(s)) - 1], 2)


def run(db_path: Path, phase: str, rebuild: bool, repeat: int, out_json: Path | None) -> dict:
    from pam.mem.memory import rebuild_index

    db, mem = build_memory(db_path)
    fts_before = db.one("SELECT count(*) AS n FROM memory_fts")["n"]
    kinds_before = {r["kind"]: r["n"] for r in db.all("SELECT kind, count(*) AS n FROM memory_fts GROUP BY 1 ORDER BY 2 DESC")}
    rebuilt = 0
    if rebuild:
        with db.write() as c:
            rebuilt = rebuild_index(c)
    fts_after = db.one("SELECT count(*) AS n FROM memory_fts")["n"]
    kinds_after = {r["kind"]: r["n"] for r in db.all("SELECT kind, count(*) AS n FROM memory_fts GROUP BY 1 ORDER BY 2 DESC")}

    now = datetime.now(TZ)
    rows, lat = [], []
    for spec in gold_specs(now):
        gold = gold_of(db, spec)
        narrow = gold_of(db, spec, "narrow_") if ("narrow_claim" in spec or "narrow_item" in spec) else set()
        t0 = time.perf_counter()
        res = mem.search(spec["q"], top_k=TOP_K)
        first_ms = (time.perf_counter() - t0) * 1000
        lat.append(first_ms)
        for _ in range(repeat):
            t0 = time.perf_counter()
            mem.search(spec["q"], top_k=TOP_K)
            lat.append((time.perf_counter() - t0) * 1000)
        got = [(h["kind"], h["ref"]) for h in res[:TOP_K]]
        hits, first_rank = 0, None
        seen: set[tuple[str, str]] = set()
        for i, key in enumerate(got, 1):
            if key in gold and key not in seen:
                seen.add(key)
                hits += 1
                if first_rank is None:
                    first_rank = i
        narrow_rank = next((i for i, k in enumerate(got, 1) if k in narrow), None) if narrow else None
        rows.append({"id": spec["id"], "q": spec["q"], "why": spec["why"], "gold_n": len(gold), "narrow_n": len(narrow),
                     "top": [f"{k}:{r}" for k, r in got], "hits_at5": hits, "first_rank": first_rank,
                     "narrow_rank": narrow_rank,
                     "p5": round(hits / TOP_K, 3), "mrr": round(1.0 / first_rank, 3) if first_rank else 0.0,
                     "ms": round(first_ms, 2)})
    p5 = sum(r["p5"] for r in rows) / len(rows)
    mrr = sum(r["mrr"] for r in rows) / len(rows)
    nz = sum(1 for r in rows if r["hits_at5"])
    result = {
        "phase": phase, "db": str(db_path), "top_k": TOP_K, "repeat": repeat, "at": now.isoformat(timespec="seconds"),
        "fts": {"before": fts_before, "after": fts_after, "rebuilt": rebuilt, "kinds_before": kinds_before, "kinds_after": kinds_after},
        "metrics": {"p5": round(p5, 3), "mrr": round(mrr, 3), "queries_with_hit": f"{nz}/{len(rows)}",
                    "lat_p50_ms": pct(lat, 50), "lat_p95_ms": pct(lat, 95), "lat_max_ms": round(max(lat), 2), "samples": len(lat)},
        "queries": rows,
    }
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def brief(r: dict) -> str:
    m = r["metrics"]
    print(f"[{r['phase']}] P@5={m['p5']:.2f} MRR={m['mrr']:.2f} 命中查询={m['queries_with_hit']} "
          f"P50={m['lat_p50_ms']}ms P95={m['lat_p95_ms']}ms  fts {r['fts']['before']}→{r['fts']['after']} (rebuilt {r['fts']['rebuilt']})")
    for q in r["queries"]:
        narrow = f" 窄口径首条={'—' if q['narrow_rank'] is None else q['narrow_rank']}" if q["narrow_n"] else ""
        print(f"   {q['id']} {q['q']:<8} gold={q['gold_n']:<5} hits@5={q['hits_at5']} first_rank={q['first_rank']}"
              f"{narrow} {q['ms']}ms  top={q['top']}")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--phase", default="run")
    ap.add_argument("--rebuild", action="store_true", help="先按当前代码 rebuild_index 整表重建（只在副本上跑）")
    ap.add_argument("--repeat", type=int, default=0, help="每条查询额外计时次数（延迟样本）")
    ap.add_argument("--json", type=Path, default=None)
    a = ap.parse_args()
    brief(run(Path(a.db), a.phase, a.rebuild, a.repeat, a.json))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
