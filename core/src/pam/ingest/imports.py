# 别家 AI 记忆搬家（数据导入唯一的一条路，设计 FAMILIAR-C0-C1 §3）：粘贴的“它记得的我”、ChatGPT / Claude / Gemini 导出
#   → observations(source=import.<kind>.<批次>) → Summarizer → memory_items(source=import:import.<kind>.<批次>) → 记忆整理。
# 一批一个数据源：导出不截断、每个会话由本地模型写成带出处的陈述，整批可撤、能按来源遗忘。
# 导入是用户主动动作，不受摄取模块开关控制（列批次、撤销同）。
# 撤销：整理从这批条目抽出的 claim 逐条 memory.forget（claims_from 的认法）→ app.ingest.forget_source（观察、条目、带 origin 的
#   claim、原件目录）→ 删这批的数据源登记。
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import oscompat
from ..store.db import new_id, now
from . import parsers
from .parsers import ai_export
from ..jobs import bg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.ingest.imports")
KINDS = ("paste", "chatgpt", "claude", "gemini")
EXPORTS = ("chatgpt", "claude", "gemini")
PROVIDERS = {"chatgpt": "ChatGPT", "claude": "Claude", "gemini": "Gemini"}
PASTE_MAX_CHARS = 50_000
PUT_CHUNK = 200  # put_observations 单次上限是 policies/ingest.toml batch.max_items（500）
MEMORY_JOB = "heartbeat-memory"
BATCH_RE = re.compile(r"^imp_[0-9a-f]{12}$")
META = "batch.json"


BadExport = ai_export.BadExport


def source_of(kind: str, batch: str) -> str:
    return f"import.{kind}.{batch}"


def _ingest(app: "App"):
    return app.ingest


def _tz(app: "App"):
    from ..guard.safety import user_tz

    return user_tz(app)


def _open_batch(app: "App", kind: str) -> tuple[str, str]:
    batch = new_id("imp")
    source = source_of(kind, batch)
    _ingest(app).register_source(source, platform="core", origin_kind="import")
    return batch, source


def _put(app: "App", kind: str, batch: str, source: str, items: list[dict], meta: dict, restore: tuple[Path, Path] | None = None) -> dict:
    ing = _ingest(app)
    d = ing.raw_dir(source)
    d.mkdir(parents=True, exist_ok=True)
    try:
        n = sum(ing.put_observations(source, items[i:i + PUT_CHUNK]) for i in range(0, len(items), PUT_CHUNK))
    except BaseException:  # 写到一半失败（磁盘满、库错）：这一批整个不留。留着半批的话，导入报了错，记忆页却多出一个只有一部分的批次，还会照常被摘进记忆
        if restore is not None and restore[0].is_file() and not restore[1].exists():  # 他的原文件是「移动」进来的：还回原处，不能因为导入失败丢了
            shutil.move(str(restore[0]), str(restore[1]))
        _discard(ing, source)
        raise
    meta = {"import_id": batch, "kind": kind, "source": source, "created_at": int(now() * 1000), "observations": n, **meta}
    (d / META).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def _discard(ing, source: str) -> None:
    """这一批导入没写完：观察、数据源登记、原始仓目录都删掉（还没摘要、没出条目，不用走遗忘）。"""
    with ing.db.write() as c:
        c.execute("DELETE FROM observation_bodies WHERE obs_id IN (SELECT id FROM observations WHERE source=?)", (source,))
        c.execute("DELETE FROM observations WHERE source=?", (source,))
        c.execute("DELETE FROM ingest_sources WHERE source=?", (source,))
    oscompat.rmtree(ing.raw_root() / source, ignore_errors=True)


