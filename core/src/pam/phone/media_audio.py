# 手机录音取回（D14）：用户说「把我手机里那段录音拿去整理」时缺的那一层 —— 按来源列出可取的录音、选中、取回原件并投递转写。
#   · 模型只看到一个工具：phone.audio（tools/phone/__init__.py），action = list / fetch；下发到手机的节点命令是 media.list / media.fetch。
#   · 字节不走第二套通道：手机自己按 media_origins / media_parts 契约分段 POST /v1/ingest/media
#     （name = <origin>-p<k>of<n>，meta.origin{id,content_ver,dur_ms} + meta.part{no,total,start_ms,end_ms}，同 MediaTextReader 的源 android.recordings）；
#     这一头只做「列（含是否已转写）」「下发取回」「按段回读」（recognition.result_for / media_text.status）。落库、排队、切句全在 media_text / recognition，不重复写一份。
#   · 闸门一律照既有开关：ingest 源登记 + read_enabled、media_text.on（录音和视频转成文字）、features.media_text；手机侧另有 phone 模块 + 三档 + READ_MEDIA_AUDIO，
#     它回 permission_denied 时不重试（tools/phone.send → mark_no_retry）。
# 用法：precheck(app) / list_params(a) / fetch_params(a) / list_media(app, r) / fetch_media(app, r)（tools/phone/__init__.py 的 _audio 调）。
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

from ..base.toolresult import _code as _int  # 整数解析只有一份（底座层 toolresult._code）：能 int() 的就认，其余 None，各自不另写
from ..ingest import media_text, recognition

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.phone.media_audio")

SOURCE = "android.recordings"  # 节点这一层的源 id（Android MediaTextRules.RECORDINGS）；ios / mac 各有自己的源，这条只开通安卓
LIST = "media.list"
FETCH = "media.fetch"
TRANSCRIPT = "transcript"  # 本地动作：不下发手机，只把 Core 里已经转好的正文按段拼出来交回模型（D15 补的最后那一跳）
DEFAULT_LIST = 20
MAX_LIST = 100
MAX_FETCH = 10  # 一次取回几条：每条按 max_seconds 切段、段间要等 Core 的 200，取太多一条回合就耗光了
DEFAULT_SECONDS = 300
MAX_SECONDS_CAP = 1800
PREVIEW_CHARS = 120  # list 每条带的前 120 字：让他先认是哪一场，不把整套正文塞进清单
TRANSCRIPT_DEFAULT = 8000  # transcript 一次默认给多少字（真机四场会 ≈ 4k 字/场，一场一次给完）
TRANSCRIPT_MAX = 20000
TRANSCRIPT_MIN = 200
_PART_RE = re.compile(r"-p(\d+)of(\d+)(?:\.p(\d+))?$")

# 失败语义（和 /v1/ingest/media 的错误码一一对上，模型照 code 一句话转告用户；不要混成一个「失败了」）
CODES = {
    "not_found": "手机上找不到这段录音（可能已经被删了）：重新 media.list 看现在的清单",
    "permission_denied": "手机没给读音频的权限：到 设置 › 应用 › Familiar › 权限 里打开「音乐和音频」再试",
    "read_disabled": "录音转成文字这个功能关着（设置 › 数据源 › 录音和视频转成文字），打开后再取",
    "source_off": "这个来源没登记或读取已经关了（设置 › 数据源 › 录音），先在数据源页打开读取",
    "too_large": "单段音频超过上限（300 秒 / 9.6 MB）：需要按段切，不能一次整条送",
    "unavailable": "手机现在不在线，取不到；等它连上再试",
    "unknown_command": "手机上的 Familiar 版本旧、还没有 media.list / media.fetch：更新手机上的 App 再试",
    "device_required": "要读的是哪台手机的录音还不确定：多台手机配对着、又没说哪一台，先 device.list 看清单、"
                       "问用户是哪一台（或者带 device_id=…）再要正文",
}
NO_TRANSCRIPT = ("还没有这段录音的转写正文（没 fetch 取回过，或者原始分段已经清掉了）："
                 "先 action=list 看那条的 transcribed，没转过的先用 action=fetch 取回来转，转完再 action=transcript 要正文")


def _err(code: str, message: str = "") -> dict:
    return {"ok": False, "error": {"code": code, "message": message or CODES.get(code, "")}}


