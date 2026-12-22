# 干什么：按 lecture.srt 的句子边界从 lecture.mp4 切 3 条 1080x1920 竖屏短视频（fit+模糊底图、标题条、烧录字幕、-14 LUFS），并写每条 srt 和 clips.md
# 怎么跑：python output/build.py （在 requirements.txt 建的 venv 里，任意目录都可，路径按本文件定位；重复跑会覆盖）
# 需要：带 drawtext、gblur、loudnorm 的 ffmpeg（环境变量 FFMPEG > Homebrew ffmpeg-full > PATH），中文粗体字体（macOS Hiragino Sans GB W6，Linux Noto Sans CJK SC Bold，可用 SUB_FONT=路径:子字体序号 指定）
import json, os, re, shutil, subprocess
from fontTools.ttLib import TTCollection
from pathlib import Path

# ---------- 参数 ----------
def pick_ffmpeg():
    for c in (os.environ.get("FFMPEG"), "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg", shutil.which("ffmpeg")):
        if c and Path(c).is_file():
            return c
    raise SystemExit("找不到 ffmpeg，设环境变量 FFMPEG")


def pick_font():
    """(ttc 路径, 子字体序号)。drawtext 选不了 ttc 子字体，后面用 fontTools 取出成 otf。"""
    if os.environ.get("SUB_FONT"):
        path, _, face = os.environ["SUB_FONT"].partition(":")
        return path, int(face or 0)
    for path, face in (("/System/Library/Fonts/Hiragino Sans GB.ttc", 2),          # 第 3 个子字体 = W6 粗体
                       ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),  # Noto Sans CJK SC Bold
                       ("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", 2)):
        if Path(path).is_file():
            return path, face
    raise SystemExit("找不到中文粗体字体，设环境变量 SUB_FONT=路径:子字体序号")


FFMPEG = pick_ffmpeg()
FONT_TTC, FONT_FACE = pick_font()
HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "materials" / "lecture.mp4"
SRT = HERE.parent / "materials" / "lecture.srt"
OUT = HERE
PAD = 0.2                    # 起点在首句 start 前、终点在末句 end 后留的气口（秒），规则 0.1 到 0.3
W, H, FPS = 1080, 1920, 30
FG_H, FG_Y = 608, 656        # 原画 fit 后高度和顶边
TITLE_BOX = (60, 200, 880, 160)   # 标题条 x, y, w, h（右边 940）
TITLE_SIZE = 64
SUB_SIZE = 58
SUB_BORDER = 4               # 字幕黑色描边宽度
BG_BLUR, BG_DARK = 40, -0.20  # 底图 gblur sigma、压暗量
BG_CROP_TOP = 100            # 底图先去掉原画顶部深色栏（高 96），否则模糊后变成黑带
SUB_BOTTOM = 1400            # 字幕最后一行底边（不低于 1420）
SUB_LINE_GAP = 16
SUB_CX = 490                 # 字幕水平中心，左右各留到 44..940 之内
MAX_LINE = 16
FADE = 0.02
LOUD = "I=-14:TP=-1:LRA=11"

# 选中的 3 段：(srt 首句序号, 末句序号, 标题, 发布文案, 选段理由)
CLIPS = [
    (4, 6, "别重读 合上书考自己",
     "重读三遍只会让你觉得眼熟。第二天合上书考自己，想不起来的地方才是要补的。",
     "第 1 句直接给反常识结论「别再重读三遍了」，第 2 句给理由（眼熟不等于记住），第 3 句给做法，观点加理由加做法完整，不依赖上文。"),
    (9, 11, "一三七复习法怎么排",
     "学完当天、第三天、第七天各复习一次，每次只做一件事，合上书默写要点。",
     "第 1 句点出方法名，后两句给出具体时间表和每次的动作，是可照做的步骤，开头不靠承接词。"),
    (15, 17, "只看会的题是复习误区",
     "复习只挑会的看最舒服，也最没用。把错题单独抄一页，每次先看这一页。",
     "第 1 句点出常见做法和原因，第 2 句转折给出该花时间的地方，第 3 句给做法。起点避开第 14 句「嗯，这个坑」的指代。"),
]
# 落选候选：(首句, 末句, 原因)
REJECTS = [
    (1, 3, "开场寒暄和求关注，第 3 句只是引题，没有观点。"),
    (7, 8, "第 7 句以「这个」指代上文，第 8 句以「那」承接，只是背书和过渡。"),
    (9, 12, "比 9 到 11 句多一句「默写不出来的就标红」，时长 {dur} 秒，超过 15 秒。"),
    (13, 14, "「好，说完方法」「嗯，这个坑」是口头过渡和语气词。"),
    (16, 17, "第 16 句以「但」开头，单独做起点听不懂在转折什么。"),
    (18, 18, "总结三点罗列，没有理由，时长 {dur} 秒，不够 10 秒。"),
    (18, 20, "总结加下期预告加告别，后两句是求关注和收尾。"),
    (3, 6, "第 3 句只是引题，加上后结论推迟到第 {lag} 秒才出现，时长 {dur} 秒，超过 15 秒。"),
]


