# 读图（画像设计 §A，docs/design/portrait.md）：截图、照片是一种观察（kind=image），沿用摄取链路——设备取文字、缩图，
# POST /v1/ingest/image 把缩过的图放进原始仓，sources.publish 一张图一条观察；这里管 Core 这一侧的四件事：
#   1. 收图（save）：JPEG 落到 raw/<源>/<名字>.jpg，观察的 raw_ref 指向它；记忆页「看原图」经 path_of(观察 id) 取回。
#   2. 入库把关（intake）：取出的文字命中验证码 / 付款码 / 证件 / 银行卡 / 密钥 / 成人内容 → 抹掉文字、删图，只留一条「没读」的记录。
#   3. 读（read）：一张图一次模型调用（steps/ingest_image）——文字 + 图（摘要模型是用户自己的算力且能收图时）→ 类型、是否敏感、涉及谁、值得记的话。
#   4. 出口把关：模型报敏感的整张不记并删图；不是说用户的句子、带号码的句子不记。
# 用法：Summarizer 遇到 kind=image 的组调 read(summarizer, wf, group, tz)；Ingest.put_observations 逐条过 intake(ingest, source, item)。
from __future__ import annotations

import json
import logging
import re
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import design, disk, diskspace, locale as i18n
from .. import prompts
from ..store.db import dumps, now
from ..mem.memory_infer import clean_material, writer_rules
from ..mem import privacy_scope
from ..jobs.pipeline import S, StepError, obj
from ..jobs import bg as jobs_bg
from . import file_origin, rollup

if TYPE_CHECKING:
    from ..app import App
    from ..jobs.pipeline import Workflow
    from . import Ingest
    from .summarize import Summarizer

log = logging.getLogger("pam.ingest.images")
KIND = "image"
ORIGIN_KIND = "image"
STEP = "image"
MAX_BYTES = 3 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
JPEG_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}\.jpg")
TYPES = ("chat", "order", "receipt", "trip", "note", "web", "error", "code", "doc", "social", "schedule", "photo", "other")
SENSITIVE = ("none", "otp", "payment_code", "id_doc", "bank_card", "secret", "adult")
SKIPPED = "image_skip"  # 观察 entities 里的标记：{type: image_skip, value: 原因}（没读、不出条目）
TYPE = "image_type"  # 观察 entities 里的标记：{type: image_type, value: chat / order / …}（读过）
SCHEMA = obj({"type": {"type": "string", "enum": list(TYPES)}, "sensitive": {"type": "string", "enum": list(SENSITIVE)},
              "people": {"type": "array", "items": S}, "when": S,
              "rows": {"type": "array", "items": obj({"text": S, "about_user": {"type": "boolean"}}, ["text", "about_user"])}},
             ["type", "sensitive", "rows"])

# ---------- 敏感（不进画像的图）----------
_OTP_WORD = "验证码|校验码|动态码|动态密码"
# 取出的文字一行一行，「验证码」和数字常在相邻两行，所以中间允许换行。Android 端上（node/ImageSensitive.kt）照抄这里，
# 两边测试读同一份正反例 tests/data/image_sensitive_cases.json，改这里要一起改
_OTP = re.compile(rf"(?:{_OTP_WORD}|verification code|security code|one[- ]time (?:pass)?code|(?<![A-Za-z])OTP(?![A-Za-z]))(?:\s+is)?[^0-9a-zA-Z]{{0,12}}(?:\d{{4,8}}|\d{{3}} \d{{3}})(?!\d)"
                  rf"|(?<!\d)\d{{4,8}}\s*(?:是|为)?\s*(?:您|你)?的?(?:{_OTP_WORD})"
                  r"|(?<!\d)\d{4,8} is your [^\n]{0,30}?(?:code|OTP)", re.I)
_PAY_CODE = re.compile(r"付款码|收款码|收付款|向商家付款|扫一扫付款|出示付款|payment code|pay(?:ment)? qr", re.I)
_ID_WORDS = re.compile(r"居民身份证|公民身份号码|签发机关|护照号|Passport No|机动车驾驶证|港澳居民来往内地通行证|往来港澳通行证", re.I)
_CN_ID = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_CARD_WORDS = re.compile(r"卡号|银行卡|信用卡|储蓄卡|借记卡|有效期|card ?number|valid thru|cardholder", re.I)
_CARD_GROUPS = re.compile(r"(?<!\d)\d{4}[ \-]\d{4}[ \-]\d{4}[ \-]\d{4}(?:[ \-]\d{1,3})?(?!\d)")
_DIGITS = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_SECRET = re.compile(r"助记词|私钥|恢复短语|recovery phrase|seed phrase|private key|(?<![A-Za-z])CVV2?(?![A-Za-z])|(?<![A-Za-z])CVC(?![A-Za-z])|安全码[^\n]{0,6}\d{3}", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?86[ \-]?)?1[3-9]\d[ \-]?\d{4}[ \-]?\d{4}(?!\d)")


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest_summarize").get(f"images.{key}", default)