# ---------- 这是哪台手机的录音（P0：以前整条读路径都不带设备）----------
def device_of(app: "App", a: dict) -> tuple[str, dict | None]:
    """这条录音属于哪台设备：回 (device_id, 错误回包)。
    · a.device_id 给了就用它（离线也行：正文已经在 Core 里，本地回读不需要手机在线）；
    · 没给就推「当前端」：配对着的安卓手机只有一台 → 就是它（单机场景和以前逐字节一样）；多台里只有一台在线 → 那台；
    · 两种都说不清 → 回 device_required，让模型点明是哪一台，**不再静默按 media_id 取全部**（那就是串录音的根因）。
    只认安卓：这条工具只开通了 android.recordings 这个源，别的平台的设备上不会有这条路上的段。"""
    if dev := _arg(a.get("device_id")):
        return dev, None
    reg = getattr(app, "nodes", None)  # 没有节点表的场合（脱库回放 / 单测里的裸 app）当作「一台都说不清」，不抛
    phones = [n for n in ((reg.list() if reg is not None else None) or [])
              if str(n.get("platform")) == "android" and n.get("node_id")]
    ids = [str(n["node_id"]) for n in phones]
    if len(ids) == 1:
        return ids[0], None
    online = [str(n["node_id"]) for n in phones if n.get("online")]
    if len(online) == 1:
        return online[0], None
    who = f"现在配对着 {len(ids)} 台安卓手机（{'、'.join(ids)}）" if ids else "现在没有配对着的安卓手机"
    return "", _err("device_required", f"{CODES['device_required']}（{who}）")


# ---------- 闸门 ----------
def precheck(app: "App") -> dict | None:
    """发到手机之前先看 Core 这一侧的开关：关着就直接回，不假装已经同步。返回 None = 放行。"""
    src = app.ingest.get_source(SOURCE)
    if not app.ingest.on():
        return _err("source_off", "数据来源模块关着（设置 › 数据源），收不了录音")
    if not src:
        return _err("source_off", "手机还没登记「录音」这个来源：先在手机 Familiar 的权限页打开 数据来源 › 录音，再让助理取")
    if not src["read_enabled"]:
        return _err("source_off")
    if not media_text.on(app):
        return _err("read_disabled")
    return None


# ---------- 参数（工具层 → 节点命令）----------
def list_params(a: dict) -> dict:
    """media.list 的参数：按时间窗 + 条数；include_music 默认 false（铃声 / 音乐不进清单，和 MediaTextRules.isRecording 同口径）。"""
    out: dict[str, Any] = {
        "since_ms": _int(a.get("since_ms")),
        "until_ms": _int(a.get("until_ms")),
        "max": min(_int(a.get("max")) or DEFAULT_LIST, MAX_LIST),
        "include_music": bool(a.get("include_music")),
    }
    return {k: v for k, v in out.items() if v is not None}


def fetch_params(a: dict) -> dict:
    """media.fetch 的参数：media_ids 最多 10 个；max_seconds 夹在 1–1800（同 MediaTextRules.secondsOf）；
    from_part 从第几段开始取（默认 1，等于 1 时不下发——较早版本手机不认识这个键，报文与今天逐字节相同）。
    长录音手机一次只切前面若干段（12 段），剩下的靠 transcript 回的 partial / next_from_part 接着取。"""
    seconds = min(max(_int(a.get("max_seconds")) or DEFAULT_SECONDS, 1), MAX_SECONDS_CAP)
    out: dict[str, Any] = {"media_ids": ids_of(a.get("media_ids"))[:MAX_FETCH], "max_seconds": seconds}
    if (from_part := _int(a.get("from_part")) or 0) > 1:
        out["from_part"] = from_part
    return out


def ids_of(v: Any) -> list[str]:
    """media_ids 容错：数组、或逗号 / 中英文标点分隔的字符串（模型常把数组写成字符串）。"""
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if str(x).strip()]
    if not isinstance(v, str):
        return []
    return [x for part in v.replace("，", ",").replace("、", ",").split(",") for x in [part.strip().strip('"\'[]')] if x]


