# 采集端实际写进来的观察（browser.visit / file.meta / call / notification / screen / location …）在交给模型前先由代码归并（C0 设计 §3「按周按主题聚合」）。
# 线上积压 2 万条里 1.4 万是浏览记录、5 千是文件元数据：一条一次调用要 2 万次，且单条看不出什么。这里按来源特点合成「单元」，一组几十个单元一次调用：
#   浏览 → 按（周, 域名）合并：次数 + 标题；文件 → 按目录：个数、类型、最近的文件名；通话 → 按号码（通讯录里有名字就用名字）；
#   通知 / 短信 → 按应用 / 发件人：条数 + 最近几条正文；读屏 → 按应用：出现的文字；通讯录、日历、闹钟、相册、书签 → 一组；
#   位置 → 不过模型，代码聚类出所在城市与常在的地点（places）；电量、文件删除、没正文的系统通知 → 不记（只标已读）。
# 用法：groups = rollup.plan(obs, tz, names={号码: 名字})；每组 {mode: digest|skip, kind, obs, units:[{text, obs, at}]}；
#       rollup.handles(kind) 判断这类观察归不归这里；rollup.priority(source) 给来源排先后（先高信息量）；rollup.locate(rows, tz) 出位置摘要。
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Callable

from ..model.segments import split_by_budget
from ..model.tokens import estimate_text_budget

SKIP = "skip"
FAMILY = {  # 实际入库的 kind → 归并办法
    "browser.visit": "browsing", "browser.bookmark": "bookmark", "file.meta": "files", "file.dir_meta": "files", "file.removed": SKIP,
    "notification": "notification", "sms": "sms", "screen": "screen", "screen.app": "screen", "photo": "photo", "battery": SKIP,
    "location": "location", "calendar.event": "calendar", "alarm": "alarm", "call": "calls", "contact": "contacts",
}
# 来源先后：消息 / 通知 / 日历 / 位置 / 通话这些直接说到他本人的在前，其他 AI 工具会话、截图内容、文件其次，读屏、浏览在后（量大、单条信息少），照片内容最后
ORDER = (r"\.(sms|imessage|mail)$", r"notification", r"calendar|reminder|alarm", r"location|geofence", r"call_log|contacts", r"^import\.", r"^agent[.:]",
         r"\.screenshots$", r"\.fs$|file", r"photo", r"screen", r"bookmark", r"history|browser", r"\.pictures$")
UNITS_PER_GROUP = 60
ITEM_OVERHEAD_TOKENS = 32  # 每条材料进提示词时带的编号、日期、来源、类别那一行的估计
LOCAL_HOST = re.compile(r"^(localhost|127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|\[?::1)|\.local$|^[\d.]+$")
HOLIDAY = re.compile(r"节假日|节气|holidays?", re.I)
# 不进画像的：成人内容（网站、标题）；系统自己和调试工具发的通知 / 界面（adb 发的测试通知应用名是 Shell）；营销短信（带退订说明的）
PRIVATE = re.compile(r"porn|hanime|hentai|xvideos|xnxx|xhamster|missav|jable|stripchat|spankbang|eporner|supjav|njav|thisav|avgle|18comic|禁漫|rule34|jav(bus|db|lib|hd)?\b|91p|onlyfans|chaturbate|裏番|里番|色情|成人(视频|影片|电影|网站|漫画)|無碼|无码|做爱|口交|媚药|媚藥|AV\s?女优|番号"
                     r"|\b(nude|nudes|naked|nsfw|xxx|porno?|erotic\w*|r-?18|ntr|milf|hentai)\b|\bsex(y|ual)?\b|裸照|裸体|裸聊|黄片|黄网|约炮|情色|福利姬", re.I)
