# 文件的原始信息（创建 / 拍摄 / 截图时间、文件名、大小、尺寸、时长、来源文件夹和应用、格式）：从各端上传入库起就带着，一直传到给模型看的那一步。
# 为什么要有：回填的旧截图（2024 年的）入库那天是今天，只看入库时间模型就把里面的「明天下午」当成今天的明天。
#   1. 传：端上在 sources.publish 的条目里多给一个可选对象 `file`（键见 FIELDS，时间一律 epoch 秒）；旧端不带，照常工作。
#   2. 存：入库（ingest._clean → merge）把它折进正文末尾的 `[meta] k=v; …` 行（观察表没有 meta 列，图片、Mac 采集层一直这么存），
#      所以摘要、记忆抽取、读图、主动判断读到的都是同一份，敏感图抹文字时也保留这一行（images.intake）。
#   3. 看：describe() 把它写成一行「文件创建时间：2024-12-02 12:18（距今 713 天）；来源：截图；文件名：…」，摘要、读图、记忆抽取、
#      主动判断的提示词都放这一行。音视频的设备时间可能来自文件入库，不能用它推算内容里的日期。
#   4. 回退：旧端没报 created / taken 就用观察的 observed_at（端上报的发生时间），行里标明「端上没报」。
# 用法：file_origin.merge(text, file) 入库时折进正文；file_origin.describe(obs_row, tz) 给模型的一行；for_refs(db, "obs:…", tz) 按条目出处找。
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from ..base import design
from ..store.db import now
from . import rollup

# 时间类（epoch 秒）：created 文件创建 / 拍摄 / 截图时间（端上拿得到的最早的那个）、taken 系统记的拍摄时间、added 进相册 / 文件夹的时间、
# exif 图片 EXIF 里相机记的拍摄时间（没有时区，端上按本机时区换算）、modified 最后修改时间。别的：bytes 文件字节数、mime 格式、path 所在文件夹（相对路径）、duration 时长（秒）
TIME_KEYS = ("created", "taken", "exif", "added", "modified")
FIELDS = (*TIME_KEYS, "bytes", "mime", "path", "duration")
FILE_KINDS = ("image", "photo", "audio", "video")  # 这几种观察是一个文件
MS_FROM = 1e11  # 大于它的当毫秒（端上有的字段是毫秒）


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest").get(f"file_origin.{key}", default)


def old_days() -> float:
    """超过这么多天的材料只当背景（0 = 不标）。"""
    return float(pol("old_days", 7) or 0)


def epoch(v: Any) -> float | None:
    """端上给的时间 → epoch 秒；不是正数、不是数字返回 None；毫秒自动换成秒。"""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= 0 or f != f:
        return None
    return f / 1000 if f > MS_FROM else f


def clean(file: Any) -> dict:
    """端上报的 file 对象 → [meta] 的键值（字符串）。认的键：created_at / taken_at / added_at / modified_at（epoch 秒，毫秒也认）、
    size_bytes、mime、path、duration_ms。不是对象、值不合规的丢掉（不让整批失败），没有可用的值返回空。"""
    if not isinstance(file, dict):
        return {}
    out: dict[str, str] = {}
    for k in TIME_KEYS:
        if (t := epoch(file.get(f"{k}_at"))) is not None:
            out[k] = str(int(t))
    for key, k, div in (("size_bytes", "bytes", 1), ("duration_ms", "duration", 1000)):
        v = file.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            out[k] = str(max(1, int(v / div)))
    for k in ("mime", "path"):
        v = re.sub(r"[;\r\n]+", " ", str(file.get(k) or "")).strip()[:120]
        if v:
            out[k] = v
    return out


def merge(text: str, file: Any) -> str:
    """把 file 里的原始信息折进正文末尾的 [meta] 行：正文里端上已经写了的键不动，只补缺的；没有可用的值原样返回。"""
    add = clean(file)
    if not add:
        return text
    m = rollup._META.search(text or "")
    have = rollup.meta(text) if m else {}
    add = {k: v for k, v in add.items() if k not in have}
    if not add:
        return text
    if m:
        # 原来的行保持原样，补的键接在后面（不重排，免得动已有的键序）
        return text[: m.end()].rstrip() + "; " + "; ".join(f"{k}={v}" for k, v in sorted(add.items())) + text[m.end():]
    return (text or "").rstrip("\n") + "\n[meta] " + "; ".join(f"{k}={v}" for k, v in sorted(add.items()))