# ---------- 结果补全 ----------
def list_media(app: "App", r: dict, device_id: str) -> dict:
    """清单里每条补上「是否已转写」：同一段录音可能已经被节律转过（MediaTextReader 用 MediaStore id 当 name 投递），
    也可能按段投过（<origin>-p<k>of<n>）。两种都认，不重复投。
    device_id 是「这份清单来自哪台手机」：同名 media_id 的另一台手机的段不能算进来（P0）。"""
    inner = r.get("result") if isinstance(r.get("result"), dict) else None
    if inner is None or not isinstance(inner.get("items"), list):
        return r
    items = [_listed(app, i, device_id) for i in inner["items"]]
    inner = {**inner, "items": items, "done": sum(1 for i in items if i.get("transcribed")), "count": len(items)}
    return {**r, "result": inner}


def _listed(app: "App", i: Any, device_id: str) -> dict:
    if not isinstance(i, dict):
        return i
    return {**i, **transcribed(app, str(i.get("media_id") or ""), i.get("origin"), device_id=device_id)}


def transcribed(app: "App", media_id: str, origin: str | None = None, *, device_id: str) -> dict:  # default-ok: 只读查询，origin 只是段名的前缀候选（None = 只按 media_id 找行），拿不到就当没给，不是身份字段
    """这段录音在 Core 里转到哪一步了：{transcribed, status, delivered_parts, covered_s, total_s, chars, parts_done, parts_total, preview}。
    没有对应行 = 没投过（transcribed=false）。chars 是整场（各段加起来）的字数，preview 是前 120 字——让模型在清单里就能认出是哪一场。
    device_id 必给：同名 media_id 在另一台手机上就是另一场录音。"""
    rows = _parts(app, media_id, origin, device_id)
    if not rows:
        return {"transcribed": False, "status": None, "delivered_parts": 0}
    done = [x for x in rows if x["status"] == recognition.DONE]
    pick = max(done, key=lambda x: (x["total_s"] or 0, x["covered_s"] or 0)) if done else rows[0]
    text = "".join(x["text"] or "" for x in done)
    return {"transcribed": bool(done), "status": pick["status"], "delivered_parts": len(rows),
            "covered_s": pick["covered_s"], "total_s": pick["total_s"], "chars": len(text),
            "parts_done": len(done), "parts_total": max(x["total"] for x in rows), "preview": _preview(text)}


def _preview(text: str) -> str:
    """前 120 字（换行压成空格）：清单里只花这点字节，正文留给 transcript。"""
    return " ".join((text or "").split())[:PREVIEW_CHARS]


def _file_key(q: Any) -> str:
    """清单里的 media_id（"1481"）和 origin（"a1481-153b4bff"，尾巴上的哈希随 App 版本变）都归到同一个稳定 key：a<MediaStore id>。
    段名只带这个 key（<key>-p<k>of<n>），按它找才跨版本、跨 origin 哈希对得上同一场录音。"""
    base = str(q or "").strip().split("#")[0]
    if base.isdigit():
        return "a" + base
    return m.group(1) if (m := re.match(r"^([avm]\d+)-", base)) else base


def _part_of(name: str) -> tuple[int, int, int]:
    """段名里的（段号, 总段数, 段内分片号）：<key>-p<k>of<n>，老版本还带 .p<kkkk>；不带段号的（节律那条路用 MediaStore id 当名字）当 1/1。"""
    m = _PART_RE.search(name)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else (1, 1, 0)


def _parts(app: "App", media_id: Any, origin: Any, device_id: str) -> list[dict]:
    """这段录音在 Core 里已有的识别行，一段一行，按段号排好：按 MediaStore id（节律那条路）和段名 <key>-p…（取回那条路）两种都查。
    同一场录音被取回两遍时会有两套段名（origin 哈希不同、段号重复，老版本还多个 .p<k> 尾巴）：按段号只留一条——
    转好的优先，其次字数多的，最后最新的。不按 .p<k> 分（真机上它跟段号同值，分了就会把同一段算两遍、正文翻倍）。
    设备这一维进 WHERE（见 _refs）：两台手机都有 media_id=1481 时，段名前缀一模一样，只靠 LIKE 就会串。"""
    found: dict[int, dict] = {}
    for q in (origin, media_id):
        raw = _arg(q).split("#")[0]
        if not raw:
            continue
        names = list(dict.fromkeys(x for x in (raw, _file_key(raw)) if x))  # 节律那条路用 media_id 当名字，取回这条路用 a<id>-<哈希>
        for ref in _refs(app, names, device_id):
            name = str(ref["ref_id"])[len(f"raw:{SOURCE}/"):-len(".pcm")]
            no, total, sub = _part_of(name)
            try:
                meta = json.loads(ref["meta"])
            except (ValueError, TypeError):
                meta = {}
            item = {"no": no, "total": total, "sub": sub, "name": name, "status": ref["status"],
                    "text": ref["text"] or "", "covered_s": ref["covered_s"], "total_s": ref["total_s"],
                    "file": str(meta.get("name") or ""), "at": ref["created_at"]}
            old = found.get(no)
            if old is None or _better(item, old):
                found[no] = item
    return [found[k] for k in sorted(found)]


