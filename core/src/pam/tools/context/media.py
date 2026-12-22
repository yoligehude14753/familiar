# context 工具的「材料面」：把已经收进这个工作区的录音 / 视频 / 附件列出来、把正文读出来。
# 为什么有这两个动作（RUN-WORLD-D-SMOKE）：三段真转写 4075 字全在 observation_bodies 里，模型却只能 ls 目录、装识别组件、
# curl 一遍（都被挡），最后回「录音读不了」。材料在库里，少的是「按来源列材料 / 读某条材料正文」这一个入口。
#   media_list  列已收进来的材料：observations(kind=audio/video) 的正文 + media_refs/media_results 里还在排的那部分；
#               给名字、时长、字数、转完没有（done / pending，带 done/total）、时间、设备。
#   media_read  按 key 现取正文（observation_bodies.text，现读不落库）；超出单次预算按原段边界分页，返回续读位置。
# 只读：不落新表、不动 phone.audio、不认别的来源。权限口径与本设备 / 本工作区一致：
#   · 设备来的（media_refs.owner=device）：device 给了就只认那台，那台的读取开关关着不给（ingest.device_on）；两台同名录音各是各的，不拼成一条；
#   · 工作区来的（owner=upload）：只有在**本会话**消息里带过的附件、且路径落在本工作区里才算（越出工作区的不列）。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from ...base import design, textread
from ...base.clock import window_now
from ...guard.safety import iso_local

if TYPE_CHECKING:
    from ...app import App

MEDIA_KINDS = ("audio", "video", "media")  # observations.kind：录音 / 视频 / 入库归一后的 media
INGEST_LIKE = "ingest:%"  # 带 ingest: 前缀的来源也算材料（proactive 侧对同一批材料的叫法）
LIST_DEFAULT, LIST_MAX = 20, 200
READ_DEFAULT, READ_MAX = 8000, 20000
# 扫描上界（不是回包条数）：回包要报「本次筛选条件下的总条数」，所以候选面必须比一页宽得多，
# 否则 total 会跟着 limit 一起缩水，翻页就漏条目。时间窗内的行数本来没有上限，这里给一个够用的地板：
# 日常几百条素材都能数准，真到几千条时 total 报的是「扫到的这些」，翻页仍然够 200 条一页往下走。
SCAN_MIN = 2000
KEY_SCHEMES = ("obs:", "origin:", "raw:")  # key 的三种写法；不带前缀的照这三种顺序猜
_DUR_RE = re.compile(r"时长\s*(?:(\d+)\s*分\s*)?(\d+)\s*秒")
_PART_RE = re.compile(r"\.p\d{4}$")  # 同一份原件分段落盘时的后缀（media_text._part_stem）


def face_on() -> bool:
    """灰度（policies/context.toml 顶层 media_face）：关着时 media_list / media_read 这两个动作不下发、也不可执行（旧行为）。"""
    return bool(design.policy("context").get("media_face", True))


def list_default() -> int:
    """默认列几条（policy media_list_limit，默认 20；上限 LIST_MAX）。"""
    return max(1, min(int(design.policy("context").get("media_list_limit", LIST_DEFAULT) or LIST_DEFAULT), LIST_MAX))


def read_default() -> int:
    """默认给多少字（policy media_read_chars，默认 8000；上限 READ_MAX）。"""
    return max(200, min(int(design.policy("context").get("media_read_chars", READ_DEFAULT) or READ_DEFAULT), READ_MAX))


def _queued() -> str:
    from ...ingest import recognition

    return recognition.QUEUED


def _done_state() -> str:
    from ...ingest import recognition

    return recognition.DONE


# ---------- 小件 ----------
def _stem(path: str) -> str:
    """raw:源/名字.pcm 或 uploads/名字.m4a -> 名字（去掉分段后缀）。"""
    name = str(path or "").rsplit("/", 1)[-1]
    for suf in (".pcm", ".wav", ".m4a", ".mp3", ".aac", ".mp4", ".mov", ".webm", ".mkv", ".3gp", ".amr", ".opus", ".ogg"):
        if name.lower().endswith(suf):
            name = name[: -len(suf)]
            break
    return _PART_RE.sub("", name) or str(path or "")


def _source_of(path: str) -> str:
    """raw:<源>/<名字> 里的 <源>；工作区里的附件没有源，回空串。"""
    p = str(path or "")
    return p[4:].split("/", 1)[0] if p.startswith("raw:") and "/" in p[4:] else ""


def _dur(seconds: Any) -> str:
    try:
        s = int(float(seconds or 0))
    except (TypeError, ValueError):
        return ""
    return f"{s // 60} 分 {s % 60} 秒" if s >= 60 else (f"{s} 秒" if s > 0 else "")


