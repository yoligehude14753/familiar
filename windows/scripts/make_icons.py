#!/usr/bin/env python3
# 从 design/mili/icon.png 生成 Windows / Linux 图标。加 --all 同步 Android、macOS、iOS、Web 和官网。
# 在仓库根目录运行 python3 windows/scripts/make_icons.py --all，需要 Pillow。
import argparse
import io
import struct
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / 'design/mili/icon.png'
OUT = HERE.parent / 'resources'
ICONS = OUT / 'icons'
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]
# Linux 侧要的尺寸：512 是主图（icon.png 与 hicolor/512x512），其余是桌面 / 任务栏 / 托盘各档
PNG_SIZES = [16, 24, 32, 48, 64, 128, 256, 512]


def rounded_icon(icon: Image.Image) -> Image.Image:
    # 桌面壳直接展示 PNG，保留透明圆角。iOS 和 Android 由系统裁切。
    mask = Image.new('L', icon.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, icon.width - 1, icon.height - 1),
                                           radius=round(icon.width * 0.224), fill=255)
    rounded = icon.copy()
    rounded.putalpha(mask)
    return rounded


def sync_icons(icon: Image.Image, rounded: Image.Image) -> None:
    tile = rounded.resize((824, 824), Image.Resampling.LANCZOS)
    mac = Image.new('RGBA', (1024, 1024))
    mac.paste(tile, (100, 100))  # 保留 macOS 图标原有的网格边距
    mac.save(ROOT / 'macos/Resources/AppIcon.icns')
    ios = ROOT / 'ios/Familiar/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png'
    icon.resize((1024, 1024), Image.Resampling.LANCZOS).save(ios, optimize=True)
    web = png_bytes(icon.resize((256, 256), Image.Resampling.LANCZOS))
    for path in ('web/public/mili/icon.png', 'site/public/_site/icon.png'):
        (ROOT / path).write_bytes(web)
    subprocess.run([sys.executable, str(ROOT / 'android/gen_launcher_icons.py')], check=True)


def bmp_entry(im: Image.Image) -> bytes:
    w, h = im.size
    header = struct.pack('<IiiHHIIiiII', 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    xor = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes('raw', 'BGRA')
    mask_row = ((w + 31) // 32) * 4  # AND 掩码全 0：透明靠 alpha
    return header + xor + b'\0' * (mask_row * h)


def png_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, 'PNG', optimize=True)
    return buf.getvalue()


def write_ico(path: Path, src: Image.Image) -> None:
    blobs = []
    for s in ICO_SIZES:
        im = src.resize((s, s), Image.Resampling.LANCZOS)
        blobs.append((s, png_bytes(im) if s >= 256 else bmp_entry(im)))
    head = struct.pack('<HHH', 0, 1, len(blobs))
    offset = len(head) + 16 * len(blobs)
    dirs, data = b'', b''
    for s, blob in blobs:
        dirs += struct.pack('<BBBBHHII', s % 256, s % 256, 0, 0, 1, 32, len(blob), offset + len(data))
        data += blob
    path.write_bytes(head + dirs + data)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--all', action='store_true', help='同时更新其他平台的 App 图标')
    icon = Image.open(SRC).convert('RGB')
    src = rounded_icon(icon)
    if parser.parse_args().all:
        sync_icons(icon, src)
    OUT.mkdir(exist_ok=True)
    write_ico(OUT / 'icon.ico', src)
    scaled = {s: src.resize((s, s), Image.Resampling.LANCZOS) for s in PNG_SIZES}
    for name, s in (('tray.png', 16), ('tray@2x.png', 32)):
        (OUT / name).write_bytes(png_bytes(scaled[s]))
    (OUT / 'icon.png').write_bytes(png_bytes(scaled[512]))
    ICONS.mkdir(exist_ok=True)
    for s in PNG_SIZES:
        (ICONS / f'{s}x{s}.png').write_bytes(png_bytes(scaled[s]))
    print(f'wrote {OUT / "icon.ico"} {ICO_SIZES}, tray.png, tray@2x.png, icon.png 512, icons/{",".join(f"{s}x{s}" for s in PNG_SIZES)}')


if __name__ == '__main__':
    main()