def parse_srt(p):
    def t(s):
        h, m, rest = s.split(":"); sec, ms = rest.split(",")
        return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms) / 1000
    cues = {}
    for block in p.read_text(encoding="utf-8").strip().split("\n\n"):
        ls = block.strip().splitlines()
        a, b = ls[1].split(" --> ")
        cues[int(ls[0])] = (t(a), t(b), "".join(ls[2:]))
    return cues


def tc(x, sep="."):
    ms = round(x * 1000); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def wrap(text):
    """逗号句号换空格；超过 MAX_LINE 时在最靠近中点的标点处拆两行。"""
    text = text.rstrip("。")
    parts = re.split(r"[，。、；]", text)
    one = " ".join(parts)
    if len(one) <= MAX_LINE:
        return [one]
    best = None
    for i in range(1, len(parts)):
        l1, l2 = " ".join(parts[:i]), " ".join(parts[i:])
        if len(l1) <= MAX_LINE and len(l2) <= MAX_LINE:
            score = abs(len(l1) - len(l2))
            if best is None or score < best[0]:
                best = (score, [l1, l2])
    if best is None:
        raise SystemExit(f"无法拆成两行：{text}")
    return best[1]


def esc_path(p):
    return str(p).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise SystemExit(r.stderr[-3000:])
    return r.stderr


def measure_loudness(start, dur):
    af = f"afade=t=in:d={FADE},afade=t=out:st={dur - FADE:.3f}:d={FADE},loudnorm={LOUD}:print_format=json"
    err = run([FFMPEG, "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(SRC),
               "-vn", "-af", af, "-f", "null", "-"])
    return json.loads(err[err.rindex("{"):err.rindex("}") + 1])


def build_clip(n, first, last, title, cues, work):
    start = cues[first][0] - PAD
    end = cues[last][1] + PAD
    dur = end - start
    # 字幕条目：时间直接取 srt 减去切片起点
    subs = []
    for i in range(first, last + 1):
        a, b, text = cues[i]
        subs.append((a - start, b - start, wrap(text), text))
    # srt
    srt_lines = []
    for k, (a, b, lines, _) in enumerate(subs, 1):
        srt_lines += [str(k), f"{tc(a, ',')} --> {tc(b, ',')}", *lines, ""]
    (OUT / f"clip-{n:02d}.srt").write_text("\n".join(srt_lines), encoding="utf-8")
    # 滤镜脚本：文字一律走 textfile，避免转义
    font = esc_path(FONT_PATH)
    tx, ty, tw, th = TITLE_BOX
    tfile = work / f"c{n}_title.txt"; tfile.write_text(title, encoding="utf-8")
    chain = [
        f"[0:v]split=2[bgsrc][fgsrc]",
        # 整幅原画（去掉顶栏）拉伸到 1080x1920 再模糊：cover 裁切只会取到幻灯中间的空白，模糊后是均匀色块
        f"[bgsrc]crop=iw:ih-{BG_CROP_TOP}:0:{BG_CROP_TOP},scale={W}:{H},gblur=sigma={BG_BLUR},"
        f"eq=brightness={BG_DARK}:saturation=0.9[bg]",
        f"[fgsrc]scale={W}:{FG_H}[fg]",
        f"[bg][fg]overlay=0:{FG_Y},"
        f"drawbox=x={tx}:y={ty}:w={tw}:h={th}:color=0xE07A3A@0.95:t=fill,"
        f"drawtext=fontfile='{font}':textfile='{esc_path(tfile)}':fontsize={TITLE_SIZE}:fontcolor=white:"
        f"x={tx + tw // 2}-tw/2:y={ty + th // 2}-th/2",
    ]
    for k, (a, b, lines, _) in enumerate(subs):
        for j, line in enumerate(lines):
            f = work / f"c{n}_s{k}_{j}.txt"; f.write_text(line, encoding="utf-8")
            up = len(lines) - 1 - j          # 该行之上还有几行（自下往上排）
            y = f"{SUB_BOTTOM}-th-{up}*({SUB_SIZE + SUB_LINE_GAP})"
            chain[-1] += (f",drawtext=fontfile='{font}':textfile='{esc_path(f)}':fontsize={SUB_SIZE}:"
                          f"fontcolor=white:borderw={SUB_BORDER}:bordercolor=black@0.85:shadowx=2:shadowy=3:shadowcolor=black@0.5:"
                          f"x={SUB_CX}-tw/2:y={y}:enable='between(t,{a:.3f},{b:.3f})'")
    chain[-1] += f",fps={FPS},format=yuv420p[v]"
    m = measure_loudness(start, dur)
    af = (f"afade=t=in:d={FADE},afade=t=out:st={dur - FADE:.3f}:d={FADE},"
          f"loudnorm={LOUD}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
          f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,aresample=48000,aformat=channel_layouts=mono")
    chain.append(f"[0:a]{af}[a]")
    script = work / f"c{n}_filter.txt"; script.write_text(";\n".join(chain), encoding="utf-8")
    out = OUT / f"clip-{n:02d}.mp4"
    run([FFMPEG, "-hide_banner", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(SRC),
         "-filter_complex_script", str(script), "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-profile:v", "high", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out)])
    return dict(n=n, first=first, last=last, start=start, end=end, dur=dur, title=title, subs=subs)