def is_source(source: str) -> bool:
    """这个源是不是图片内容源（android.screenshots / mac.pictures …）：一批取得少，一张一次调用。"""
    return str(source or "").rsplit(".", 1)[-1] in ("screenshots", "pictures") or source == "ios.photos"  # iPhone 相册：照片本身逐张传上来读（docs/design/ios-node.md）


def sensitive(text: str) -> str | None:
    """图上取出的文字说明这张图不该读：返回原因（SENSITIVE 里的一个），否则 None。
    整张图都不记，所以比逐句的 looks_secret 严：卡号要有「卡号 / 银行卡」这类字样或写成四位一组，光是一串过 Luhn 的数字（订单号十个里有一个）不算。"""
    from ..mem.memory import cn_id_ok, luhn_ok

    t = text or ""
    if _OTP.search(t):
        return "otp"
    if _PAY_CODE.search(t):
        return "payment_code"
    if _ID_WORDS.search(t) or any(cn_id_ok(m.group(0)) for m in _CN_ID.finditer(t)):
        return "id_doc"
    if any(luhn_ok(m.group(0)) for m in _CARD_GROUPS.finditer(t)) or (_CARD_WORDS.search(t) and any(luhn_ok(m.group(0)) for m in _DIGITS.finditer(t))):
        return "bank_card"
    if _SECRET.search(t):
        return "secret"
    if rollup.PRIVATE.search(t):
        return "adult"
    return None


# ---------- 原始仓 ----------
def save(ing: "Ingest", source: str, name: str, data: bytes) -> str:
    """缩过的 JPEG 放进原始仓，返回 raw_ref。名字不合规 / 不是 JPEG / 太大抛 ValueError（"name" / "unsupported" / "too_large"）；
    源没登记抛 KeyError；读取关着抛 PermissionError。同名覆盖（同一张图重传）。"""
    if not NAME_RE.fullmatch(name or "") or name.startswith("."):
        raise ValueError("name")
    src = ing._need(source)
    if not ing.on() or not src["read_enabled"]:
        raise PermissionError(source)
    if len(data) > MAX_BYTES:
        raise ValueError("too_large")
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError("unsupported")
    if why := disk.low(ing.app, "bulk_ingest" if diskspace.is_bulk(source) else "ingest"):
        raise disk.NoSpace("upload", why)
    stem = name[:-4] if name.lower().endswith(".jpg") else name
    ref = f"raw:{source}/{stem}.jpg"
    target = original_path(ing, source, ref)
    if target is None:
        raise ValueError("name")
    d = ing.raw_dir(source)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=d, prefix=".image-", suffix=".part", delete=False) as pending:
            tmp = Path(pending.name)
            pending.write(data)
        tmp.replace(target)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    if time.monotonic() - _pruned[0] > PRUNE_EVERY_S:
        _pruned[0] = time.monotonic()
        prune(ing)
    return ref


PRUNE_EVERY_S = 300
_pruned = [0.0]


def prune(ing: "Ingest", cap: float | None = None) -> int:
    """图片源的原始仓合计超过 storage.raw_images.cap_gb：从最旧的、已经读过的图删起，没读的不删。返回删了几张。"""
    if cap is None:
        cap = float(design.policy("storage").get("raw_images.cap_gb", 2) or 0) * disk.GB
    root = ing.raw_root()
    if cap <= 0 or root.is_symlink() or not root.is_dir():
        return 0
    files = []
    for d in root.iterdir():
        if not d.is_symlink() and d.is_dir() and is_source(d.name):
            for p in d.glob("*.jpg"):
                if p.is_symlink() or not p.is_file():
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                files.append((st.st_mtime, st.st_size, d.name, p))
    total = sum(f[1] for f in files)
    if total <= cap:
        return 0
    rows = ing.db.all("SELECT source, raw_ref FROM observations WHERE kind=? AND raw_ref IS NOT NULL"
                      " GROUP BY source, raw_ref HAVING COUNT(*)=SUM(CASE WHEN entities LIKE ? OR entities LIKE ? THEN 1 ELSE 0 END)",
                      (KIND, f'%"{TYPE}"%', f'%"{SKIPPED}"%'))
    from . import recognition

    read = {(r["source"], r["raw_ref"]) for r in rows}
    removed: list[str] = []
    for _, size, src, p in sorted(files):
        if total <= cap:
            break
        if (src, ref := f"raw:{src}/{p.name}") in read:
            p.unlink(missing_ok=True)
            total -= size
            removed.append(ref)
    recognition.drop_refs(ing.db, recognition.DEVICE, removed)  # 原图删了：设备引用放掉，没人引用的识别结果删（墓碑留着）
    n = len(removed)
    if n:
        log.info("raw images over cap: removed %d oldest read images", n)
    return n


