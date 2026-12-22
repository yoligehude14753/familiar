# 临时 Core（还没起 serve）的数据目录里种一批「产物预览页」布局验收用的产物：竖 / 横视频、竖 / 横 / 小 / 超宽 / 超长图片、长文本、markdown、代码、网页、PDF，
# 给 preview_layout_browser.py 用。只往传进来的临时目录写，不碰线上数据。媒体文件由 ffmpeg 现生成（daheng 上有），不入库。
# 用法：python seed_preview_layout.py <数据目录> <素材目录>   （环境变量同 core_proc.TempCore.env：PYTHONPATH 指到 core/src 和 diary/src）
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=120)


def make_media(d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    def video(key: str, w: int, h: int, codec: list[str], ext: str) -> None:
        p = d / f"{key}.{ext}"
        # testsrc2 带网格和时间码，一眼能看出有没有被裁；音轨让原生控件里有音量键
        ff("-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=25:duration=6", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-shortest", *codec, str(p))
        out[key] = p

    vp9 = ["-c:v", "libvpx", "-b:v", "600k", "-c:a", "libvorbis"]
    h264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-c:a", "aac"]
    video("video_916", 1080, 1920, vp9, "webm")
    video("video_169", 1920, 1080, vp9, "webm")
    video("video_916_mp4", 1080, 1920, h264, "mp4")  # 同线上「卡点成片」：H.264 + AAC，竖屏 1080x1920；浏览器不带 H.264 时测试里跳过这一条

    def image(key: str, w: int, h: int, ext: str = "png") -> None:
        p = d / f"{key}.{ext}"
        ff("-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=1:duration=1", "-frames:v", "1", str(p))
        out[key] = p

    image("image_916", 1080, 1920)
    image("image_169", 1920, 1080)
    image("image_small", 200, 120)
    image("image_pano", 4000, 600)
    image("image_tall", 600, 4000)
    return out


def make_pdf(p: Path) -> None:
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        None,
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    stream = b"BT /F1 28 Tf 72 760 Td (PDF preview layout fixture) Tj ET\n" + b"".join(b"BT /F1 12 Tf 72 %d Td (line %d) Tj ET\n" % (720 - i * 18, i) for i in range(30))
    objs[3] = b"<</Length %d>>\nstream\n" % len(stream) + stream + b"endstream"
    buf, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(buf))
        buf += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(buf)
    buf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    buf += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    p.write_bytes(buf)


async def main(data_dir: str, media_dir: str) -> None:
    from pam.app import App
    from pam.conf.config import load_config

    media = make_media(Path(media_dir))
    cfg = load_config(Path(data_dir))
    app = App(cfg)
    app.init()
    try:
        app.ws.flush()
        root = app.ws.root
        out = root / "outputs" / "preview-layout"
        out.mkdir(parents=True, exist_ok=True)
        arts: dict[str, dict] = {}

        def reg(key: str, name: str, title: str, src: Path | None = None, text: str | bytes | None = None) -> None:
            p = out / name
            if src is not None:
                shutil.copyfile(src, p)
            elif isinstance(text, bytes):
                p.write_bytes(text)
            else:
                p.write_text(text or "", encoding="utf-8")
            a = app.artifacts.register(p.relative_to(root).as_posix(), session_id=None, title=title)
            arts[key] = {"artifact_id": a["artifact_id"], "title": title}

        reg("video_916", "卡点成片-竖屏.webm", "卡点成片 竖屏 9:16", media["video_916"])
        reg("video_169", "横屏视频.webm", "横屏视频 16:9", media["video_169"])
        reg("video_916_mp4", "卡点成片-24秒.mp4", "卡点成片 24秒", media["video_916_mp4"])
        reg("image_916", "竖图.png", "竖图 9:16", media["image_916"])
        reg("image_169", "横图.png", "横图 16:9", media["image_169"])
        reg("image_small", "小图.png", "小图 200x120", media["image_small"])
        reg("image_pano", "超宽图.png", "超宽图 4000x600", media["image_pano"])
        reg("image_tall", "超长图.png", "超长图 600x4000", media["image_tall"])
        reg("text_long", "长文本.txt", "长文本", text="\n".join(f"第 {i} 行：这是用来检查长文本预览是否居中、是否能滚动到底的一行文字，故意写得长一些以便换行 {'字' * (i % 40)}" for i in range(1, 401)))
        reg("md_long", "长文档.md", "长文档 markdown", text="# 长文档\n\n" + "\n\n".join(f"## 第 {i} 节\n\n这一节的正文，用来撑高页面。**加粗**、`code`、[链接](https://example.com)。" for i in range(1, 80)))
        reg("code_wide", "宽代码.py", "宽代码 py", text="\n".join(f"print({'1234567890' * 14}, {i})  # 一行很长很长的代码用来检查横向滚动只发生在代码块里" for i in range(1, 120)))
        reg("html_page", "网页.html", "网页 html", text="<!doctype html><html><body style='margin:0;font-family:system-ui;background:#dfe9ff'><h1 style='margin:0;padding:24px'>HTML 预览布局</h1><div style='height:1600px;background:linear-gradient(#dfe9ff,#ffd9d9)'>长页面，页内自己滚动</div></body></html>")
        pdf = out / "文档.pdf"
        make_pdf(pdf)
        a = app.artifacts.register(pdf.relative_to(root).as_posix(), session_id=None, title="PDF 文档")
        arts["pdf"] = {"artifact_id": a["artifact_id"], "title": "PDF 文档"}
        print(json.dumps(arts, ensure_ascii=False))
    finally:
        await app.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
