# 入库卫生（pam/ingest/hygiene.py，0.3.9 C1 / C4）：mac.fs 只记文档类文件（规则清单和 Mac 端 IngestFileRules 逐项一致）、入口挡旧客户端的噪声、
# 升级后一次性清理只删 mac.fs 里不该记的、不碰其它源；browser.visit 同一网址一天一条——已入库的零散访问合并、新上报的原地更新。
from __future__ import annotations
from task_run_helpers import run_task

import hashlib
import re
from datetime import datetime
from pathlib import Path

from pam.store.db import new_id, now
from pam.ingest import hygiene
from pam.entry.rpc import Rpc

SWIFT = Path(__file__).resolve().parents[2] / "macos/Sources/PamMac/IngestDeny.swift"
TS = Path(__file__).resolve().parents[2] / "windows/src/ingest-files.ts"
FS, CHROME, WIN_FS = "mac.fs", "mac.chrome_history", "win.fs"


class Conn:
    def __init__(self):
        self.who = {"platform": "macos", "node_id": "mac-1"}
        self.node_ids = {"mac-1"}
        self.platform = "macos"


def swift_set(name: str) -> set[str]:
    body = SWIFT.read_text(encoding="utf-8").split(f"static let {name}: Set<String> = [", 1)[1].split("]\n", 1)[0]
    return set(re.findall(r'"([^"]+)"', body))


def reg(app, source: str, origin: str) -> None:
    app.ingest.register_source(source, platform="macos", origin_kind=origin)


def raw(app, source: str, kind: str, text: str, *, at: float | None = None, created: float | None = None, ref: str | None = None) -> str:
    """绕过入口直接写一行：模拟旧版已经入库的数据。"""
    oid, t = new_id("obs"), created or now()
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, raw_ref, content_hash, created_at) VALUES(?,?,?,?,?,?,?)",
                  (oid, source, kind, at or t, ref, hashlib.sha256(oid.encode()).hexdigest(), t))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (oid, text))
    return oid


def fmeta(path: str) -> str:
    return f"{path}\n[meta] deep=false; ext=x; mtime=1; name=x; path=/Users/u{path[1:]}; size=21"


def dmeta(path: str, zone: str) -> str:
    return f"{path}\n[meta] children=3; deep=false; mtime=1; path=/Users/u{path[1:]}; zone={zone}"


def texts(app, source: str) -> set[str]:
    return {r["text"].split("\n", 1)[0] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (source,))}


# ---------- 规则 ----------
def test_lists_match_swift():
    assert swift_set("skipDirs") == set(hygiene.SKIP_DIRS)
    assert swift_set("packageExts") == set(hygiene.PACKAGE_EXTS)
    assert swift_set("docExts") == set(hygiene.DOC_EXTS)
    assert swift_set("mediaExts") == set(hygiene.MEDIA_EXTS) and hygiene.MEDIA_EXTS < hygiene.DOC_EXTS
    assert re.search(rf"static let mediaDirCap = {hygiene.MEDIA_DIR_CAP}\n", SWIFT.read_text(encoding="utf-8"))
    assert len(hygiene.DOC_EXTS) > 100 and not hygiene.DOC_EXTS & hygiene.PACKAGE_EXTS


