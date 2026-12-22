# 临时 Core（还没起 serve）的数据目录里种「视频成果原地播放」验收用的聊天内容（docs/design/inline-video.md）：
#   ① 主动卡：一张做完的「卡点成片 24 秒」（H.264 + AAC 竖屏 1080x1920，传进来的 mp4），按钮〔打开〕；
#   ② 聊天里产品剪出的 15 秒版：一条消息带一串文件卡（成片 mp4 + scan.json / plan.md / verify.json / 署名.txt / README.md / 接触表.jpg / 说明.docx）；
#   ③ 对照：一条只有 docx 的消息（没有成片，不能折叠）；一条只有横屏 webm 的消息（横屏内嵌）。
# 只往传进来的临时目录写，不碰线上数据。媒体小文件由 ffmpeg 现生成（daheng 上有），不入库。
# 用法：python seed_inline_video.py <数据目录> <mp4 路径> <素材目录>   （环境变量同 core_proc.TempCore.env：PYTHONPATH 指到 core/src 和 diary/src）
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=120)


async def main(data_dir: str, mp4: str, media_dir: str) -> None:
    from pam.app import App
    from pam.conf.config import load_config

    media = Path(media_dir)
    media.mkdir(parents=True, exist_ok=True)
    cut15 = media / "成片15秒.mp4"  # 聊天里剪出的 15 秒版：竖屏 H.264，小码率
    ff("-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=25:duration=15", "-f", "lavfi", "-i", "sine=frequency=440:duration=15", "-shortest",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-b:v", "1500k", "-c:a", "aac", "-movflags", "+faststart", str(cut15))
    wide = media / "横屏样片.webm"
    ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=6", "-f", "lavfi", "-i", "sine=frequency=330:duration=6", "-shortest",
       "-c:v", "libvpx", "-b:v", "500k", "-c:a", "libvorbis", str(wide))
    sheet = media / "接触表.jpg"
    ff("-f", "lavfi", "-i", "testsrc2=size=1200x800:rate=1:duration=1", "-frames:v", "1", str(sheet))

    cfg = load_config(Path(data_dir))
    app = App(cfg)
    app.init()
    try:
        app.ws.flush()
        root = app.ws.root
        sid = app.session_store.main_session_id()

        def reg(rel: str, title: str, src: Path | None = None, text: str | None = None) -> dict:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if src is not None:
                shutil.copyfile(src, p)
            else:
                p.write_text(text or "", encoding="utf-8")
            return app.artifacts.register(rel, session_id=None, title=title)

        # ① 主动卡里的成片
        vid = reg("outputs/卡点成片/卡点成片-24秒.mp4", "卡点成片", src=Path(mp4))
        it = app.proactive_exits.post(exit="done", seen="相册里有一段新拍的视频", did="「卡点成片」：剪好了一支 24 秒的成片", button=("打开", "open"), topic="相册新视频",
                                      kind="event:message", why="来自：相册", artifact_id=vid["artifact_id"], payload={"test": True})
        app.proactive_exits.flush()

        def post_files(text: str, arts: list[dict]) -> dict:
            mid = app.session_store.post_agent_message(sid, text)
            pids = [app.presentations.create("file", app.artifacts.card(a), sid)["presentation_id"] for a in arts]
            app.presentations.attach_ids(pids, sid, mid)
            return {"message_id": mid, "n": len(arts)}

        # ② 一串文件卡：成片夹在过程文件中间（顺序同产品实际出的：先 scan / plan，后成片，再 verify / 署名 / README / 接触表 / 说明）
        d = "outputs/卡点成片-15秒版/"
        from docx import Document

        doc = Document()
        doc.add_heading("成片说明", level=1)
        doc.add_paragraph("素材来源、节拍、剪辑点。")
        docx_path = root / (d + "说明.docx")
        docx_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(docx_path)
        arts = [
            reg(d + "scan.json", "scan", text='{"clips": 12, "beats": 38}'),
            reg(d + "plan.md", "剪辑计划", text="# 剪辑计划\n\n- 0-3s 开场\n- 3-15s 卡点"),
            reg(d + "成片15秒.mp4", "卡点成片 15 秒版", src=cut15),
            reg(d + "verify.json", "verify", text='{"fps": 25, "ok": true}'),
            reg(d + "署名.txt", "署名", text="素材来自相册"),
            reg(d + "README.md", "README", text="# 说明\n\n过程文件。"),
            reg(d + "接触表.jpg", "接触表", src=sheet),
            app.artifacts.register((d + "说明.docx"), session_id=None, title="成片说明"),
        ]
        cut = post_files("剪好了，成片 15 秒版在下面。", arts)
        # ③ 对照：没有成片的一条（单个 docx）、只有横屏视频的一条
        only_doc = post_files("另外整理了一份报告。", [reg("outputs/报告/月度报告.md", "月度报告", text="# 月度报告\n\n正文。")])
        only_wide = post_files("横屏样片在这里。", [reg("outputs/样片/横屏样片.webm", "横屏样片", src=wide)])
        print(json.dumps({"card": {"item_id": it["item_id"], "artifact_id": vid["artifact_id"]}, "cut": cut, "only_doc": only_doc, "only_wide": only_wide}, ensure_ascii=False))
    finally:
        await app.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3]))
