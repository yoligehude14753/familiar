# 第一分钟（docs/design/portrait.md §B）：和「互相起称呼」同一屏（naming.get / naming.set）。
# 不用问就知道的（时区、语言、设备、已装 App）客户端带上来直接记；再问最多三个一键选项的问题，每题的答案当场改变 Familiar 怎么做事：
#   focus → USER.md「最想要帮忙的事」（每轮进系统提示，补位研究先看这一行）；proactive → 主动消息的「什么算值得说」门槛（proactive.settings 的 speak_up，判断值不值得打扰的分数线，不是条数）；style → USER.md「回复风格」。
# 答案按用户亲口说的记（origin=user_said、置信度 1）；改答案时旧的那条被取代。跳过的 focus / style 交给每日两问当事实，问不问由模型定。
# 用法：questions(app, lang) / check(answers, device) / apply(app, answers, device) / followups(app)
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

from ..store.db import new_id, now
from ..mem import memory_source
from ..mem import memory_commit as mc
from ..mem.memory_files import files_changed
from ..store.workspace import strip_comments

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.intro")

KV = "intro.answers"  # {问题 id: {"option": 选项 id, "claim_id": 记下的那条}}
KV_DEVICES = "intro.devices"  # {"<平台>/<机型>": claim_id, "locale": {"value", "claim_id"}}
APPS_SOURCE = "android.apps"
MAX_APPS = 300
DEVICE_ORIGIN = "device:first_open"
# 问题：id、标题、选项（id、选项文字、写进画像的话；None = 这个选项不往画像里写）
QUESTIONS: list[dict] = [
    {"id": "focus", "title": ("最想让我帮你哪类事？", "What should I help you with most?"),
     "label": ("最想要帮忙的事", "Wants help with"), "note": ("最想要帮忙的事：{}", "Most wants help with: {}"),
     "options": [("work", ("工作和项目", "Work and projects")), ("study", ("学习和研究", "Study and research")),
                 ("life", ("生活琐事（购物、出行、账单）", "Everyday life (shopping, trips, bills)")), ("code", ("写代码", "Coding")),
                 ("chat", ("先随便聊聊", "Just chat for now"))],
     "silent": ("chat",)},
    {"id": "proactive", "title": ("什么事值得我主动告诉你？", "What's worth telling you without being asked?"),
     "note": ("什么事值得主动告诉他：{}", "What's worth telling them unprompted: {}"),
     "options": [("more", ("有意思的也说", "Interesting things too")), ("some", ("值得的才说", "When it's worth it")),
                 ("urgent", ("只说要紧的", "Only what matters"))],
     "speak_up": {"more": "interesting", "some": "worth", "urgent": "urgent", "": "worth"}},
    {"id": "style", "title": ("我回答你的时候", "When I answer you"),
     "label": ("回复风格", "Reply style"), "note": ("希望的回复风格：{}", "Preferred reply style: {}"),
     "options": [("brief", ("简短直接，先说结论", "Short and direct, conclusion first")), ("detail", ("讲清楚来龙去脉", "Explain the reasoning and background")),
                 ("casual", ("轻松一点，像朋友", "Relaxed, like a friend"))]},
]
BY_ID = {q["id"]: q for q in QUESTIONS}
# 进门一屏（T-320）的两组多选：「下面哪些说的是你」「想先把哪些事交给我」，加「都不像，我自己说一句」。
# 勾的每一项、自己说的那句各记成一条他自己说的记忆（remember_picks），是 Familiar 对他最初的了解：走现有记忆这条路
# （记忆页能看、能改、能删；整理时并进 USER.md / MEMORY.md），不往系统提示里另加一块。首屏的推荐所有人同一组（11-12 起），不看它。
# 新客户端不再显示上面三道单选（老客户端照旧能答）。
KV_PICKS = "intro.picks"  # {"traits": [id], "tasks": [id], "self": 自己说的一句}
KV_PICK_CLAIMS = "intro.picks.claims"  # 哪一项写过哪条记忆：{"traits": {id: claim_id}, "tasks": {id: claim_id}, "self": {"text", "claim_id"}}
# 记忆条目的那句 = 选项原文前面加一个很短的固定前缀，不经模型。前缀要短：记忆页删一条会连带删字面重合过半的条目
# （forget.claim_overlap），前缀长了同一组的会被一起删（tests/test_intro_know.py 钉着两两重合不过半）。
PICK_NOTE = {"traits": ("他说：{}", "Says: {}"), "tasks": ("他想交办：{}", "Wants: {}")}
PICK_RUN, SELF_RUN = "intro_picks", "intro_self"  # memory_claims.run_id：勾的 / 自己说的那句
TRAITS: list[tuple[str, tuple[str, str]]] = [
    ("writer", ("我每天要写很多东西", "I write a lot every day")), ("meetings", ("我的会一个接一个", "My meetings are back to back")),
    ("coder", ("我写代码", "I write code")), ("lead", ("我带着一个团队", "I lead a team")),
    ("freelance", ("我自己接活、自己安排时间", "I freelance and set my own hours")), ("seller", ("我要盯订单和客户", "I keep track of orders and customers")),
    ("creator", ("我做内容，要拍要剪要发", "I make content: shoot, edit, post")), ("traveler", ("我常出差", "I travel for work a lot")),
    ("student", ("我在上学或备考", "I'm studying or preparing for exams")), ("jobseeker", ("我在找工作或换工作", "I'm looking for or changing jobs")),
    ("maker", ("我在做一件自己的事", "I'm building something of my own")), ("home", ("我管着家里一摊事", "I run things at home")),
]
TASKS: list[tuple[str, tuple[str, str]]] = [
    ("research", ("查资料、整理成文", "Research and write it up")), ("watch_inbox", ("盯着消息和待办，别让我漏事", "Watch my messages and to-dos so nothing slips")),
    ("booking", ("订票、订餐、买东西", "Book tickets, order food, buy things")), ("files", ("整理文件和表格", "Sort out files and spreadsheets")),
    ("remind", ("到点提醒我", "Remind me on time")), ("track", ("盯着一件事的进展，有变化告诉我", "Follow something and tell me when it changes")),
    ("phone_apps", ("在手机上替我操作 App", "Use apps on my phone for me")), ("accounts", ("记账和对账", "Track spending and reconcile accounts")),
    ("video", ("做视频、配字幕", "Make videos and add subtitles")), ("learn", ("陪我学一样东西", "Help me learn something")),
]
SELF_MAX = 80
# 跳过的题的开放问法（proactive 跳过就用默认值，不追问）：每日两问把它们当事实交给模型，问不问由它定；题号只是标识
FOLLOWUPS = {"focus": (-1, ("最想让我帮你哪类事？", "What kind of things would you most like my help with?")),
             "style": (-2, ("我回答你的时候，你喜欢简短点还是讲细一点？", "When I answer you, do you prefer it short or more detailed?"))}