def test_fs_keep_rules():
    keep = lambda p, kind="file.meta": hygiene.fs_keep(kind, fmeta(p))  # noqa: E731
    # bugs-0.3.9 C1 里点名的噪声
    for p in ("~/.codex/.tmp/git-dHNeMU/HEAD", "~/.codex/cursor_context_index.json.bak", "~/.claude/file-history/ab/c.md", "~/.claude/projects/x/a.jsonl",
              "~/.android/metrics/m.txt", "~/Library/Caches/a.png", "~/code/app/node_modules/react/README.md", "~/code/app/.git/HEAD",
              "~/p/build/out.pdf", "~/p/dist/index.html", "~/p/target/doc.md", "~/p/DerivedData/x.png", "~/p/.venv/readme.txt", "~/p/__pycache__/a.txt",
              "~/p/Pods/README.md", "~/p/tmp/a.png", "~/p/Caches/a.png", "~/Applications/Familiar.app/Contents/Resources/a.png",
              "~/Pictures/Photos Library.photoslibrary/originals/1.heic", "~/Documents/稿.pages/Data/a.jpg"):
        assert not keep(p), p
    # 源代码、配置、隐藏文件、锁文件
    for p in ("~/code/main.py", "~/code/App.swift", "~/code/x.json", "~/Desktop/pam.db", "~/Desktop/.DS_Store", "~/Documents/~$报告.docx", "~/Desktop/Makefile"):
        assert not keep(p), p
    for p in ("~/Documents/方案.docx", "~/Desktop/预算.XLSX", "~/Downloads/西藏路书.pdf", "~/Desktop/截图.png", "~/Movies/片子.mp4", "~/Desktop/包.zip",
              "~/Documents/稿.pages", "~/work/Library/手册.pdf", "~/笔记.md", "/Volumes/盘/a.pdf"):
        assert keep(p), p
    assert hygiene.fs_keep("file.removed", "~/Documents/a.pdf\n[meta] path=/Users/u/Documents/a.pdf") and not hygiene.fs_keep("file.removed", "~/.codex/a.pdf")
    # 目录级：只留仓库根和「文件太多」；旧版的 library / cache / git / node_modules / package 分区不留
    assert hygiene.fs_keep("file.dir_meta", dmeta("~/code/app", "repo")) and hygiene.fs_keep("file.dir_meta", dmeta("~/Desktop/frames", "bulk"))
    for p, z in (("~/Library/Caches", "library"), ("~/code/app/.git", "git"), ("~/code/app/node_modules", "node_modules"), ("~/x/.venv", "cache"),
                 ("~/Applications/Familiar.app", "package"), ("~/.codex", "repo")):
        assert not hygiene.fs_keep("file.dir_meta", dmeta(p, z)), p
    assert hygiene.fs_keep("screen.app", "~/.codex/whatever")  # 不是 file.* 的 kind 不管
    # .key：小文件当私钥不记；Keynote 文稿（大文件，或 size=0 的文档包）记
    key = lambda size: hygiene.fs_keep("file.meta", f"~/Documents/a.key\n[meta] deep=false; ext=key; mtime=1; name=a.key; path=/Users/u/Documents/a.key; secret_like=true; size={size}")  # noqa: E731
    assert not key(1704) and key(3_000_000) and key(0)
    assert not keep("~/go/pkg/mod/github.com/x/README.md")
    assert re.search(r"minKeynoteBytes: Int64 = 32 \* 1024", SWIFT.read_text(encoding="utf-8")) and hygiene.MIN_KEYNOTE_BYTES == 32 * 1024


# ---------- 入口 ----------
def test_put_drops_fs_noise_only_for_mac_fs(app):
    reg(app, FS, "file")
    reg(app, "mac.screen", "screen")
    items = [{"kind": "file.meta", "text": fmeta(p)} for p in ("~/.codex/.tmp/git-x/HEAD", "~/Documents/a.pdf", "~/code/main.py")]
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev["payload"]) if ev["event"] == "ingest.updated" else None)
    assert app.ingest.put_observations(FS, items, cursor={"last": "x"}) == 1
    assert texts(app, FS) == {"~/Documents/a.pdf"} and app.ingest.get_cursor(FS) == {"last": "x"}  # 丢了噪声，水位照常推进
    assert seen[-1]["added"] == 1
    # 全是噪声的一批：一条不写，水位照常
    assert app.ingest.put_observations(FS, items[:1], cursor={"last": "y"}) == 0 and app.ingest.get_cursor(FS) == {"last": "y"}
    # 别的源同样的文本不受影响
    assert app.ingest.put_observations("mac.screen", [{"kind": "file.meta", "text": fmeta("~/.codex/a")}, {"kind": "screen.app", "text": "~/.codex/b"}]) == 2


