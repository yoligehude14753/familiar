#!/usr/bin/env python3
# 干什么：度量 memory.search 的耗时（10L 迁移 review §2.2 缺口 5 / §6 Gate 4 最后一项：「记录 memory.search P50/P95 耗时
#   作为后续是否建索引的实证依据」，阈值口径 >150ms 需根治）。两条路径，同一个查询集、同一份库：
#   ① sql：直接对 world 快照库跑 _item_candidates / _old_claim_candidates 的等价 SQL（LIKE '%词%' + ORDER BY rowid DESC
#      LIMIT item_scan/old_scan），量的是「补充档那两张表被 LIKE 全扫」本身的代价；附带 EXPLAIN QUERY PLAN 证据。
#   ② e2e：起一个临时核（pam serve，PAM_TEST_MODE=1 PAM_TEST_NO_WEB=1 --no-scheduler，端口与数据目录由
#      tests/support/temp_core.py 选），走真实 RPC test.world_seed 把快照灌进主库（memory_items 53k + memory_fts 重建），
#      停核之后在同一 PAM_HOME 上用产品自己的 App + memory 工具函数（pam.tools.memory.memory_search →
#      app.memory.search_many）逐条计时 —— 走的是真实调用栈（FTS 档 / LIKE 档 / 条目档 / 旧说法档 + 遗忘围栏 + 去重），
#      不含网关 socket 那几十微秒（网关没有「直接调某个工具」的方法：tools.call 只给已配对的混合节点，audience=core）。
# 怎么跑：cd core && uv run --frozen python scripts/bench_memory_search.py \
#           --queries scripts/bench_memory_queries.json --out ../docs/bench/memory-search --repeat 5
#         cd core && uv run --frozen python scripts/bench_memory_search.py --mode sql --db /path/world_base.db --out /tmp/bench
# 需要什么：快照库默认读 ~/work/familiar-eval/eval/world/local_snapshot/world_base.db（--db 覆盖；**只读**打开，不改快照）；
#   e2e 要买得起一个临时核（本机回环、地址全是假的、不连线上核/中继）。结果写 --out 目录：JSON + 人读 Markdown。
# 口径：每个查询先空跑一遍热身，再跑 --repeat 遍计入统计；百分位用最近秩（sort 后取 ceil(p%×n)，不插值）。
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / "src"))
sys.path.insert(0, str(CORE / "tests" / "support"))

DEFAULT_DB = Path.home() / "work" / "familiar-eval" / "eval" / "world" / "local_snapshot" / "world_base.db"
DEFAULT_QUERIES = CORE / "scripts" / "bench_memory_queries.json"
THRESHOLD_MS = 150.0  # 文档给的阈值口径：稀疏词 P95 > 150ms 就要按存储契约层根治
ITEM_STATES_OFF = ("blocked_secret", "dropped_judge")  # 与 memory._item_candidates 的 WHERE 一致
SEED_DAYS = 1  # 只给 messages / observations 的窗口；memory_items 不受窗口限制（要的是那张 53k 的表）


# ---------------------------------------------------------------- 统计
def pct(samples: list[float], p: float) -> float | None:
    """最近秩百分位：排好序后取 ceil(p% × n) 那一个（不插值——样本少时插值会给出实际没出现过的数）。"""
    if not samples:
        return None
    s = sorted(samples)
    k = max(1, math.ceil(p / 100.0 * len(s)))
    return round(s[min(k, len(s)) - 1], 2)


def stats(samples: list[float]) -> dict:
    if not samples:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None, "mean": None}
    return {"count": len(samples), "p50": pct(samples, 50), "p95": pct(samples, 95), "p99": pct(samples, 99),
            "max": round(max(samples), 2), "mean": round(sum(samples) / len(samples), 2)}


# ---------------------------------------------------------------- 查询集与等价 SQL
def load_queries(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    qs = data.get("queries") or []
    if not qs:
        raise SystemExit(f"{path} 里没有 queries")
    cats = {q["category"] for q in qs}
    for cat in sorted(cats):
        n = sum(1 for q in qs if q["category"] == cat)
        if n < 20:
            print(f"！类别 {cat} 只有 {n} 条（验收要求每类 ≥20）", file=sys.stderr)
    return data


def terms_of(query: str) -> list[str]:
    """产品切词：pam.mem.memory.query_terms + _independent_terms（补充档用的就是后者）。"""
    from pam.mem.memory import _independent_terms, query_terms

    return _independent_terms([t.lower() for t in query_terms(query)])


def like_args(terms: list[str]) -> list[str]:
    from pam.store.db import esc_like

    return [f"%{esc_like(t)}%" for t in terms]


def item_sql(terms: list[str], scan: int, has_state: bool) -> tuple[str, tuple]:
    cond = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in terms)
    state = f"consolidation_state NOT IN ({','.join('?' * len(ITEM_STATES_OFF))}) AND " if has_state else ""
    sql = f"SELECT item_id, text FROM memory_items WHERE {state}({cond}) ORDER BY rowid DESC LIMIT ?"
    return sql, (*(ITEM_STATES_OFF if has_state else ()), *like_args(terms), scan)