def of(o: dict) -> dict:
    """观察行 → 原始信息：{created, basis, taken, added, modified, bytes, mime, path, duration, name, size, album, app, type, kind}。
    created 取 meta 的 created，其次 taken、exif，都没有（旧端）取观察的 observed_at，basis 对应 created / taken / observed；没有时间 created 是 None。"""
    m = rollup.meta(o.get("text") or "")
    out: dict[str, Any] = {k: epoch(m.get(k)) for k in TIME_KEYS}
    basis = "created" if out["created"] else "taken" if (out["taken"] or out["exif"]) else None  # exif 拍摄时间也归 taken
    created = out["created"] or out["taken"] or out["exif"]
    if not created and (obs := epoch(o.get("observed_at"))):
        created, basis = obs, "observed"
    out["created"], out["basis"] = created, basis
    for k in ("bytes", "duration"):
        try:
            out[k] = float(m[k]) if m.get(k) and float(m[k]) > 0 else None
        except ValueError:
            out[k] = None
    for k in ("mime", "path", "name", "size", "album", "app", "type"):
        out[k] = m.get(k) or None
    out["kind"] = str(o.get("kind") or "")
    return out


def is_file(o: dict) -> bool:
    """这条观察是一个文件（图片、照片、录音、视频），或端上带了文件的时间。"""
    if str(o.get("kind") or "") in FILE_KINDS:
        return True
    m = rollup.meta(o.get("text") or "")
    return any(k in m for k in ("created", "taken", "exif"))


