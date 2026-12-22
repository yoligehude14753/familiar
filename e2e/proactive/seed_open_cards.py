# 临时 Core（还没起 serve）的数据目录里种两张「做完的」主动卡：一份文档产物（docx）、一份视频产物（mp4），各自挂在 proactive_exits 上，
# 给 card_open_browser.py 点〔打开〕用。只往传进来的临时目录写，不碰线上数据。
# 用法：python seed_open_cards.py <数据目录> <mp4 路径>   （环境变量同 core_proc.TempCore.env：PYTHONPATH 指到 core/src 和 diary/src）
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path


async def main(data_dir: str, mp4: str) -> None:
    from pam.app import App
    from pam.conf.config import load_config

    cfg = load_config(Path(data_dir))
    app = App(cfg)
    app.init()
    try:
        app.ws.flush()
        root = app.ws.root
        # 文档产物：形状同线上那份「景田桶装水下单候选」（标题 + 段落 + 加粗列表项）
        from docx import Document

        d = Document()
        d.add_heading("景田桶装水下单候选", level=1)
        d.add_paragraph("这份文件整理了美团上景田桶装水的上次购买记录和待确认事项。")
        d.add_heading("上次购买记录", level=2)
        for k, v in (("商品", "景田桶装水（18.9L）"), ("价格", "¥16.5/件")):
            p = d.add_paragraph(style="List Bullet")
            p.add_run(k).bold = True
            p.add_run("：" + v)
        out = root / "goals" / "完成美团桶装水下单" / "files"
        out.mkdir(parents=True, exist_ok=True)
        doc_path = out / "景田桶装水下单候选.docx"
        d.save(doc_path)
        doc = app.artifacts.register(doc_path.relative_to(root).as_posix(), session_id=None, title="景田桶装水下单候选")
        # 视频产物：卡点成片（H.264 + AAC，竖屏 1080x1920）
        vdir = root / "outputs" / "卡点成片"
        vdir.mkdir(parents=True, exist_ok=True)
        vid_path = vdir / "卡点成片-24秒.mp4"
        shutil.copyfile(mp4, vid_path)
        vid = app.artifacts.register(vid_path.relative_to(root).as_posix(), session_id=None, title="卡点成片")
        ex = app.proactive_exits
        cards = {}
        for name, art, topic, seen, did in (
            ("doc", doc, "家里水快喝完", "微信·LL 刚说：家里水快喝完了", "「景田桶装水下单候选」：整理了一份候选清单"),
            ("video", vid, "相册新视频", "相册里有一段新拍的视频", "「卡点成片」：剪好了一支 24 秒的成片"),
            ("orphan", doc, "另一张指向同一份文档的卡", "又一条消息", "「景田桶装水下单候选」：这张卡的记录之后会被删掉（模拟记录丢了 / 收掉了）"),
        ):
            it = ex.post(exit="done", seen=seen, did=did, button=("打开", "open"), topic=topic, kind="event:message", why="来自：别人发来的消息 · 微信",
                         artifact_id=art["artifact_id"], payload={"test": True})
            ex.flush()
            cards[name] = {"item_id": it["item_id"], "artifact_id": art["artifact_id"]}
        print(json.dumps(cards, ensure_ascii=False))
    finally:
        await app.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