def old_sql(terms: list[str], scan: int, statuses: tuple[str, ...]) -> tuple[str, tuple]:
    cond = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in terms)
    sql = (f"SELECT claim_id, text, status FROM memory_claims WHERE status IN ({','.join('?' * len(statuses))})"
           f" AND ({cond}) ORDER BY rowid DESC LIMIT ?")
    return sql, (*statuses, *like_args(terms), scan)


def count_sql(table: str, terms: list[str], has_state: bool) -> tuple[str, tuple]:
    """命中数（OR 掉全部检索词）：P95 有没有解释力就看它；同时是「这张表要扫多少行」的对照。"""
    cond = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in terms)
    state = f"consolidation_state NOT IN ({','.join('?' * len(ITEM_STATES_OFF))}) AND " if has_state and table == "memory_items" else ""
    return f"SELECT count(*) FROM {table} WHERE {state}({cond})", (*like_args(terms),)


def db_meta(con: sqlite3.Connection, db: Path) -> dict:
    def one(sql: str) -> int | None:
        try:
            return int(con.execute(sql).fetchone()[0])
        except sqlite3.Error:
            return None

    return {"path": str(db), "bytes": db.stat().st_size, "sqlite_version": sqlite3.sqlite_version,
            "memory_items": one("SELECT count(*) FROM memory_items"),
            "memory_claims": one("SELECT count(*) FROM memory_claims"),
            "schema_has_consolidation_state": bool(con.execute(
                "SELECT 1 FROM pragma_table_info('memory_items') WHERE name='consolidation_state'").fetchone()),
            "old_claims": one("SELECT count(*) FROM memory_claims WHERE status IN ('superseded','expired')")}


def plan_of(con: sqlite3.Connection, sql: str, args: tuple) -> list[str]:
    rows = con.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall()
    return [f"{r[0]}|{r[1]}|{r[2]}|{r[3]}" for r in rows]


# ---------------------------------------------------------------- ① SQL 层
def sql_mode(db: Path, queries: list[dict], repeat: int) -> dict:
    from pam.mem.memory import OLD_STATUSES

    item_scan, old_scan = policy_scans()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)  # 只读：快照一个字节都不改
    con.row_factory = sqlite3.Row
    meta = db_meta(con, db)
    out = {"db": meta, "params": {"item_scan": item_scan, "old_scan": old_scan}, "queries": []}
    plans: dict[str, dict] = {}
    for q in queries:
        terms = terms_of(q["query"])
        rec = {"id": q["id"], "category": q["category"], "query": q["query"], "terms": len(terms),
               "term_sample": terms[:8], "item_ms": [], "old_ms": [], "both_ms": [], "hits": None,
               "item_rows": None, "old_rows": None, "skipped": None, "hits_at_pick": q.get("hits_at_pick")}
        if len(terms) < 2:  # 与产品一致：不足 need=2 个独立检索词，补充档根本不查（不扫表）
            rec["skipped"] = "terms<2（产品在这里直接返回空，不扫 memory_items / memory_claims）"
            out["queries"].append(rec)
            continue
        isql, iargs = item_sql(terms, item_scan, meta["schema_has_consolidation_state"])
        osql, oargs = old_sql(terms, old_scan, OLD_STATUSES)
        csql, cargs = count_sql("memory_items", terms, meta["schema_has_consolidation_state"])
        rec["hits"] = int(con.execute(csql, cargs).fetchone()[0])
        con.execute(isql, iargs).fetchall()  # 热身
        con.execute(osql, oargs).fetchall()
        rec["item_rows"] = len(con.execute(isql, iargs).fetchall())
        rec["old_rows"] = len(con.execute(osql, oargs).fetchall())
        for _ in range(repeat):
            t = time.perf_counter()
            con.execute(isql, iargs).fetchall()
            rec["item_ms"].append(round((time.perf_counter() - t) * 1000, 2))
            t = time.perf_counter()
            con.execute(osql, oargs).fetchall()
            rec["old_ms"].append(round((time.perf_counter() - t) * 1000, 2))
            t = time.perf_counter()  # 产品里这两条是连着跑的：合起来才是补充档的真实开销
            con.execute(isql, iargs).fetchall()
            con.execute(osql, oargs).fetchall()
            rec["both_ms"].append(round((time.perf_counter() - t) * 1000, 2))
        rec["limit_filled"] = bool(rec["item_rows"] and rec["item_rows"] >= item_scan)
        if rec["category"] not in plans:  # 每类留一条执行计划当证据（LIKE 全表扫没有索引可走）
            plans[rec["category"]] = {"query": q["query"], "item": plan_of(con, isql, iargs),
                                      "old": plan_of(con, osql, oargs), "count": plan_of(con, csql, cargs)}
        out["queries"].append(rec)
    con.close()
    out["plans"] = plans
    return out