def _dur_of(text: str) -> int:
    """正文头一行里的「时长 3 分 12 秒」-> 秒。读不到回 0（不为了补这个数另查表）。"""
    m = _DUR_RE.search(str(text or "")[:200])
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0) if m else 0


def _in_workspace(app: "App", path: str) -> bool:
    """工作区来的材料：路径必须落在本工作区里（越出、绝对路径一律不认）。"""
    p = str(path or "").strip()
    if not p or p.startswith(("/", "~")) or ".." in p.split("/"):
        return False
    try:
        app.ws.path(p)
        return True
    except (ValueError, OSError):
        return False


def _visible(app: "App", source: str, device_id: str | None, want: str) -> bool:
    """一台设备一条口径：want 给了就只认那台（别的设备同一份材料看不见）；那台的读取开关关着也不给。"""
    if want and (device_id or "") != want:
        return False
    return app.ingest.device_on(source, device_id) if source else True


def _session_files(app: "App", session_id: str) -> set[str]:
    """本会话消息里带过的附件（chat 附件的本体记在 messages.meta.attachments[].file_id）。只在本会话里算材料。"""
    ids: set[str] = set()
    for r in app.db.all("SELECT meta FROM messages WHERE session_id=? AND meta LIKE ? ORDER BY created_at DESC LIMIT 500",
                        (session_id, "%attachments%")):
        try:
            meta = json.loads(r["meta"] or "{}")
        except ValueError:
            continue
        for att in meta.get("attachments") or []:
            if isinstance(att, dict) and att.get("file_id"):
                ids.add(str(att["file_id"]))
    return ids


# ---------- 正文 ----------
OBS_SQL = ("SELECT o.id, o.kind, o.source, o.device_id, o.raw_ref, o.observed_at, b.text FROM observations o"
           " LEFT JOIN observation_bodies b ON b.obs_id=o.id")


def _origin_of(app: "App", path: str, device_id: str | None) -> str:
    """这条材料属于哪份原件（<源>/<设备>/<原件 id>#<版本>）。开了原件分段才会有；没有回空串。

    设备口径「空就是全体」：device_id 为 None / 空 / "-"（上传、通用来源本来就没有设备）时只看路径，
    有设备时仍先认那台、再退回不带设备的那行（旧端不带 device_id 的引用）。
    这样才与 recognition.origin_key_of 的 `device_id or '-'` 对得上——那道 `if unit.get("device_id")`
    的门会把没有设备的上传全按单段列出来，同一份原件被拆成好几条。
    """
    want = str(device_id or "").strip()
    sql = "SELECT s.origin_key FROM media_refs f JOIN media_parts s ON s.sha256=f.sha256 WHERE f.path=?"
    args: tuple[Any, ...] = (str(path or ""),)
    if want and want != "-":
        sql += " AND (f.device_id=? OR f.device_id IS NULL)"
        args += (want,)
    row = app.db.one(sql + " ORDER BY s.created_at DESC LIMIT 1", args)
    return str(row["origin_key"]) if row else ""


def _origin(app: "App", origin_key: str) -> dict | None:
    """一份原件的全部段（按段号），每段取正文：先取观察正文，还没写成观察的退回识别结果那一份。

    chars / duration_s 报的是整份原件的量（各段正文字数之和、原件 total_ms），不是单段的：
    list 里一行代表一份原件，报单段的字数与时长会让人以为只转了一小截（CORE-016 / 218）。
    """
    org = app.db.one("SELECT origin_key, source, device_id, total_ms, parts_total FROM media_origins WHERE origin_key=?", (origin_key,))
    if not org:
        return None
    state = _done_state()
    parts = app.db.all("SELECT part_no, sha256, status, start_ms, end_ms FROM media_parts WHERE origin_key=? ORDER BY part_no", (origin_key,))
    texts: list[str] = []
    done, latest = 0, 0.0
    for p in parts:
        done += 1 if p["status"] == state else 0
        rows = app.db.all(OBS_SQL + " WHERE o.raw_ref IN (SELECT path FROM media_refs WHERE sha256=?) ORDER BY o.observed_at", (p["sha256"],))
        latest = max([latest, *[float(r["observed_at"] or 0) for r in rows]])
        text = next((r["text"] for r in rows if r["text"]), "")
        if not text:
            res = app.db.one("SELECT text FROM media_results WHERE sha256=?", (p["sha256"],))
            text = (res or {}).get("text") or ""
        if text:
            texts.append(str(text))
    total_ms = int(org["total_ms"] or 0)
    if total_ms <= 0:
        # 端漏报 dur_ms：退回各段覆盖到的最大 end_ms；再拿不到就把各段时长加起来（宁可略短，也不能报成一段的量）
        total_ms = max([int(p["end_ms"] or 0) for p in parts] or [0]) or sum(
            max(0, int(p["end_ms"] or 0) - int(p["start_ms"] or 0)) for p in parts)
    total = int(org["parts_total"] or len(parts))
    return {"origin_key": org["origin_key"], "name": _stem(origin_key.split("/", 2)[-1]), "source": org["source"] or "",
            "device_id": org["device_id"], "texts": texts, "parts_total": total,
            "parts_done": done, "at": latest, "total_ms": total_ms, "duration_s": total_ms // 1000,
            "chars": sum(len(t) for t in texts),
            "status": "done" if total and done == total else "pending"}


