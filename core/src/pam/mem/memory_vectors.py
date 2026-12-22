# 记忆检索的向量一路：BM25（memory.search）之外，可选地按语义再排一遍，两路用 RRF（k=60）合并。
# 向量模型沿用记忆去重的那一个（policies/memory.toml 的 dedup.embed_model，或 llm_kinds 里 kind "memory.embed" 的 model），
# 算向量复用 memory._embed。没配模型时 fuse 原样返回 BM25 结果的前 top_k 条：不建表、不查库、不调模型。
# 向量存在 memory_vectors（本模块是属主）：按 ref 一行，记下模型名、维数、正文哈希；模型名变了整表作废，正文变了那一行重算；
# 只在检索时对候选里缺的批量补算。不存原文；遗忘时钩子 forget 删掉 memory_fts 里已经没有的 ref。
from __future__ import annotations

import hashlib
import logging
import math
import time
import weakref
from array import array
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .memory import Memory

log = logging.getLogger("pam.memory_vectors")

RRF_K = 60
RECALL_SCAN = 300       # 除 BM25 命中之外，再从 memory_fts 取最近这么多行一起按语义排
EMBED_BATCH = 64        # 补算缺的向量时每次请求最多带几段正文
SEMANTIC_FACTOR = 2     # 语义一路最多出 top_k 的几倍参与合并

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS memory_vectors (
  ref TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, hash TEXT NOT NULL DEFAULT '', vec BLOB NOT NULL, updated_at REAL NOT NULL)""",
]

_ensured: "weakref.WeakSet[Any]" = weakref.WeakSet()  # 已经建过表的库对象，同一个库只执行一次建表


# 出处：nanoMuse nanomuse/memory/embeddings.py cosine（GPL-3.0-or-later）；改为维数不同时返回 0
def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


# 出处：nanoMuse nanomuse/memory/embeddings.py fuse（GPL-3.0-or-later）；改为按 dict 的 ref 合并、k 可传，同分时先出现的在前
def rrf(*rankings: list[dict], limit: int, k: int = RRF_K) -> list[dict]:
    """倒数排名融合：两路都靠前的胜过只在一路排第一的。同一个 ref 取最先出现的那个元素（BM25 一路排在前面传，保留它的 hits 等字段）。"""
    score: dict[str, float] = {}
    items: dict[str, dict] = {}
    first_seen: dict[str, int] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            ref = item["ref"]
            score[ref] = score.get(ref, 0.0) + 1.0 / (k + rank + 1)
            items.setdefault(ref, item)
            first_seen.setdefault(ref, len(first_seen))
    order = sorted(score, key=lambda ref: (-score[ref], first_seen[ref]))
    return [items[ref] for ref in order[: max(0, limit)]]


# 出处：nanoMuse nanomuse/memory/embeddings.py standouts（GPL-3.0-or-later）；改为对 (相似度, 行) 元组
def standouts(scored: list[tuple[float, dict]], limit: int) -> list[dict]:
    """相似度明显高出一截的，近的在前。不同模型的余弦尺度不同（有的无关是 0.1、有的是 0.45），所以门槛是相对的：
    高于均值；候选够多（≥ 8）时高于均值加一个标准差。"""
    if not scored:
        return []
    values = [similarity for similarity, _ in scored]
    mean = sum(values) / len(values)
    cut = mean
    if len(values) >= 8:
        cut = mean + math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))
    kept = sorted((pair for pair in scored if pair[0] >= cut), key=lambda pair: -pair[0])
    return [row for _, row in kept[:limit]]


def embed_model(memory: "Memory") -> str:
    """当前的向量模型名，与 memory._embed 的取法一致；空 = 没配。"""
    from ..model.llm_kinds import kind_cfg
    from .memory import pol

    return kind_cfg(memory.app, "memory.embed").model or pol("dedup.embed_model", "") or ""


def _text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def pack(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def unpack(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return values.tolist()


def _ensure_table(db) -> None:
    if db not in _ensured:
        db.ensure(SCHEMA)
        _ensured.add(db)


def _candidates(memory: "Memory", bm25_hits: list[dict]) -> list[dict]:
    """要按语义排的行：BM25 命中的，加 memory_fts 最近的一批。正文一律取索引里的（BM25 结果里条目正文被改写成带日期的行）。"""
    db = memory.db
    rows: dict[str, dict] = {}
    refs = [hit["ref"] for hit in bm25_hits]
    if refs:
        marks = ",".join("?" * len(refs))
        for row in db.all(f"SELECT ref, kind, text FROM memory_fts WHERE ref IN ({marks})", refs):
            rows.setdefault(row["ref"], row)
    for row in db.all("SELECT ref, kind, text FROM memory_fts ORDER BY rowid DESC LIMIT ?", (RECALL_SCAN,)):
        rows.setdefault(row["ref"], row)
    return [row for row in rows.values() if (row.get("text") or "").strip()]


async def _vectors_for(memory: "Memory", model: str, rows: list[dict]) -> dict[str, list[float]] | None:
    """rows 里每个 ref 的向量：库里有且模型、正文哈希对得上的直接用，缺的批量补算并存下。模型名变了先整表作废。补算失败返回 None。"""
    db = memory.db
    _ensure_table(db)
    if db.one("SELECT 1 AS x FROM memory_vectors WHERE model<>? LIMIT 1", (model,)) is not None:
        with db.write() as conn:
            conn.execute("DELETE FROM memory_vectors")
        log.info("向量模型换成了 %s：memory_vectors 整表作废，检索时重算", model)
    wanted = {row["ref"]: _text_hash(row["text"]) for row in rows}
    stored: dict[str, list[float]] = {}
    refs = list(wanted)
    for start in range(0, len(refs), 500):
        part = refs[start:start + 500]
        marks = ",".join("?" * len(part))
        for row in db.all(f"SELECT ref, hash, vec FROM memory_vectors WHERE model=? AND ref IN ({marks})", [model, *part]):
            if row["hash"] == wanted[row["ref"]]:
                stored[row["ref"]] = unpack(row["vec"])
    missing = [row for row in rows if row["ref"] not in stored]
    for start in range(0, len(missing), EMBED_BATCH):
        batch = missing[start:start + EMBED_BATCH]
        embedded = await memory._embed([row["text"] for row in batch])
        if not embedded or len(embedded) != len(batch):
            return None
        now = time.time()
        with db.write() as conn:
            conn.executemany(
                "INSERT INTO memory_vectors(ref, model, dim, hash, vec, updated_at) VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(ref) DO UPDATE SET model=excluded.model, dim=excluded.dim, hash=excluded.hash, vec=excluded.vec, updated_at=excluded.updated_at",
                [(row["ref"], model, len(vec), wanted[row["ref"]], pack(vec), now) for row, vec in zip(batch, embedded)],
            )
        for row, vec in zip(batch, embedded):
            stored[row["ref"]] = list(vec)
    return stored


def _as_hit(memory: "Memory", row: dict, claims: dict[str, dict]) -> dict:
    """只在语义一路出现的行，转成和 memory.search 一样的结构；条目同样换成带日期、到期日和标记的那一行。"""
    text = row["text"]
    if row["kind"] == "claim" and row["ref"] in claims:
        text = memory.claim_line(claims[row["ref"]])
    return {"ref": row["ref"], "kind": row["kind"], "text": text, "hits": 0}


async def fuse(memory: "Memory", query: str, bm25_hits: list[dict], top_k: int) -> list[dict]:
    """BM25 结果与语义排序用 RRF 合并，返回 top_k 条，元素结构同 memory.search（ref / kind / text / hits）。
    没配向量模型：原样返回 bm25_hits[:top_k]，不做任何别的事。任何异常或向量算不出来：记日志，退回 bm25_hits[:top_k]。"""
    fallback = bm25_hits[: max(0, top_k)]
    try:
        model = embed_model(memory)
        if not model or top_k <= 0 or not query.strip():
            return fallback
        rows = _candidates(memory, bm25_hits)
        if not rows:
            return fallback
        query_vec = await memory._embed([query])
        if not query_vec:
            return fallback
        vectors = await _vectors_for(memory, model, rows)
        if vectors is None:
            return fallback
        scored = [(cosine(query_vec[0], vectors[row["ref"]]), row) for row in rows if row["ref"] in vectors]
        by_meaning = standouts(scored, limit=SEMANTIC_FACTOR * top_k)
        known = {hit["ref"] for hit in bm25_hits}
        claim_ids = [row["ref"] for row in by_meaning if row["kind"] == "claim" and row["ref"] not in known]
        claims: dict[str, dict] = {}
        if claim_ids:
            marks = ",".join("?" * len(claim_ids))
            claims = {row["claim_id"]: row for row in memory.db.all(f"SELECT * FROM memory_claims WHERE claim_id IN ({marks})", claim_ids)}
        semantic = [_as_hit(memory, row, claims) for row in by_meaning]
        return rrf(bm25_hits, semantic, limit=top_k)
    except Exception:  # 向量一路坏了不挡检索
        log.warning("向量检索失败，退回 BM25 结果", exc_info=True)
        return fallback


def forget(app: Any, scope, cx=None) -> dict[str, int]:
    """遗忘钩子（memory_vectors 的属主）：向量由原文算出，原文从索引里删掉后向量也不留。
    登记在 memory_fts 之后，memory_fts 的钩子先删命中的索引行，这里再删 memory_fts 里已经没有的 ref。不计入遗忘结果的层数（是索引的副本）。"""
    conn = scope.conn(app, cx)
    if not conn.has("memory_vectors") or not conn.has("memory_fts"):
        return {}
    refs = [row["ref"] for row in conn.all("SELECT ref FROM memory_vectors WHERE ref NOT IN (SELECT ref FROM memory_fts)")]
    for part in scope.chunks(refs):
        with conn.write() as write_conn:
            write_conn.execute(f"DELETE FROM memory_vectors WHERE ref IN ({','.join('?' * len(part))})", part)
    return {}