def policy_scans() -> tuple[int, int]:
    """产品默认：policies/memory.toml [retrieval] item_scan=200 / old_scan=100（文件里是注释，代码里是默认值）。"""
    from pam.base import design

    pol = design.policy("memory")
    return int(pol.get("retrieval.item_scan", 200)), int(pol.get("retrieval.old_scan", 100))


# ---------------------------------------------------------------- ② 端到端（临时核 + 真实调用栈）
def _core_cmd(port: int) -> list[str]:
    entry = CORE / ".venv" / "bin" / "pam"
    base = [str(entry)] if entry.exists() else [sys.executable, "-m", "pam.cli"]
    return [*base, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-scheduler"]


async def _seed(home, snapshot: Path) -> dict:
    import aiohttp

    url = f"http://127.0.0.1:{home.port}"
    async with aiohttp.ClientSession(trust_env=False) as s:
        for _ in range(240):  # 起核 + 建库
            try:
                if (await s.get(url + "/v1/health")).status < 500:
                    break
            except (aiohttp.ClientError, OSError):
                pass
            await asyncio.sleep(0.5)
        else:
            raise SystemExit("临时核没起来（/v1/health 一直 5xx）")
        r = await s.post(url + "/v1/auth/login", json={"node_id": "mem-bench", "platform": "macos", "display_name": "mem-bench"})
        body = await r.json()
        if r.status != 200:
            raise SystemExit(f"登录失败 HTTP {r.status}：{body}")
        ws = await s.ws_connect(url + "/v1/ws", heartbeat=None)
        await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": body["access_token"],
                            "node_id": "mem-bench", "platform": "macos", "last_seq": 0})
        hello = await ws.receive_json()
        if hello.get("type") != "hello_ok":
            raise SystemExit(f"hello 失败：{hello}")
        await ws.send_json({"type": "req", "id": "seed", "method": "test.world_seed",
                            "params": {"path": str(snapshot), "days": SEED_DAYS}})
        t0 = time.perf_counter()
        while True:
            f = await ws.receive_json()
            if f.get("type") == "res" and f.get("id") == "seed":
                break
        await ws.close()
        res = f.get("result") or {}
        if res.get("ok") is False:
            raise SystemExit(f"world_seed 失败：{f}")
        return {"counts": res.get("counts"), "skipped": res.get("skipped"), "seconds": round(time.perf_counter() - t0, 2)}


def e2e_mode(db: Path, queries: list[dict], repeat: int, keep_home: bool) -> dict:
    import temp_core
    from pam.app import App
    from pam.conf.config import load_config
    from pam.tools.memory import memory_search

    home = temp_core.make_home("pam-mem-bench-")
    env = temp_core.env_for(home, PAM_TEST_MODE="1", PAM_TEST_NO_WEB="1", PAM__AUTH__AUTO_LOGIN="true")
    log = open(home.path / "core.log", "wb")
    proc = subprocess.Popen(_core_cmd(home.port), env=env, stdout=log, stderr=subprocess.STDOUT)
    temp_core.register_proc(home, proc.pid, owner=True)
    out: dict = {"home": str(home.path), "port": home.port}
    try:
        out["seed"] = asyncio.run(_seed(home, db))
        proc.terminate()
        proc.wait(timeout=60)
        log.close()
        os.environ["PAM_HOME"] = str(home.path)
        cfg = load_config()
        app = App(cfg, llm=None)
        app.init()
        try:
            con = sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True)
            out["seeded_db"] = db_meta(con, cfg.db_path)
            con.close()
            out["queries"] = asyncio.run(_measure(app, queries, repeat, memory_search))
        finally:
            asyncio.run(app.close())
    finally:
        with open(home.path / "core.log", "rb") as f:
            out["core_log_tail"] = f.read().decode("utf-8", "replace").strip().splitlines()[-8:]
        temp_core.cleanup(home, keep=keep_home)
    return out