def _units(app: "App", *, since: float, source: str, device: str, session_id: str, limit: int,
           offset: int = 0) -> tuple[list[dict], int]:
    """本会话 / 本工作区里能看到的材料，新的在前。一条材料一份（开了原件分段时按原件合并，正文在 read 里拼）。

    回（这一页, 本次筛选条件下的总条数）。顺序先定死（时间倒序、同刻保持来源顺序），再按 offset 跳、取 limit：
    底层本来就是全量排序后切片，所以切片位置是准的；要留意的是候选扫描面——见 SCAN_MIN 那段注释，
    扫描面比一页宽得多，total 才不会跟着 limit 一起缩水（CORE-003 的谎报就是 50 条硬顶加一句「没列出来 = 还没收进来」）。
    """
    queued, state = _queued(), _done_state()
    files = _session_files(app, session_id)
    out: list[dict] = []
    seen: set[str] = set()
    agg_cache: dict[str, dict | None] = {}  # 同一份原件（多段分别进来）只查一次库：12 分钟的录音有几十段
    start = max(0, int(offset or 0))
    scan = max((start + max(1, int(limit or 1))) * 4, SCAN_MIN)

    def add(u: dict) -> None:
        key = u["key"]
        if key in seen:
            return
        if source and source.lower() not in str(u.get("source") or "").lower() and source.lower() not in str(u.get("name") or "").lower():
            return
        seen.add(key)
        out.append(u)

    def merged(path: str, device_id: str | None) -> dict | None:
        """这条材料落在哪份原件上：{"origin_key": ..., **_origin(...)}；没有原件回 None。"""
        key = _origin_of(app, path, device_id)
        if not key:
            return None
        if key not in agg_cache:
            agg_cache[key] = _origin(app, key)
        return {"origin_key": key, **(agg_cache[key] or {})}

    def push(unit: dict, *, text: str = "", at: float = 0.0) -> None:
        # 不管有没有 device_id 都先认一次原件：上传 / 通用来源没有 device（None 或 "-"），
        # 同一份原件照样该合并成一条；原来那道 `if unit.get("device_id")` 的门把这类材料全按单段列了。
        agg = merged(unit["path"], unit.get("device_id"))
        key = f"origin:{agg['origin_key']}" if agg else unit["key"]
        total, done = int((agg or {}).get("parts_total") or 0), int((agg or {}).get("parts_done") or 0)
        chars, seconds = len(text or ""), _dur_of(text)
        if agg:
            # 一行 = 一份原件：字数是各段正文之和、时长是原件全长（total_ms），不是这一段的
            chars, seconds = int(agg["chars"]), int(agg["duration_s"]) or seconds
        add({"key": key, "name": _stem(unit["name"]), "source": (agg or {}).get("source") or unit.get("source") or "",
             "kind": unit.get("kind") or "", "device": (agg or {}).get("device_id") or unit.get("device_id") or "",
             "at": iso_local(app, at or None), "_at": at,
             "duration_s": seconds, "duration": _dur(seconds), "chars": chars,
             "status": agg["status"] if agg else unit["status"], **({"done": done, "total": total} if total else {})})

    # ① 已经转完的：正文在 observation_bodies
    for r in app.db.all(OBS_SQL + " WHERE (o.kind IN (?,?,?) OR o.source LIKE ?) AND o.observed_at>=? ORDER BY o.observed_at DESC LIMIT ?",
                        (*MEDIA_KINDS, INGEST_LIKE, since, scan)):
        if not _visible(app, r["source"], r["device_id"], device):
            continue
        push({"key": f"obs:{r['id']}", "path": r["raw_ref"] or "", "name": r["raw_ref"] or r["id"], "source": r["source"],
              "kind": r["kind"], "device_id": r["device_id"], "status": "done"}, text=r["text"] or "", at=float(r["observed_at"] or 0))

    # ② 还在排的：media_refs + media_results（设备采集的、聊天附件的都在这）
    for f in app.db.all("SELECT f.owner, f.ref_id, f.path, f.device_id, f.created_at, r.kind, r.status"
                        " FROM media_refs f JOIN media_results r ON r.sha256=f.sha256"
                        " WHERE r.status=? AND r.kind IN (?,?) AND f.created_at>=? ORDER BY f.created_at DESC LIMIT ?",
                        (queued, "audio", "video", since, scan)):
        if f["owner"] == "upload":
            if f["ref_id"] not in files or not _in_workspace(app, f["path"]):
                continue
        elif not _visible(app, _source_of(f["path"]), f["device_id"], device):
            continue
        push({"key": f"raw:{f['path']}", "path": f["path"], "name": f["path"], "source": _source_of(f["path"]),
              "kind": f["kind"], "device_id": f["device_id"], "status": "pending"}, at=float(f["created_at"] or 0))

    # ③ 工作区里已经转完的附件（正文同样在识别结果里，没有观察行）
    if files:
        state_rows = app.db.all("SELECT f.ref_id, f.path, f.created_at, r.kind, r.text FROM media_refs f JOIN media_results r ON r.sha256=f.sha256"
                                " WHERE f.owner='upload' AND r.status=? AND r.kind IN (?,?) AND f.created_at>=? ORDER BY f.created_at DESC LIMIT ?",
                                (state, "audio", "video", since, scan))
        for f in state_rows:
            if f["ref_id"] not in files or not _in_workspace(app, f["path"]):
                continue
            push({"key": f"raw:{f['path']}", "path": f["path"], "name": f["path"], "source": "", "kind": f["kind"],
                  "device_id": None, "status": "done"}, text=f["text"] or "", at=float(f["created_at"] or 0))

    out.sort(key=lambda u: u.get("_at") or 0, reverse=True)
    for u in out:
        u.pop("_at", None)
    return out[start: start + max(1, int(limit or 1))], len(out)