# 搜索引擎的结果页：标题里只有搜索词。成人站同一段浏览（前后 PRIVATE_NEAR_S 秒内）里的搜索词一律不进画像——
# 演员名、作品名这类词认不出来，但它们几乎总和成人站挨着出现；同一段里打开的普通网页照常保留
SEARCH = re.compile(r"(^|\.)(google\.[a-z.]+|bing\.com|baidu\.com|duckduckgo\.com|sogou\.com|so\.com|yandex\.[a-z]+|search\.yahoo\.com)$|^m\.baidu\.com$", re.I)
SEARCH_TITLE = re.compile(r" - Google (Search|搜索)$|_百度搜索$| - 搜索$| - Bing$| at DuckDuckGo$", re.I)
PRIVATE_NEAR_S = 900
SYSTEM_APP = re.compile(r"^(Shell|Android 系统|Android System|系统界面|System UI|MTP 主机|安全服务|小米互联通信服务|权限管理服务|应用包管理组件|软件包安装程序|设置|Settings|系统更新|Familiar|短信)$")
# 不是用户生活里来的数据：命令行 / 调试工具发的通知（adb `cmd notification post` 的包名是 com.android.shell）、带模拟标记的测试数据。
# 按来源认（raw_ref 里的包名、标记），不按内容猜；显示名「Shell」那一层由 SYSTEM_APP 兜底
SYNTHETIC_REF = re.compile(r"\|com\.android\.shell\||\|pamsim", re.I)
SYNTHETIC_TEXT = re.compile(r"模拟注入|\[pamsim\]|\[simulated\]", re.I)


def synthetic(o: dict) -> bool:
    return bool(SYNTHETIC_REF.search(o.get("raw_ref") or "") or SYNTHETIC_TEXT.search(o.get("text") or ""))


PROMO_SMS = re.compile(r"拒收请回复|退订|回\s*[A-Za-z]{1,3}\s*退|回复\s*[A-Za-z]{1,3}\s*(退|拒)|unsubscribe", re.I)
_SIGN = re.compile(r"【([^】]{1,20})】")
_META = re.compile(r"\n?\[meta\] (.*)$", re.S)
_CODE = re.compile(r"(验证码|校验码|动态码|verification code|one[- ]time|OTP)[^\n]{0,40}", re.I)
_QUOTED = re.compile(r'"([^"\n]{2,80})"')
_UI_NOISE = re.compile(r"^\s*(\[?\d+\]?\s+)?(group|other|scroll|text|button|image|list|Button|Group|StaticText|TextArea|DisclosureTriangle|ScrollArea)\b\s*", re.I)


def handles(kind: str) -> bool:
    return kind in FAMILY


def priority(source: str) -> int:
    if (source or "").endswith(".pictures"):  # 照片内容排最后（先截图后照片；不能被上面 photo / screen 这些片段先匹配走）
        return len(ORDER)
    for i, pat in enumerate(ORDER):
        if re.search(pat, source or ""):
            return i
    return len(ORDER) // 2


def meta(text: str) -> dict:
    """观察正文末尾的 `[meta] k=v; k=v` → dict（值里有分号的字段不保证完整，只取用得上的短字段）。"""
    m = _META.search(text or "")
    out = {}
    if m:
        for part in m.group(1).split("; "):
            k, _, v = part.partition("=")
            if k and _ and k not in out:
                out[k.strip()] = v.strip()
    return out


def body(text: str) -> str:
    return _META.sub("", text or "").strip()


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _day(t: float, tz) -> str:
    return datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d")


def _span(rows: list[dict], tz) -> str:
    a, b = _day(min(r["observed_at"] for r in rows), tz), _day(max(r["observed_at"] for r in rows), tz)
    return a if a == b else f"{a} 至 {b}"


def _week(t: float, tz) -> str:
    y, w, _ = datetime.fromtimestamp(t, tz).isocalendar()
    return f"{y}-W{w:02d}"


def _unit(text: str, rows: list[dict]) -> dict:
    return {"text": text, "obs": rows, "at": max(r["observed_at"] for r in rows)}


def digits(s: str) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[-11:] if len(d) > 11 else d


def _ent(o: dict, typ: str) -> str:
    return next((str(e.get("value") or "") for e in o.get("entities") or [] if e.get("type") == typ), "")


# ---------- 各类归并：rows（同一来源同一类）→ 单元列表 ----------
def is_private_visit(o: dict) -> bool:
    m = meta(o["text"])
    dom = (m.get("domain") or _ent(o, "url")).lower()
    return bool(PRIVATE.search(dom) or PRIVATE.search(body(o["text"]).split("\n", 1)[0]))


def near(t: float, times: list[float], window: float = PRIVATE_NEAR_S) -> bool:
    import bisect

    i = bisect.bisect_left(times, t - window)
    return i < len(times) and times[i] <= t + window