async def _measure(app, queries: list[dict], repeat: int, memory_search) -> list[dict]:
    rows = []
    for q in queries:  # 热身：每条都先跑一遍（FTS 段缓存 / LIKE 页缓存会改第一枪的数）
        await memory_search(app, None, {"queries": [q["query"]]})
    for q in queries:
        rec = {"id": q["id"], "category": q["category"], "query": q["query"], "ms": [], "hits": None, "tiers": {}}
        for i in range(repeat):
            t = time.perf_counter()
            res = await memory_search(app, None, {"queries": [q["query"]]})
            rec["ms"].append(round((time.perf_counter() - t) * 1000, 2))
            hits = (res or {}).get("hits") or []
            if i == 0:
                rec["tiers"] = {tier: sum(1 for h in hits if h.get("tier") == tier) for tier in {h.get("tier") for h in hits}}
            rec["hits"] = max(rec["hits"] or 0, len(hits))
        rows.append(rec)
    return rows


# ---------------------------------------------------------------- 汇总与输出
def aggregate(queries: list[dict], keys: dict[str, str]) -> dict:
    """按类别分组：键是「指标名 → 记录里 list 字段名」。"""
    by_cat: dict[str, dict[str, list[float]]] = {}
    for q in queries:
        cat = q.get("category") or "?"
        slot = by_cat.setdefault(cat, {k: [] for k in keys})
        for name, field in keys.items():
            slot[name].extend(q.get(field) or [])
    return {cat: {name: stats(samples) for name, samples in slot.items()} for cat, slot in sorted(by_cat.items())}


def md_table(title: str, agg: dict[str, dict], metric: str) -> list[str]:
    lines = [f"### {title}", "", "| 类别 | 样本数 | P50 (ms) | P95 (ms) | P99 (ms) | max (ms) |", "|---|---|---|---|---|---|"]
    for cat, m in agg.items():
        s = m.get(metric) or {}
        lines.append(f"| {cat} | {s.get('count')} | {s.get('p50')} | {s.get('p95')} | {s.get('p99')} | {s.get('max')} |")
    lines.append("")
    return lines