def _refs(app: "App", names: list[str], device_id: str) -> list[dict]:
    """按段名取这台设备的引用行（一条查询连 media_results 一起取回）。
    · 设备必须进 WHERE：两台手机都有 media_id=1481、段名前缀都是 raw:android.recordings/a1481-，
      哈希那截又随 App 版本变（所以 LIKE 只锁 key 前面那截），不按设备过滤就会把对方的段拼进来（P0）。
    · 老行（/v1/ingest/media 还没带 device_id 时投的，device_id 为 NULL）在「这台设备一条都没有」时才兜底读：
      升级前取回的正文不至于突然变 not_found；一旦这台设备有了自己的行，兜底就不再参与拼接。"""
    exact = [f"raw:{SOURCE}/{k}.pcm" for k in names]
    tail = [f"raw:{SOURCE}/{k}-%" for k in names]
    where = (f"f.owner=? AND (f.ref_id IN ({','.join('?' * len(exact))})"
             f" OR {' OR '.join('f.ref_id LIKE ?' for _ in tail)})")
    sql = ("SELECT f.ref_id, f.meta, f.created_at, r.status, r.text, r.covered_s, r.total_s FROM media_refs f "
           f"JOIN media_results r ON r.sha256=f.sha256 WHERE {{dev}} AND {where}")
    args = (recognition.DEVICE, *exact, *tail)
    rows = app.db.all(sql.format(dev="f.device_id=?"), (device_id, *args)) if device_id else []
    if rows or not device_id:
        return rows
    return app.db.all(sql.format(dev="f.device_id IS NULL"), args)


def _better(a: dict, b: dict) -> bool:
    """同一段的两条行留哪条：转好的优先，其次字数多的，最后新的。"""
    return (a["status"] == recognition.DONE, len(a["text"]), a["at"] or 0) > (b["status"] == recognition.DONE, len(b["text"]), b["at"] or 0)


def readback(app: "App", names: list[str], device_id: str) -> list[dict]:
    """按段名回读转写状态（端到端验证与模型第二次调用都用它）：每段一行 {name, status, covered_s, total_s, chars}。
    只认这台设备投的段：同名段名在另一台手机上可能是另一份内容。
    一段在原始仓里的落盘名有新旧两种：不开原件分段时是 <段名>.pcm，开了 media_text.origin_parts 之后是 <段名>.p0001.pcm
    （media_text._part_stem 按段号分开落盘，否则后一段会把前一段的文件整行换掉）。所以按 <段名>.p 前缀找，两种都认——
    只按 <段名>.pcm 精确查时，开了原件分段之后每一段都会回读成「没转」（CORE-015 打开总开关的连带面，test_phone_audio 端到端当场红）。"""
    out = []
    for name in names:
        row = _row_named(app, name, device_id)
        out.append({"name": name, "status": (row or {}).get("status"), "covered_s": (row or {}).get("covered_s"),
                    "total_s": (row or {}).get("total_s"), "chars": len(((row or {}).get("text") or ""))})
    return out


def _row_named(app: "App", name: str, device_id: str) -> dict | None:
    """按段名找这一段的识别结果：<段名>.pcm 与 <段名>.p0001.pcm 两种落盘名都认。
    命中多行时（同一段既投过没分段的、又投过分段的）取最像「这一段的最终结果」的那行：转好的优先，其次字数多的，最后新的。
    设备口径与 _row 一致：先认这台设备投的，本设备没有这一行才兜底认老行（device_id 为 NULL）。"""
    safe = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # 段名里的 _ 是 LIKE 通配符，得转义，否则会跨段名命中
    like = f"raw:{SOURCE}/{safe}.p%"  # <段名>.pcm 与 <段名>.p0001.pcm 都命中
    sql = ("SELECT f.ref_id, r.status, r.text, r.covered_s, r.total_s, f.created_at FROM media_refs f "
           "JOIN media_results r ON r.sha256=f.sha256 WHERE f.owner=? AND f.ref_id LIKE ? ESCAPE '\\' AND {dev}")
    rows = []
    if device_id:
        rows = app.db.all(sql.format(dev="f.device_id=?"), (recognition.DEVICE, like, device_id))
        if not rows:
            rows = app.db.all(sql.format(dev="f.device_id IS NULL"), (recognition.DEVICE, like))
    if not rows:
        return None
    return max(rows, key=lambda r: (r["status"] == recognition.DONE, len(str(r["text"] or "")), float(r["created_at"] or 0)))