def browsing(rows: list[dict], tz, private_at: list[float] | None = None) -> list[dict]:
    """按（周, 域名）：访问次数 + 去重标题。本机地址、登录跳转、成人站、成人站同一段浏览里的搜索词不算。
    private_at：成人站访问的时间（升序，调用方从全部浏览记录里查好，跨批次也认得出）；没给就只看这一批。"""
    times = sorted(private_at if private_at is not None else (o["observed_at"] for o in rows if is_private_visit(o)))
    by: dict[tuple, dict] = {}
    for o in rows:
        m = meta(o["text"])
        dom = (m.get("domain") or _ent(o, "url")).lower().removeprefix("www.")
        if not dom or LOCAL_HOST.search(dom) or PRIVATE.search(dom):
            continue
        title = _clip(body(o["text"]).split("\n", 1)[0], 70)
        if PRIVATE.search(title):
            continue
        if times and (SEARCH.search(dom) or SEARCH_TITLE.search(title)) and near(o["observed_at"], times):
            continue
        b = by.setdefault((_week(o["observed_at"], tz), dom), {"n": 0, "titles": Counter(), "rows": []})
        n = int(m.get("visits") or 1) if str(m.get("visits") or "1").isdigit() else 1
        b["n"] += n
        b["rows"].append(o)
        if title and not title.startswith("http"):
            b["titles"][title] += n
    out = []
    for (week, dom), b in by.items():
        titles = "；".join(t for t, _ in b["titles"].most_common(6))
        out.append(_unit(f"{_span(b['rows'], tz)}（{week}）{dom} 访问 {b['n']} 次" + (f"：{titles}" if titles else ""), b["rows"]) | {"week": week, "n": b["n"]})
    weeks = defaultdict(list)
    for u in out:
        weeks[u["week"]].append(u)
    keep = []
    for week in sorted(weeks, reverse=True):  # 每周只留访问最多的那些网站，零散的一两次不给模型看
        keep += sorted(weeks[week], key=lambda u: -u["n"])[:UNITS_PER_GROUP]
    return keep


def bookmark(rows: list[dict], tz) -> list[dict]:
    by = defaultdict(list)
    for o in rows:
        if not PRIVATE.search(o["text"]):
            by[meta(o["text"]).get("folder") or "未分类"].append(o)
    return [_unit(f"书签夹「{_clip(folder, 30)}」{len(rs)} 个：" + "；".join(_clip(body(o["text"]).split("\n", 1)[0], 50) for o in rs[:25]), rs) for folder, rs in by.items()]


def files(rows: list[dict], tz) -> list[dict]:
    """按目录（~ 下两级）：文件个数、类型分布、最近改动的文件名。"""
    by = defaultdict(list)
    for o in rows:
        path = body(o["text"]).split("\n", 1)[0].strip()
        parts = [p for p in path.split("/") if p]
        is_dir = o["kind"] == "file.dir_meta"
        top = "/".join(parts[: 3 if len(parts) > (2 if is_dir else 3) else max(1, len(parts) - (0 if is_dir else 1))])
        by[top or path].append((o, parts[-1] if parts else path, is_dir))
    out = []
    bare: dict[str, list] = defaultdict(list)  # 只见到目录本身、没见到里面文件的：按上一级合成一条（几十个同名前缀的仓库目录不各占一条）
    for top, items in list(by.items()):
        if all(d for _, _, d in items):
            bare[top.rsplit("/", 1)[0] if "/" in top else top].append((top.rsplit("/", 1)[-1], items))
            del by[top]
    for parent, subs in bare.items():
        rs = [o for _, items in subs for o, _, _ in items]
        repos = sum(1 for _, items in subs if any(meta(o["text"]).get("zone") == "repo" for o, _, _ in items))
        subs.sort(key=lambda x: -max(o["observed_at"] for o, _, _ in x[1]))
        out.append(_unit(f"{parent} 下有 {len(subs)} 个目录" + (f"（其中 {repos} 个是代码仓库）" if repos else "") + f"，最近改动 {_day(max(o['observed_at'] for o in rs), tz)}："
                         + "、".join(_clip(n, 40) for n, _ in subs[:30]), rs))
    for top, items in by.items():
        rs = [o for o, _, _ in items]
        fs = sorted((x for x in items if not x[2]), key=lambda x: -x[0]["observed_at"])
        exts = Counter(meta(o["text"]).get("ext") or "其它" for o, _, d in items if not d)
        repo = any(meta(o["text"]).get("zone") == "repo" for o, _, d in items if d)
        bits = [f"{top}" + ("（代码仓库）" if repo else "")]
        if fs:
            bits.append(f"{len(fs)} 个文件（" + "、".join(f"{e} {n}" for e, n in exts.most_common(5)) + f"），最近改动 {_day(fs[0][0]['observed_at'], tz)}")
            bits.append("最近的：" + "、".join(_clip(name, 60) for _, name, _ in fs[:8]))
        else:
            bits.append(f"目录，最近改动 {_day(max(o['observed_at'] for o in rs), tz)}")
        out.append(_unit("；".join(bits), rs))
    return sorted(out, key=lambda u: -u["at"])