def import_paste(app: "App", text: str, provider: str = "") -> dict:
    """粘贴的清单：逐行成 kind=note 的观察（Summarizer 直通，不过模型），整理时像“用户记下”的一样抽取。"""
    text = str(text or "").strip()
    if not text:
        raise ValueError("缺少参数：text")
    if len(text) > PASTE_MAX_CHARS:
        raise ValueError(f"内容太长，最多 {PASTE_MAX_CHARS} 字")
    provider = re.sub(r"\s+", " ", str(provider or "")).strip()[:40]
    items = parsers.parse("paste", text, provider=provider, observed_at=now())
    if not items:
        raise ValueError("没有可以记下的内容")
    _ingest(app)
    batch, source = _open_batch(app, "paste")
    return _put(app, "paste", batch, source, items, {"provider": provider, "lines": len(items)})


def import_file(app: "App", path: str | Path, kind: str | None = None, name: str = "", move: bool = False) -> dict:
    """ChatGPT / Claude / Gemini 导出（zip 或单个 JSON / HTML）。先解析，认不出或解析失败什么都不改；成功后原件进这批的原始仓目录。"""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError("文件不存在")
    _ingest(app)
    if move:  # move=True 会把原文件搬走（C12-15）：只许搬工作区里（上传目录）的文件，不动用户别处的原件
        try:
            p.resolve().relative_to(app.ws.root.resolve())
        except ValueError:
            raise ValueError("只能移动工作区内的上传文件；其它位置的文件请用复制导入") from None
    kind = kind or ai_export.detect(p)
    if kind not in EXPORTS:
        raise ai_export.BadExport("认不出这是 ChatGPT、Claude 还是 Gemini 的导出")
    items = parsers.parse(kind, p, tz=_tz(app))
    if not items:
        raise ai_export.BadExport("导出里没有你说过的话")
    batch, source = _open_batch(app, kind)
    d = _ingest(app).raw_dir(source)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / (Path(name).name or p.name)
    (shutil.move if move else shutil.copy2)(str(p), dest)
    convs = sum(1 for x in items if x["kind"] == "conversation")
    return _put(app, kind, batch, source, items, {"provider": PROVIDERS[kind], "name": dest.name, "conversations": convs,
                                                  "notes": len(items) - convs, "raw_ref": f"raw:{source}/{dest.name}"},
                restore=(dest, p) if move else None)


def _origin(source: str) -> str:
    return f"import:{source}"


