# 动态无限流真跑：临时 PAM_HOME + 真实公开源 + heyi Qwen，采一轮、连刷 N 批，打印每张卡（来源 / 选题 / 导语 / 附件）与耗时；跑完删临时目录。
# 第一批从空池开始（量冷启动首屏耗时），之后每批前等 2 s 让后台导语跟上。
# 运行：cd core && uv run python scripts/feed_stream_live.py [批数，默认 10] [--brief "动态指令"] [--keep]
# 需要：heyi Qwen 隧道 127.0.0.1:18792（PAM_DEV_PROVIDERS=1 时的默认配置，本脚本自动设）；本机能直连 36氪 / B 站等源（HN、xkcd、Wikimedia 走境外，失败就跳过）
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from pam.app import App

os.environ.setdefault("PAM_DEV_PROVIDERS", "1")  # 临时数据目录用开发机的模型隧道（pam.config.DEV_PROVIDERS_TOML）

ap = argparse.ArgumentParser()
ap.add_argument("batches", nargs="?", type=int, default=10)
ap.add_argument("--brief", default="AI 与大模型、编程工具、硬件与 3D 打印、互联网公司动态；不要融资快讯和标题党。")
ap.add_argument("--keep", action="store_true")
args = ap.parse_args()


async def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pam-stream-"))
    app = App.open(str(tmp))
    try:
        app.modules.set("feed_stream", True)
        app.feed.set_prompt(args.brief)
        have: list[str] = []
        for b in range(args.batches):
            t1 = time.time()
            out = await app.feed_stream.next(have)
            if not out["units"] and app.feed_stream.harvesting():
                await asyncio.sleep(10)
                out = await app.feed_stream.next(have)
            if not out["units"]:
                print(f"第 {b + 1} 批：空（done={out['done']}）")
                break
            if b == 0:
                print("冷启动采集：", json.dumps(app.db.one("SELECT output FROM workflow_steps WHERE step='fetch' ORDER BY rowid DESC LIMIT 1")["output"], ensure_ascii=False)[:400])
            print(f"\n== 第 {b + 1} 批 {time.time() - t1:.1f}s，池里还剩 {out['pool']}")
            for u in out["units"]:
                h = app.db.one("SELECT source, use, priority, reason FROM harvest_items WHERE unit_id=?", (u["unit_id"],)) or \
                    app.db.one("SELECT 'AI 生成' AS source, kind AS use, priority, json_extract(card,'$.why_did_i_see_this') AS reason FROM gen_cards WHERE unit_id=?", (u["unit_id"],))
                att = json.loads(u["attachment"]) if u.get("attachment") else {}
                print(f"- [{h['source']}·{h['use']}·{h['priority']:.1f}] {u['beat']}｜{u['title']}  {att.get('kind', '')}")
                print(f"    {u['body_md']}")
                print(f"    为什么：{u['why_did_i_see_this'] or '（空）'}｜选题理由：{h['reason']}")
                app.feed.seen(u["unit_id"], 1500)
            have += [u["unit_id"] for u in out["units"]]
        if app.feed_stream._harvest and not app.feed_stream._harvest.done():  # 生成卡在搜集卡之后做：等这一轮做完再刷一次
            await app.feed_stream._harvest
        out = await app.feed_stream.next(have)
        print(f"\n== 后台一轮做完后再刷：{len(out['units'])} 张")
        for u in out["units"]:
            print(f"- [{u['origin']}] {u['beat']}｜{u['title']}\n    {u['body_md'][:400]}\n    为什么：{u['why_did_i_see_this']}｜来源：{json.loads(u['sources'] if isinstance(u['sources'], str) else json.dumps(u['sources']))[:1]}")
        have += [u["unit_id"] for u in out["units"]]
        print(f"\n共 {len(have)} 张，不重复 {len(set(have))}")
        for row in app.db.all("SELECT state, COUNT(*) n FROM harvest_items GROUP BY state"):
            print(f"  {row['state']}: {row['n']}")
        g = app.db.all("SELECT kind, state FROM gen_cards")
        print(f"生成卡 {len(g)} 张：", ", ".join(f"{x['kind']}/{x['state']}" for x in g), "｜下发里占比", f"{sum(1 for _ in g if _['state'] == 'delivered')}/{len(have)}")
        for x in app.db.all("SELECT step, substr(output,1,300) o FROM workflow_steps WHERE step LIKE 'gen_%' OR step LIKE 'chart_check%'"):
            print("  ", x["step"], x["o"])
        return 0
    finally:
        await app.close()
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print("保留", tmp)


raise SystemExit(asyncio.run(main()))
