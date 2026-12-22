# 记忆检索的向量一路（mem/memory_vectors.py）：未配模型时零开销原样返回、RRF 合并顺序、模型名变化整表作废重算、
# _embed 返回 None 时退回 BM25，以及 cosine / rrf 单测。_embed 一律 mock，不连真模型。
from __future__ import annotations

import pytest

from pam.mem import memory_vectors as mv

VECTORS_BY_TEXT = {
    "q": [1.0, 0.0],
    "alpha": [0.0, 1.0],
    "beta": [0.9, 0.1],
    "gamma": [1.0, 0.0],
    "delta": [0.0, 1.0],
}
FTS_ROWS = [("a", "item", "alpha"), ("b", "item", "beta"), ("c", "item", "gamma"), ("d", "item", "delta")]
BM25_HITS = [
    {"ref": "a", "kind": "item", "text": "alpha", "hits": 2},
    {"ref": "b", "kind": "item", "text": "beta", "hits": 1},
]


def _seed_index(app) -> None:
    with app.db.write() as conn:
        conn.execute("DELETE FROM memory_fts")
        conn.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", FTS_ROWS)


def _has_vectors_table(app) -> bool:
    return bool(app.db.all("SELECT name FROM sqlite_master WHERE type='table' AND name='memory_vectors'"))


class RecordingEmbed:
    """按正文查表返回向量，并记下每次请求带了哪些正文。"""

    def __init__(self, result_override=None):
        self.calls: list[list[str]] = []
        self.result_override = result_override

    async def __call__(self, texts):
        self.calls.append(list(texts))
        if self.result_override is not None:
            return self.result_override(texts)
        return [VECTORS_BY_TEXT[text] for text in texts]

    def embedded_texts(self) -> list[str]:
        return [text for call in self.calls for text in call]


def _use_model(monkeypatch, model_name: str) -> None:
    monkeypatch.setattr(mv, "embed_model", lambda memory: model_name)


def test_cosine_basic_cases():
    assert mv.cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert mv.cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert mv.cosine([1.0, 2.0], [-1.0, -2.0]) == pytest.approx(-1.0)
    assert mv.cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert mv.cosine([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0
    assert mv.cosine([], []) == 0.0


def test_rrf_orders_by_reciprocal_rank_and_keeps_first_element():
    keyword = [{"ref": "a", "hits": 3}, {"ref": "b", "hits": 1}]
    meaning = [{"ref": "c", "hits": 0}, {"ref": "b", "hits": 0}]
    fused = mv.rrf(keyword, meaning, limit=3)
    # b：1/62 + 1/62 最高；a、c 都是 1/61，同分时先出现的 a 在前
    assert [item["ref"] for item in fused] == ["b", "a", "c"]
    assert fused[0]["hits"] == 1  # 同一个 ref 保留第一路（BM25）的元素
    assert [item["ref"] for item in mv.rrf(keyword, meaning, limit=1)] == ["b"]
    assert mv.rrf(keyword, limit=0) == []
    custom_k = mv.rrf([{"ref": "x"}], [{"ref": "y"}, {"ref": "x"}], limit=2, k=0)
    assert [item["ref"] for item in custom_k] == ["x", "y"]


def test_pack_roundtrip():
    assert mv.unpack(mv.pack([0.5, -1.25, 2.0])) == [0.5, -1.25, 2.0]


async def test_no_model_returns_bm25_without_embedding(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "")
    embed = RecordingEmbed()
    monkeypatch.setattr(app.memory, "_embed", embed)
    result = await mv.fuse(app.memory, "q", BM25_HITS, top_k=1)
    assert result == BM25_HITS[:1]
    assert embed.calls == []
    assert not _has_vectors_table(app)


async def test_rrf_merge_order_with_vectors(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "embed-m1")
    embed = RecordingEmbed()
    monkeypatch.setattr(app.memory, "_embed", embed)
    result = await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)
    # 语义一路：gamma(1.0)、beta(≈0.99) 高于均值入选；alpha、delta 为 0 落选
    assert [hit["ref"] for hit in result] == ["b", "a", "c"]
    assert result[0] == BM25_HITS[1]
    assert result[2] == {"ref": "c", "kind": "item", "text": "gamma", "hits": 0}
    assert set(embed.embedded_texts()) == {"q", "alpha", "beta", "gamma", "delta"}
    rows = app.db.all("SELECT ref, model, dim FROM memory_vectors ORDER BY ref")
    assert [(row["ref"], row["model"], row["dim"]) for row in rows] == [(ref, "embed-m1", 2) for ref in "abcd"]


async def test_model_change_invalidates_and_recomputes(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "embed-m1")
    embed = RecordingEmbed()
    monkeypatch.setattr(app.memory, "_embed", embed)
    await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)

    embed.calls.clear()
    await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)
    assert embed.calls == [["q"]]  # 同一模型：库里的向量直接用，只算查询

    embed.calls.clear()
    _use_model(monkeypatch, "embed-m2")
    result = await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)
    assert set(embed.embedded_texts()) == {"q", "alpha", "beta", "gamma", "delta"}
    assert {row["model"] for row in app.db.all("SELECT model FROM memory_vectors")} == {"embed-m2"}
    assert [hit["ref"] for hit in result] == ["b", "a", "c"]


async def test_changed_text_is_reembedded(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "embed-m1")
    embed = RecordingEmbed()
    monkeypatch.setattr(app.memory, "_embed", embed)
    await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)
    with app.db.write() as conn:
        conn.execute("UPDATE memory_fts SET text='gamma' WHERE ref='d'")
    embed.calls.clear()
    await mv.fuse(app.memory, "q", BM25_HITS, top_k=3)
    assert embed.calls == [["q"], ["gamma"]]


async def test_embed_none_falls_back_to_bm25(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "embed-m1")
    monkeypatch.setattr(app.memory, "_embed", RecordingEmbed(result_override=lambda texts: None))
    assert await mv.fuse(app.memory, "q", BM25_HITS, top_k=1) == BM25_HITS[:1]

    def only_query(texts):
        return [VECTORS_BY_TEXT["q"]] if texts == ["q"] else None

    monkeypatch.setattr(app.memory, "_embed", RecordingEmbed(result_override=only_query))
    assert await mv.fuse(app.memory, "q", BM25_HITS, top_k=2) == BM25_HITS[:2]


async def test_exception_falls_back_to_bm25(app, monkeypatch):
    _seed_index(app)
    _use_model(monkeypatch, "embed-m1")

    async def broken_embed(texts):
        raise RuntimeError("boom")

    monkeypatch.setattr(app.memory, "_embed", broken_embed)
    assert await mv.fuse(app.memory, "q", BM25_HITS, top_k=2) == BM25_HITS[:2]
