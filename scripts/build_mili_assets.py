# 将 mili 交付包的原始 PNG 和花纹转为五帧透明图集及衣橱方样。
# 用法：python3 scripts/build_mili_assets.py ~/Downloads/Familiar-mili-Handoff
# 依赖：Python 3.10+、支持 WebP 的 Pillow 10+。
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

from PIL import Image

OUTPUT = Path(__file__).resolve().parents[1] / 'web/public/mili'
QUALITY = 88
SWATCH_SIZE = 128
# 密集花纹只采中央一部分，保证小尺寸仍能看清图案。
PATTERN_SCALE = {'03-sprinkles': 0.83, '05-stars': 0.93, '06-plaid': 0.88,
                 '07-crayon': 0.92, '10-leopard': 0.68, '12-new-year': 0.52}


def swatch(source: Path, outfit: str) -> None:
    if outfit in ('00-white', '01-bare'):
        with Image.open(source / '03-Frames' / outfit / '00-idle/0.png') as img:
            tile = img.crop((114, 221, 222, 329))
    else:
        with Image.open(source / '04-Patterns' / f'{outfit}.jpg') as img:
            size = round(min(img.size) * PATTERN_SCALE.get(outfit, 1))
            x, y = (img.width - size) // 2, (img.height - size) // 2
            tile = img.crop((x, y, x + size, y + size))
    tile.resize((SWATCH_SIZE, SWATCH_SIZE), Image.Resampling.LANCZOS).save(
        OUTPUT / 'swatch' / f'{outfit}.webp', quality=92
    )


def main() -> None:
    parser = argparse.ArgumentParser(description='转换 mili 交付包的角色动效和衣橱花纹。')
    parser.add_argument('source', type=Path, help='Familiar-mili-Handoff 目录')
    source = parser.parse_args().source.expanduser()
    manifest = source / '06-Dev/motion.json'
    motion = json.loads(manifest.read_bytes())
    width, height = motion['width'], motion['height']
    (OUTPUT / 'swatch').mkdir(parents=True, exist_ok=True)
    (OUTPUT / 'motion.json').write_text(manifest.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')
    for outfit in motion['outfits']:
        (OUTPUT / outfit).mkdir(exist_ok=True)
        swatch(source, outfit)

    def write_strip(pair: tuple[str, str]) -> None:
        outfit, action = pair
        # 保留全部透明边距，图集按原帧号排列。往返播放和时长由 motion.json 控制。
        strip = Image.new('RGBA', (width * 5, height))
        for frame in range(5):
            path = source / '03-Frames' / outfit / action / f'{frame}.png'
            with Image.open(path) as img:
                if img.size != (width, height) or img.mode != 'RGBA':
                    raise ValueError(f'{path}: {img.size} {img.mode}')
                strip.paste(img, (frame * width, 0))
        strip.save(OUTPUT / outfit / f'{action}.webp', quality=QUALITY)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_strip, product(motion['outfits'], motion['states'])))


if __name__ == '__main__':
    main()
