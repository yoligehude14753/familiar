# V1：导入数据写进 memory_items(source=import:...) 后，现有整理管线能否抽成 claim 并写进 USER.md / MEMORY.md。
# 跑：cd <repo>/core && uv run python ../.kiro/specs/personal-ai-muse/data-import/spike/v1_import_consolidate.py
# 需要：~/.pam/config.toml 里的模型 provider 可用（默认 heyi Qwen 隧道 18792）；数据目录用临时目录，不碰 ~/.pam 数据。
import asyncio, os, shutil, sys, tempfile
from pathlib import Path
from pam.app import App
from pam.config import load_config

SRC = os.environ.get("SRC", "import:wechat_bill:demo1")
ITEMS = [  # 解析器产出的聚合摘要（脱敏样例，非真实数据）
    "（导入·微信账单）2026-03 至 2026-08 外卖共 61 次，常点轻食沙拉和美式咖啡，下单时间多在 12:00–13:00 和 21:00 后",
    "（导入·微信账单）每月 1 日固定向「XX健身」付月卡，持续 6 个月",
    "（导入·微信账单）2026-07 有 3 笔成都的酒店与餐饮消费，集中在 07-12 至 07-15",
    "（导入·微信账单）每月给备注「妈妈」的联系人转账一次",
    "（导入·日历）每周二 19:30 重复日程「羽毛球」",
    "（导入·通讯录）分组「家人」3 人；公司字段最多的是「某科技公司」，共 14 人",
]

async def main():
    d = Path(tempfile.mkdtemp(prefix="pam-v1-"))
    shutil.copy(Path.home() / ".pam/config.toml", d / "config.toml")
    app = App(load_config(d))
    app.init()
    try:
        ids = [app.memory.append(t, source=SRC) for t in ITEMS]
        print("items:", len([i for i in ids if i]))
        res = await app.memory.consolidate("import")
        print("consolidate:", res if not isinstance(res, dict) else {k: res[k] for k in list(res)[:6]})
        rows = app.db.all("SELECT kind, status, source, text FROM memory_claims ORDER BY created_at")
        print(f"claims: {len(rows)}")
        for r in rows:
            print(f"  [{r['kind']}/{r['status']}] {r['text']}  <- {r['source']}")
        print("---- USER.md\n" + app.ws.read("USER.md"))
        print("---- MEMORY.md\n" + app.ws.read("MEMORY.md"))
    finally:
        app.close()
        if not os.environ.get("KEEP"):
            shutil.rmtree(d, ignore_errors=True)

asyncio.run(main())
