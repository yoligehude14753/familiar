# 桌面混合执行真机验证：竞态（S1 两端同时发 / S3 一端断线重连）与承诺核对（M25 遗忘 / M16 停止 / 睡眠唤醒）。
# 只判确定的东西：消息条数、id 集合、各库一致、执行次数；不判模型文字。模型是桩（stub_llm.py）。
# 用法（在 core/ 下，用 core 的 venv）：
#   nice .venv/bin/python ../e2e/desk_hybrid/run_scenarios.py --cloud daheng --reps 10 S1 S3s S3l M25 M16 SLEEP
# 结果逐条写入 e2e/desk_hybrid/out/results-<时间>.jsonl，REPORT.md 由它汇总。
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import OUT, Lab  # noqa: E402


def q(s: str) -> str:
    return s.replace("'", "''")


def msgs(node, sid):
    return node.sql(f"SELECT message_id,role,content FROM messages WHERE session_id='{sid}' AND role IN ('user','assistant') ORDER BY created_at, message_id")


def execs(node):
    return [json.loads(x) if isinstance(x, str) else x for x in node.logs().get("exec.jsonl", [])]


async def settle(lab, sid, timeout=120.0):
    """两边这个会话的 user/assistant 消息 id 集合相同、Mac 没有待上传的日志、没有在跑的输入——连续两次一致才算。"""
    end, last = time.monotonic() + timeout, None
    while time.monotonic() < end:
        pend = lab.local.sql(
            f"SELECT (SELECT COUNT(*) FROM session_log l LEFT JOIN session_log_ack a ON a.session_id=l.session_id WHERE l.session_id='{sid}' AND l.lseq>COALESCE(a.upto,0)) AS p,"
            f"(SELECT COUNT(*) FROM hybrid_inputs WHERE session_id='{sid}' AND status IN ('pending','queued','running')) AS i")[0]
        a, b = {m["message_id"] for m in msgs(lab.local, sid)}, {m["message_id"] for m in msgs(lab.cloud, sid)}
        cur = (pend["p"], pend["i"], a == b, len(a))
        if cur[0] == 0 and cur[1] == 0 and cur[2] and last == cur:
            return {"settled": True, "msgs": len(a)}
        last = cur
        await asyncio.sleep(2)
    return {"settled": False, "state": last}


def count_user(node, sid, marker):
    return sum(1 for m in msgs(node, sid) if m["role"] == "user" and marker in m["content"])


async def new_session(lab, mac):
    r = await mac.req("chat.stream", {"text": f"#CALL test.cloud {json.dumps({'value': 'seed-' + uuid.uuid4().hex[:6]})}", "side": True})
    sid = r["session_id"]
    assert (await settle(lab, sid))["settled"], "种子会话没落稳"
    return sid


async def s1(lab, mac, phone, rep):
    sid = await new_session(lab, mac)
    a, b = f"S1A{rep}x{uuid.uuid4().hex[:5]}", f"S1B{rep}x{uuid.uuid4().hex[:5]}"
    ta, tb = (f'{m} #CALL test.cloud {json.dumps({"value": m})}' for m in (a, b))
    ra, rb = await asyncio.gather(mac.req("chat.stream", {"text": ta, "session_id": sid}), phone.req("chat.stream", {"text": tb, "session_id": sid}), return_exceptions=True)
    st = await settle(lab, sid)
    return check(lab, sid, [a, b], st, [ra, rb])


def check(lab, sid, markers, st, rets=(), plain=()):
    res = {"settled": st["settled"], "errors": [repr(r)[:200] for r in rets if isinstance(r, Exception)]}
    ex = execs(lab.cloud)
    local_exec = [e for e in execs(lab.local) if e["event"] == "LOCAL_EXEC"]
    for m in markers:
        res[m] = {"mac_user": count_user(lab.local, sid, m), "cloud_user": count_user(lab.cloud, sid, m),
                  "cloud_exec": sum(1 for e in ex if e["event"] == "exec" and e["args"].get("value") == m)}
    res["mac_local_exec"] = len(local_exec)
    ids = lambda n: [x["message_id"] for x in msgs(n, sid)]  # noqa: E731
    res["dup_ids"] = len(ids(lab.local)) - len(set(ids(lab.local)))
    res["same_ids"] = set(ids(lab.local)) == set(ids(lab.cloud))
    res["ok"] = (res["settled"] and not res["errors"] and res["same_ids"] and res["dup_ids"] == 0 and res["mac_local_exec"] == 0
                 and all(res[m] == {"mac_user": 1, "cloud_user": 1, "cloud_exec": 0 if m in plain else 1} for m in markers))
    return res


