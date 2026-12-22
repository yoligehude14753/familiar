from conftest import *
from test_rc6_review_r3_relationships import person, group, tracked_state, pg, PASS, now
_mods=modules_on('relationships')

def row(slug,merge=None, summary='new'):
    names={'ann-a':'Anna','ann-b':'Brenda','ann-c':'Cara','ann-d':'Drew'}
    r=dict(slug=slug,display_name=names[slug],summary=summary, evidence=['msg:x'])
    if merge:r['merge_into']=merge
    return r

def seed(app,apart):
    for n,s in enumerate(['ann-a','ann-b','ann-c','ann-d']):
        person(app,s,row(s)['display_name'],rank=n+1,facts='- old fact '+s)
    t=now()-60
    if apart:
        with app.db.write() as cx:
            cx.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) VALUES('apart-xy','person',?,?,'apart','user','different people',?,?)",(*apart,t,t))
    app.db.kv_set('relationships.watermark','123.0')
    app.session_store.add_message('main','user','Anna talked to Brenda about Cara and Drew')

def pair():
    return [row('ann-b',summary='mixed Anna and Brenda'),row('ann-a','ann-b')]

def status(app,result):
    rs=app.relationships
    print(result['outcome'],result.get('pages'),app.db.kv_get('relationships.watermark'),[tuple(r.values()) for r in app.db.all('SELECT a,b,state FROM people_same')], 'mixed', 'mixed Anna' in rs.page_text('person','ann-b'))

@pytest.mark.parametrize('variant',['target_only_repair','two_independent','direct_alias','concurrent_alias','concurrent_alias_repair','grounded_control'])
async def test_review(app,fake_llm,variant):
    rs=app.relationships
    repair=variant in ['target_only_repair','concurrent_alias_repair']
    seed(app, None if variant=='grounded_control' else ('ann-a','ann-b' if variant=='target_only_repair' else 'ann-c'))
    if variant=='direct_alias': pg.merge_pages(rs,'ann-c','ann-b')
    before=tracked_state(app,[('person',s) for s in ['ann-a','ann-b','ann-c','ann-d']])
    def responder(messages,role,tools):
        step=step_of(messages)
        if step=='relationships/pages':
            if repair: return finish(people=[row('ann-b')],groups=[])
            return finish(people=pair()+([row('ann-d'),row('ann-c','ann-d')] if variant=='two_independent' else []),groups=[])
        if step=='relationships/verify_pages' and repair:
            return finish(verdicts=[{'reading':'evidence_grounded','verdict':'pass'},{'reading':'preservation','verdict':'fail','failing':[{'slug':'ann-b','reason':'repair Brenda'}]}])
        if step=='relationships/repair_pages':return finish(people=pair(),groups=[])
        if step in ['relationships/verify_pages','relationships/verify_pages_recheck']:return PASS
        return finish(outcome='no_change')
    fake_llm.responder=responder
    async def hook(messages):
        st=step_of(messages)
        if (variant=='concurrent_alias' and st=='relationships/verify_pages') or (variant=='concurrent_alias_repair' and st=='relationships/verify_pages_recheck'):
            pg.merge_pages(rs,'ann-c','ann-b')
    fake_llm.hook=hook
    res=await rs.run(); print(variant); status(app,res)
    if variant in ['target_only_repair','direct_alias']:
        assert res['outcome']=='user_changed' and tracked_state(app,[('person',s) for s in ['ann-a','ann-b','ann-c','ann-d']])==before
    if variant in ['concurrent_alias','concurrent_alias_repair']:
        assert res['outcome']=='user_changed' and 'mixed Anna' not in rs.page_text('person','ann-b')
    if variant in ['two_independent','grounded_control']:
        assert res['outcome']=='updated' and not rs.page_text('person','ann-a') and 'mixed Anna' in rs.page_text('person','ann-b')
        if variant=='two_independent': assert not rs.page_text('person','ann-c') and len(app.db.all("SELECT a,b FROM people_same WHERE state='merged'"))==2