def original_path(ing: "Ingest", source: str, ref: str | None) -> Path | None:
    """Resolve only the exact JPEG slot owned by this observation's source."""
    from . import SOURCE_RE

    prefix = f"raw:{source}/"
    if not SOURCE_RE.fullmatch(source) or not isinstance(ref, str) or not ref.startswith(prefix) or not JPEG_NAME_RE.fullmatch(ref[len(prefix):]):
        return None
    root = ing.raw_root()
    path = root.resolve() / source / ref[len(prefix):]
    return path if not root.is_symlink() and not path.parent.is_symlink() and not path.is_symlink() else None


def drop(ing: "Ingest", source: str, ref: str | None) -> bool:
    p = original_path(ing, source, ref)
    if p and p.is_file():
        p.unlink()
        return True
    return False


def path_of(ing: "Ingest", obs_id: str) -> Path | None:
    """观察 id → 原始仓里那张图；不是图片观察、图已删（敏感 / 过期）返回 None。"""
    r = ing.db.one("SELECT source, raw_ref FROM observations WHERE id=? AND kind=?", (obs_id, KIND))
    p = original_path(ing, r["source"], r["raw_ref"]) if r else None
    return p if p and p.is_file() else None


def intake(ing: "Ingest", source: str, item: dict) -> dict:
    """入库前：图片观察的文字命中敏感规则 → 文字只留 [meta] 行、删图、标 image_skip。别的观察原样返回。"""
    if item.get("kind") != KIND:
        return item
    if item.get("raw_ref") and original_path(ing, source, item["raw_ref"]) is None:
        item = {**item, "raw_ref": None}
    why = sensitive(rollup.body(item["text"]))
    if not why:
        return item
    drop(ing, source, item.get("raw_ref"))
    m = rollup._META.search(item["text"])
    return {**item, "text": "（敏感内容，没有读取）" + (m.group(0) if m else ""), "raw_ref": None,
            "entities": [{"type": SKIPPED, "value": why}]}


def content_key(item: dict) -> str | None:
    """图片观察按内容的去重键：类型 + 文件名 + 拍摄时间（秒）+ 尺寸，同短信、照片记录那一套（ingest/android.py）。
    设备报的键是本机图库 id / 路径，换手机、重装后同一张图 id 变了，按它去重会再读一遍；[meta] 缺名字或尺寸返回 None（照旧按设备的键）。"""
    if item.get("kind") != KIND or not item.get("observed_at"):
        return None
    m = rollup.meta(item.get("text") or "")
    if not m.get("name") or not m.get("size"):
        return None
    return f"image:{m.get('type') or ''}:{m['name']}:{round(item['observed_at'])}:{m['size']}"


def by_content(ing: "Ingest", source: str, items: list[dict]) -> list[dict]:
    """图片观察换成按内容的去重键；按设备的键（升级前入库的）或内容键已经存过的这一批不再入库，它们刚传上来、没有观察引用的图删掉。"""
    from . import content_hash

    out = []
    for x in items:
        key = content_key(x)
        if key and key != x.get("dedup_key"):
            old_dedup_key = x.get("dedup_key")
            x = {**x, "dedup_key": key}
            hashes = [content_hash(source, x, 0)] + ([content_hash(source, {"dedup_key": old_dedup_key}, 0)] if old_dedup_key else [])
            if ing.db.one(f"SELECT 1 FROM observations WHERE content_hash IN ({','.join('?' * len(hashes))}) LIMIT 1", tuple(hashes)):
                ref = x.get("raw_ref")
                if ref and not ing.db.one("SELECT 1 FROM observations WHERE kind=? AND raw_ref=? LIMIT 1", (KIND, ref)):  # 带 kind 才走 ix_observations_image_ref（db.py），否则整表扫
                    drop(ing, source, ref)
                continue
        out.append(x)
    return out