def render_md(report: dict) -> str:
    sql, e2e = report.get("sql") or {}, report.get("e2e") or {}
    db = (sql.get("db") or e2e.get("seeded_db") or {})
    lines = ["# memory.search 实测（10L 迁移 Gate 4 最后一项）", "",
             f"- 跑的时间：{report['meta']['started_at']}（{report['meta']['host']}，repeat={report['meta']['repeat']}）",
             f"- 快照：`{report['meta'].get('snapshot')}`（跑的是它的副本 `{report['meta'].get('work_db')}`：快照目录一个字节不碰）",
             f"- 库：memory_items {db.get('memory_items')} 行 / memory_claims {db.get('memory_claims')} 行 / "
             f"superseded+expired {db.get('old_claims')} 行，sqlite {db.get('sqlite_version')}，"
             f"consolidation_state 列：{'有' if db.get('schema_has_consolidation_state') else '无（老快照，等价 SQL 不给这一条 WHERE，见文末）'}",
             f"- 查询集：`{report['meta']['queries_file']}`（{report['meta']['query_count']} 条）",
             f"- 阈值口径：稀疏词 P95 > {THRESHOLD_MS:.0f}ms 需按存储契约层根治（不建索引则不改应用层）", ""]
    if sql:
        lines += md_table("① 候选检索 SQL 层（等价 SQL，直接对着库跑）", sql.get("agg") or {}, "item_ms")
        lines += md_table("① 候选检索 SQL 层：两条连跑（item + old）", sql.get("agg") or {}, "both_ms")
    if e2e:
        lines += md_table("② 端到端 memory.search（临时核灌入快照后，产品自己的工具函数）", e2e.get("agg") or {}, "ms")
    if sql.get("plans"):
        lines += ["### 执行计划（EXPLAIN QUERY PLAN）", ""]
        for cat, p in sql["plans"].items():
            lines += [f"- **{cat}** · `{p['query']}`", f"  - item: `{'; '.join(p['item'])}`",
                      f"  - old: `{'; '.join(p['old'])}`", f"  - count: `{'; '.join(p['count'])}`"]
        lines.append("")
    if sql.get("queries"):
        lines += ["### 每条查询（SQL 层）", "", "| id | 类别 | terms | 命中数 | item rows | item P50 | old P50 | both P50 | 查询 |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for q in sql["queries"]:
            i50, o50, b50 = pct(q["item_ms"], 50), pct(q["old_ms"], 50), pct(q["both_ms"], 50)
            lines.append(f"| {q['id']} | {q['category']} | {q['terms']} | {q['hits']} | {q['item_rows']} | {i50} | {o50} | {b50} | `{q['query']}` |")
        lines.append("")
    if e2e.get("queries"):
        lines += ["### 每条查询（端到端）", "", "| id | 类别 | 命中数 | tier 分布 | P50 (ms) | P95 (ms) | max (ms) | 查询 |",
                  "|---|---|---|---|---|---|---|---|"]
        for q in e2e["queries"]:
            tiers = ", ".join(f"{k}×{v}" for k, v in sorted((q.get("tiers") or {}).items(), key=lambda kv: str(kv[0])))
            lines.append(f"| {q['id']} | {q['category']} | {q['hits']} | {tiers or '-'} | {pct(q['ms'], 50)} | "
                         f"{pct(q['ms'], 95)} | {round(max(q['ms']), 2) if q['ms'] else None} | `{q['query']}` |")
        lines.append("")
    return "\n".join(lines)


def work_copy(snapshot: Path, workdir: Path) -> Path:
    """把快照拷一份再跑：快照目录（WAL 的 -shm）一个字节都不碰，两次跑的数也好对比。
    返回副本路径；副本目录由调用方删。"""
    workdir.mkdir(parents=True, exist_ok=True)
    dst = workdir / "world_base.db"
    shutil.copy2(snapshot, dst)
    wal = snapshot.with_name(snapshot.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        shutil.copy2(wal, dst.with_name(dst.name + "-wal"))
    return dst


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="memory.search 的 SQL 层 / 端到端耗时实测")
    ap.add_argument("--db", default=os.environ.get("PAM_BENCH_SNAPSHOT") or str(DEFAULT_DB), help="world 快照库（只读打开）")
    ap.add_argument("--queries", default=str(DEFAULT_QUERIES), help="查询集 JSON")
    ap.add_argument("--repeat", type=int, default=5, help="每条查询计时的遍数（另有 1 遍热身）")
    ap.add_argument("--mode", choices=("both", "sql", "e2e"), default="both")
    ap.add_argument("--out", default=str(CORE.parent / "docs" / "bench" / "memory-search"), help="结果目录")
    ap.add_argument("--keep-home", action="store_true", help="e2e 的临时核数据目录留着排错（默认删掉）")
    a = ap.parse_args(argv)
    db, qfile, out_dir = Path(a.db).expanduser(), Path(a.queries), Path(a.out)
    if not db.exists():
        raise SystemExit(f"快照库不存在：{db}（用 --db 指一份；默认是 heyi 上 eval 的 local_snapshot）")
    repeat = max(1, a.repeat)
    data = load_queries(qfile)
    queries = data["queries"]
    workdir = Path(tempfile.mkdtemp(prefix="mem-bench-db-"))
    use_db = work_copy(db, workdir)  # 快照只读：跑的是这一份副本
    report: dict = {"meta": {"started_at": time.strftime("%F %T"), "host": os.uname().nodename, "repeat": repeat,
                             "queries_file": str(qfile), "query_count": len(queries), "mode": a.mode,
                             "python": sys.version.split()[0], "threshold_ms": THRESHOLD_MS,
                             "snapshot": str(db), "work_db": str(use_db), "queries_meta": data.get("meta") or {}}}
    t0 = time.perf_counter()
    if a.mode in ("both", "sql"):
        report["sql"] = sql_mode(use_db, queries, repeat)
        report["sql"]["agg"] = aggregate(report["sql"]["queries"],
                                         {"item_ms": "item_ms", "old_ms": "old_ms", "both_ms": "both_ms"})
        print(render_md({**report, "e2e": None}))
    if a.mode in ("both", "e2e"):
        report["e2e"] = e2e_mode(use_db, queries, repeat, a.keep_home)
        report["e2e"]["agg"] = aggregate(report["e2e"]["queries"], {"ms": "ms"})
    report["meta"]["seconds"] = round(time.perf_counter() - t0, 1)
    shutil.rmtree(workdir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "memory-search-bench.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_md(report)
    (out_dir / "memory-search-bench.md").write_text(md, encoding="utf-8")
    print(md)
    sparse = ((report.get("sql") or {}).get("agg") or {}).get("sparse") or {}
    p95 = (sparse.get("item_ms") or {}).get("p95")
    if p95 is not None:
        print(f"→ 稀疏词 SQL 层 P95 = {p95} ms（阈值 {THRESHOLD_MS:.0f} ms）：{'超阈值' if p95 > THRESHOLD_MS else '未超阈值'}")
    print(f"结果写在 {out_dir}（memory-search-bench.json / .md），总耗时 {report['meta']['seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
