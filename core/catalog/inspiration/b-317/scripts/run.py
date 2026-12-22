# Validate the reviewed 27-field template interface and invoke its local renderer.
# Run: python3 -I scripts/run.py --data FILE --template FILE --sources FILE --out FILE
# Needs: rights-cleared inputs, local reviewed render.mjs and its existing Node dependencies.
import argparse
import json
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

LIMITS = {'cover_title':28,'cover_subtitle':80,'disclaimer_body':600,
          **{f'es_b{i}':90 for i in range(1,4)}, **{f'kpi{i}_value':12 for i in range(1,5)},
          'th_lead':70, **{f'th_b{i}':110 for i in range(1,4)},'mk_lead':70,
          **{f'mk_b{i}':110 for i in range(1,3)}, **{f'cp_r{i}':95 for i in range(1,4)},
          **{f'rk_b{i}':110 for i in range(1,4)},'rec_action':4,'rec_target':8,'rec_upside':8,'closing_tagline':60}
DEFAULT_RENDERER = '~/.agents/skills/ppt_ib_deck/render.mjs'

def validate(data, sources, template):
    errors = []
    if set(data) != set(LIMITS):
        errors.append('27字段不匹配: missing=' + str(sorted(set(LIMITS)-set(data))) + ' extra=' + str(sorted(set(data)-set(LIMITS))))
    for key, limit in LIMITS.items():
        value = data.get(key)
        if not isinstance(value,str) or not value.strip() or len(value)>limit or re.search(r'[{}]',value):
            errors.append('字段类型/长度/占位符错误: '+key)
    for key in LIMITS:
        evidence = sources.get('fields',{}).get(key,{})
        if not all(evidence.get(k) for k in ['source','locator','as_of']):
            errors.append('缺来源/位置/时点: '+key)
    if sources.get('template_redistribution_approved') is not True:
        errors.append('母版再分发授权缺失')
    with zipfile.ZipFile(template) as z:
        slides = [n for n in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)]
        text = '\n'.join(t.text or '' for n in slides for t in ET.fromstring(z.read(n)).iter('{http://schemas.openxmlformats.org/drawingml/2006/main}t'))
        if len(slides)!=14: errors.append('母版不是14页')
        if any(x in text for x in ['Goldman Sachs','NVDA','TOTAL REVENUE FY2025','HYPERSCALER CAPEX 2025E']):
            errors.append('母版仍含未参数化身份/固定公司/期间指标，拒绝新报告')
    return errors

def main():
    p=argparse.ArgumentParser()
    for arg in ['data','template','sources','out']: p.add_argument('--'+arg,type=Path)
    p.add_argument('--renderer',type=Path,default=Path(DEFAULT_RENDERER))
    a=p.parse_args()
    missing=[x for x in ['data','template','sources'] if getattr(a,x) is None or not getattr(a,x).is_file()]
    errors=['缺输入 '+x for x in missing]
    if a.out is None: errors.append('缺输出路径 --out')
    if not errors:
        errors=validate(json.loads(a.data.read_text(encoding="utf-8")),json.loads(a.sources.read_text(encoding="utf-8")),a.template)
    if errors:
        print(json.dumps({'status':'blocked','run_id':None,'blockers':errors,'outputs':[]},ensure_ascii=False,indent=2));return 2
    a.out.parent.mkdir(parents=True,exist_ok=True)
    result=subprocess.run(['node',str(a.renderer.resolve()),str(a.template.resolve()),str(a.data.resolve()),str(a.out.resolve())],capture_output=True,text=True, encoding="utf-8", errors="replace", timeout=600)
    print(result.stdout,end='');print(result.stderr,end='')
    if result.returncode: return result.returncode
    with zipfile.ZipFile(a.out) as z:
        n=sum(bool(re.fullmatch(r'ppt/slides/slide\d+\.xml',n)) for n in z.namelist())
        if n!=14: raise ValueError('生成页数不是14')
    print(json.dumps({'status':'local_render_only','run_id':None,'outputs':[str(a.out.resolve())],'not_verified':['financial_chart_recalculation','visual_review','Familiar agent execution']},ensure_ascii=False))
    return 0

if __name__=='__main__': raise SystemExit(main())
