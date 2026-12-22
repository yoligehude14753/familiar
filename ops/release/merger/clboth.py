import sys,re
p=sys.argv[1]; s=open(p, encoding="utf-8").read()
s=re.sub(r'^<<<<<<< [^\n]*\n(.*?)^=======\n(.*?)^>>>>>>> [^\n]*\n', lambda m:m.group(1)+m.group(2), s, flags=re.S|re.M)
assert '<<<<<<<' not in s and '>>>>>>>' not in s
open(p,'w', encoding="utf-8").write(s)
