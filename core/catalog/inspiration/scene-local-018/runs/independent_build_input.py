import json,hashlib,sys,datetime,pathlib
src=pathlib.Path(sys.argv[1]); tasks=json.loads(sys.argv[2]); out=sys.argv[3]
d=json.loads(src.read_text(encoding="utf-8")); h=hashlib.sha256(src.read_bytes()).hexdigest()
def esc(s): return s.replace('~','~0').replace('/','~1')
bm=[]
for t,metrics in tasks.items():
    n=d['n-samples'][t]['effective']
    ms=[]
    for m in metrics:
        inst=m.startswith('inst_level')
        ms.append({"name":m,"value":d['results'][t][m],"scope":"selected_native","unit":"instructions" if inst else "tasks","numerator":None,"denominator":None if inst else n,
          "source":{"path":src.name,"pointer":f"/results/{t}/{esc(m)}",**({} if inst else {"denominator_pointer":f"/n-samples/{t}/effective"})}})
    bm.append({"id":t,"selected_n":n,"selection":{"version":f"{d['versions'][t]}/{d['task_hashes'][t]}","sha256":h,"path":src.name,"count_pointer":f"/n-samples/{t}/effective"},
      "evaluator":{"name":"lm-evaluation-harness","revision":d['git_hash']},"permission":"public-approved","status":"SCORED_NATIVE","reason":None,
      "counts":{"effective":{"value":n,"unit":"tasks"}},"metrics":ms,"evidence":[{"path":src.name,"sha256":h}]})
doc={"schema":"benchmark-gradebook-input.v1","model":{"id":d['model_name'],"route":f"hf:{d['model_name']}@{d['config']['model_revision']}"},
 "recorded_at":datetime.datetime.fromtimestamp(d['date'],datetime.UTC).isoformat(),"task_version":d['git_hash'],"benchmarks":bm}
json.dump(doc,open(out,'w', encoding="utf-8"),ensure_ascii=False,indent=2)