def calls(rows: list[dict], tz, names: dict | None = None) -> list[dict]:
    """按号码：次数、去电 / 来电、总时长、时间范围；通讯录里有名字的写名字，号码只留尾号。只打过一次且没存名字的不单列。"""
    names = names or {}
    by = defaultdict(list)
    for o in rows:
        by[digits(_ent(o, "phone") or o["text"])].append(o)
    out = []
    for num, rs in by.items():
        name = names.get(num)
        if not name and len(rs) < 2:
            continue
        secs = sum(int(m.group(1) or 0) * 60 + int(m.group(2) or 0) for o in rs if (m := re.search(r"时长 (?:(\d+) 分 )?(\d+) 秒", o["text"])))
        kinds = Counter(o["text"].split("：", 1)[0] for o in rs)
        who = f"通讯录里的「{name}」" if name else f"没存名字的号码（尾号 {num[-4:]}）"  # 有名字的不带号码：画像里不出现号码片段
        out.append(_unit(f"{_span(rs, tz)} 与{who}通话 {len(rs)} 次（" + "、".join(f"{k} {n}" for k, n in kinds.most_common()) + f"），共约 {secs // 60} 分钟", rs) | {"n": len(rs)})
    return sorted(out, key=lambda u: -u["n"])[:UNITS_PER_GROUP]


def contacts(rows: list[dict], tz) -> list[dict]:
    out = []
    for o in rows:
        m = meta(o["text"])
        name = m.get("name") or _ent(o, "person") or body(o["text"]).split("\n", 1)[0].removeprefix("联系人：").split("；", 1)[0]
        org = m.get("organization") or ""
        if name:
            out.append(_unit(f"通讯录联系人：{_clip(name, 30)}" + (f"（{_clip(org, 30)}）" if org and org != name else ""), [o]))
    return out


def notification(rows: list[dict], tz) -> list[dict]:
    """按应用：条数 + 最近几条不重复的正文。只有应用名、没有正文的（系统界面、正在运行）不算。"""
    by = defaultdict(list)
    for o in rows:
        t = o["text"].removeprefix("通知 ").strip()
        app, sep, rest = t.partition(" · ")
        app = app.strip() or _ent(o, "app")
        if not sep or not rest.strip() or re.search(r"正在运行|running|已隐藏敏感通知内容", rest) or SYSTEM_APP.search(app) or PRIVATE.search(rest):
            continue
        by[app].append((o, _CODE.sub("[验证码]", rest.strip())))
    out = []
    for app, items in by.items():
        seen, texts = set(), []
        for _, t in sorted(items, key=lambda x: -x[0]["observed_at"]):
            k = re.sub(r"\d+", "", t)[:40]
            if k not in seen and len(texts) < 10:
                seen.add(k)
                texts.append(_clip(t, 120))
        rs = [o for o, _ in items]
        out.append(_unit(f"{_span(rs, tz)} 「{app}」通知 {len(rs)} 条：" + " ｜ ".join(texts), rs) | {"n": len(rs)})
    return sorted(out, key=lambda u: -u["n"])