def _row(app: "App", ref_id: str, device_id: str) -> dict | None:
    """一条引用的识别结果，只认这台设备（口径同 _refs：老行 device_id 为 NULL 时，本设备没有这一条才兜底）。"""
    sql = ("SELECT f.ref_id, r.status, r.text, r.covered_s, r.total_s FROM media_refs f "
           "JOIN media_results r ON r.sha256=f.sha256 WHERE f.owner=? AND f.ref_id=? AND {dev}")
    if device_id and (row := app.db.one(sql.format(dev="f.device_id=?"), (recognition.DEVICE, ref_id, device_id))):
        return row
    if device_id:
        return app.db.one(sql.format(dev="f.device_id IS NULL"), (recognition.DEVICE, ref_id))
    return None


def fetch_media(app: "App", r: dict, device_id: str) -> dict:
    """取回的补全：手机回的是「每段投了几段、哪段超限」；这一头按段名回读 media_text 的落地情况，再带一句 media_text 的总账。
    手机如果回的是 413 / not_found / permission_denied 的失败体，原样交回去（上层按 code 分流，不重试）。
    device_id 是下发的那台手机：回读也只认它投的段（同一份段名在另一台手机上可能是另一场录音）。"""
    if not isinstance(r, dict) or r.get("ok") is False:
        return _split(r)
    inner = r.get("result") if isinstance(r.get("result"), dict) else {}
    files = []
    for f in inner.get("files") or []:
        if not isinstance(f, dict):
            continue
        names = [str(p.get("name")) for p in (f.get("parts") or []) if isinstance(p, dict) and p.get("name")]
        files.append({**f, "readback": readback(app, names, device_id)})
    status = media_text.status(app)
    return {**r, "result": {**inner, "files": files, "media_text": status}}


def _split(r: Any) -> Any:
    """节点回的失败体里的 code 归一到本模块的 CODES（未知的保留原文）：未知命令说成「版本旧」，超限说成「要切段」。"""
    if not isinstance(r, dict):
        return r
    err = r.get("error")
    if isinstance(err, dict) and err.get("code") in CODES and not err.get("message"):
        return {**r, "error": {**err, "message": CODES[err["code"]]}}
    if isinstance(err, dict) and err.get("code") == "too_large":
        return {**r, "error": {**err, "message": CODES["too_large"]}}
    return r


