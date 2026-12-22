#!/usr/bin/env python3
"""Build an evidence-gated 11-page B2B sales proposal from explicit JSON.
Run: python3 -I scripts/build.py --brief FILE --out FILE
Needs: Python 3.10+ standard library. No network, deployment, or external writes.
"""
import argparse
import html
import json
import math
from pathlib import Path

REQUIRED = ('buyer','meeting','problem','urgency','solution','workflow','proof','roi','implementation','pricing','next_steps','sources','slides')
SLIDES = ('买方背景','核心问题','为何现在','解决方案','使用流程','客户证明','ROI测算','实施计划','报价与范围','风险与异议','下一步')

def check(d):
    if not isinstance(d,dict): return ['brief必须为JSON对象']
    missing=[k for k in REQUIRED if not d.get(k)]
    if missing: return ['缺少必填部分: '+', '.join(missing)]
    blockers=[]
    sources=d.get('sources')
    if not isinstance(sources,dict):
        blockers.append('sources必须为对象');sources={}
    for key in ('buyer','meeting','problem','urgency','solution','workflow','proof','roi','implementation','pricing','next_steps'):
        part=d[key]
        if not isinstance(part,dict): blockers.append(key+' 必须为对象');continue
        claims=part.get('claims',[])
        if not isinstance(claims,list): blockers.append(key+' claims必须为数组');continue
        if key not in ('workflow','implementation','pricing','next_steps') and not claims:
            blockers.append(key+' 无可追溯主张')
        for claim in claims:
            if not isinstance(claim,dict): blockers.append(key+' 存在无效主张');continue
            sid=claim.get('source_id')
            if not isinstance(sid,str) or not sid or sid not in sources: blockers.append(key+' 存在无来源主张')
    slide_data=d.get('slides',{})
    if not isinstance(slide_data,dict) or set(slide_data)!={str(i) for i in range(1,12)}:
        blockers.append('必须提供完整11页正文，键为1到11')
    else:
        for index in range(1,12):
            body=slide_data[str(index)].get('body') if isinstance(slide_data[str(index)],dict) else None
            if not isinstance(body,list) or not any(str(item).strip() for item in body):
                blockers.append(f'第{index}页缺少正文')
    buyer=d.get('buyer'); meeting=d.get('meeting')
    if not isinstance(buyer,dict) or not buyer.get('name') or not isinstance(meeting,dict) or not meeting.get('context'):
        blockers.append('缺买方名称或会议上下文')
    roi=d.get('roi')
    if not isinstance(roi,dict): blockers.append('roi必须为对象');roi={}
    numeric=('users','hours_saved_per_user_week','hourly_cost','weeks_per_year','annual_price','implementation_cost','annual_gross_value')
    valid_numbers={k:type(roi.get(k)) in (int,float) and math.isfinite(roi[k]) and roi[k]>=0 for k in numeric}
    for k in numeric:
        if not valid_numbers[k]: blockers.append('ROI缺少非负数值: '+k)
    if all(valid_numbers[k] for k in ('users','hours_saved_per_user_week','hourly_cost','weeks_per_year','annual_gross_value')):
        calc=roi['users']*roi['hours_saved_per_user_week']*roi['hourly_cost']*roi['weeks_per_year']
        if abs(calc-roi['annual_gross_value'])>0.01: blockers.append('annual_gross_value与输入公式不一致')
    pricing=d.get('pricing')
    if not isinstance(pricing,dict): blockers.append('pricing必须为对象');pricing={}
    if not pricing.get('price') or not pricing.get('scope'): blockers.append('报价或范围缺失')
    ns=d.get('next_steps')
    if not isinstance(ns,dict): blockers.append('next_steps必须为对象');ns={}
    if not ns.get('owner') or not ns.get('date') or not ns.get('action'): blockers.append('下一步缺少经确认的负责人、日期或动作')
    proof=d.get('proof')
    if not isinstance(proof,dict) or proof.get('redistribution_approved') is not True: blockers.append('客户案例/商标再分发授权未确认')
    return blockers

def render(d):
    sections=[]
    for i,title in enumerate(SLIDES):
        content=d.get('slides',{}).get(str(i+1),{})
        items=content.get('body',[]) if isinstance(content,dict) else []
        body=''.join('<p>'+html.escape(str(x))+'</p>' for x in items)
        meta=f'<p><strong>{html.escape(str(d["buyer"]["name"]))}</strong> · {html.escape(str(d["meeting"]["context"]))}</p>' if i==0 else ''
        sections.append(f'<section class="slide"><small>{i+1:02d} / 11</small><h1>{html.escape(title)}</h1>{meta}{body}</section>')
    return '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Sales proposal</title><style>body{font:18px system-ui;margin:0;background:#eef1ef;color:#182522}.slide{box-sizing:border-box;min-height:100vh;padding:8vh max(8vw,24px);border-bottom:1px solid #aab7b0;background:white}h1{font-size:2rem}p{max-width:70ch;line-height:1.55}small{color:#48645c}</style>'+''.join(sections)

def main():
    p=argparse.ArgumentParser();p.add_argument('--brief',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    if not a.brief.is_file(): print(json.dumps({'status':'blocked','run_id':None,'blockers':['brief不存在'],'outputs':[]}));return 2
    d=json.loads(a.brief.read_text(encoding="utf-8"));errors=check(d)
    if errors: print(json.dumps({'status':'blocked','run_id':None,'blockers':errors,'outputs':[]},ensure_ascii=False,indent=2));return 2
    a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(render(d),encoding='utf-8')
    print(json.dumps({'status':'local_build_only','run_id':None,'outputs':[str(a.out.resolve())],'slides':11,'not_verified':['Familiar 运行','买方认可','HTML视觉审阅']},ensure_ascii=False));return 0
if __name__=='__main__': raise SystemExit(main())
