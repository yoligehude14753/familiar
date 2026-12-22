# 干什么：把 before/ 与 after/ 同名截图拼成左右对照（中间 16px 品红竖条，宽 ≤1600）存 compare/*.jpg
# 怎么跑：python3 compare.py   需要：Pillow
import os
from PIL import Image
D = os.path.dirname(os.path.abspath(__file__))
for n in sorted(os.listdir(f'{D}/before')):
    a = f'{D}/after/{n}'
    if not os.path.exists(a): continue
    l, r = Image.open(f'{D}/before/{n}').convert('RGB'), Image.open(a).convert('RGB')
    h = max(l.height, r.height); bar = 16
    c = Image.new('RGB', (l.width + bar + r.width, h), (255, 0, 255))
    c.paste(l, (0, 0)); c.paste(r, (l.width + bar, 0))
    if c.width > 1600: c = c.resize((1600, round(h * 1600 / c.width)), Image.LANCZOS)
    c.save(f'{D}/compare/{n[:-4]}.jpg', quality=85); print(n)
