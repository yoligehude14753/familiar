# 探针：混合会话里出的审批卡在 Mac 上长什么样、能不能点（竞态 2 的前置）。不进验证清单，只用来摸现状。
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import Lab  # noqa: E402


async def main() -> None:
    lab = await Lab.up("daheng")
    try:
        mac = await lab.client(lab.local, "n07-macui", "macos")
        r = await mac.req("chat.stream", {"text": '#CALL test.cloud_ask {"value":"probe"}', "side": True})
        sid = r["session_id"]
        for _ in range(60):
            rows = lab.local.sql(f"SELECT approval_id,status,card,origin FROM approvals WHERE session_id='{sid}' AND audit=0")
            if rows:
                break
            await asyncio.sleep(0.5)
        print("rows", json.dumps(rows, ensure_ascii=False)[:600])
        lst = await mac.req("approvals.list", {"session_id": sid})
        print("list", json.dumps(lst, ensure_ascii=False)[:1500])
        aid = rows[0]["approval_id"]
        try:
            out = await mac.req("approval.decide", {"approval_id": aid, "decision": "allow_once"})
            print("decide", json.dumps(out, ensure_ascii=False)[-400:])
        except Exception as e:  # noqa: BLE001
            print("decide ERR", e)
        t0 = asyncio.get_event_loop().time()
        while asyncio.get_event_loop().time() - t0 < 70:
            st = lab.local.sql(f"SELECT status FROM approvals WHERE session_id='{sid}'")
            if st and st[0]["status"] != "pending":
                break
            await asyncio.sleep(1)
        print("waited", round(asyncio.get_event_loop().time() - t0, 1))
        print("msgs", lab.local.sql(f"SELECT role,substr(content,1,80) c FROM messages WHERE session_id='{sid}' ORDER BY created_at"))
        print("hi", lab.local.sql("SELECT * FROM hybrid_inputs"))
        print("mac approvals", lab.local.sql(f"SELECT approval_id,status,decision,decided_by FROM approvals WHERE session_id='{sid}'"))
        print("cloud exec", lab.cloud.logs()["exec.jsonl"])
    finally:
        print(await lab.down())


asyncio.run(main())