DEVICE_LABELS = {"timezone": ("时区", "Timezone"), "locale": ("语言", "Language"), "device": ("设备", "Devices")}
PLATFORM_NAMES = {"android": "Android", "macos": "Mac", "windows": "Windows", "linux": "Linux", "ios": "iPhone", "web": ("浏览器", "browser")}
_BAD = re.compile(r"[\x00-\x1f\x7f<>]")


def _en(app: "App", lang: str | None = None) -> bool:
    return (lang or app.ws.lang or "").lower().startswith("en")


def _parse(raw: str | None) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def answers(app: "App") -> dict[str, str]:
    return {k: str(v.get("option") or "") for k, v in _parse(app.db.kv_get(KV)).items() if k in BY_ID and isinstance(v, dict)}


def questions(app: "App", lang: str | None = None) -> list[dict]:
    i, got = int(_en(app, lang)), answers(app)
    return [{"id": q["id"], "title": q["title"][i], "options": [{"id": oid, "label": lab[i]} for oid, lab in q["options"]], "answer": got.get(q["id"], "")}
            for q in QUESTIONS]


def followups(app: "App") -> list[tuple[int, str]]:
    """第一分钟那一屏过了（答过或跳过）却没答的 focus / style：每日两问把它们当事实交给模型。"""
    from . import naming

    if not naming.asked(app):
        return []
    i, got = int(_en(app, app.cfg.language)), answers(app)
    return [(n, q[i]) for k, (n, q) in FOLLOWUPS.items() if not got.get(k)]


def _short(v: Any, cap: int) -> str:
    return _BAD.sub("", v).strip()[:cap] if isinstance(v, str) else ""