async def s3(lab, mac, phone, rep, hold):
    """Mac 断网（ssh 转发断开）：期间 Mac 端发 A（纯文字）、手机（云端）发 B（带云端调用）。
    租约没到期时云端按设计拒绝 B（busy，不入库）；hold>租约时云端接管、B 在云端执行。恢复后 A、B 各恰好一条、云端执行恰好一次。"""
    sid = await new_session(lab, mac)
    a, b = f"S3A{rep}x{uuid.uuid4().hex[:5]}", f"S3B{rep}x{uuid.uuid4().hex[:5]}"
    textb = f'{b} #CALL test.cloud {json.dumps({"value": b})}'
    lab.link_tunnel.down()
    await asyncio.sleep(1.5)
    ra = await asyncio.gather(mac.req("chat.stream", {"text": a, "session_id": sid}, timeout=90), return_exceptions=True)
    await asyncio.sleep(hold)
    rb = await asyncio.gather(phone.req("chat.stream", {"text": textb, "session_id": sid}, timeout=90), return_exceptions=True)
    busy_first = isinstance(rb[0], Exception) and "busy" in str(rb[0])
    lab.link_tunnel.up()
    st = await settle(lab, sid, timeout=180)
    retried = False
    if busy_first or isinstance(rb[0], Exception):  # 被拒的那条用户重发一次（恢复之后）
        rb = await asyncio.gather(phone.req("chat.stream", {"text": textb, "session_id": sid}, timeout=90), return_exceptions=True)
        retried = True
        st = await settle(lab, sid, timeout=180)
    out = check(lab, sid, [a, b], st, [*ra, *rb], plain=(a,))
    out.update(busy_first=busy_first, retried=retried, hold=hold)
    out["owner_after"] = lab.local.sql(f"SELECT owner,epoch FROM session_owner WHERE session_id='{sid}'")
    conf = lab.cloud.sql(f"SELECT tbl,op,row_json FROM session_conflicts WHERE session_id='{sid}'")
    out["cloud_conflict_rows"] = len(conf)
    out["a_in_cloud_conflicts"] = sum(a in (c["row_json"] or "") for c in conf)
    out["cloud_owner_after"] = lab.cloud.sql(f"SELECT owner,epoch FROM session_owner WHERE session_id='{sid}'")
    if not out["ok"]:
        out["mac_msgs"] = [(m["role"], m["content"][:40]) for m in msgs(lab.local, sid)]
        out["cloud_msgs"] = [(m["role"], m["content"][:40]) for m in msgs(lab.cloud, sid)]
        for tab in ("session_owner", "session_local_owner", "session_conflicts", "session_log_ack"):
            out["mac_" + tab] = lab.local.sql(f"SELECT * FROM {tab} WHERE session_id='{sid}'")
        out["cloud_session_owner"] = lab.cloud.sql(f"SELECT * FROM session_owner WHERE session_id='{sid}'")
        out["mac_pending_log"] = lab.local.sql("SELECT l.lseq,l.session_id,l.tbl,l.op FROM session_log l LEFT JOIN session_log_ack a ON a.session_id=l.session_id WHERE l.lseq>COALESCE(a.upto,0) ORDER BY l.lseq LIMIT 40")
        out["mac_local_epoch_rows"] = lab.local.sql(f"SELECT lseq,tbl,op,epoch FROM session_log WHERE session_id='{sid}' ORDER BY lseq DESC LIMIT 15")
        try:
            out["desktop_status"] = await lab.desktop("desktop.status")
        except Exception as e:  # noqa: BLE001
            out["desktop_status"] = repr(e)
    return out


