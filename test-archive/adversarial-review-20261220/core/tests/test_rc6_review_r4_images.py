import pytest, json, base64, io
from PIL import Image, ImageDraw
import test_rc6_review_r3_privacy as f
from conftest import finish
from pam.ingest import images, recognition
from pam.turn.turn_prompt import PromptBuilder
from pam.store.db import now
@pytest.mark.parametrize('case',['normal','id_only','id_and_scrub','long_caption','full_ocr'])
async def test_image(app, fake_llm, monkeypatch, case):
    f._forget_markers(app)
    monkeypatch.setattr(recognition, 'kick', lambda app:None)
    rel='uploads/2026-12-20/new.png'; dest=app.ws.path(rel); dest.parent.mkdir(parents=True,exist_ok=True)
    img=Image.new('RGB',(300,80),'white'); ImageDraw.Draw(img).text((10,10),'ORDINARY' if case=='normal' else f.FORGOTTEN,fill='black'); img.save(dest)
    raw=dest.read_bytes(); sha=recognition.sha256_of(dest); fid='fid-new'
    d=dict(text='公开内容。',caption='说明。',sensitive='none')
    if case in ('id_only','id_and_scrub'):
        d['text']='居民身份证 SAMPLE-ID-ZZ。' + ('旧记录 '+f.FORGOTTEN+'。' if case=='id_and_scrub' else '')
        assert images.sensitive(d['text'])=='id_doc'
    if case=='long_caption': d['caption']='普通照片内容。'*46+'旧记录 '+f.FORGOTTEN+'。'
    if case=='full_ocr':
        found=await images.recognize(app,dest,f.FORGOTTEN,urgent=False)
        recognition.submit(app,owner=recognition.DEVICE,ref_id='raw:test/f.png',sha256=sha,kind='image',path='raw:test/f.png',urgent=False)
        recognition._save(app,sha,found)
    app.uploads.put({'file_id':fid,'session_id':'main','name':'new.png','mime':'image/png','size':len(raw),'path':rel,'created_at':now(),'scope':'session'})
    recognition.submit(app,owner=recognition.UPLOAD,ref_id=fid,sha256=sha,kind='image',path=rel,urgent=True)
    if case!='full_ocr':
        fake_llm.responder=lambda *a,**kw:finish(**d)
        found=await images.recognize(app,dest,'',urgent=True)
        recognition._save(app,sha,found)
    att=app.uploads.resolve([fid],'main'); restricted=app.uploads.image_restricted(att[0]); res=recognition.result_for(app,recognition.UPLOAD,fid)
    messages=PromptBuilder.to_openai([{'role':'user','content':'看图','created_at':now(),'meta':json.dumps({'attachments':att})}],uploads=app.uploads,lang='zh'); blob=json.dumps(messages,ensure_ascii=False)
    print(case,'found',found.get('sensitive'),'stored',res.get('sensitive'),'restricted',restricted,'png_in_prompt',base64.b64encode(raw).decode() in blob,'id_in_prompt','SAMPLE-ID-ZZ' in blob)
    assert ('SAMPLE-ID-ZZ' not in blob)
    assert (base64.b64encode(raw).decode() in blob)==(case=='normal')