def skipped(o: dict) -> str | None:
    return next((str(e.get("value")) for e in o.get("entities") or [] if isinstance(e, dict) and e.get("type") == SKIPPED), None)


def _mark(app: "App", o: dict, ents: list[dict], *, wipe: bool = False) -> None:
    """把读的结果记回这条观察（类型、涉及谁，或没读的原因）；wipe = 模型判了敏感：文字和图一起去掉。"""
    with app.db.write() as c:
        if wipe:
            m = rollup._META.search(o["text"])
            c.execute("UPDATE observations SET entities=?, raw_ref=NULL WHERE id=?", (dumps(ents), o["id"]))
            c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", ("（敏感内容，没有读取）" + (m.group(0) if m else ""), o["id"]))
        else:
            c.execute("UPDATE observations SET entities=? WHERE id=?", (dumps(ents), o["id"]))


# ---------- 看图：图交给谁读（§A.5，三种用户）----------
# own：本机 / 局域网 / 自己的服务器上的模型——能收图就给图。
# cloud：用户自己配的云端 API——没选过时按 config.toml [permissions] images_cloud_default：新装 ask（B10 / D-ASK-03：先不发图，只用设备上取出的文字，
# 用户在 设置 › 数据源 选「允许」后才把图交给云端模型，随时可改回 deny）；旧配置没有这一段 = allow（旧行为，升级用户不变）。
# shared：朋友分享的算力——图绝不发给别人的机器，后台读图也不占朋友的额度：图片源整批延后，等用户有自己的模型或 key 再读。
KV_CLOUD = "images.cloud"
CLOUD_CHOICES = ("allow", "deny")
CLOUD_DEFAULT = "allow"  # 配置里也没写（旧 config.toml）时的兜底 = 放行；早先版本存过的 ask / 其它值也按放行算（那时 ask 没有实现，实际一直在放行）


def _chain_kinds(app: "App", role: str) -> list[tuple[str, set[str]]]:
    """后台链上的每个候选模型，连同能服务它的后端各属哪类算力（compute_kind：own / paid / share）。"""
    from ..model.compute_kind import provider_kind

    cfg = app.cfg
    chain = cfg.chain_for(role) if cfg.sources else [cfg.model_for(role), *cfg.role_fallback.get(role, []), *cfg.fallback]
    return [(model, {provider_kind(p) for p in cfg.providers_for(model)}) for model in chain]


def vision_model(app: "App", role: str) -> str | None:
    """读图实际会先用的模型：后台链里去掉只有朋友来源的候选后，自己的在前、付费的在后（llm.chat no_share 同一个顺序）。"""
    from ..model.compute_kind import OWN, PAID

    chain = [(model, kinds) for model, kinds in _chain_kinds(app, role) if kinds & {OWN, PAID}]
    return next((model for model, kinds in chain if OWN in kinds), chain[0][0] if chain else None)


def compute(app: "App", role: str) -> str:
    """读图落在哪类算力上（compute_kind 的判法，看整条后台链、不只首选）：链里有自己的就是 own（首选是朋友的也一样）；
    没有自己的、有用户填的付费 key 是 cloud；只剩朋友的是 shared；都没有 none。平台组（config.toml / 部署生成的）算自己的，不论地址。"""
    from ..model.compute_kind import OWN, PAID, SHARE

    kinds = set().union(*(model_kinds for _, model_kinds in _chain_kinds(app, role)))
    return "own" if OWN in kinds else "cloud" if PAID in kinds else "shared" if SHARE in kinds else "none"


def cloud_choice(app: "App") -> str:
    v = app.db.kv_get(KV_CLOUD)
    if v in CLOUD_CHOICES:
        return v
    if v:  # 早先版本存过的 ask：当时按放行，原样保留
        return CLOUD_DEFAULT
    d = getattr(app.cfg, "images_cloud_default", CLOUD_DEFAULT)  # 没选过：新装 ask（先不发图），旧配置 allow
    return d if d in ("ask", "allow") else CLOUD_DEFAULT


def set_cloud_choice(app: "App", choice: str) -> None:
    if choice not in CLOUD_CHOICES:
        raise ValueError(choice)
    app.db.kv_set(KV_CLOUD, choice)