def sms(rows: list[dict], tz, names: dict | None = None) -> list[dict]:
    """按发件方（【签名】，没有签名的按通讯录名字或号码尾号）：条数 + 最近几条正文。营销短信（带退订说明）、只有验证码的不算。"""
    names = names or {}
    by = defaultdict(list)
    for o in rows:
        text = o["text"].split("：", 1)[-1].strip()
        if PROMO_SMS.search(text) or PRIVATE.search(text) or (_CODE.search(text) and len(text) < 90):
            continue
        num = digits(_ent(o, "phone"))
        signs = _SIGN.findall(text)
        sign = signs[-1] if signs and text.endswith("】") else (signs[0] if signs else "")  # 签名在开头或结尾
        who = f"「{sign}」" if sign else (names.get(num) or (f"号码尾号 {num[-4:]}" if num else "没显示号码的发件方"))
        by[who].append((o, _clip(_CODE.sub("[验证码]", text), 220)))
    out = []
    for who, items in by.items():
        seen, texts = set(), []
        for _, t in sorted(items, key=lambda x: -x[0]["observed_at"]):
            k = re.sub(r"\d+", "", t)[:30]
            if k not in seen and len(texts) < 6:
                seen.add(k)
                texts.append(t)
        rs = [o for o, _ in items]
        out.append(_unit(f"{_span(rs, tz)} {who}发来的短信 {len(rs)} 条：" + " ｜ ".join(texts), rs))
    return sorted(out, key=lambda u: -u["at"])


def screen(rows: list[dict], tz) -> list[dict]:
    """按应用：看过几次 + 屏幕上出现过的文字（去掉控件树的编号和类型）。桌面、锁屏这类不算。"""
    by = defaultdict(list)
    for o in rows:
        app = _ent(o, "app") or _ent(o, "mention") or o["text"].split("\n", 1)[0][:30]
        if re.search(r"桌面|launcher|锁屏|loginwindow", app, re.I) or SYSTEM_APP.search(app.strip()):
            continue
        by[app].append(o)
    out = []
    for app, rs in by.items():
        words: list[str] = []
        for o in sorted(rs, key=lambda r: -r["observed_at"]):
            lines = o["text"].split("\n")[1:]
            found = _QUOTED.findall(o["text"]) or [_UI_NOISE.sub("", ln).strip() for ln in lines]
            for w in found:
                w = _clip(w, 60)
                if len(w) >= 3 and w not in words and not w.startswith("---") and not PRIVATE.search(w):
                    words.append(w)
            if len(words) >= 40:
                break
        if words:
            out.append(_unit(f"{_span(rs, tz)} 屏幕上的「{_clip(app, 30)}」{len(rs)} 次，出现过的文字：" + " ｜ ".join(words[:40]), rs))
    return out


def photo(rows: list[dict], tz) -> list[dict]:
    by = Counter()
    for o in rows:
        m = re.search(r"相册 ([^，,]+)", o["text"])
        by[m.group(1) if m else "相机 / 其它"] += 1
    return [_unit(f"{_span(rows, tz)} 手机相册新增 {len(rows)} 张：" + "、".join(f"{k} {n} 张" for k, n in by.most_common(6)), rows)]


def calendar(rows: list[dict], tz) -> list[dict]:
    out = []
    for o in rows:
        m = meta(o["text"])
        if HOLIDAY.search(m.get("calendar") or ""):
            continue
        title = m.get("title") or body(o["text"]).split("\n", 1)[0]
        out.append(_unit(f"{_day(o['observed_at'], tz)} 日历事件：{_clip(title, 80)}" + (f"（{m['calendar']}）" if m.get("calendar") else ""), [o]))
    return out


def alarm(rows: list[dict], tz) -> list[dict]:
    times = Counter(m.group(1) for o in rows if (m := re.search(r"T(\d\d:\d\d)", o["text"])))
    return [_unit(f"{_span(rows, tz)} 手机下一个闹钟的时间：" + "、".join(f"{t}（{n} 次）" for t, n in times.most_common(5)), rows)] if times else []


ROLLUPS = {"browsing": browsing, "bookmark": bookmark, "files": files, "calls": calls, "contacts": contacts, "notification": notification, "sms": sms,
           "screen": screen, "photo": photo, "calendar": calendar, "alarm": alarm}