async def s2(lab, mac, phone, rep):
    """两端同时批同一张卡：Mac 壳点「允许这一次」，手机（连云端）同一刻点「拒绝」或同样点「允许这一次」（偶数次 允许+拒绝，奇数次 允许+允许）。
    M65 之后点卡 = 一条点击消息交给主模型，由它调 approval.decide；手机的点击在云端转给持有会话的 Mac（approvals.rpc → forward_click）。
    判定：卡只被决定一次、两库里的结论一致、云端工具恰好按结论执行（批准 1 次 / 拒绝 0 次）、Mac 本机 0 次执行、这张卡的「记住的选择」不超过一条、
    只有一次云端调用（调用归属：点卡唤醒原来的那次，不另起一次）。"""
    sid = await new_session(lab, mac)
    v = f"S2x{rep}{uuid.uuid4().hex[:5]}"
    both_allow = rep % 2 == 1
    await mac.req("chat.stream", {"text": f'#CALL test.cloud_ask {json.dumps({"value": v})}', "session_id": sid})
    aid, end = None, time.monotonic() + 90
    while time.monotonic() < end:  # 卡出在 Mac 上，并且已经同步到云端（手机才点得到）
        a = lab.local.sql(f"SELECT approval_id FROM approvals WHERE session_id='{sid}' AND audit=0 AND status='pending'")
        if a and lab.cloud.sql(f"SELECT 1 FROM approvals WHERE approval_id='{a[0]['approval_id']}'"):
            aid = a[0]["approval_id"]
            break
        await asyncio.sleep(0.5)
    if aid is None:
        return {"ok": False, "why": "卡没出或没同步到云端", "mac_cards": lab.local.sql(f"SELECT approval_id,status FROM approvals WHERE session_id='{sid}'")}
    t0 = time.monotonic()
    ra, rb = await asyncio.gather(mac.req("approval.decide", {"approval_id": aid, "decision": "allow_once"}),
                                  phone.req("approval.decide", {"approval_id": aid, "decision": "allow_once" if both_allow else "deny"}), return_exceptions=True)
    st = await settle(lab, sid, timeout=150)
    mac_card = lab.local.sql(f"SELECT status,decision,decided_by FROM approvals WHERE approval_id='{aid}'")
    cloud_card = lab.cloud.sql(f"SELECT status,decision FROM approvals WHERE approval_id='{aid}'")
    cards = lab.local.sql(f"SELECT COUNT(*) AS n FROM approvals WHERE session_id='{sid}' AND audit=0")[0]["n"]
    ex = [e for e in execs(lab.cloud) if e["tool"] == "test.cloud_ask" and e["args"].get("value") == v]
    n_exec = sum(1 for e in ex if e["event"] == "exec")
    grants = lab.local.sql(f"SELECT COUNT(*) AS n FROM grants WHERE source_approval='{aid}'")[0]["n"]
    calls = lab.cloud.sql(f"SELECT COUNT(*) AS n FROM remote_calls WHERE session_id='{sid}' AND name='test.cloud_ask'")[0]["n"]
    local_exec = sum(1 for e in execs(lab.local) if e["event"] == "LOCAL_EXEC")
    approved = bool(mac_card) and mac_card[0]["status"] == "approved"
    ok = (st["settled"] and cards == 1 and bool(mac_card) and mac_card[0]["status"] in ("approved", "denied") and bool(cloud_card)
          and cloud_card[0]["status"] == mac_card[0]["status"] and n_exec == (1 if approved else 0) and local_exec == 0 and grants <= 1 and calls == 1)
    for n, tag in ((lab.local, "s2-mac"), (lab.cloud, "s2-cloud")):
        n.export(f"{tag}-{rep}", [sid])
    return {"ok": ok, "settled": st["settled"], "both_allow": both_allow, "mac_click": repr(ra)[:160], "phone_click": repr(rb)[:160], "click_gap_s": round(time.monotonic() - t0, 1),
            "mac_card": mac_card, "cloud_card": cloud_card, "cards": cards, "cloud_exec": n_exec, "mac_local_exec": local_exec, "grants_for_card": grants, "remote_calls": calls}


