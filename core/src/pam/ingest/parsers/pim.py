# 系统 PIM 解析器（C0 设计 §2.1 D）：通讯录、日历、提醒事项。字段名兼容 Android watcher / Mac Contacts·EventKit 的常见写法。
# 通讯录：一人一条 kind=contact（名字、单位、职位、生日、备注、关系；电话和邮箱只进 entities，不进 text）。
# 日历：一个事件一条 kind=event（observed_at = 开始时间；时间、地点、参与人、所属日历、备注）。提醒：一条 kind=reminder（到期、完成、列表）。
# 用法：parse_contacts([{"name": "王小明", "org": "某公司", "phones": ["138..."]}])；parse_calendar([...], tz=tz)；parse_reminders([...], tz=tz)
from __future__ import annotations

from typing import Any

from . import clip, observation, one_line, stamp, tidy, to_epoch
from ._common import items


def _list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.replace("；", ";").split(";") if x.strip()]
    out = []
    for x in v if isinstance(v, (list, tuple)) else [v]:
        if isinstance(x, dict):
            x = x.get("value") or x.get("number") or x.get("address") or x.get("email") or x.get("name") or ""
        if str(x).strip():
            out.append(str(x).strip())
    return out


def _name(c: dict) -> str:
    n = c.get("name") or c.get("display_name") or c.get("displayName")
    if not n:
        n = " ".join(str(c.get(k) or "") for k in ("family_name", "given_name", "familyName", "givenName")).strip()
    return one_line(str(n or ""))


def parse_contacts(raw: Any, *, tz=None) -> list[dict]:
    out = []
    for c in items(raw, "contacts"):
        name = _name(c)
        phones, emails = _list(c.get("phones") or c.get("phone")), _list(c.get("emails") or c.get("email"))
        if not name and not phones and not emails:
            continue
        parts = [f"联系人：{name or '（无名字）'}"]
        org = " · ".join(one_line(str(c.get(k) or "")) for k in ("org", "organization", "company") if c.get(k))
        title = one_line(str(c.get("title") or c.get("job_title") or c.get("jobTitle") or ""))
        if org or title:
            parts.append("单位：" + " · ".join(x for x in (org, title) if x))
        if c.get("relation") or c.get("relations"):
            parts.append("关系：" + "、".join(_list(c.get("relation") or c.get("relations"))))
        if c.get("birthday"):
            parts.append(f"生日：{one_line(str(c['birthday']))}")
        if c.get("groups"):
            parts.append("分组：" + "、".join(_list(c["groups"])))
        if emails:
            parts.append("邮箱域名：" + "、".join(sorted({e.split("@")[-1] for e in emails if "@" in e})))
        if c.get("note") or c.get("notes"):
            parts.append("备注：" + clip(one_line(str(c.get("note") or c.get("notes"))), 300))
        cid = str(c.get("id") or c.get("contact_id") or c.get("identifier") or name)
        ver = str(c.get("updated_at") or c.get("version") or "")
        ents = ([{"type": "person", "value": name}] if name else []) + [{"type": "phone", "value": p} for p in phones] + \
               [{"type": "email", "value": e} for e in emails] + ([{"type": "org", "value": org}] if org else [])
        out.append(observation("contact", "；".join(parts), to_epoch(c.get("updated_at")), ents, dedup_key=f"contact:{cid}:{ver}:{'；'.join(parts)}"))
    return out


def parse_calendar(raw: Any, *, tz=None) -> list[dict]:
    out = []
    for e in items(raw, "events"):
        title = one_line(str(e.get("title") or e.get("summary") or ""))
        start = to_epoch(e.get("start") or e.get("begin") or e.get("dtstart") or e.get("start_time"))
        if not title or not start:
            continue
        end = to_epoch(e.get("end") or e.get("dtend") or e.get("end_time"))
        all_day = bool(e.get("all_day") or e.get("allDay"))
        when = stamp(start, tz)[:10] + "（全天）" if all_day else stamp(start, tz) + (f"–{stamp(end, tz)[11:]}" if end else "")
        parts = [f"日程「{title}」：{when}"]
        loc = one_line(str(e.get("location") or ""))
        if loc:
            parts.append(f"地点：{loc}")
        people = _list(e.get("attendees") or e.get("participants"))
        if people:
            parts.append("参与：" + "、".join(people[:20]))
        if e.get("organizer"):
            parts.append(f"组织者：{_list(e['organizer'])[0] if _list(e['organizer']) else ''}")
        if e.get("calendar") or e.get("calendar_name"):
            parts.append(f"日历：{one_line(str(e.get('calendar') or e.get('calendar_name')))}")
        if e.get("recurrence") or e.get("rrule"):
            parts.append("重复")
        notes = tidy(str(e.get("notes") or e.get("description") or ""))
        if notes:
            parts.append("备注：" + clip(notes, 600))
        if e.get("status") in ("cancelled", "canceled"):
            parts.append("已取消")
        ents = [{"type": "event", "value": title}] + ([{"type": "place", "value": loc}] if loc else []) + [{"type": "person", "value": p} for p in people[:20]]
        eid = str(e.get("id") or e.get("event_id") or e.get("uid") or title)
        out.append(observation("event", "；".join(parts), start, ents, dedup_key=f"event:{eid}:{start}:{'；'.join(parts)}"))
    return out


def parse_reminders(raw: Any, *, tz=None) -> list[dict]:
    out = []
    for r in items(raw, "reminders"):
        title = one_line(str(r.get("title") or r.get("text") or ""))
        if not title:
            continue
        due = to_epoch(r.get("due") or r.get("due_date") or r.get("dueDate") or r.get("time"))
        done = bool(r.get("completed") or r.get("done") or r.get("isCompleted"))
        parts = [f"提醒事项「{title}」"]
        if due:
            parts.append(f"到期：{stamp(due, tz)}")
        parts.append("已完成" if done else "未完成")
        if r.get("list") or r.get("list_name"):
            parts.append(f"列表：{one_line(str(r.get('list') or r.get('list_name')))}")
        if r.get("notes"):
            parts.append("备注：" + clip(one_line(str(r["notes"])), 300))
        rid = str(r.get("id") or title)
        at = to_epoch(r.get("updated_at") or r.get("created_at")) or due
        out.append(observation("reminder", "；".join(parts), at, [{"type": "task", "value": title}], dedup_key=f"reminder:{rid}:{'；'.join(parts)}"))
    return out