def _ago(sec: float, en: bool) -> str:
    if sec >= 86400:
        d = int(sec // 86400)
        return f"{d} days ago" if en else f"距今 {d} 天"
    if sec >= 3600:
        h = int(sec // 3600)
        return f"{h} hours ago" if en else f"距今 {h} 小时"
    return "under an hour ago" if en else "距今不到 1 小时"


def _size(n: float) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{max(1, round(n / 1024))} KB"


def _dur(s: float) -> str:
    s = int(s)
    return f"{s // 60} 分 {s % 60} 秒" if s >= 60 else f"{s} 秒"


def _kind_label(x: dict) -> tuple[str, str]:
    """(中文, 英文)：截图 / 照片 / 图片 / 录音 / 视频；认不出两边都空。"""
    kind, typ = x["kind"], x.get("type")
    if typ == "screenshot":
        return "截图", "screenshot"
    if typ == "photo" or kind == "photo":
        return "照片", "photo"
    return {"image": ("图片", "image"), "audio": ("录音", "recording"), "video": ("视频", "video")}.get(kind, ("", ""))


def describe(o: dict, tz, *, en: bool = False, now_ts: float | None = None) -> str:
    """给模型看的一行（没有任何时间可说返回空串）：文件创建时间（距今）；来源；文件名；尺寸 / 时长；大小；格式；修改时间；旧材料的提醒。"""
    x = of(o)
    at = x["created"]
    if not at:
        return ""
    t = now_ts if now_ts is not None else now()
    fmt = "%Y-%m-%d %H:%M"
    L = (lambda zh, e: e) if en else (lambda zh, e: zh)
    sep, colon = ("; ", ": ") if en else ("；", "：")
    ago = _ago(max(0.0, t - at), en)
    media = x["kind"] in ("audio", "video")
    time_label = L("文件创建时间", "File created")
    if media:
        time_label = L("观察时间", "Observed at") if x["basis"] == "observed" else L("设备文件时间", "Device file time")
    elif x["basis"] == "observed":
        ago += L("；端上没报文件时间，按观察到的时间算", "; the device did not report the file time, using the observed time")
    parts = [f"{time_label}{colon}{datetime.fromtimestamp(at, tz).strftime(fmt)}" + (f" ({ago})" if en else f"（{ago}）")]
    label = _kind_label(x)[1 if en else 0]
    where = []
    if x["album"] or x["path"]:
        where.append(f"{L('文件夹', 'folder')} {x['album'] or x['path']}")
    if x["app"]:
        where.append(f"{L('截自', 'from app')} {x['app']}")
    if label or where:
        parts.append(f"{L('来源', 'source')}{colon}{label}" + (f" ({', '.join(where)})" if en and where else f"（{'，'.join(where)}）" if where else ""))
    if media:
        parts.append(L("文件和转写头的时间可能是归档时间，不能确定事件时间。推算相对日期需有内容依据",
                       "File and transcript header dates may reflect archiving. Resolve relative dates only from evidence of the event date."))
    if x["name"]:
        parts.append(f"{L('文件名', 'file')}{colon}{x['name']}")
    dim = [str(x["size"])] if x["size"] else []
    if x["duration"]:
        dim.append(f"{int(x['duration'])}s" if en else _dur(x["duration"]))
    if dim:
        parts.append(f"{L('尺寸/时长', 'size/length')}{colon}{' / '.join(dim)}")
    if x["bytes"]:
        parts.append(f"{L('大小', 'bytes')}{colon}{_size(x['bytes'])}")
    if x["mime"]:
        parts.append(f"{L('格式', 'format')}{colon}{x['mime']}")
    if x["modified"] and abs(x["modified"] - at) >= 3600:
        parts.append(f"{L('修改时间', 'modified')}{colon}{datetime.fromtimestamp(x['modified'], tz).strftime(fmt)}")
    od = old_days()
    if od > 0 and t - at >= od * 86400:
        if media:
            parts.append(L("旧材料，只当背景", "Old material, for background only"))
        else:
            day = datetime.fromtimestamp(at, tz).strftime("%Y-%m-%d")
            parts.append(f"this is old material from {day}: background only; its \"tomorrow\" / \"next week\" are relative to that day, not something to do now" if en
                         else f"这是 {day} 的旧材料，只当背景：里面的「明天」「下周」按 {day} 算，不是现在要办的事")
    return sep.join(parts)


def guide(en: bool = False) -> str:
    """跟着带文件时间的材料一起给模型的一段话（只在材料里真有这一行时放一次；放在材料旁而不是写进步骤文件，步骤文件的字数有上限）。"""
    if en:
        return ("Use \"File created\" to resolve relative dates in images. For audio and video, use the event date established by the content. If unknown, leave relative dates unresolved. "
                "Material marked old is background only: write it as something that happened, not something to do now; a request made by someone else is theirs, not a promise by Familiar.")
    return ("图片中的「今天、明天、下周、周五」按「文件创建时间」换算，写成具体日期（event 的日期和 valid_until 也是）。音视频需先从内容确认事件日期，缺少依据就保留相对日期。"
            "标了「旧材料」的只当背景，写成过去发生的事，不写成现在要办的事；别人要他做的事是别人的要求，不是 Familiar 的承诺。")


def notable(o: dict, *, now_ts: float | None = None) -> bool:
    """主动判断的材料行要不要带这一行：端上报了文件时间（旧端没报的，时间就是观察的发生时间，主动本来只收新发生的），或已经是旧材料。"""
    m = rollup.meta(o.get("text") or "")
    return is_file(o) and (any(k in m for k in ("created", "taken", "exif")) or stale(o, now_ts=now_ts))


def stale(o: dict, *, now_ts: float | None = None) -> bool:
    """这条材料的文件时间比现在早 old_days 天以上（没报时间的算不旧）。"""
    od, at = old_days(), of(o)["created"]
    return bool(od > 0 and at and (now_ts if now_ts is not None else now()) - at >= od * 86400)


def for_refs(db, refs: Any, tz, *, en: bool = False) -> str:
    """条目 / claim 的出处（`obs:<id>,obs:<id>`，或 id 列表）里第一个是文件的观察 → describe；找不到返回空串。"""
    ids = [r[4:] if str(r).startswith("obs:") else str(r) for r in (refs.split(",") if isinstance(refs, str) else refs or [])]
    ids = [i.strip() for i in ids if i and i.strip()][:8]
    if not ids:
        return ""
    marks = ",".join("?" * len(ids))
    rows: list[dict] = []
    try:
        rows.extend(db.all(
            f"SELECT o.id, o.kind, o.observed_at, b.text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id "
            f"WHERE o.id IN ({marks}) ORDER BY o.observed_at", tuple(ids)))
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e).lower():
            raise
    # agent.* 的观察拆在 agent_sessions.db：按同一个出处 id 再查外库（pam.db 的兄弟文件），不丢文件时间行
    path = getattr(db, "path", None)
    if path is not None:
        agent_path = Path(path).parent / "agent_sessions.db"
        if agent_path.is_file() and agent_path.resolve() != Path(path).resolve():
            try:
                ac = sqlite3.connect(f"file:{agent_path}?mode=ro", uri=True)
                try:
                    ac.row_factory = sqlite3.Row
                    rows.extend(dict(r) for r in ac.execute(
                        f"SELECT o.id, o.kind, o.observed_at, b.text FROM agent_observations o "
                        f"JOIN agent_observation_bodies b ON b.obs_id=o.id WHERE o.id IN ({marks}) ORDER BY o.observed_at", tuple(ids)))
                finally:
                    ac.close()
            except sqlite3.OperationalError as e:
                if "no such table" not in str(e).lower():
                    raise
            except sqlite3.DatabaseError:
                pass
    rows.sort(key=lambda r: r.get("observed_at") or 0)
    for r in rows:
        if is_file(r) and (line := describe(r, tz, en=en)):
            return line
    return ""