def ts_set(name: str) -> set[str]:
    body = TS.read_text(encoding="utf-8").split(f"export const {name} = new Set([", 1)[1].split("])\n", 1)[0]
    return set(re.findall(r"'([^']+)'", body))


def test_lists_match_windows():
    """Windows 壳的文件源（windows/src/ingest-files.ts）和 Mac、Core 同一份清单。"""
    assert ts_set("SKIP_DIRS") == set(hygiene.SKIP_DIRS)
    assert ts_set("PACKAGE_EXTS") == set(hygiene.PACKAGE_EXTS)
    assert ts_set("DOC_EXTS") == set(hygiene.DOC_EXTS)
    assert ts_set("MEDIA_EXTS") == set(hygiene.MEDIA_EXTS)
    assert ts_set("HOME_SKIP") == set(hygiene.HOME_SKIP)
    src = TS.read_text(encoding="utf-8")
    assert f"export const MEDIA_DIR_CAP = {hygiene.MEDIA_DIR_CAP}\n" in src and "export const MIN_KEYNOTE_BYTES = 32 * 1024\n" in src


def test_put_filters_windows_fs_like_mac(app):
    """win.fs 入口过同一套规则：AppData、依赖目录、源代码不收，从没入过库的删除不收；正文第一行是 ~/ 开头的正斜杠路径。"""
    app.ingest.register_source(WIN_FS, platform="windows", origin_kind="file")
    win = lambda p: f"{p}\n[meta] deep=false; ext=x; mtime=1; name=x; path=C:/Users/u{p[1:]}; size=21"  # noqa: E731
    items = [{"kind": "file.meta", "text": win(p), "raw_ref": "file://C:/Users/u" + p[1:]}
             for p in ("~/AppData/Local/Temp/a.pdf", "~/Documents/方案.docx", "~/proj/node_modules/x/README.md", "~/code/main.py")]
    items.append({"kind": "file.removed", "text": "~/Downloads/从没见过.pdf", "raw_ref": "file://C:/Users/u/Downloads/从没见过.pdf"})
    assert app.ingest.put_observations(WIN_FS, items, cursor={"event_seq": "1"}) == 1
    assert texts(app, WIN_FS) == {"~/Documents/方案.docx"} and app.ingest.get_cursor(WIN_FS) == {"event_seq": "1"}
    gone = {"kind": "file.removed", "text": "~/Documents/方案.docx", "raw_ref": "file://C:/Users/u/Documents/方案.docx"}
    assert app.ingest.put_observations(WIN_FS, [gone]) == 1  # 入过库的删除照收
    assert hygiene.fs_keep("file.meta", "~/work/AppData/手册.pdf")  # 只有家目录那一层的 AppData 不进


def test_windows_sources_have_labels(app):
    from pam.chat.first_screen import LABELS

    for s in ("win.chrome_history", "win.edge_history", "win.brave_history", "win.bookmarks", "win.fs"):
        assert s in LABELS, s


# ---------- 浏览历史按天合并 ----------
def vtext(title: str, url: str, extra: str = "") -> str:
    return f"{title}\n{url}\n[meta] browser=chrome; {extra}domain=x.com; profile=Default; title={title}; url={url}"


