import sys
p=sys.argv[1]; L=open(p, encoding="utf-8").read().split('\n')
s=L.index('## [Unreleased]'); e=next(i for i in range(s+1,len(L)) if L[i].startswith('## ['))
seen=set(); out=[]; n=0
for x in L[s+1:e]:
    if x.startswith('- ') and x in seen: n+=1; continue
    seen.add(x); out.append(x)
open(p,'w', encoding="utf-8").write('\n'.join(L[:s+1]+out+L[e:])); print('removed',n)
