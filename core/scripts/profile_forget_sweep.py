#!/usr/bin/env python3
# 干什么：在数据副本上量一次「记忆页删一条」连带清理（forget.cascade → forget_run.run）各段的耗时：每条 SQL 的取数时间、每层逐行比对的时间。只读：不写库。
# 怎么跑：cd core && uv run --frozen python scripts/profile_forget_sweep.py <数据目录> <claim_id>
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> None:
    data, cid = sys.argv[1], sys.argv[2]
    os.environ["PAM_HOME"] = data
    from pam.app import App
    from pam.conf.config import load_config
    from pam.mem.forget import pol
    from pam.base.textsim import overlap
    from pam.mem import forget_run, history_loop
    from pam.tools.skills import skills

    cfg = load_config(Path(data))
    cfg.relay_auto = False
    app = App(cfg, llm=None)
    app.init()
    f = app.forget
    r = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))
    target = r["text"]
    thr = pol("forget.claim_overlap", 0.5)
    t = time.monotonic()
    msgs = f._chat_like(target, pol("forget.chat_overlap", 0.5))
    print(f"_chat_like {time.monotonic() - t:.2f}s msgs={len(msgs)}")
    t = time.monotonic()
    claims = app.db.all("SELECT claim_id, text, quote, source_message_id FROM memory_claims WHERE status!='forgotten'")
    hit = [x for x in claims if (x["text"] and overlap(x["text"], target) >= thr) or (x["quote"] and overlap(x["quote"], target) >= thr)
           or (x["source_message_id"] and x["source_message_id"] in msgs)]
    chain = f._claim_chain({x["claim_id"] for x in hit})
    texts = [x["text"] for x in hit if x["text"]] + [target]
    print(f"claims match {time.monotonic() - t:.2f}s hit={len(hit)} chain={len(chain)} texts={len(texts)}")

    real_all, real_write = app.db.all, app.db.write
    log: list = []
    state = {"t": time.monotonic(), "sql": None}

    def timed_all(sql, args=()):
        now = time.monotonic()
        if state["sql"]:
            log.append(("python", state["sql"], now - state["t"]))
        t0 = time.monotonic()
        rows = real_all(sql, args)
        log.append(("fetch", sql[:70], time.monotonic() - t0, len(rows)))
        state["t"], state["sql"] = time.monotonic(), sql[:70]
        return rows

    class NoWrite:
        def __enter__(self):
            class C:
                def execute(self, *a, **k): pass
                def executemany(self, *a, **k): pass
            return C()

        def __exit__(self, *a):
            return False

    app.db.all = timed_all
    app.db.write = lambda: NoWrite()
    app.db.kv_set = lambda *a, **k: None
    t = time.monotonic()
    skills.forget = lambda app, scope, cx=None: {}  # 技能文件、拉进来的目标会动文件和会话：这里只量数据库的段
    history_loop.drop_pulled_goal = lambda app, g: False
    try:
        forget_run.run(app, forget_run.make_scope(app, (), texts=texts, chain=chain, fence=f._sources(chain) | msgs))
    except Exception as e:  # noqa: BLE001  末尾几层（分组、人物）会写库，桩住的写会让它们抛错：前面的计时照样有效
        print("sweep 中途停下：", type(e).__name__, e)
    total = time.monotonic() - t
    if state["sql"]:
        log.append(("python", state["sql"], time.monotonic() - state["t"]))
    for e in sorted(log, key=lambda e: -e[2])[:15]:
        print(f"{e[2]:8.2f}s {e[0]:6} {e[1]} {e[3] if len(e) > 3 else ''}")
    print(f"sweep total {total:.1f}s")


if __name__ == "__main__":
    main()