def _tz_text(tz: str) -> str:
    """Asia/Shanghai → UTC+8（Shanghai）：给人看的写法。记忆页不显示 Asia/… 这种时区标识（user_text），照原样写会只剩「时区是」。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    city = tz.rsplit("/", 1)[-1].replace("_", " ")
    try:
        off = datetime.now(ZoneInfo(tz)).utcoffset()
    except Exception:  # noqa: BLE001  UTC+8 这种写法本身就能看
        return tz if "/" not in tz else city
    m = int(off.total_seconds() // 60)
    h, r = divmod(abs(m), 60)
    return f"UTC{'+' if m >= 0 else '-'}{h}{f':{r:02d}' if r else ''}（{city}）"


def check(ans: Any, device: Any) -> tuple[dict[str, str], dict]:
    """整份先校验，不认识的问题 / 选项直接报错（什么都不写）。device 里看不懂的项丢掉，不报错。"""
    if ans is None:
        ans = {}
    if not isinstance(ans, dict):
        raise ValueError("answers 必须是对象")
    for k, v in ans.items():
        q = BY_ID.get(k)
        if q is None:
            raise ValueError(f"没有这个问题：{k}")
        if v != "" and v not in {oid for oid, _ in q["options"]}:
            raise ValueError(f"{k} 没有这个选项：{v}")
    d = device if isinstance(device, dict) else {}
    apps = d.get("apps")
    out = {k: _short(d.get(k), cap) for k, cap in (("timezone", 64), ("locale", 20), ("platform", 20), ("model", 60))}
    out["apps"] = list(dict.fromkeys(a for a in (_short(x, 40) for x in apps[:MAX_APPS]) if a)) if isinstance(apps, list) else []
    return dict(ans), out


def _claim(app: "App", cx, kind: str, text: str, quote: str, origin: str, *, status: str = "kept", target: str = "user", run_id: str | None = None,
           basis: str | None = None, sensitivity: str = "normal") -> str:
    """直接记一条：答案是用户亲口说的，设备信息是事实，都不是推测。status=kept = 已经在画像里（调用方自己写了 USER.md）；
    accepted = 等整理时并进文件（同他在聊天里明说「记住」的那种）。"""
    cid, t = new_id("clm"), now()
    said = origin == "user_said"
    memory_source.add_claim(app.db, {"claim_id": cid, "kind": kind, "text": text, "source": "first_open", "quote": quote, "status": status, "run_id": run_id,
                                     "created_at": t, "target": target, "confidence": 1.0, "sensitivity": sensitivity, "first_seen": t, "reinforced_at": t,
                                     "explicit": int(said), "merged_at": t if status == "kept" else None, "origin": origin, "hypothesis": 0, "observed_at": t,
                                     "basis": basis}, c=cx)
    return cid


def _replace(app: "App", cx, old: str | None) -> None:
    if old:
        memory_source.set_status(app.db, old, "superseded", c=cx, not_status=("forgotten", "retracted"))


def _set_label(text: str, labels: tuple[str, str], value: str, en: bool) -> str:
    """USER.md 顶部的一行「标签：值」：有就原地改（空值 = 删掉这一行），没有就加在标题下面。"""
    from .naming import _set_line

    pat = re.compile(rf"^[ \t]*(?:[-*][ \t]*)?\**(?:{'|'.join(map(re.escape, labels))})\**[ \t]*[：:].*\n?", re.M | re.I)
    has = any(pat.match(ln + "\n") for ln in strip_comments(text).splitlines())
    if not value:
        return pat.sub("", text, count=1) if has else text
    return _set_line(text, labels, value, labels[int(en)], "USER")


def _user_md(app: "App", lines: dict[tuple[str, str], str], msg: str) -> bool:
    cur = app.ws.read("USER.md")

    def edit(latest: str) -> str:
        # 改的是最新的 USER.md（用户可能刚在记忆页改过）：标签行按新内容定位，不把旧副本整份写回
        en = "What to call them" in strip_comments(latest) or (not latest and app.ws.lang == "en")
        new = latest
        for labels, value in lines.items():
            new = _set_label(new, labels, value, en)
        return new

    if edit(cur) == cur:
        return False
    res = mc.commit(app, mc.Change(why="intro user", msg=msg, files=[mc.FileIntent("USER.md", transform=edit)]))
    if not res.ok:
        return False
    mc.record(app, res, msg)
    if (portrait := getattr(app, "portrait", None)) is not None:
        portrait.clear()
    return True


def _label_value(text: str, labels: tuple[str, str]) -> str:
    m = re.search(rf"^[ \t]*(?:[-*][ \t]*)?\**(?:{'|'.join(map(re.escape, labels))})\**[ \t]*[：:][ \t]*(.*)$", strip_comments(text), re.M | re.I)
    return m.group(1).strip() if m else ""


def apply(app: "App", ans: dict[str, str], device: dict) -> dict:
    """写答案和设备信息（已经过 check）。返回 {"changed": 改了哪些文件}。"""
    from ..guard.safety import parse_tz_value

    en = _en(app, app.cfg.language)
    i = int(en)
    st, dev = _parse(app.db.kv_get(KV)), _parse(app.db.kv_get(KV_DEVICES))
    _old = {k: dict(v) for k, v in st.items() if isinstance(v, dict)}
    lines: dict[tuple[str, str], str] = {}
    with app.db.write() as cx:
        for qid, opt in ans.items():
            q, old = BY_ID[qid], st.get(qid) or {}
            if opt == old.get("option", ""):
                continue
            _replace(app, cx, old.get("claim_id"))
            label = dict(q["options"]).get(opt, ("", ""))[i]
            written = bool(opt) and opt not in q.get("silent", ())
            if "label" in q:
                lines[q["label"]] = label if written else ""
            if opt:
                st[qid] = {"option": opt, "claim_id": _claim(app, cx, "preference", q["note"][i].format(label), label, "user_said") if written else None}
            else:
                st.pop(qid, None)
        # 设备信息：出处是设备，不是推测；同一台设备、同一种语言只记一次
        user = app.ws.read("USER.md")
        tz = device.get("timezone") or ""
        if tz and parse_tz_value(tz) is not None and not _label_value(user, DEVICE_LABELS["timezone"]):
            lines[DEVICE_LABELS["timezone"]] = tz
            dev["timezone"] = _claim(app, cx, "fact", ("Timezone is {}" if en else "时区是 {}").format(_tz_text(tz)), tz, DEVICE_ORIGIN)
        loc = device.get("locale") or ""
        if loc and (dev.get("locale") or {}).get("value") != loc:
            _replace(app, cx, (dev.get("locale") or {}).get("claim_id"))
            lines[DEVICE_LABELS["locale"]] = loc
            dev["locale"] = {"value": loc, "claim_id": _claim(app, cx, "fact", ("Device language is {}" if en else "设备语言是 {}").format(loc), loc, DEVICE_ORIGIN)}
        plat, model = device.get("platform") or "", device.get("model") or ""
        if plat or model:
            pn = PLATFORM_NAMES.get(plat, plat)
            pn = pn[i] if isinstance(pn, tuple) else pn
            name = f"{model}（{pn}）" if model and pn and pn.lower() not in model.lower() else (model or pn)
            names = dev.setdefault("names", {})
            if f"{plat}/{model}" not in names:
                names[f"{plat}/{model}"] = {"name": name, "claim_id": _claim(app, cx, "fact", ("Uses {}" if en else "在用 {}").format(name), name, DEVICE_ORIGIN)}
                lines[DEVICE_LABELS["device"]] = ("、" if not en else ", ").join(dict.fromkeys(v["name"] for v in names.values()))
    app.db.kv_set(KV, json.dumps(st, ensure_ascii=False))
    app.db.kv_set(KV_DEVICES, json.dumps(dev, ensure_ascii=False))
    for qid, opt in ans.items():
        if "speak_up" in BY_ID[qid] and opt != (_old.get(qid) or {}).get("option", ""):
            from ..initiative import proactive_settings as ps

            ps.update(app, {"speak_up": BY_ID[qid]["speak_up"][opt]})
    changed = ["USER.md"] if lines and _user_md(app, lines, "client: first minute") else []
    if changed:
        files_changed(app, "USER.md")
    if device.get("apps") and app.modules.enabled("phone_usage"):  # 装了哪些 App 归「手机使用情况」：关着时端上报来也不记
        _apps(app, device["apps"])
    return {"changed": changed}


def _apps(app: "App", apps: list[str]) -> None:
    """桌面上的 App 名记成数据源 android.apps 的一条观察，走摄取链路（摘要 → 整理 → 画像），和别的设备材料一样只当推测。清单没变不重复记。"""
    ing = getattr(app, "ingest", None)
    if ing is None or not ing.on():
        return
    ing.register_source(APPS_SOURCE, platform="android", origin_kind="device")
    text = ("Apps on the phone ({}): {}" if _en(app, app.cfg.language) else "手机上装的 App（共 {} 个）：{}").format(len(apps), "、".join(apps))
    ing.put_observations(APPS_SOURCE, [{"kind": "apps", "text": text, "dedup_key": "apps:" + "\0".join(sorted(apps))}])


def picks(app: "App") -> dict:
    v = _parse(app.db.kv_get(KV_PICKS))
    t_ids, k_ids = {i for i, _ in TRAITS}, {i for i, _ in TASKS}
    return {"traits": [x for x in v.get("traits") or [] if x in t_ids], "tasks": [x for x in v.get("tasks") or [] if x in k_ids],
            "self": str(v.get("self") or "")}


def entry(app: "App", lang: str | None = None) -> dict:
    """进门一屏的两组多选和已经选过的（naming.get 的 entry 字段）。"""
    i = int(_en(app, lang))
    return {"traits": [{"id": k, "label": lab[i]} for k, lab in TRAITS], "tasks": [{"id": k, "label": lab[i]} for k, lab in TASKS],
            "self_max": SELF_MAX, "picks": picks(app)}


def check_picks(v: Any) -> dict | None:
    """naming.set 的 picks：{traits:[id], tasks:[id], self?}。None = 不改；不认识的 id 报错（整份不写）。"""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError("picks 必须是对象")
    out: dict = {}
    for key, pool in (("traits", TRAITS), ("tasks", TASKS)):
        got = v.get(key) or []
        if not isinstance(got, list):
            raise ValueError(f"picks.{key} 必须是数组")
        ids = {i for i, _ in pool}
        for x in got:
            if x not in ids:
                raise ValueError(f"picks.{key} 没有这一项：{x}")
        out[key] = [i for i, _ in pool if i in got]
    me = v.get("self") or ""
    if not isinstance(me, str):
        raise ValueError("picks.self 必须是字符串")
    me = _BAD.sub("", me).strip()
    if len(me) > SELF_MAX:
        raise ValueError(f"自己说的一句最多 {SELF_MAX} 个字")
    out["self"] = me
    return out


def save_picks(app: "App", v: dict | None) -> None:
    """None（进门跳过、或这次没带 picks）= 不改，什么都不记。"""
    if v is not None:
        app.db.kv_set(KV_PICKS, json.dumps(v, ensure_ascii=False))
        app.bus.emit("home.updated", {"change": "picks"})
        remember_picks(app)


def backfill_picks(app: "App") -> None:
    """Core 启动时：升级前就勾过、还没记成记忆的补记一次（记过的不重记，可重入）。补不上只记日志，不挡启动，下次启动再补。"""
    try:
        remember_picks(app)
    except Exception:
        log.exception("backfill onboarding picks")


def pick_text(app: "App", group: str, label: str) -> str:
    """一项勾选 / 自己说的那句 → 记忆条目的那句（按实例语言）。group = traits / tasks；自己说的那句同 traits。"""
    return PICK_NOTE[group][int(_en(app, app.cfg.language))].format(label)


def remember_picks(app: "App") -> dict:
    """两组勾选和自己说的那句，同记下的记忆对一遍账。存完 picks 后、Core 启动时（升级前就勾过的补记一次）都走这里，可重入。
    - 勾了、还没记过的：记一条他自己说的（origin=user_said、明说、把握 1、accepted），整理时并进 USER.md（说的是你 / 自己说的那句）或 MEMORY.md 偏好（交给我的事）；
    - 取消勾的：当初记的那条还原样在（没被他在记忆页改过、删过、转成别再提）才去掉，文件和日记里字面相同的那一行一起删，不连带别的条目；
    - 记过的不再记：他在记忆页删掉或改过的，勾选还在也不写回来。取消后又勾上算重新选了一次。
    返回 {"added": n, "removed": n}。"""
    from ..base import diskspace
    from ..store.events import MEMORY_UPDATED
    from ..mem.memory import ACTIVE, looks_secret, looks_test, sensitivity_of
    from ..mem.memory_source import _scrub

    out = {"added": 0, "removed": 0}
    if not _parse(app.db.kv_get(KV_PICKS)):
        return out  # 从没选过（进门跳过的也在这里：什么都不记）
    if diskspace.blocked(app, "record"):
        return out  # 磁盘只读一档：不记新东西，下次再对
    gone: list[str] = []
    with app.db.write() as cx:  # 读和写在一个事务里：两个进程同时启动也只记一遍
        def kv(key: str) -> dict:
            r = cx.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            try:
                v = json.loads(r["value"]) if r else {}
            except ValueError:
                v = {}
            return v if isinstance(v, dict) else {}

        def drop(cid: str | None) -> None:
            """只去掉还是当初记下那样的一条（没被改过、删过、转成别再提：那些状态不在 ACTIVE 里）。"""
            sql = f"SELECT text FROM memory_claims WHERE claim_id=? AND text!='' AND status IN ({','.join('?' * len(ACTIVE))})"
            r = cx.execute(sql, (cid, *ACTIVE)).fetchone() if cid else None
            if r:
                # 作废这件事不靠记忆整理让路：main 的 memory_guard 只剩 hold()（同一把锁），
                # 被忘掉的内容由 {{no_record}}（mem/forget_block.py）交给写记忆的那一步自己遵守
                memory_source.set_status(app.db, cid, "forgotten", c=cx, text="", quote="")
                app.memory_review.forget(cx, cid)
                gone.append(r["text"])

        want, st = kv(KV_PICKS), kv(KV_PICK_CLAIMS)
        before = json.dumps(st, ensure_ascii=False, sort_keys=True)
        i = int(_en(app, app.cfg.language))
        for group, pool, kind, target in (("traits", TRAITS, "fact", "user"), ("tasks", TASKS, "preference", "memory")):
            labels = dict(pool)
            picked = [x for x in want.get(group) or [] if x in labels]
            have = st[group] = st.get(group) if isinstance(st.get(group), dict) else {}
            for pid in [x for x in have if x not in picked]:
                drop(have.pop(pid))
            for pid in picked:
                if pid not in have:
                    text = pick_text(app, group, labels[pid][i])
                    have[pid] = _claim(app, cx, kind, text, labels[pid][i], "user_said", status="accepted", target=target, run_id=PICK_RUN, basis="user",
                                       sensitivity=sensitivity_of(text, None))
                    out["added"] += 1
        me, old = str(want.get("self") or "").strip(), st.get("self") if isinstance(st.get("self"), dict) else {}
        if me != (old.get("text") or ""):
            drop(old.get("claim_id"))
            st.pop("self", None)
            if me:
                text = pick_text(app, "traits", me)
                keep = not looks_secret(me) and not looks_test(me)  # 像密码 / 证件号、像测试内容的不记（同 memory.note）
                st["self"] = {"text": me, "claim_id": _claim(app, cx, "fact", text, me, "user_said", status="accepted", run_id=SELF_RUN, basis="user",
                                                             sensitivity=sensitivity_of(text, None)) if keep else None}
                out["added"] += int(keep)
        if json.dumps(st, ensure_ascii=False, sort_keys=True) != before:
            app.db.kv_set(KV_PICK_CLAIMS, json.dumps(st, ensure_ascii=False))
    out["removed"] = len(gone)
    if gone:  # 文件和日记里字面相同的那一行（没有就最像的一行，retract.overlap）；被整理改写得不像了的留着，他可以在记忆页删
        with mc.batch(app) as ver:  # 删掉的那几行攒成这一版（段外读盘会把后一笔一起记走）
            touched = _scrub(app, gone)
            ver.record("memory: onboarding picks")
        app.portrait.clear()  # 画像里可能写到了去掉的这件事：作废，夜间重写
        for rel in sorted(touched):
            files_changed(app, rel)
    if gone or out["added"]:
        app.memory.reindex()  # 新记的立刻能被检索到、进每轮预取
        app.bus.emit(MEMORY_UPDATED, {"picks": out})
    return out


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("intro.backfill_picks", "U14-session-persona", "recover", lambda app, ctx: backfill_picks(app), recover_only=True, required=False)]
