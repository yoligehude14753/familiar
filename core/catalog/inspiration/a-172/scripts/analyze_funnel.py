# Calculate a closed, deduplicated cohort funnel and produce a locally editable analysis page.
# Run: python3 -I analyze_funnel.py --csv INPUT --start YYYY-MM-DD --end YYYY-MM-DD --cohort LABEL --output JSON --html HTML
# Requires Python 3 standard library and the original step,metric,users,note CSV; no network.
import argparse
import csv
import hashlib
import html
import json
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path

MAX_COUNT = 9007199254740991


def compute(counts, minimum_sample=30):
    if len(counts) < 2 or any(type(n) is not int or n < 0 or n > MAX_COUNT for n in counts):
        raise ValueError('at least two nonnegative safe integers required')
    if type(minimum_sample) is not int or minimum_sample < 1:
        raise ValueError('minimum sample must be positive')
    if any(b > a for a, b in zip(counts, counts[1:])):
        raise ValueError('closed funnel required; check cohort, period and deduplication')
    pct = lambda a, b: str((Decimal(a) * 100 / Decimal(b)).quantize(Decimal('.1'), rounding=ROUND_HALF_UP)) if b else None
    rows = [{'from_step': i + 1, 'to_step': i + 2, 'denominator': a, 'users': b, 'lost': a - b,
             'conversion_pct': pct(b, a), 'loss_pct': pct(a - b, a), 'sample_insufficient': a < minimum_sample}
            for i, (a, b) in enumerate(zip(counts, counts[1:]))]
    positive = [r for r in rows if r['denominator'] and r['lost'] > 0]
    max_lost = max((r['lost'] for r in positive), default=0)
    max_ratio = max((Fraction(r['lost'], r['denominator']) for r in positive), default=None)
    for r in rows:
        r['most_lost'] = r['lost'] > 0 and r['lost'] == max_lost
        r['highest_loss_rate'] = bool(r['denominator'] and r['lost'] > 0 and Fraction(r['lost'], r['denominator']) == max_ratio)
    return {'rows': rows, 'overall_pct': pct(counts[-1], counts[0]),
            'warnings': ['Zero denominator: conversion is undefined.'] if any(n == 0 for n in counts[:-1]) else [],
            'interpretation': 'Counts show associations, not causes. Small samples require more observations; no significance or causal claims.'}