def test_merge_visits(app):
    reg(app, CHROME, "browser")
    reg(app, "mac.bookmarks", "browser")
    tz = app.tasks.tz
    d1 = datetime(2026, 11, 9, 12, tzinfo=tz).timestamp()
    d2 = d1 + 86400
    u, g = "https://x.com/inbox", "https://x.com/grok?token=[redacted]"
    for i in range(5):
        raw(app, CHROME, "browser.visit", vtext("收件箱", u), at=d1 + i * 60, ref=f"chrome:Default:visit:{i}")
    raw(app, CHROME, "browser.visit", vtext("收件箱 (1)", u), at=d1 + 600, ref="chrome:Default:visit:9")  # 同一网址标题变了也算同一条
    for i in range(3):
        raw(app, CHROME, "browser.visit", vtext("收件箱", u), at=d2 + i * 60, ref=f"chrome:Default:visit:{20 + i}")  # 另一天
    raw(app, CHROME, "browser.visit", vtext("收件箱", u), at=d1, ref="chrome:Profile 1:visit:1")  # 另一个浏览器配置
    raw(app, CHROME, "browser.visit", vtext("Grok", g), at=d1 + 5, ref="chrome:Default:visit:30")
    raw(app, CHROME, "browser.visit", "no url here", at=d1, ref="chrome:Default:visit:31")  # 认不出网址：不碰
    raw(app, CHROME, "other.kind", vtext("收件箱", u), at=d1, ref="chrome:Default:visit:32")
    raw(app, "mac.bookmarks", "browser.bookmark", vtext("收件箱", u), at=d1, ref="chrome:Default:bookmark:abc")
    raw(app, "mac.bookmarks", "browser.bookmark", vtext("收件箱", u), at=d1, ref="chrome:Default:bookmark:abd")

    out = app.ingest.merge_visits()
    assert out == {"scanned": 11, "merged": 2, "deleted": 7}
    rows = {r["raw_ref"]: r for r in app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? AND kind='browser.visit'", (CHROME,))}
    h = hashlib.sha256(u.encode()).hexdigest()[:16]
    one = rows[f"chrome:Default:day:2026-11-09:{h}"]
    assert one["observed_at"] == d1 + 600 and one["text"].startswith("收件箱 (1)\n" + u)  # 最近访问时间和最新标题
    assert one["text"].endswith("; visits=6") and "[meta] browser=chrome; day=2026-11-09; domain=x.com" in one["text"]
    assert rows[f"chrome:Default:day:2026-11-10:{h}"]["text"].endswith("; visits=3")
    assert rows[f"chrome:Profile 1:day:2026-11-09:{h}"]["text"].endswith("; visits=1")
    assert rows[f"chrome:Default:day:2026-11-09:{hashlib.sha256(g.encode()).hexdigest()[:16]}"]["text"].endswith("; visits=1")
    assert "chrome:Default:visit:31" in rows and len(rows) == 5
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source='mac.bookmarks'")["n"] == 2  # 书签不碰
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE kind='other.kind'")["n"] == 1
    assert app.ingest.merge_visits() == {"scanned": 4, "merged": 0, "deleted": 0}  # 再跑一遍什么都不改
    # 合并后的指纹和 Mac 端重发时一致：同样的次数再报不新增也不改
    ref = one["raw_ref"]
    dedup = hashlib.sha256(f"{ref}|6|{int(d1 + 600)}".encode()).hexdigest()
    item = {"kind": "browser.visit", "observed_at": d1 + 600, "text": "来自 Mac", "raw_ref": ref, "dedup_key": dedup}
    assert app.ingest.put_observations(CHROME, [item]) == 0
    assert app.db.one("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (one["id"],))["text"] == one["text"]


def test_merge_keeps_day_row_over_stray_visits(app):
    """没升级的客户端又报了零散访问：并进已有的按天那条（它的次数是当天绝对值），不重复加。"""
    reg(app, CHROME, "browser")
    tz = app.tasks.tz
    d1 = datetime(2026, 11, 9, 12, tzinfo=tz).timestamp()
    u = "https://x.com/inbox"
    ref = f"chrome:Default:day:2026-11-09:{hashlib.sha256(u.encode()).hexdigest()[:16]}"
    keep = raw(app, CHROME, "browser.visit", vtext("收件箱", u, "day=2026-11-09; ") + "; visits=4", at=d1 + 300, ref=ref)
    for i in range(2):
        raw(app, CHROME, "browser.visit", vtext("收件箱", u), at=d1 + i, ref=f"chrome:Default:visit:{i}")
    assert app.ingest.merge_visits()["deleted"] == 2
    rows = app.db.all("SELECT id, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (CHROME,))
    assert [r["id"] for r in rows] == [keep] and rows[0]["text"].endswith("; visits=4")
    assert (app.ingest.purge_expired() | {"x": 1})["observations"] == 0


async def test_day_visit_publish_updates_in_place(app):
    r, conn = Rpc(app, background=lambda c: None), Conn()
    await r.call("sources.register", {"source": CHROME, "platform": "macos", "origin_kind": "browser"}, conn)
    ref = "chrome:Default:day:2026-11-10:0123456789abcdef"

    def item(n: int, at: int, ref: str = ref) -> dict:
        return {"kind": "browser.visit", "observed_at": at, "text": f"收件箱\nhttps://x.com/inbox\n[meta] browser=chrome; day=2026-11-10; visits={n}",
                "raw_ref": ref, "dedup_key": hashlib.sha256(f"{ref}|{n}|{at}".encode()).hexdigest(), "entities": [{"type": "url", "value": "x.com"}]}

    assert (await r.call("sources.publish", {"source": CHROME, "items": [item(1, 1_794_300_000_000)], "device_id": "mac-1"}, conn))["added"] == 1
    oid = app.db.one("SELECT id FROM observations WHERE source=?", (CHROME,))["id"]
    with app.db.write() as c:
        c.execute("UPDATE observations SET summarized_at=1 WHERE id=?", (oid,))
    # 当天又访问两次：同一条改成 3 次、最近访问时间前移；不新增、不重新排进待摘要
    out = await r.call("sources.publish", {"source": CHROME, "items": [item(3, 1_794_300_900_000)], "cursor": {"p:Default:t": "1"}, "device_id": "mac-1"}, conn)
    assert out["added"] == 0 and out["cursor"] == {"p:Default:t": "1"}
    rows = app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (CHROME,))
    assert len(rows) == 1 and rows[0]["id"] == oid and rows[0]["text"].endswith("visits=3") and rows[0]["observed_at"] == 1_794_300_900.0
    assert rows[0]["summarized_at"] == 1 and app.ingest.pending(CHROME) == 0
    # 原样重推（对账重读）：不变
    assert (await r.call("sources.publish", {"source": CHROME, "items": [item(3, 1_794_300_900_000)]}, conn))["added"] == 0
    # 另一天、另一个网址各是新的一条；旧版客户端的「每次访问一条」照常入库（等每天的合并）
    other = [item(1, 1_794_400_000_000, "chrome:Default:day:2026-11-11:0123456789abcdef"), item(1, 1_794_300_000_000, "chrome:Default:day:2026-11-10:fedcba9876543210"),
             {"kind": "browser.visit", "observed_at": 1_794_300_000_000, "text": "a\nhttps://a.com/", "raw_ref": "chrome:Default:visit:7", "dedup_key": "k7"}]
    assert (await r.call("sources.publish", {"source": CHROME, "items": other}, conn))["added"] == 3
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (CHROME,))["n"] == 4
    plan = app.db.all("EXPLAIN QUERY PLAN SELECT id FROM observations WHERE source=? AND kind='browser.visit' AND raw_ref=? LIMIT 1", (CHROME, ref))
    assert any("ix_observations_visit_ref" in str(dict(p)) for p in plan)


async def test_daily_job_merges_stray_visits(app):
    reg(app, CHROME, "browser")
    for i in range(3):
        raw(app, CHROME, "browser.visit", vtext("a", "https://a.com/"), at=1_794_300_000 + i, ref=f"chrome:Default:visit:{i}")
    run = await run_task(app, 'heartbeat-ingest-ttl', trigger='manual')
    assert run["status"] == "succeeded" and '"visits_merged": 2' in run["result"]
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (CHROME,))["n"] == 1