async def can_see(app: "App", role: str) -> tuple[bool, str]:
    """这张图能不能交给摘要模型看：按算力归属（见上）和用户的选择，再看来源报没报能收图。"""
    if str(pol("vision", "auto")) == "off":
        return False, "策略里关了看图"
    from ..phone import phone_vision

    kind = compute(app, role)
    if kind == "none":
        return False, "没有服务它的来源"
    if kind == "shared":
        return False, "朋友分享的算力不收图"
    if kind == "cloud" and cloud_choice(app) != "allow":
        return False, "还没问你要不要把图片交给云端模型，先只用设备上取出的文字" if cloud_choice(app) == "ask" else "关了把图片交给云端模型"
    return await phone_vision.capable(app, vision_model(app, role))


async def status(app: "App", role: str) -> dict:
    """数据源页 / 记忆页显示的读图设置：compute（own / cloud / shared / none）、cloud（ask / allow / deny）、
    vision（模型能不能收图，算不出为 None）、waiting（shared = 用的是朋友的算力，图片源暂停；None = 在读）。"""
    from ..phone import phone_vision

    kind = compute(app, role)
    vision = None
    if kind in ("own", "cloud"):
        try:
            vision = (await phone_vision.capable(app, vision_model(app, role)))[0]
        except Exception:  # noqa: BLE001  探不到能力不挡页面
            vision = None
    waiting = "shared" if kind == "shared" else None
    return {"compute": kind, "cloud": cloud_choice(app), "vision": vision, "waiting": waiting}


async def gate(app: "App", role: str) -> None:
    """读一批图之前：用的是朋友的算力，整批延后（不调模型、不标已读）。"""
    from .summarize import Deferred

    st = await status(app, role)
    if st["waiting"] == "shared":
        raise Deferred("用的是朋友分享的算力：图片不发给别人的机器，后台读图也不占朋友的额度")


_VAGUE = re.compile(r"无法辨认|难以辨认|看不清|辨认不出|unrecogni[sz]able|can(?:not|'t) be (?:identified|made out)|too blurry", re.I)  # 模型自己都说认不出的行不记
SELF_APP = "dev.yoli.pam"  # Familiar 自己的包名（cn / global 渠道同前缀）
# 内容平台和浏览器的包名（截图文件名里带）：截自这些 App 的图是别人发的内容，不当成用户本人的事。可在策略 images.feed_apps 里改
FEED_APPS = r"zhihu|xingin|weibo|twitter|bili|ruguoapp|aweme|toutiao|kuaishou|gifmaker|reddit|youtube|instagram|douban|hupu|tieba|chrome|browser|quark|ucmobile|firefox"


def ocr_text(text: str) -> str:
    """观察正文里设备从图上取出的字：ocr=none（取过、确实没有字）按空算；Mac 的占位行也带 ocr=none。"""
    return "" if rollup.meta(text).get("ocr") == "none" else rollup.body(text).strip()


def too_long(m: dict) -> bool:
    """长图（长边超过短边 images.max_aspect 倍，默认 4）：缩到长边 1568 之后字小得看不清，模型只会编——不给图，只凭设备在原图上取出的文字读。"""
    try:
        w, h = (int(x) for x in str(m.get("size") or "").lower().split("x"))
    except ValueError:
        return False
    return min(w, h) > 0 and max(w, h) / min(w, h) > float(pol("max_aspect", 4))


PLATFORM = {"android": ("手机", "phone"), "ios": ("手机", "phone"), "mac": ("电脑", "computer"), "windows": ("电脑", "computer")}


def facts(o: dict, tz, en: bool = False) -> str:
    """提示词里「这张图」那一行：截图还是照片、哪台设备、时间、文件夹、截自哪个 App、原图尺寸、拍摄地点。"""
    m = rollup.meta(o["text"])
    shot = m.get("type") != "photo"
    dev = PLATFORM.get(str(o.get("source", "")).split(".", 1)[0], ("", ""))[1 if en else 0]
    at = datetime.fromtimestamp(o["observed_at"], tz).strftime("%Y-%m-%d %H:%M") if o.get("observed_at") else ""
    parts = [dev + (("截图" if shot else "照片") if not en else (" screenshot" if shot else " photo")), at]
    for key, zh, e in (("album", "文件夹", "folder"), ("app", "截自", "from app"), ("name", "文件名", "file"), ("size", "原图", "original"), ("place", "拍摄地点", "taken at")):
        if m.get(key):
            parts.append(f"{e if en else zh} {m[key]}")
    line = " · ".join(p for p in parts if p)
    origin = file_origin.describe({**o, "kind": o.get("kind") or KIND}, tz, en=en)  # 文件创建时间、距今、来源、文件名、尺寸、旧材料提醒
    return f"{line}\n{origin}\n{file_origin.guide(en)}" if origin else line