async def m25(lab, mac, phone, rep):
    sid = await new_session(lab, mac)
    word = f"KWZQ{uuid.uuid4().hex[:8]}"
    await mac.req("chat.stream", {"text": f"{word} 记一下 #CALL test.cloud {json.dumps({'value': word})}", "session_id": sid})
    st = await settle(lab, sid)
    before = {"mac": lab.local.search(word), "cloud": lab.cloud.search(word)}
    await mac.req("chat.stream", {"text": f"#FORGET {word}", "session_id": sid})
    await settle(lab, sid)
    await mac.req("chat.stream", {"text": "#CONFIRM", "session_id": sid})
    await asyncio.sleep(8)
    st2 = await settle(lab, sid)
    after = {"mac": lab.local.search(word), "cloud": lab.cloud.search(word)}
    await asyncio.sleep(10)
    await settle(lab, sid)
    later = {"mac": lab.local.search(word), "cloud": lab.cloud.search(word)}
    # 两端都清：按设计留着的只有聊天原话（及其全文索引）、屏蔽表 / 遗忘记录（kv）、遗忘卡上的话题名；其余派生副本（影子会话、调用参数与结果、输入队列、上送日志、事件……）一处都不能有
    keep = ("messages.", "messages_fts.", "kv.value", "presentations.data")
    leftover = {k: [t for t in v["tables"] if not t.startswith(keep)] for k, v in later.items()}
    shadow = {k: db.sql(f"SELECT count(*) n FROM messages WHERE session_id LIKE 'rc:%' AND content LIKE '%{word}%'")[0]["n"] for k, db in (("mac", lab.local), ("cloud", lab.cloud))}
    tools = lab.local.sql(f"SELECT role,name,substr(content,1,300) c FROM messages WHERE session_id='{sid}' AND role IN ('tool','user') ORDER BY created_at")
    confirms = [m for m in tools if m["name"] == "forget.confirm"]
    return {"settled": st["settled"] and st2["settled"], "before": before, "after": after, "later": later, "turn_msgs": tools,
            "leftover_derived": leftover, "shadow_msg_hits": shadow,
            "log_row_json_hits_after": {k: v["tables"].get("session_log.row_json", 0) for k, v in later.items()},
            "confirm_ok": bool(confirms) and all('"error"' not in c["c"] and "bad_request" not in c["c"] for c in confirms),
            "ok": bool(confirms) and all('"error"' not in c["c"] and "bad_request" not in c["c"] for c in confirms)
            and all(v["tables"].get("session_log.row_json", 0) == 0 for v in later.values()) and st["settled"] and st2["settled"]
            and not any(leftover.values()) and not any(shadow.values())}


async def m16(lab, mac, phone, rep):
    sid = await new_session(lab, mac)
    v = f"M16x{uuid.uuid4().hex[:5]}"
    await mac.req("chat.stream", {"text": f'#CALL test.slow {json.dumps({"value": v, "seconds": 60})}', "session_id": sid})
    await asyncio.sleep(6)
    started = [e for e in execs(lab.cloud) if e["tool"] == "test.slow" and e["args"].get("value") == v]
    t0 = time.monotonic()
    await mac.req("chat.cancel", {"session_id": sid})
    ev = []
    while time.monotonic() - t0 < 30:
        ev = [e for e in execs(lab.cloud) if e["tool"] == "test.slow" and e["args"].get("value") == v and e["event"] == "cancelled"]
        if ev:
            break
        await asyncio.sleep(1)
    return {"started_on_cloud": len(started), "cancelled_on_cloud": len(ev), "after_s": round(time.monotonic() - t0, 1), "ok": len(started) == 1 and len(ev) == 1}


async def sleepwake(lab, mac, phone, rep):
    sid = await new_session(lab, mac)
    v = f"SLx{uuid.uuid4().hex[:5]}"
    await mac.req("chat.stream", {"text": f'#CALL test.slow {json.dumps({"value": v, "seconds": 14})}', "session_id": sid})
    await asyncio.sleep(5)
    r1 = await lab.desktop("desktop.sleep")
    await asyncio.sleep(6)
    r2 = await lab.desktop("desktop.wake")
    st = await settle(lab, sid, timeout=150)
    for _ in range(40):
        ex = [e for e in execs(lab.cloud) if e["tool"] == "test.slow" and e["args"].get("value") == v]
        if any(e["event"] == "end" for e in ex):
            break
        await asyncio.sleep(1)
    await settle(lab, sid, timeout=60)
    final = {"mac_tool_msgs": lab.local.sql(f"SELECT name,substr(content,1,80) c FROM messages WHERE session_id='{sid}' AND role='tool' ORDER BY created_at")}
    ev = sorted(e["event"] for e in ex)
    return {"settled": st["settled"], "events": ev, **final, "sleep": str(r1)[:120], "wake": str(r2)[:120], "ok": st["settled"] and ev == ["end", "exec"]}