# ---------- 回读正文（D15：把「已经转好的正文」交给模型）----------
def transcript(app: "App", a: dict) -> dict:
    """把这段录音已经转好的正文按段拼起来交回模型（本地动作：不下发手机、不占设备预算、不落新表，正文现从 media_refs / media_results 取）。
    a：{media_id 或 origin, device_id?, from_part?, max_chars?}。device_id 缺省按 device_of 的规则推，推不出来就报 device_required。
    回：ok=true + result{status, done/total, chars, parts[], text, truncated, next_from_part}；
        status = done（这一段录音的每一段都到了）/ partial（只到了一部分段，带 done/total、missing_parts 和 next_from_part：
            剩下的段先用 fetch 带 from_part=<next_from_part> 取回来）/ pending（一段都还没转完）/ empty（转完了但一个字都没有）；
        一条行都查不到 = not_found（没取回过，或原始分段已经清掉）。"""
    media_id, origin = _arg(a.get("media_id")), _arg(a.get("origin"))
    if not media_id and not origin:
        return _err("not_found", "要给 media_id 或 origin（action=list 回来的那一条），不给不知道要哪一场")
    device_id, bad = device_of(app, a)  # P0：正文只从这一台手机的段里拼，同名 media_id 的另一台不参与
    if bad:
        return bad
    from_part = max(_int(a.get("from_part")) or 1, 1)
    cap = min(max(_int(a.get("max_chars")) or TRANSCRIPT_DEFAULT, TRANSCRIPT_MIN), TRANSCRIPT_MAX)
    rows = _parts(app, media_id, origin, device_id)
    if not rows:
        return _err("not_found", f"{device_id} 这台手机：{NO_TRANSCRIPT}")
    finished = [r for r in rows if r["status"] == recognition.DONE]
    done = [r for r in finished if (r["text"] or "").strip()]
    whole = sum(len(r["text"]) for r in done)
    head = {"media_id": media_id, "origin": origin, "device_id": device_id,
            "name": next((r["file"] for r in rows if r["file"]), ""),
            "done": len(done), "total": max(r["total"] for r in rows), "chars": whole,
            "parts": [{"no": r["no"], "total": r["total"], "status": r["status"], "covered_s": r["covered_s"],
                       "chars": len(r["text"])} for r in rows]}
    # 这份原件的段数（手机切的总段数）比已经转完的段多 → 还有段没取回来：不能说 done（长录音手机一次只切前面 12 段）
    have = {r["no"] for r in finished}
    missing = [n for n in range(1, head["total"] + 1) if n not in have]
    if not finished:  # 一段都还没转完
        return {"ok": True, "result": {**head, "status": "pending", "text": "", "truncated": False, "next_from_part": 1,
                                       "note": f"还在转：{len(finished)}/{head['total']} 段好了；过一会儿再要，别当这段没有录音"}}
    if not done:  # 转完了，但一个字都没有
        return {"ok": True, "result": {**head, "status": "empty", "text": "", "truncated": False, "next_from_part": 1,
                                       "note": "这段录音转出来一个字都没有（多半整段没声音），不要凭文件名编内容"}}
    text, given, cut = _compose(done, from_part, cap)
    if not text:  # from_part 给过了头：告诉他从头要
        return {"ok": True, "result": {**head, "status": "partial" if missing else "done", "text": "", "truncated": False, "next_from_part": 1,
                                       "note": f"from_part={from_part} 之后没有段了（这段录音共 {head['total']} 段），从 1 开始要"}}
    tail = f"\n\n（已截断：共 {whole} 字，只给前 {given} 字；要后面的给 from_part={cut}）" if cut else ""
    out = {**head, "status": "partial" if missing else "done", "text": text + tail, "from_part": from_part, "given": given,
           "truncated": bool(cut), "next_from_part": cut or (missing[0] if missing else 0), "missing_parts": missing}
    if missing:  # 正文只覆盖已经到了的段：明说「别当成整场」，并给出接着 fetch 的段号
        out["note"] = (f"只到了 {len(finished)}/{head['total']} 段（缺 {_missing_text(missing)}）：先用 fetch 带 "
                       f"from_part={missing[0]} 把剩下的取回来，转好再 action=transcript 要正文；现在的 text 只是已经转好的那几段，"
                       "不要当成整场，也不要凭 list 的 preview 补全")
    return {"ok": True, "result": out}


def _missing_text(missing: list[int]) -> str:
    """缺的段号写给人看：连成一片就写成区间（13–48），零散的列举前几个。"""
    if not missing:
        return ""
    if len(missing) == 1:
        return str(missing[0])
    if missing == list(range(missing[0], missing[-1] + 1)):
        return f"{missing[0]}–{missing[-1]}"
    return "、".join(str(n) for n in missing[:6]) + ("…" if len(missing) > 6 else "")


def _arg(v: Any) -> str:
    return str(v).strip() if v is not None else ""


def _compose(rows: list[dict], from_part: int, cap: int) -> tuple[str, int, int]:
    """按段拼正文：每段先写一行〔段 k/n · 时长 · 字数〕，再写正文；给到 cap 字就停，返回（正文, 给了多少字, 从第几段没给）。
    只在段边界上截断（不切半段）：要剩下的就按 next_from_part 从下一段要，既不重复开头，也不会转着圈要同一段。
    一段就超过 cap 时仍然给这一段（宁可超一点也不给空回包）。"""
    out: list[str] = []
    given, cut = 0, 0
    for r in rows:
        if r["no"] < from_part:
            continue
        text = (r["text"] or "").strip()
        if not text:
            continue
        if out and given + len(text) > cap:
            cut = r["no"]
            break
        secs = f"{r['covered_s']:.0f}s" if r["covered_s"] else "时长未知"
        out.append(f"〔段 {r['no']}/{r['total']} · {secs} · {len(text)} 字〕\n{text}")
        given += len(text)
    return "\n\n".join(out), given, cut