def pack_by_budget(items: list[dict], budget_tokens: int | None, must_break: Callable[[list[dict], dict], bool] | None = None) -> list[list[dict]]:
    """按顺序把条目（带 text 的 dict）装箱：每箱估算 token 之和不超过 budget_tokens（None / ≤0 = 不按 token 切），must_break(当前箱, 下一条) 为真时也另起一箱。
    单条本身超预算：交 segments.split_by_budget 切开（切不开才截断并记日志），每片单独一箱，片上标 part（1 起），出处 / obs 与原条目相同。"""
    limited = budget_tokens is not None and budget_tokens > 0
    boxes: list[list[dict]] = []
    current: list[dict] = []
    current_tokens = 0
    for item in items:
        item_tokens = estimate_text_budget(item["text"]) + ITEM_OVERHEAD_TOKENS
        if limited and item_tokens > budget_tokens:
            if current:
                boxes.append(current)
                current, current_tokens = [], 0
            piece_budget = max(1, budget_tokens - ITEM_OVERHEAD_TOKENS)
            pieces = [piece for segment in split_by_budget([item["text"]], piece_budget) for piece in segment]
            boxes.extend([{**item, "text": piece, "part": index}] for index, piece in enumerate(pieces, 1))
            continue
        if current and ((limited and current_tokens + item_tokens > budget_tokens) or (must_break is not None and must_break(current, item))):
            boxes.append(current)
            current, current_tokens = [], 0
        current.append(item)
        current_tokens += item_tokens
    if current:
        boxes.append(current)
    return boxes


def plan(obs: list[dict], tz=None, names: dict | None = None, private_at: list[float] | None = None, budget_tokens: int | None = None) -> list[dict]:
    """这里管的观察 → 组。每个来源每类一串单元，按 UNITS_PER_GROUP 与 token 预算 budget_tokens（摘要模型 input_max 扣掉提示词固定部分，调用方给）切成组（浏览按周切）；
    归并后没剩下单元的、SKIP 的进一个 skip 组（只标已读）。"""
    by: dict[tuple, list[dict]] = defaultdict(list)
    skipped: list[dict] = []
    for o in obs:
        fam = FAMILY.get(o["kind"])
        if fam is None:
            continue
        (skipped if fam in (SKIP, "location") or synthetic(o) else by[(o["source"], fam)]).append(o)  # 位置由 Summarizer 用 locate() 单独出，不在这里
    out: list[dict] = []
    for (_, fam), rows in by.items():
        units = (ROLLUPS[fam](rows, tz, names) if fam in ("calls", "sms") else browsing(rows, tz, private_at) if fam == "browsing" else ROLLUPS[fam](rows, tz))
        used = {id(o) for u in units for o in u["obs"]}
        skipped += [o for o in rows if id(o) not in used]
        def must_break(cur: list[dict], u: dict) -> bool:
            return len(cur) >= UNITS_PER_GROUP or u.get("week") != cur[-1].get("week")

        for cur in pack_by_budget(units, budget_tokens, must_break):
            out.append({"mode": "digest", "kind": fam, "units": cur, "obs": [o for x in cur for o in x["obs"]]})
    if skipped:
        out.append({"mode": SKIP, "kind": SKIP, "units": [], "obs": skipped})
    return out