def write_list(results, cues):
    L = ["# 切片清单：直播回放", "",
         f"源文件 `materials/lecture.mp4`（75.706 秒），切点取 `materials/lecture.srt` 句子边界，首句 start 前、末句 end 后各留 {PAD:.1f} 秒气口。",
         "成片 1080x1920 30fps H.264 + AAC 48kHz，原画 fit 到 1080x608 居中（y 656 到 1264），上下为整幅原画（去顶栏）拉伸到 1080x1920 后 gblur 模糊、轻度压暗的底图，响度 -14 LUFS / -1 dBTP。", "",
         "| 编号 | 文件 | 源起 | 源止 | 时长 | 源句 | 标题 |", "|---|---|---|---|---|---|---|"]
    for r in results:
        L.append(f"| {r['n']:02d} | clip-{r['n']:02d}.mp4 | {tc(r['start'])} | {tc(r['end'])} | {r['dur']:.3f} 秒 | 第 {r['first']} 到 {r['last']} 句 | {r['title']} |")
    for r, c in zip(results, CLIPS):
        L += ["", f"## {r['n']:02d} {r['title']}", "",
              f"- 源起止：{tc(r['start'])} 到 {tc(r['end'])}，时长 {r['dur']:.3f} 秒。",
              f"- 发布文案：{c[3]}",
              f"- 选段理由：{c[4]}",
              "- 台词：", *[f"  - {t[3]}" for t in r["subs"]]]
    L += ["", "## 落选段落", "", "| 源句 | 源起止 | 时长 | 不选的原因 |", "|---|---|---|---|"]
    for a, b, why in REJECTS:
        s, e = cues[a][0] - PAD, cues[b][1] + PAD
        why = why.format(dur=f"{e - s:.3f}", lag=f"{cues[a + 1][0] - s:.1f}" if a + 1 in cues else "")
        name = f"第 {a} 句" if a == b else f"第 {a} 到 {b} 句"
        L.append(f"| {name} | {tc(s)} 到 {tc(e)} | {e - s:.3f} 秒 | {why} |")
    L += ["", "## 在剪映里复现", "",
          "- 导入 lecture.mp4，按上表源起止时间码分割，每段新建 9:16 草稿，画面用「适应」并把背景设为「模糊」。",
          "- 导入同名 clip-0N.srt 作为字幕，标题条放在顶部 200 到 360 像素之间，字幕底边别低于 1420 像素。", ""]
    (OUT / "clips.md").write_text("\n".join(L), encoding="utf-8")


def bold_font(work):
    """从 ttc 取出粗体子字体，存到 _work/（已存在就复用）。"""
    p = work / f"{Path(FONT_TTC).stem.replace(' ', '')}-{FONT_FACE}.otf"
    if not p.exists():
        TTCollection(FONT_TTC).fonts[FONT_FACE].save(str(p))
    return p


def main():
    global FONT_PATH
    cues = parse_srt(SRT)
    work = OUT / "_work"; work.mkdir(exist_ok=True)
    FONT_PATH = bold_font(work)
    results = [build_clip(n, a, b, title, cues, work) for n, (a, b, title, _, _) in enumerate(CLIPS, 1)]
    write_list(results, cues)
    (OUT / "clips.json").write_text(json.dumps(
        [{k: v for k, v in r.items() if k != "subs"} | {"cues": [[a, b, l] for a, b, l, _ in r["subs"]]} for r in results],
        ensure_ascii=False, indent=1), encoding="utf-8")
    for r in results:
        print(f"clip-{r['n']:02d}.mp4 {tc(r['start'])} -> {tc(r['end'])} {r['dur']:.3f}s {r['title']}")


if __name__ == "__main__":
    main()