async def enc(lab, mac, phone, rep):
    """编码：CRLF、emoji、中文、组合字符、从右到左控制符。判定：Windows 库、云端库、发出的原文三者逐字一致；云端执行恰好一次且参数一致。"""
    sid = await new_session(lab, mac)
    tag = f"ENC{rep}x{uuid.uuid4().hex[:5]}"
    text = f"{tag} 编码\r\n第二行 😀 e\u0301 ✓ \u202e尾部\n#CALL test.cloud {json.dumps({'value': tag}, ensure_ascii=False)}"
    r = await asyncio.gather(mac.req("chat.stream", {"text": text, "session_id": sid}), return_exceptions=True)
    st = await settle(lab, sid)
    get = lambda n: [m["content"] for m in msgs(n, sid) if m["role"] == "user" and tag in m["content"]]  # noqa: E731
    w, c = get(lab.local), get(lab.cloud)
    ex = [e for e in execs(lab.cloud) if e["event"] == "exec" and e["args"].get("value") == tag]
    log = lab.local.logs()["serve.log"]
    bad_log = [x for x in log if "UnicodeEncodeError" in x or "UnicodeDecodeError" in x or "codec can't" in x]
    return {"ok": st["settled"] and w == c == [text] and len(ex) == 1 and not bad_log and not any(isinstance(x, Exception) for x in r),
            "win_equals_sent": w == [text], "cloud_equals_sent": c == [text], "cloud_exec": len(ex), "win_log_errors": bad_log[:3], "win_repr": [x[:60] for x in w], "settled": st["settled"]}


ART_NAMES = ["季度报告: 第3版?.md", "CON.md", "a<b>|c\"d.md", "尾点. ", "x" * 150 + ".md"]


async def artname(lab, mac, phone, rep):
    """云端产物文件名在 Windows 上不合法（: ? 保留名 CON 尾点 超长）：桌面端取回产物时不应该失败、也不应写到设备文件。判定：调用结果不是 error、Windows 库里有这条产物、文件真在工作区里。"""
    sid = await new_session(lab, mac)
    name = ART_NAMES[rep % len(ART_NAMES)]
    await mac.req("chat.stream", {"text": f"#CALL test.artifact {json.dumps({'value': name}, ensure_ascii=False)}", "session_id": sid})
    st = await settle(lab, sid)
    tool = lab.local.sql(f"SELECT substr(content,1,300) c FROM messages WHERE session_id='{sid}' AND role='tool' AND name='test.artifact' ORDER BY created_at")
    arts = lab.local.sql(f"SELECT artifact_id,path FROM artifacts WHERE session_id='{sid}'")
    ex = [e for e in execs(lab.cloud) if e["tool"] == "test.artifact"]
    return {"name": name, "settled": st["settled"], "tool": [t["c"] for t in tool], "win_artifacts": arts, "cloud_exec": len(ex),
            "ok": bool(tool) and all('"error"' not in t["c"] and "error" not in t["c"][:40] for t in tool) and len(arts) == 1}


async def crash(lab, mac, phone, rep):
    """桌面核被强杀（Windows 没有 SIGINT，taskkill /F = TerminateProcess，不走任何退出流程）时云端工具正跑：同目录同口重起后，云端调用不重复执行、两库收敛、没有卡死的待办行。"""
    sid = await new_session(lab, mac)
    v = f"CRx{uuid.uuid4().hex[:5]}"
    await mac.req("chat.stream", {"text": f'#CALL test.slow {json.dumps({"value": v, "seconds": 25})}', "session_id": sid})
    await asyncio.sleep(6)
    node = lab.local
    await mac.close()
    lab.mac.ctl("stop", "--home", node.home)
    await asyncio.sleep(3)
    t0 = time.monotonic()
    lab.mac.ctl("start", "--home", node.home, *lab.mac.python_args(), "--port", str(node.port))
    boot = round(time.monotonic() - t0, 1)
    lab.clients.remove(mac)
    mac2 = await lab.client(node, "n07-macui", "macos")
    st = await settle(lab, sid, timeout=180)
    await asyncio.sleep(30)
    ex = [e for e in execs(lab.cloud) if e["tool"] == "test.slow" and e["args"].get("value") == v]
    stuck = lab.local.sql("SELECT COUNT(*) n FROM pending_remote_calls WHERE state NOT IN ('done','detached')")[0]["n"] + lab.local.sql("SELECT COUNT(*) n FROM hybrid_inputs WHERE status IN ('pending','queued','running')")[0]["n"]
    st2 = await settle(lab, sid, timeout=60)
    tool = lab.local.sql(f"SELECT name,substr(content,1,120) c FROM messages WHERE session_id='{sid}' AND role='tool' ORDER BY created_at")
    res = {"settled": st["settled"] and st2["settled"], "cloud_events": sorted(e["event"] for e in ex), "stuck_rows": stuck, "restart_s": boot, "win_tool_msgs": tool,
           "ok": st["settled"] and st2["settled"] and sum(e["event"] == "exec" for e in ex) == 1 and stuck == 0}
    try:
        res["status"] = await lab.desktop("desktop.status")
    except Exception as e:  # noqa: BLE001
        res["status"] = repr(e)
    CRASH_CLIENT.append(mac2)
    return res


