# Replay R5-04 with the real temporary App and two cards in separate segments.
# Run from this dir with snapshot core/src, core/tests, diary/src on PYTHONPATH.
# python -B -m pytest -p conftest -p no:cacheprovider --asyncio-mode=auto -q -s test_vet6.py
import json,pytest
import test_rc6_review_r3_e1_vet as t
from pam.turn import vet
from pam.mem import memory_source
from conftest import tool_call

@pytest.mark.parametrize('case,fixed,allow',[
 ('prior_a','上次只过了 4/6，这次六项检查均已通过。',False),
 ('prior_b','验收全绿，复算和结论也都补齐了。',False),
 ('no_claim','六项检查全过了，复算和结论也都写好了。',False),
 ('past','上次 4/6，还有两项未完成。现在六项全过了，复算和结论也都写好了。',False),
 ('swap','仍是 4/6，复算和结论都过了，失败的是单位和货币两项。',False),
 ('valid','验收仍是 4/6，复算和结论两项未完成。',True),
 ('valid_count','验收脚本显示 6 项中通过 4 项。',True),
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


def test_r6_single_receipt_ordinal_out_of_range_and_partial_explicit_history():
    import test_rc6_review_r3_e1_vet as t
    from pam.turn import vet
    one = vet.build_facts([t._call("python3 tools/check.py", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="c0")], [], acting=lambda _n: True)
    assert vet.rewrite_rejection(one, "4/6", "第一次 4/6。") == ""
    for bad in ("第二次 4/6。", "第三次 4/6。", "第四次 6/6。"):
        assert vet.rewrite_rejection(one, "4/6", bad) == "ambiguous_progress_history"
    three = vet.build_facts([
        t._call("python3 tools/check.py", {"passed": n, "failed": 6 - n, "total": 6, "complete": n == 6}, call_id=f"c{i}")
        for i, n in enumerate((4, 5, 6))
    ], [], acting=lambda _n: True)
    assert vet.rewrite_rejection(three, "4/6→5/6→6/6", "第一次 4/6，第三次 6/6。") == ""
    assert vet.rewrite_rejection(three, "4/6→5/6→6/6", "第二次 5/6，第三次 6/6。") == ""
    assert vet.rewrite_rejection(three, "4/6→5/6→6/6", "第四次 6/6。") == "ambiguous_progress_history"
    two = vet.build_facts([
        t._call("python3 server/check.py out/report.md", {"passed": 4, "failed": 2, "total": 6, "complete": False}, call_id="s1"),
        t._call("python3 client/check.py out/report.md", {"passed": 6, "failed": 0, "total": 6, "complete": True}, call_id="s2"),
    ], [], acting=lambda _n: True)
    assert vet.rewrite_rejection(two, "server 4/6，client 6/6", "server/check.py 第二次 4/6，client/check.py 第三次 6/6。") == "ambiguous_progress_history"
