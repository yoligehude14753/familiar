# 干什么：把 pet-lib.js + pet-<节>.js 拼成 use_figma code，并注入该节用到的噗噗 SVG（来自 docs/design/pet/export/，先压缩）
# 怎么跑：python3 pet-build.py [a b c]，生成 out/pet-a.js 等；再 sh pet-run.sh pet-a
# 需要：先在实验室导出页（docs/design/pet/lab/export.html）导出 SVG
import json, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
EXPORT = os.path.join(HERE, "../../../../../docs/design/pet/export")
NEED = {
    "a": ["mood-idle", "coat-"],
    "a2": ["mood-"],
    "b": ["local-", "action-land", "action-heartburst", "action-earflick_r", "action-shy"],
    "b2": ["action-wave", "action-bounce", "action-tilt", "action-look_away", "action-ask", "action-sleep", "action-yawn", "action-stretch", "action-sneeze", "action-chase"],
    "c": ["mood-idle", "mood-listening", "mood-thinking", "mood-working", "mood-excited", "mood-happy", "action-wave"],
}

def squeeze(s):
    s = re.sub(r">\s+<", "><", s)
    s = re.sub(r'\s(class)="[^"]*"', "", s)
    s = re.sub(r"(\d+\.\d)\d+", r"\1", s)
    return s.strip()

os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
lib = open(os.path.join(HERE, "pet-lib.js"), encoding="utf-8").read()
for sec in sys.argv[1:] or NEED:
    svgs = {}
    for f in sorted(os.listdir(EXPORT)):
        k = f[:-4]
        if any(k == p or (p.endswith("-") and k.startswith(p)) for p in NEED[sec]):
            svgs[k] = squeeze(open(os.path.join(EXPORT, f), encoding="utf-8").read())
    body = open(os.path.join(HERE, f"pet-{sec}.js"), encoding="utf-8").read()
    code = "const SVG = " + json.dumps(svgs, ensure_ascii=False) + ";\n" + lib + body
    out = os.path.join(HERE, "out", f"pet-{sec}.js")
    open(out, "w", encoding="utf-8").write(code)
    print(out, len(svgs), "svgs", len(code), "chars")
