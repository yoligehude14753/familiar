# mac.fs 的删除与成堆媒体（bugs-0.3.9.1 M2）：删掉的临时 worktree / CI 检出每个文件一条 file.removed，单目录成百张 drawable 逐个入库。
# 入口（hygiene.fs_filter，挡已装的 0.3.9.1 Mac）：从没入过库的东西的删除不收，单目录逐个记的图片音视频最多 MEDIA_DIR_CAP 条，CI runner 目录不收；
# 后台清理（VERSION 2）把已入库的同类删掉。
from __future__ import annotations

import hashlib
import time

from pam.store.db import new_id, now
from pam.ingest import hygiene

FS = "mac.fs"


def reg(app) -> None:
    app.ingest.register_source(FS, platform="macos", origin_kind="file")


def item(kind: str, rel: str, **meta) -> dict:
    """rel 是家目录下的相对路径；meta 折进正文末行，和 Mac 端 Observation.dict() 一样按键排序。"""
    path = f"/Users/u/{rel}"
    m = {"path": path, **meta}
    text = f"~/{rel}\n[meta] " + "; ".join(f"{k}={m[k]}" for k in sorted(m))
    return {"kind": kind, "text": text, "raw_ref": f"file://{path}", "observed_at": 1_794_300_000_000,
            "dedup_key": hashlib.sha256(f"{kind}|{rel}|{sorted(m.items())}".encode()).hexdigest()}


def meta(rel: str) -> dict:
    return item("file.meta", rel, deep="false", size=21)


def raw(app, it: dict) -> None:
    oid, t = new_id("obs"), now()
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, raw_ref, content_hash, created_at) VALUES(?,?,?,?,?,?,?)",
                  (oid, FS, it["kind"], t, it["raw_ref"], hashlib.sha256(oid.encode()).hexdigest(), t))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (oid, it["text"]))


def rows(app, kind: str | None = None) -> list[str]:
    q = "SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?" + (" AND kind=?" if kind else "")
    return sorted(r["text"].split("\n", 1)[0] for r in app.db.all(q, (FS, kind) if kind else (FS,)))


def test_fs_keep_removed_zones_and_runner_dirs():
    keep = lambda it: hygiene.fs_keep(it["kind"], it["text"])  # noqa: E731
    assert keep(item("file.removed", "Documents/pam-wt", zone="dir", children=2242))
    assert keep(item("file.removed", "Documents/apk/res/drawable", zone="bulk", children=25))
    assert keep(item("file.dir_meta", "Documents/apk/res/drawable", zone="media", children=25))
    assert not keep(item("file.removed", "Documents/x", zone="weird"))
    assert not keep(item("file.removed", "code/node_modules", zone="dir"))
    for rel in ("actions-runner-2/_work/_actions/_temp_ef1f/_staging/upload-artifact-x/CODE_OF_CONDUCT.md", "actions-runner/_work/_temp/a.html",
                "actions-runner/_diag/Runner.log.txt", "actions-runner/_work/_tool/node/README.md"):
        assert not keep(meta(rel)) and not keep(item("file.removed", rel)), rel
    assert keep(meta("Documents/方案.docx")) and keep(item("file.removed", "Documents/方案.docx"))


def test_put_drops_removed_of_never_ingested(app):
    reg(app)
    assert app.ingest.put_observations(FS, [meta("Documents/a.pdf"), meta("Documents/proj/x.md"), meta("Desktop/s.png")]) == 3
    wt = [item("file.removed", f"Documents/pam-wt-0392/docs/d{i}.md") for i in range(150)]
    batch = [
        item("file.removed", "Documents/a.pdf"),                                        # 入过库：收
        item("file.removed", "Documents/b.pdf"),                                        # 从没入过库：不收
        item("file.removed", "Documents/proj", zone="dir", children=12),                # 目录没了、下面有入过库的：收
        item("file.removed", "Documents/pam-wt-0392", zone="dir", children=2242),       # 整个 worktree 没了、从没入过库：不收
        item("file.removed", "Desktop", zone="bulk", children=30),                      # 目录还在、一批删了很多，下面有入过库的：收
        item("file.removed", "actions-runner/_work/_actions/x/README.md"),             # runner 目录：不收
        *wt,
    ]
    assert app.ingest.put_observations(FS, batch, cursor={"event_id": "9"}) == 3
    assert rows(app, "file.removed") == ["~/Desktop", "~/Documents/a.pdf", "~/Documents/proj"]
    assert app.ingest.get_cursor(FS) == {"event_id": "9"}  # 全丢的那些水位照常推进
    # 同一批先报新增、后报删除：删除认得这批里的新增
    assert app.ingest.put_observations(FS, [meta("Documents/c.pdf"), item("file.removed", "Documents/c.pdf")]) == 2


def test_put_caps_media_per_dir(app):
    reg(app)
    d = "Documents/doubao-re/res/res/drawable-hdpi"
    assert app.ingest.put_observations(FS, [meta(f"{d}/i{i}.png") for i in range(15)]) == 15
    assert app.ingest.put_observations(FS, [meta(f"{d}/i{i}.png") for i in range(15, 30)] + [meta(f"{d}/notes.md")]) == 6  # 到 20 张为止，文档照收
    assert app.ingest.put_observations(FS, [meta(f"Desktop/s{i}.jpg") for i in range(3)]) == 3
    assert app.ingest.put_observations(FS, [item("file.dir_meta", d, zone="media", children=30, deep="false")]) == 1
    n = app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=? AND kind='file.meta' AND raw_ref LIKE ?", (FS, f"%/{d}/%.png"))["n"]
    assert n == hygiene.MEDIA_DIR_CAP


def test_filter_cost_with_many_rows(app):
    """线上量级：上万条已入库，删掉的 worktree 一批 200 条删除，入口过滤不该拖慢上报。"""
    reg(app)
    with app.db.write() as c:
        t = now()
        bulk = [(new_id("obs"), i) for i in range(12_000)]
        c.executemany("INSERT INTO observations(id, source, kind, observed_at, raw_ref, content_hash, created_at) VALUES(?,?,?,?,?,?,?)",
                      [(oid, FS, "file.meta", t, f"file:///Users/u/d/f{i}.md", f"h{i}", t) for oid, i in bulk])
        c.executemany("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", [(oid, f"~/d/f{i}.md") for oid, i in bulk])
    batch = [item("file.removed", f"Documents/pam-wt-0392/x/f{i}.md") for i in range(200)]
    t0 = time.perf_counter()
    for _ in range(5):
        assert app.ingest.put_observations(FS, batch) == 0
    assert (time.perf_counter() - t0) / 5 < 0.5
