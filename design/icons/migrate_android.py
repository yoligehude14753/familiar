#!/usr/bin/env python3
# 干什么：把 Android 源码里的 Material Icons.*（Outlined/Filled/AutoMirrored）换成 FamiliarIcons.*，并删掉不再用的 icons import（幂等）。
# 怎么跑：python3 design/icons/migrate_android.py [文件...]；不带参数时处理 android/app/src/main/java 下全部 .kt。
# 需要：Python 3.9+；对应关系见下面 MAP，也写在 docs/design/icons.md「迁移对照」里。
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'android/app/src/main/java'

# Material 名 → FamiliarIcons 属性（按语义对齐 web 的概念名）
MAP = {
    'ChatBubbleOutline': 'chat', 'Forum': 'side', 'AutoAwesome': 'feed', 'RssFeed': 'feed', 'Lightbulb': 'idea',
    'Flag': 'goal', 'Inventory': 'artifact', 'Inventory2': 'artifact', 'MenuBook': 'diary', 'Notes': 'diary',
    'Menu': 'menu', 'MoreHoriz': 'more', 'MoreVert': 'moreVertical', 'Settings': 'settings', 'Search': 'search',
    'SearchOff': 'searchOff', 'History': 'history', 'Edit': 'compose', 'Add': 'plus', 'Close': 'close',
    'Check': 'check', 'ArrowBack': 'back', 'KeyboardArrowRight': 'chev', 'ChevronRight': 'chev',
    'KeyboardArrowDown': 'expand', 'Download': 'down', 'ArrowUpward': 'send', 'Stop': 'stopFilled',
    'ThumbUp': 'like', 'ThumbDown': 'dislike', 'FavoriteBorder': 'heart', 'Reply': 'reply',
    'ContentCopy': 'copy', 'Refresh': 'refresh', 'Delete': 'trash', 'Archive': 'archive', 'Unarchive': 'unarchive',
    'PushPin': 'pin', 'Share': 'share', 'OpenInNew': 'ext', 'AttachFile': 'clip', 'Image': 'image',
    'Description': 'file', 'Mail': 'letter', 'Language': 'globe', 'Devices': 'monitor', 'LaptopMac': 'laptop',
    'GridView': 'grid', 'ViewList': 'rows', 'DragIndicator': 'grip', 'Schedule': 'clock', 'Visibility': 'eye',
    'CloudOff': 'cloudOff', 'Assistant': 'assistant', 'ShoppingCart': 'cart', 'Send': 'plane',
    'PeopleOutline': 'people', 'AttachMoney': 'dollar', 'Apartment': 'building', 'Palette': 'palette',
    'RadioButtonChecked': 'ring', 'Email': 'letter', 'CalendarMonth': 'calendar', 'Power': 'plug',
}
# 实心 Material（选中态）→ FamiliarIcons 的 Filled 版；没有实心版的概念退回线性版
FILLED = {'ThumbUp': 'likeFilled', 'ThumbDown': 'dislikeFilled', 'Stop': 'stopFilled', 'FavoriteBorder': 'heartFilled'}

REF = re.compile(r'Icons\.(?:AutoMirrored\.)?(Outlined|Filled|Default|Rounded)\.([A-Za-z0-9]+)')
IMP = re.compile(r'^import androidx\.compose\.material\.icons\..*\n', re.M)


def migrate(p: Path) -> bool:
    s = p.read_text(encoding="utf-8")
    if not REF.search(s):
        return False
    pkg = re.search(r'^package ([\w.]+)', s, re.M).group(1)

    def sub(m):
        style, name = m.group(1), m.group(2)
        if name not in MAP:
            raise SystemExit(f'{p}: 没有对应的 FamiliarIcons：{m.group(0)}，先在 manifest.tsv 加概念并补 MAP')
        return 'FamiliarIcons.' + (FILLED.get(name, MAP[name]) if style == 'Filled' else MAP[name])

    s = REF.sub(sub, s)
    s = IMP.sub('', s)
    if pkg != 'dev.yoli.pam.ui' and 'import dev.yoli.pam.ui.FamiliarIcons' not in s:
        s = re.sub(r'^(package [\w.]+\n\n)', r'\1import dev.yoli.pam.ui.FamiliarIcons\n', s, count=1, flags=re.M)
    p.write_text(s, encoding="utf-8")
    return True


if __name__ == '__main__':
    files = [Path(a) for a in sys.argv[1:]] or sorted(SRC.rglob('*.kt'))
    done = [str(f.relative_to(ROOT)) for f in files if f.name != 'FamiliarIcons.kt' and migrate(f)]
    print('\n'.join(done) or '没有要换的')