_LIST_NOTE = ("挑一条把它自己的 key 交给 context.media_read 读正文；"
              "status=pending 的是还在转成文字的，done/total 是好了几段、共几段。")


def _offset_of(value: Any) -> int:
    """翻页起点：负数、空、非数字一律按 0（他要的是「从头列」，不是报错）。"""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


async def list_materials(app: "App", ctx, a: dict) -> dict:
    hours = float(a.get("since_hours") or 168)
    limit = max(1, min(int(a.get("limit") or list_default()), LIST_MAX))
    offset = _offset_of(a.get("offset"))
    source, device = str(a.get("source") or "").strip(), str(a.get("device") or "").strip()
    items, total = _units(app, since=window_now() - hours * 3600, source=source, device=device,
                          session_id=getattr(ctx, "session_id", "main") or "main", limit=limit, offset=offset)
    has_more = offset + len(items) < total
    # 以前那句「没列出来 = 还没收进来（或不在本会话、本台设备里）」是硬顶 50 条时的谎报：
    # 收进来了、也看得见，只是被 limit 截掉。现在把总数和翻页说清楚，别再让模型据此断言「没收到」。
    head = (f"这些是已经收进来的录音、视频和附件，本次筛选下共 {total} 条；"
            + (f"这里是第 {offset + 1}–{offset + len(items)} 条。**仅展示部分条目**：请传 offset={offset + len(items)} 翻下一页，"
               f"或缩小筛选范围（source / device / since_hours）再看，不要以为剩下的没收到。"
               if has_more else "已经全在这里。"))
    return {"category": "media", "since_hours": hours, "count": len(items), "total": total, "offset": offset,
            "has_more": has_more, "items": items, "note": head + _LIST_NOTE}


# ---------- 读一条 ----------
def _split_key(key: str) -> tuple[str, str]:
    for sch in KEY_SCHEMES:
        if key.startswith(sch):
            return sch[:-1], key[len(sch):]
    return "", key


