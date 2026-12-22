#!/usr/bin/env python3
# 从 design/mili/icon.png 生成 Android 各密度启动图标、应用内头像和自适应图标前景。
# 在仓库根目录运行 python3 android/gen_launcher_icons.py，需要 Pillow。
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / 'android/app/src/main/res'
SIZES = {'mdpi': 48, 'hdpi': 72, 'xhdpi': 96, 'xxhdpi': 144, 'xxxhdpi': 192}


def save(image: Image.Image, path: Path, size: int) -> None:
    path.parent.mkdir(exist_ok=True)
    image.resize((size, size), Image.Resampling.LANCZOS).save(path, optimize=True)


def main() -> None:
    icon = Image.open(ROOT / 'design/mili/icon.png').convert('RGB')
    for dpi, size in SIZES.items():
        save(icon, RES / f'mipmap-{dpi}/ic_launcher.png', size)
    save(icon, RES / 'drawable-nodpi/mili_icon.png', 256)

    # 只抠掉与边缘连通的奶白底，保留眼睛和羽毛的高光。
    mask = icon.getchannel('B').point(lambda b: 255 if b < 192 else 0)
    ImageDraw.floodfill(mask, (0, 0), 1)
    icon.putalpha(mask.point(lambda value: 0 if value == 1 else 255))
    # 108 dp 自适应图层的中央 72 dp 放完整图标，四周 18 dp 留给桌面视差。
    layer = Image.new('RGBA', (432, 432))
    layer.paste(icon.resize((288, 288), Image.Resampling.LANCZOS), (72, 72))
    save(layer, RES / 'drawable-xxxhdpi/ic_launcher_fg.png', 432)


if __name__ == '__main__':
    main()
