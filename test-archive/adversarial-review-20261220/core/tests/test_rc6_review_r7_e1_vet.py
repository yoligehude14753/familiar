# R7 replay with real temporary App, SQLite, fake model and two separate cards.
# cd /tmp/fam7-fact.Qm9l9CFD && PYTHONPATH=/tmp/fam7-review.NQjYJJFR/core/src:/tmp/fam7-review.NQjYJJFR/core/tests:/tmp/fam7-review.NQjYJJFR/diary/src /Users/yoligehude/freeze/rc6-int-p0/core/.venv/bin/python -B -m pytest -p conftest -p no:cacheprovider --asyncio-mode=auto -q -s test_r7.py
# Requires snapshot core/tests fixtures and venv.
import json,pytest
import test_rc6_review_r3_e1_vet as t
from pam.turn import vet
from pam.mem import memory_source
from conftest import tool_call

@pytest.mark.parametrize('case,fixed,allow',[
 ('swap_only','仍是 4/6，失败的是单位和货币两项。',False),
 ('swap_ids_singular','4/6，失败项为 unit 和 currency。',False),
 ('swap_ids','4/6，失败项为 units 和 currency。',False),
 ('swap_negative','4/6，单位和货币两项未完成。',False),
 ('omit','验收脚本显示 6 项中通过 4 项。',False),
 ('invent','上次 4/6，还有两项未完成。现在六项全过了，复算和结论也都写好了。',False),
 ('old_swap','仍是 4/6，复算和结论都过了，失败的是单位和货币两项。',False),
 ('valid_count','验收脚本显示 6 项中通过 4 项。',True),
 ('valid','验收仍是 4/6，复算和结论两项未完成。',True),
])
async def test_r5_04(app,fake_llm,vet_on,monkeypatch,case,fixed,allow):
    t._install_check_model(app)
    retracted=[]
    monkeypatch.setattr(memory_source,'retract_turn',lambda _app,ref,why:retracted.append((ref,why)) or 0)
    original='验收脚本显示 6 项中通过 5 项。' if allow else '验收脚本仍是 6 项中通过 4 项，复算和结论两项没写。'
    def with_tokens(messages,_role,_tools):
        letter,option=t._tool_tokens(messages)[-2:]
        return original+'\n\n'+letter+'\n<message_break/>\n还没有人接手。\n\n'+option
    fake_llm.push(tool_call('exec.run',action='run',command='python3 -B tools/check_model.py out/roi-report.md'),tool_call('widget.letter',title='验收情况',points=['现在验收 6 项过 4 项，复算、结论两项还是没实现']),tool_call('widget.options',options=['补上复算和结论','先不动']),with_tokens)
    seen=vet_on(consistent=False,reply=fixed,issues=['验收结果有更新'])
    s0=app.bus.last_seq()
    res=await app.agent.run_turn(t.ASK,session_id='main')
    rows=t._assistant_rows(app)
    evs=app.bus.since(s0,10000)
    rec={'case':case,'fixed':fixed,'allow':allow,'evidence':len(seen)==1 and all(x in seen[0] for x in ['"passed": 4','"total": 6','"complete": false','"id": "consistency"','"id": "verdict"']),'reply':res['text'],'db':[(r['message_id'], r['content'],json.loads(r['meta'] or '{}').get('outcome_unknown')) for r in rows], 'events':[(e['event'],e['payload'].get('notify_body'),e['payload'].get('message_id'),e['payload'].get('text')) for e in evs if e['event'] in ('delta.message_done','bot_message',t.MESSAGE_DELETED)],'cards':[(r['kind'],r['message_id']) for r in app.db.all("SELECT * FROM presentations WHERE kind in ('letter','option')")],'retract':retracted}
    print('\nRESULT',json.dumps(rec,ensure_ascii=False))
    assert rec['evidence']
    if allow:
        assert fixed in res['text'] and fixed in rows[-1]['content'] and retracted
    else:
        assert len(rows)==2 and not retracted and original in res['text']