RECOGNIZE = obj({"text": S, "caption": S, "sensitive": {"type": "string", "enum": list(SENSITIVE)}}, ["text", "caption", "sensitive"])


async def recognize(app: "App", path: Path, ocr: str, urgent: bool) -> dict:
    """媒体识别（recognition）对一张图的那一次看图调用：图上的字、整图描述、敏感标记。不看来源，同一内容只调这一次。
    缩完还太大的图不看，只留设备取出的字。缩图在线程里做。
    排队按谁在等：urgent（聊天附件，用户正在等）按当面档进模型门；闲时的按闲时档、走后台闸（用户回合在跑就抛 Yielded，留到下一次）。"""
    from ..jobs.pipeline import Workflow
    from ..model import model_gate
    from .summarize import ROLE, WORKFLOW
    from .uploads import scaled_file

    scope = privacy_scope.load(app)
    at = None  # 识别入口拿不到观察发生时间；按 fence_hit 口径，时间不明按解禁前保守处理
    raw_ocr = str(ocr or "")
    safe_ocr = scope.scrub(raw_ocr, at=at).strip()
    # OCR 命中 / 路径命中表示这张图的像素本身就带着受限内容：缩图不能洗掉像素里的字，
    # 因此整张图撤下，只把清洗后的 OCR 文本当普通文字材料（不把原图字节送进视觉请求）。
    restricted = bool(raw_ocr.strip() and safe_ocr != raw_ocr.strip()) or scope.path_blocked(str(path)) or scope.scrub(str(path), at=at) != str(path)
    pics: list[dict] = []
    if not restricted:
        got = await jobs_bg.current().thread(scaled_file, path, kind="media_prep", name="media.scale_image")
        if got is None:
            return {"text": safe_ocr, "caption": "", "error": "too_large"}
        pics.append({"type": "image_url", "image_url": {"url": f"data:{got[0]};base64,{got[1]}"}})
    elif not safe_ocr:
        # 受限 OCR 全部被清洗掉时也必须保留受限事实（不能返回无标记空结果让原图重新可发）。
        return {"text": "", "caption": "", "sensitive": "privacy", "_privacy_redacted": True}
    task = prompts.render("steps/media_image", ocr=scope.scrub(clean_material(safe_ocr, i18n.effective(app)), at=at) or "（没有）")
    wf = Workflow(app, WORKFLOW, trigger="recognize", tier=model_gate.USER if urgent else model_gate.IDLE, background=not urgent)
    try:
        data = await wf.model("media_image", role=ROLE, llm_kind="ingest.image", schema=RECOGNIZE, task=task, images=pics or None, no_share=True,
                              allow_cloud_images=lambda: cloud_choice(app) == "allow")  # 排队期间关了「交给云端」也拦住，原图不发出去
    except BaseException as e:
        wf.end("error", str(e)[:300], status="failed")
        raise
    wf.end("ok", "识别一张图")
    raw_text = str(data.get("text") or "").strip()
    text = scope.scrub(raw_text, at=at).strip()
    raw_caption_full = _PHONE.sub("", re.sub(r"\s+", " ", str(data.get("caption") or ""))).strip()
    # 权限判定必须先看完整描述再截断到展示长度 300；末尾的遗忘词命中不能因截断丢失。
    caption_full = scope.scrub(raw_caption_full, at=at).strip()
    caption = caption_full[:300]
    scrubbed = (text != raw_text) or (caption_full != raw_caption_full)
    flag = str(data.get("sensitive") or "none")
    if flag in ("none", ""):
        # 本地敏感分类（证件等）优先于可保留清洁文字的隐私清洗；用完整清洁文字判定，避免被截断/清洗旁路。
        flag = sensitive(f"{text}\n{caption_full}") or "none"
    if flag in ("none", "") and (restricted or scrubbed):
        # 像素受限或识别输出被遗忘清洗命中：保留已清洗文字，但标记这张图受限，原图字节与旧像素永不回传。
        flag = "privacy"
    if flag == "privacy":
        return {"text": text, "caption": "" if _VAGUE.search(caption) else caption, "sensitive": flag, "_privacy_redacted": True}
    if flag != "none":
        return {"text": "", "caption": "", "sensitive": flag}
    return {"text": text, "caption": "" if _VAGUE.search(caption) else caption}