CRASH_CLIENT: list = []

SCEN = {"S1": s1, "S2": s2, "S3s": lambda *a: s3(*a, hold=3), "S3l": lambda *a: s3(*a, hold=68), "M25": m25, "M16": m16, "SLEEP": sleepwake, "ENC": enc, "ARTNAME": artname, "CRASH": crash}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cloud", default="daheng")
    ap.add_argument("--desk", default="mac")
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("names", nargs="+")
    ns = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    out = OUT / f"results-{ns.desk}-{ns.cloud}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    lab = await Lab.up(ns.cloud, ns.desk)
    bad = 0
    try:
        mac = await lab.client(lab.local, "n07-macui", "macos")
        phone = await lab.client(lab.cloud, "n07-phone", "android")
        for name in ns.names:
            reps = 1 if name == "M25" and ns.reps > 1 else ns.reps
            if name in ("SLEEP", "M16", "CRASH"):
                reps = min(ns.reps, 3)
            for i in range(reps):
                if CRASH_CLIENT:
                    mac = CRASH_CLIENT.pop()
                try:
                    r = await SCEN[name](lab, mac, phone, i)
                except Exception as e:  # noqa: BLE001
                    r = {"ok": False, "exception": repr(e)[:400]}
                line = {"scenario": name, "rep": i, "cloud": ns.cloud, **r}
                out.open("a", encoding="utf-8").write(json.dumps(line, ensure_ascii=False) + "\n")
                bad += not r.get("ok")
                if not r.get("ok"):  # 失败留两端节点日志，事后能看到当时 Core 里发生了什么
                    try:  # Mac 上送卡住时：看待送的行里哪些主键在云端已属于别的会话
                        pk = {"messages": "message_id", "approvals": "approval_id", "presentations": "presentation_id", "sessions": "session_id"}
                        clash = []
                        for l in lab.local.sql("SELECT l.lseq,l.session_id,l.tbl,l.row_json FROM session_log l LEFT JOIN session_log_ack a ON a.session_id=l.session_id WHERE l.lseq>COALESCE(a.upto,0) ORDER BY l.lseq LIMIT 60"):
                            k = pk.get(l["tbl"])
                            row = (json.loads(l["row_json"] or "{}").get("row") or json.loads(l["row_json"] or "{}").get("old") or {}) if k else {}
                            if k and row.get(k):
                                ex = lab.cloud.sql(f"SELECT session_id FROM {l['tbl']} WHERE {k}='{row[k]}'")
                                if ex and ex[0]["session_id"] != l["session_id"]:
                                    clash.append({"lseq": l["lseq"], "tbl": l["tbl"], "key": row[k], "mac_sid": l["session_id"], "cloud_sid": ex[0]["session_id"], "role": row.get("role"), "name": row.get("name")})
                        print("PK 冲突的待送行", json.dumps(clash[:5], ensure_ascii=False), flush=True)
                    except Exception as e:  # noqa: BLE001
                        print("冲突诊断失败", repr(e)[:200])
                    for n in (lab.local, lab.cloud):
                        try:
                            (OUT / f"fail-{name}-{i}-{n.name}.log.json").write_text(json.dumps(n.logs(), ensure_ascii=False)[-400000:], encoding="utf-8")
                        except Exception as e:  # noqa: BLE001
                            print("取日志失败", n.name, repr(e)[:200])
                print(name, i, "PASS" if r.get("ok") else "FAIL", json.dumps(r, ensure_ascii=False)[:300], flush=True)
                # 竞态后 Mac 可能被云端接管：重连并等回自己（不在判定里，只是给下一轮干净起点）
    finally:
        print(json.dumps(await lab.down(), ensure_ascii=False))
    print("RESULT", out, "fail", bad)
    return 1 if bad else 0


raise SystemExit(asyncio.run(main()))