# ---------- 位置：聚类出所在城市与常在的地点（不过模型）----------
CITIES = (  # (中文名, 英文名, 纬度, 经度)：直辖市、省会、常见大城市；离最近的一个 60 公里内才算在那个城市
    ("北京", "Beijing", 39.90, 116.40), ("上海", "Shanghai", 31.23, 121.47), ("广州", "Guangzhou", 23.13, 113.26), ("深圳", "Shenzhen", 22.54, 114.06),
    ("天津", "Tianjin", 39.13, 117.20), ("重庆", "Chongqing", 29.56, 106.55), ("成都", "Chengdu", 30.67, 104.07), ("杭州", "Hangzhou", 30.27, 120.15),
    ("南京", "Nanjing", 32.06, 118.80), ("武汉", "Wuhan", 30.59, 114.31), ("西安", "Xi'an", 34.34, 108.94), ("苏州", "Suzhou", 31.30, 120.58),
    ("长沙", "Changsha", 28.23, 112.94), ("郑州", "Zhengzhou", 34.75, 113.62), ("青岛", "Qingdao", 36.07, 120.38), ("济南", "Jinan", 36.65, 117.12),
    ("沈阳", "Shenyang", 41.80, 123.43), ("大连", "Dalian", 38.91, 121.61), ("哈尔滨", "Harbin", 45.80, 126.53), ("长春", "Changchun", 43.82, 125.32),
    ("厦门", "Xiamen", 24.48, 118.09), ("福州", "Fuzhou", 26.07, 119.30), ("合肥", "Hefei", 31.82, 117.23), ("南昌", "Nanchang", 28.68, 115.86),
    ("昆明", "Kunming", 25.04, 102.71), ("贵阳", "Guiyang", 26.65, 106.63), ("南宁", "Nanning", 22.82, 108.32), ("海口", "Haikou", 20.04, 110.20),
    ("三亚", "Sanya", 18.25, 109.51), ("石家庄", "Shijiazhuang", 38.04, 114.51), ("太原", "Taiyuan", 37.87, 112.55), ("呼和浩特", "Hohhot", 40.84, 111.75),
    ("兰州", "Lanzhou", 36.06, 103.83), ("西宁", "Xining", 36.62, 101.78), ("银川", "Yinchuan", 38.49, 106.23), ("乌鲁木齐", "Urumqi", 43.83, 87.62),
    ("拉萨", "Lhasa", 29.65, 91.14), ("宁波", "Ningbo", 29.87, 121.55), ("无锡", "Wuxi", 31.49, 120.31), ("东莞", "Dongguan", 23.02, 113.75),
    ("佛山", "Foshan", 23.02, 113.12), ("珠海", "Zhuhai", 22.27, 113.58), ("温州", "Wenzhou", 28.00, 120.67), ("常州", "Changzhou", 31.81, 119.97),
    ("徐州", "Xuzhou", 34.26, 117.19), ("烟台", "Yantai", 37.46, 121.45), ("唐山", "Tangshan", 39.63, 118.18), ("洛阳", "Luoyang", 34.62, 112.45),
    ("香港", "Hong Kong", 22.32, 114.17), ("澳门", "Macau", 22.20, 113.55), ("台北", "Taipei", 25.03, 121.57), ("南通", "Nantong", 31.98, 120.89),
    ("泉州", "Quanzhou", 24.87, 118.68), ("嘉兴", "Jiaxing", 30.75, 120.76), ("绍兴", "Shaoxing", 30.00, 120.58), ("金华", "Jinhua", 29.08, 119.65),
    ("惠州", "Huizhou", 23.11, 114.42), ("中山", "Zhongshan", 22.52, 113.39), ("保定", "Baoding", 38.87, 115.46), ("廊坊", "Langfang", 39.52, 116.68),
    ("潍坊", "Weifang", 36.71, 119.16), ("临沂", "Linyi", 35.10, 118.36), ("扬州", "Yangzhou", 32.39, 119.41), ("镇江", "Zhenjiang", 32.19, 119.43),
    ("芜湖", "Wuhu", 31.35, 118.43), ("桂林", "Guilin", 25.27, 110.29), ("柳州", "Liuzhou", 24.33, 109.43), ("绵阳", "Mianyang", 31.47, 104.68),
    ("宜昌", "Yichang", 30.69, 111.29), ("襄阳", "Xiangyang", 32.01, 112.12), ("赣州", "Ganzhou", 25.83, 114.93), ("九江", "Jiujiang", 29.71, 116.00),
    ("大理", "Dali", 25.61, 100.27), ("丽江", "Lijiang", 26.86, 100.23), ("威海", "Weihai", 37.51, 122.12), ("秦皇岛", "Qinhuangdao", 39.94, 119.60),
    ("张家口", "Zhangjiakou", 40.77, 114.89), ("大同", "Datong", 40.08, 113.30), ("包头", "Baotou", 40.66, 109.84), ("鞍山", "Anshan", 41.11, 122.99),
    ("吉林", "Jilin", 43.84, 126.55), ("大庆", "Daqing", 46.59, 125.10), ("淄博", "Zibo", 36.81, 118.05), ("济宁", "Jining", 35.41, 116.59),
    ("泰安", "Tai'an", 36.20, 117.09), ("台州", "Taizhou", 28.66, 121.42), ("湖州", "Huzhou", 30.89, 120.09), ("盐城", "Yancheng", 33.35, 120.16),
    ("连云港", "Lianyungang", 34.60, 119.22), ("淮安", "Huai'an", 33.61, 119.02), ("漳州", "Zhangzhou", 24.51, 117.65), ("汕头", "Shantou", 23.35, 116.68),
    ("湛江", "Zhanjiang", 21.27, 110.36), ("江门", "Jiangmen", 22.58, 113.08), ("株洲", "Zhuzhou", 27.83, 113.13), ("岳阳", "Yueyang", 29.36, 113.13),
    ("衡阳", "Hengyang", 26.89, 112.57), ("开封", "Kaifeng", 34.80, 114.31), ("南阳", "Nanyang", 33.00, 112.53), ("咸阳", "Xianyang", 34.33, 108.71),
    ("遵义", "Zunyi", 27.73, 106.93), ("东京", "Tokyo", 35.68, 139.76), ("大阪", "Osaka", 34.69, 135.50), ("首尔", "Seoul", 37.57, 126.98),
    ("新加坡", "Singapore", 1.35, 103.82), ("曼谷", "Bangkok", 13.75, 100.50), ("吉隆坡", "Kuala Lumpur", 3.14, 101.69), ("迪拜", "Dubai", 25.20, 55.27),
    ("纽约", "New York", 40.71, -74.01), ("旧金山", "San Francisco", 37.77, -122.42), ("洛杉矶", "Los Angeles", 34.05, -118.24), ("西雅图", "Seattle", 47.61, -122.33),
    ("伦敦", "London", 51.51, -0.13), ("巴黎", "Paris", 48.86, 2.35), ("柏林", "Berlin", 52.52, 13.40), ("悉尼", "Sydney", -33.87, 151.21),
    ("多伦多", "Toronto", 43.65, -79.38), ("温哥华", "Vancouver", 49.28, -123.12),
)
CITY_KM = 60.0
_COORD = re.compile(r"(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)")


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def city_of(lat: float, lon: float, lang: str = "zh") -> str | None:
    """最近的已知城市（CITY_KM 公里内）；表里没有的地方返回 None（只报坐标，不猜）。"""
    best = min(CITIES, key=lambda c: km((lat, lon), (c[2], c[3])))
    return (best[1] if lang == "en" else best[0]) if km((lat, lon), (best[2], best[3])) <= CITY_KM else None