def _resolve(app: "App", key: str, device: str) -> dict | None:
    """key -> 一条材料：{name, source, device_id, at, status, done, total, texts[]}。看不见 / 没有回 None。"""
    sch, body = _split_key(key)
    queued = _queued()

    def from_obs(rows: list[dict]) -> dict | None:
        rows = [r for r in rows if r.get("text")]
        if not rows:
            return None
        r = rows[0]
        if not _visible(app, r["source"], r["device_id"], device):
            return None
        return {"name": _stem(r["raw_ref"] or r["id"]), "source": r["source"], "device_id": r["device_id"],
                "at": float(r["observed_at"] or 0), "status": "done", "texts": [str(x["text"]) for x in rows]}

    def from_pending(path: str) -> dict | None:
        f = app.db.one("SELECT f.owner, f.path, f.device_id, f.created_at, r.sha256, r.kind, r.status, r.text"
                       " FROM media_refs f JOIN media_results r ON r.sha256=f.sha256 WHERE f.path=? ORDER BY f.created_at DESC LIMIT 1", (path,))
        if not f:
            return None
        if f["owner"] == "upload":
            if not _in_workspace(app, f["path"]):
                return None
        elif not _visible(app, _source_of(f["path"]), f["device_id"], device):
            return None
        done, total = 0, 0
        if origin := _origin_of(app, f["path"], f["device_id"]):
            twice = _origin(app, origin)
            if twice:
                done, total = twice["parts_done"], twice["parts_total"]
        return {"name": _stem(f["path"]), "source": _source_of(f["path"]), "device_id": f["device_id"],
                "at": float(f["created_at"] or 0), "status": "pending" if f["status"] == queued else "done",
                "texts": [str(f["text"])] if f["text"] else [], "done": done, "total": total}

    if sch in ("", "origin"):
        # 原件：<源>/<设备>/<原件 id>#<版本>（开了原件分段才有）；不带前缀时也先按这个试一次
        if agg := _origin(app, body):
            if not _visible(app, agg["source"], agg["device_id"], device):
                return None
            return {"name": agg["name"], "source": agg["source"], "device_id": agg["device_id"], "at": float(agg["at"] or 0),
                    "status": agg["status"], "texts": agg["texts"], "duration_s": agg["duration_s"], "done": agg["parts_done"], "total": agg["parts_total"]}
    if sch in ("", "obs"):
        row = app.db.one(OBS_SQL + " WHERE o.id=?", (body,))
        if row:
            return from_obs([row])
    if sch in ("", "raw"):
        rows = app.db.all(OBS_SQL + " WHERE o.raw_ref=? ORDER BY o.observed_at", (body,))
        got = from_obs(rows)
        if got:
            return got
        if pend := from_pending(body):
            return pend
    return None


async def read_material(app: "App", ctx, a: dict) -> dict:
    key = str(a.get("key") or "").strip()
    if not key:
        return {"error": "key 必填：先用 context.media_list 看有哪些材料，再拿每条的 key 来读"}
    cap = max(200, min(int(a.get("max_chars") or read_default()), READ_MAX))
    device = str(a.get("device") or "").strip()
    got = _resolve(app, key, device)
    if not got:
        return {"found": False, "key": key, "category": "media",
                "note": "没找到这条材料：可能还没收进来、不在本会话 / 本台设备里，或者 key 写错了。"
                        "用 context.media_list 再列一次，拿它给的 key 重试；不要自己去翻目录。"}
    text = "\n\n".join(got["texts"])
    total = len(text)
    head = {"found": True, "category": "media", "key": key, "name": got["name"], "source": got.get("source") or "",
            "device": got.get("device_id") or "", "at": iso_local(app, got.get("at") or None), "status": got["status"],
            "time_note": "at 和转写标题上的时间来自文件或收录记录，文件名中的日期也不能单独确定会议时间。",
            "chars": total, "duration": _dur(got.get("duration_s") or _dur_of(text))}
    done, allp = int(got.get("done") or 0), int(got.get("total") or 0)
    if allp:
        head.update(done=done, total=allp)
    if got["status"] == "pending":
        return {**head, "text": "",
                "note": f"这条还在转成文字{('：%d 段里好了 %d 段' % (allp, done)) if allp else ''}。过一会儿再读，别自己装识别组件、也别翻目录。"}
    # offset 计入段间的两个换行，按实际交给模型的字符数推进。整段放不下时留给下一页，
    # 单段自身就超出预算才在段内切。复用 file.read 的 JSON 转义后字节预算。
    start = min(_offset_of(a.get("offset")), total)
    page = textread.select([text[start:start + cap]])["content"]
    end = start + len(page)
    if end < total:
        boundary = 0
        for part in got["texts"][:-1]:
            boundary += len(part) + 2
            if boundary > end:
                break
            if boundary > start:
                page = text[start:boundary]
        end = start + len(page)
    more = end < total
    result = {**head, "text": page, "offset": start, "has_more": more, "truncated": more}
    if more:
        shown = f"只给前 {end} 字" if not start else f"本页给第 {start + 1} 至 {end} 字"
        result.update(next_offset=end, note=f"已截断：共 {total} 字，{shown}。用同一 key 传 offset={end} 继续读。")
    return result