def load_csv(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not {'step', 'metric', 'users', 'note'}.issubset(reader.fieldnames or []):
            raise ValueError('CSV needs step,metric,users,note')
        rows = list(reader)
    if len(rows) < 2:
        raise ValueError('at least two stages required')
    for i, r in enumerate(rows, 1):
        if r['step'] != str(i) or not r['metric'].strip() or not r['users'].isdigit():
            raise ValueError('sequential steps, metric names and integer counts required')
    return rows


def page(rows, context, minimum_sample):
    # Input data is JSON in an inert script node; escape '<' to prevent a closing script tag.
    payload = json.dumps({'rows': rows, 'context': context, 'minimum_sample': minimum_sample}, ensure_ascii=False).replace('<', '\\u003c')
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>转化漏斗分析</title><style>body{font:16px system-ui;max-width:960px;margin:auto;padding:24px;color:#21332d;background:#f8faf8}label{display:block;margin:12px 0}input{font:inherit;width:10em}table{width:100%;border-collapse:collapse}th,td{text-align:left;border-bottom:1px solid #b9c8bf;padding:10px;overflow-wrap:anywhere}#scroll{overflow:auto}#error,.hint{color:#a02822}.hint{margin-left:8px;font-size:14px}#bars div{margin:6px 0}#bars span{display:block;height:18px;background:#3f7d64;min-width:2px}small{display:block}caption{text-align:left;margin:12px 0}</style>
<h1>转化漏斗分析</h1><p id="context"></p><p>来自所提供的授权输入。修改数字用于情景比较，不写回原始记录。</p><p>示例数据，可修改</p><div id="inputs"></div><div id="bars" aria-label="漏斗图"></div><p id="error" role="alert"></p><div id="scroll"><table><caption>同一封闭去重人群，逐步分母为上一步人数</caption><thead><tr><th>环节</th><th>转化率</th><th>流失人数</th><th>流失率</th><th>检查</th></tr></thead><tbody id="body"></tbody></table></div><p id="overall"></p><p>最大流失人数和最大流失比例分别标注，全部并列均保留。分母为零时比率未定义。人数/比例只是描述，不能据此归因。</p><p>待验证的方向：核查对应环节的事件埋点和异常日；按相同时间窗、相同去重口径复算后再比较。小样本不形成显著性或因果判断，不自动改预算。</p>
<script type="application/json" id="data">''' + payload + '''</script><script>
const data=JSON.parse(document.getElementById('data').textContent), inputs=[], hints=[];
document.getElementById('context').textContent=`${data.context.start} 至 ${data.context.end}；去重人群 ${data.context.cohort}；封闭漏斗`;
for(const r of data.rows){const label=document.createElement('label');label.textContent=r.metric+' ';const input=document.createElement('input');input.type='text';input.inputMode='numeric';input.value=r.users;input.setAttribute('aria-label',r.metric);const hint=document.createElement('small');hint.className='hint';hint.setAttribute('role','status');label.append(input,hint);document.getElementById('inputs').append(label);inputs.push(input);hints.push(hint);input.addEventListener('input',render);}
function calculate(values){
 const bad=values.findIndex(v=>!/^\\d+$/.test(v)||!Number.isSafeInteger(Number(v)));if(bad>=0)throw Object.assign(Error('请输入非负安全整数，不能留空。'),{idx:bad});
 const n=values.map(Number),up=n.findIndex((v,i)=>i&&v>n[i-1]);if(up>0)throw Object.assign(Error('后一步大于前一步，可能混用了开放漏斗或不同时间段，请检查口径。'),{idx:up,hint:`大于${data.rows[up-1].metric}`});
 const rows=n.slice(1).map((b,i)=>({a:n[i],b,lost:n[i]-b}));
 const maxLost=Math.max(...rows.map(r=>r.lost));let best=null;
 for(const r of rows)if(r.a&&r.lost&&(!best||BigInt(r.lost)*BigInt(best.a)>BigInt(best.lost)*BigInt(r.a)))best=r;
 for(const r of rows){r.most=r.lost>0&&r.lost===maxLost;r.highest=!!best&&r.a>0&&r.lost>0&&BigInt(r.lost)*BigInt(best.a)===BigInt(best.lost)*BigInt(r.a);}
 return {n,rows};
}
function percent(a,b){if(!b)return '未定义';const scaled=(BigInt(a)*2000n+BigInt(b))/(2n*BigInt(b));return String(scaled/10n)+'.'+String(scaled%10n)+'%';}
function render(){const body=document.getElementById('body'),bars=document.getElementById('bars');body.replaceChildren();bars.replaceChildren();for(const h of hints)h.textContent='';document.getElementById('overall').textContent='';document.getElementById('error').textContent='';
 try{const result=calculate(inputs.map(x=>x.value));for(const [i,r] of result.rows.entries()){const tr=document.createElement('tr');const notes=[r.most?'流失人数最多':'',r.highest?'流失比例最高':'',r.a<data.minimum_sample?'样本不足':'',!r.a?'分母为零':''].filter(Boolean).join('；');for(const value of [data.rows[i].metric+' → '+data.rows[i+1].metric,percent(r.b,r.a),String(r.lost),percent(r.lost,r.a),notes]){const td=document.createElement('td');td.textContent=value;tr.append(td);}body.append(tr);}document.getElementById('overall').textContent='整体转化率 '+percent(result.n.at(-1),result.n[0]);
 for(const [i,v] of result.n.entries()){const row=document.createElement('div');row.textContent=data.rows[i].metric+' '+v+(i?'，本步转化 '+percent(v,result.n[i-1]):'');const bar=document.createElement('span');bar.style.width=(result.n[0]?v/result.n[0]*100:0)+'%';bar.dataset.users=String(v);row.append(bar);bars.append(row);}}
 catch(e){document.getElementById('error').textContent='结论已暂停：'+e.message;if(e.idx!==undefined)hints[e.idx].textContent=e.hint||e.message;}}
render();</script></html>'''


def main():
    p = argparse.ArgumentParser()
    for key in ('csv', 'start', 'end', 'cohort', 'output', 'html'):
        p.add_argument('--' + key, required=True)
    p.add_argument('--minimum-sample', type=int, default=30)
    a = p.parse_args()
    try:
        if date.fromisoformat(a.start) > date.fromisoformat(a.end) or not a.cohort.strip():
            raise ValueError('valid period and explicit deduplication cohort required')
        paths = [Path(a.csv).resolve(), Path(a.output).resolve(), Path(a.html).resolve()]
        if len(set(paths)) != 3:
            raise ValueError('input and output paths must differ')
        rows = load_csv(a.csv)
        result = compute([int(r['users']) for r in rows], a.minimum_sample)
        context = {'start': a.start, 'end': a.end, 'cohort': a.cohort, 'kind': 'closed_deduplicated_users', 'minimum_sample': a.minimum_sample}
        result.update(context=context, stages=rows, input_sha256=hashlib.sha256(Path(a.csv).read_bytes()).hexdigest())
        Path(a.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding="utf-8")
        Path(a.html).write_text(page(rows, context, a.minimum_sample), encoding="utf-8")
        print(json.dumps({'overall_pct': result['overall_pct'], 'stages': len(rows)}))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.exit(2, 'blocked: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