def coords(o: dict) -> tuple[float, float] | None:
    m = _COORD.search(_ent(o, "place") or o.get("text") or "")
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0.0, 0.0) else None


def locate(rows: list[dict], tz=None, lang: str = "zh") -> dict | None:
    """位置观察 → {text, key, n, city}：各城市占比、夜里（22–7 点）和白天最常在的那一片（约 1 公里见方，坐标两位小数）。
    key = 城市 + 夜里那一片，变了才值得再记一条。没有可用坐标返回 None。"""
    pts = [(c, o["observed_at"]) for o in rows if (c := coords(o))]
    if not pts:
        return None
    cities = Counter(city_of(*c, lang) or "" for c, _ in pts)
    night, daytime = Counter(), Counter()
    for (lat, lon), t in pts:
        h = datetime.fromtimestamp(t, tz).hour
        (night if h >= 22 or h < 7 else daytime)[(round(lat, 2), round(lon, 2))] += 1
    top, n = cities.most_common(1)[0]
    span = _span([{"observed_at": t} for _, t in pts], tz)
    n_spot, d_spot = (night.most_common(1)[0] if night else None), (daytime.most_common(1)[0] if daytime else None)
    apart = round(km(n_spot[0], d_spot[0])) if n_spot and d_spot else None  # 夜里和白天那两片隔多远；坐标不写进正文（画像里不出现经纬度）
    if lang == "en":
        bits = [f"Phone location, {span}, {len(pts)} fixes: " + (", ".join(f"{k or 'elsewhere'} {v}" for k, v in cities.most_common(3)))]
        if n_spot:
            bits.append(f"at night (22:00–07:00) mostly in one area ({n_spot[1]} fixes)")
        if d_spot:
            bits.append(f"in the daytime mostly in the same area ({d_spot[1]} fixes)" if apart == 0 or not n_spot else f"in the daytime mostly in an area about {apart} km from there ({d_spot[1]} fixes)")
        text = "; ".join(bits)
    else:
        bits = [f"手机定位（{span}，共 {len(pts)} 次）：" + "、".join(f"{k or '其它地方'} {v} 次" for k, v in cities.most_common(3))]
        if n_spot:
            bits.append(f"夜里（22 点到 7 点）多在同一片（{n_spot[1]} 次）")
        if d_spot:
            bits.append(f"白天也多在那一片（{d_spot[1]} 次）" if apart == 0 and n_spot else (f"白天多在离那里约 {apart} 公里的另一片（{d_spot[1]} 次）" if n_spot else f"白天多在同一片（{d_spot[1]} 次）"))
        text = "；".join(bits)
    return {"text": text, "key": f"{top}|{night.most_common(1)[0][0] if night else ''}", "n": len(pts), "city": top or None, "at": max(t for _, t in pts)}