def _meta(app: "App", source: str) -> dict:
    try:
        return json.loads((_ingest(app).raw_dir(source) / META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def list_imports(app: "App") -> list[dict]:
    out = []
    for r in app.db.all("SELECT source, origin, created_at FROM ingest_sources WHERE source LIKE 'import.%' ORDER BY created_at DESC"):
        _, kind, batch = r["source"].split(".", 2)
        o = app.db.one("SELECT COUNT(*) AS n, SUM(summarized_at IS NULL) AS pending FROM observations WHERE source=?", (r["source"],))
        it = app.db.one("SELECT COUNT(*) AS n, SUM(consolidated) AS done FROM memory_items WHERE source=?", (r["origin"],))
        m = _meta(app, r["source"])
        out.append({"import_id": batch, "kind": kind, "source": r["source"], "provider": m.get("provider") or PROVIDERS.get(kind, ""),
                    "name": m.get("name") or "", "observations": o["n"], "pending": int(o["pending"] or 0), "items": it["n"],
                    "consolidated": int(it["done"] or 0), "conversations": m.get("conversations"), "created_at": int(r["created_at"] * 1000)})
    return out


def _find(app: "App", import_id: str) -> str:
    if not BATCH_RE.match(import_id or ""):
        raise KeyError("导入批次不存在")
    for kind in KINDS:
        if app.db.one("SELECT 1 AS x FROM ingest_sources WHERE source=?", (source_of(kind, import_id),)):
            return source_of(kind, import_id)
    raise KeyError("导入批次不存在")


def claims_from(app: "App", items: list[dict]) -> list[str]:
    """由这批条目抽出的、还在的 claim。整理写 claim 时出处是“n<序号> <条目时间 月-日 时:分>”（memory.consolidate），
    所以按：出处是 n 开头、时间对得上这批条目、原话（有的话）出现在这批某条里。"""
    if not items:
        return []
    from ..mem.memory_files import HIDDEN_STATUS

    tz = app.memory.tz
    stamps = {datetime.fromtimestamp(it["created_at"], tz).strftime("%m-%d %H:%M") for it in items}
    flat = [re.sub(r"\s+", "", it["text"]) for it in items]
    rows = app.db.all(f"SELECT claim_id, source, quote FROM memory_claims WHERE source LIKE 'n%' AND created_at>=?"
                      f" AND status NOT IN ({','.join('?' * len(HIDDEN_STATUS))})", (min(it["created_at"] for it in items) - 1, *HIDDEN_STATUS))
    # 推断扩展（memory_infer）之后 claim 的 source_ref 直接是条目 id：先按它认，旧数据再按出处格式认
    ids = [it["item_id"] for it in items if it.get("item_id")]
    out = [r["claim_id"] for r in app.db.all(f"SELECT claim_id FROM memory_claims WHERE source_ref IN ({','.join('?' * len(ids))})"
                                             f" AND status NOT IN ({','.join('?' * len(HIDDEN_STATUS))})", (*ids, *HIDDEN_STATUS))] if ids else []
    for r in rows:
        if r["claim_id"] in out:
            continue
        ref, _, when = (r["source"] or "").partition(" ")
        if not re.fullmatch(r"n\d+", ref) or when.strip() not in stamps:
            continue
        q = re.sub(r"\s+", "", r["quote"] or "")
        if q and not any(q in t for t in flat):
            continue
        out.append(r["claim_id"])
    return out


async def undo(app: "App", import_id: str) -> dict:
    """整批撤销：这批抽出的 claim、观察、条目、原件、数据源登记全删。call = 已有连接上的 RPC 调用（缺省自建，同 forget_source）。"""
    from ..mem.memory_files import forget_claim
    from ..base.rpc_base import RpcError

    ing = _ingest(app)
    source = _find(app, import_id)
    items = app.db.all("SELECT item_id, text, created_at FROM memory_items WHERE source=?", (_origin(source),))
    claims = 0
    for cid in claims_from(app, items):
        try:
            forget_claim(app, cid, correction=False)  # 撤销导入不算用户纠正
            claims += 1
        except RpcError:  # 已被连带撤回（取代链、重合度）
            pass
    r = await ing.forget_source(source)
    with app.db.write() as c:
        c.execute("DELETE FROM ingest_sources WHERE source=?", (source,))
    return {"import_id": import_id, "source": source, "observations": r["observations"], "items": r["items"], "claims": claims + r["claims"]}


# ---------- 摘要后接着整理 ----------
async def _consolidate(app: "App", asked: bool) -> None:
    """asked：他自己导入的，等着在记忆页看结果，算他交办的。其余（后台读进来的东西摘出了新条目）是 Familiar 自己起的闲时的活：
    标上 background.OWNER，memory.consolidate 据此按后台档排、有人在等的事就不做（借整点任务的运行记录跑，触发方式那一栏仍是 manual）。"""
    from ..tasking.background import OWNER

    OWNER.set(None if asked else "job:memory")  # 这个函数在自己的 task 里跑，只影响这一次整理
    try:
        has_job = await bg.current().thread(
            app.db.one, "SELECT 1 AS x FROM tasks WHERE job_id=?", (MEMORY_JOB,),
            kind="ingest_group", name="ingest.consolidate_check")
        if not has_job:
            await app.memory.consolidate(trigger="import")
            return
        rid = await bg.current().thread(
            app.tasks.claim_run, MEMORY_JOB, "manual",
            kind="ingest_group", name="ingest.consolidate_claim", settle=True)
        if rid:  # 整点那次正在跑：留给它的下一轮
            await app.tasks.run(rid)
    except Exception:  # 整理失败不影响导入，条目留着等下一次
        log.exception("import consolidate failed")


def consolidate_soon(app: "App", asked: bool = False) -> bool:
    return bg.spawn(_consolidate(app, asked), name="ingest.consolidate", quiet=True) is not None