def worth_recognizing(app: "App", item: dict) -> bool:
    """设备传上来的这张图要不要交给识别：截的是 Familiar 自己的界面、手机任务进行中这台手机上的画面不读（read 会把它们标成跳过）。"""
    from ..phone import phone_tasks

    if str(rollup.meta(item.get("text") or "").get("app") or "").startswith(SELF_APP):
        return False
    return not phone_tasks.made_during_run(app, item.get("observed_at"), item.get("device_id"))


async def read(s: "Summarizer", wf: "Workflow", g: dict, tz, scope: privacy_scope.PrivacyScope | None = None) -> list[dict]:
    """一张图 → ItemSpec 列表（多数时候 0–3 条）：读的是媒体识别（recognition）对这张图的结果（图上的字 + 整图描述），这里不再看图。
    还在识别抛 Deferred；不出条目的情况：入库时已判敏感、识别判敏感、没有字也没有描述、没有和用户有关的内容。"""
    from ..mem.memory import looks_secret
    from . import recognition
    from .summarize import ROLE, Deferred, _day

    app, raw_o = s.app, g["obs"][0]
    scope = scope or privacy_scope.load(app)
    if scope.observation_blocked(raw_o):
        return []
    o = scope.sanitize_observation(raw_o)
    if o is None:
        return []
    if skipped(o):
        return []
    await gate(app, ROLE)
    at = raw_o.get("observed_at") or raw_o.get("created_at") or o.get("observed_at")
    lang = app.memory.lang()
    # 设备没取出字（ocr=none）：正文按空算。Mac 端的观察正文不能空，这时写的是占位行「image raw:…」，不是图上的字
    raw_text = ocr_text(str(raw_o.get("text") or ""))
    text = ocr_text(o["text"])
    why = sensitive(raw_text)  # 入库时没过 intake 的（老数据、别的入口）这里再拦一次
    if why:
        drop(app.ingest, o["source"], o.get("raw_ref"))
        _mark(app, o, [{"type": SKIPPED, "value": why}], wipe=True)
        return []
    m = rollup.meta(o["text"])
    if str(m.get("app") or "").startswith(SELF_APP):  # 截的是 Familiar 自己的界面：内容本来就在会话里，再读一遍只会重复
        _mark(app, o, [{"type": SKIPPED, "value": "self"}])
        return []
    from ..phone import phone_tasks

    if phone_tasks.made_during_run(app, o.get("observed_at"), o.get("device_id")):  # 手机任务进行中这台手机上的画面：Familiar 自己在办的事，不当他的材料、不记进记忆
        _mark(app, o, [{"type": SKIPPED, "value": "phone_task"}])
        return []
    seen = recognition.result_for(app, recognition.DEVICE, o["raw_ref"]) if o.get("raw_ref") else None
    blind = False
    if seen and seen["status"] == recognition.QUEUED:
        can_see_now, _ = await can_see(app, ROLE)
        if can_see_now:
            raise Deferred("图片还在识别")
        blind, seen = True, None  # 摘要模型看不了图：识别会一直排着，不等它，只读设备取出的字
    if seen and seen["sensitive"]:
        drop(app.ingest, o["source"], o.get("raw_ref"))
        _mark(app, o, [{"type": SKIPPED, "value": seen["sensitive"]}], wipe=True)
        return []
    if seen and seen["status"] == recognition.DONE and (seen["text"] or seen["caption"]):
        seen_text = scope.scrub(clean_material(str(seen["text"] or ""), lang), at=at).strip()
        seen_caption = scope.scrub(clean_material(str(seen["caption"] or ""), lang), at=at).strip()
        material = "\n".join(x for x in (seen_text, f"整图描述：{seen_caption}" if seen_caption else "") if x)
    else:
        material = scope.scrub(clean_material(text, lang), at=at).strip()
    if len(material) < int(pol("min_text_chars", 12)):
        unreadable = blind or (seen is not None and seen["status"] != recognition.DONE)
        _mark(app, o, [{"type": SKIPPED, "value": "no_vision" if unreadable else "no_text"}])
        return []

    # 只有在这台设备上截的屏才算他本人的第一手材料。存下来的图、内容平台上截的图，里面的聊天和故事多半是别人的：
    # 不交代的话，模型会把帖子里贴的别人的聊天记成用户的家事，把下载的段子图里别人说的话记成用户说的。
    # 这两类提示词里单独交代，产出也压到最多一行（下面 limit）。
    own = str(o.get("source") or "").endswith(".screenshots")
    feed = bool(re.search(str(pol("feed_apps", FEED_APPS)), str(m.get("app") or ""), re.I))
    if not own:
        origin = ("这是存在设备里的图片，不是在这台设备上截的屏：就算图里是聊天、订单、文档，也不一定是用户本人的。"
                  "最多写一行\"用户存了一张 … 的图片\"（看得出是他自己用相机拍的写\"用户拍了 …\"），不要写成他做了什么、说了什么。")
    elif feed:
        origin = (f"这张图截自内容平台（{m.get('app')}）：帖子、回答、评论和里面贴的图都是别人发的内容，里面的\"我\"\"你\"\"妈妈\"不是这位用户和他的家人。"
                  "最多写一行\"用户看了 / 存了关于 … 的内容\"，不要把里面的事写成用户的事。")
    else:
        origin = ""

    rule_at = now()
    try:
        raw_rules = writer_rules(app)
    except privacy_scope.PrivacyScopeUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error) as e:
        raise privacy_scope.PrivacyScopeUnavailable("forgotten_unreadable") from e
    rules = {k: scope.scrub(v, at=rule_at) for k, v in raw_rules.items()}
    clean_facts = scope.scrub(facts(o, tz, lang == "en"), at=at).strip()
    clean_origin = scope.scrub(origin, at=at).strip()
    task = prompts.render("steps/ingest_image", **rules, today=_day(now(), tz), facts=clean_facts, origin_note=clean_origin,
                          ocr=(scope.scrub(clean_material(material, lang), at=at) or "（没有取出文字）"), max_rows=int(pol("max_rows", 4)))
    async with s.image_semaphore():
        await s.yield_to_user()
        s.check_share()
        s.image_active += 1
        s.peak = max(s.peak, s.image_active)
        try:
            data = await wf.model(STEP, role=ROLE, llm_kind="ingest.summarize", schema=SCHEMA, task=task, no_share=True)
        except Exception as e:
            if getattr(e, "kind", None) == "quota":
                raise Deferred("模型额度用完") from e
            if not isinstance(e, StepError):
                raise
            log.warning("image %s unreadable: %s", o["id"], str(e)[:200])
            data = None
        finally:
            s.image_active -= 1
    if data is None:  # 别让一张读不了的图把整批、整个源卡住
        _mark(app, o, [{"type": SKIPPED, "value": "unreadable"}])
        return []
    flag = str(data.get("sensitive") or "none")
    if flag != "none":
        drop(app.ingest, o["source"], o.get("raw_ref"))
        _mark(app, o, [{"type": SKIPPED, "value": flag}], wipe=True)
        return []
    ents = [{"type": TYPE, "value": str(data.get("type") or "other")}]
    people = [scope.scrub(_PHONE.sub("", str(p)), at=at).strip()[:40] for p in (data.get("people") or [])[:8]]
    ents += [{"type": "person", "value": p} for p in people if p]
    if str(data.get("when") or "").strip():
        when = scope.scrub(str(data["when"]), at=at).strip()[:40]
        if when:
            ents.append({"type": "when", "value": when})
    _mark(app, o, ents)
    out: list[dict] = []
    seen_rows: set[str] = set()
    limit = 1 if not own or feed or ents[0]["value"] in ("web", "social") else int(pol("max_rows", 4))
    for row in (data.get("rows") or [])[:limit]:
        t = scope.scrub(_PHONE.sub("", str(row.get("text") or "")), at=at).strip()
        if not t or t in seen_rows or row.get("about_user") is False or looks_secret(t) or sensitive(t) or _VAGUE.search(t):
            continue
        seen_rows.add(t)
        out.append({"text": t[:400], "refs": [o["id"]], "observed_at": o.get("observed_at"), "kind": KIND})
    return out


def view(app: "App", obs_ids: list[str]) -> list[dict]:
    """记忆页一条条目的图片出处：[{id, at, type, shot, available}]（available = 原图还在，点得开）。"""
    if not obs_ids:
        return []
    rows = app.db.all(f"SELECT o.id, o.source, o.observed_at, b.text, o.entities, o.raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.kind=? AND o.id IN ({','.join('?' * len(obs_ids))})"
                      " ORDER BY o.observed_at DESC", (KIND, *obs_ids))
    out = []
    for r in rows:
        try:
            ents = json.loads(r["entities"] or "[]")
        except ValueError:
            ents = []
        p = original_path(app.ingest, r["source"], r["raw_ref"])
        out.append({"id": r["id"], "at": int((r["observed_at"] or 0) * 1000),
                    "type": next((e.get("value") for e in ents if isinstance(e, dict) and e.get("type") == TYPE), None),
                    "shot": rollup.meta(r["text"]).get("type") != "photo", "available": bool(p and p.is_file())})
    return out
