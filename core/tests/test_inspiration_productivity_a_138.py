"""Independent code tests; in-memory strings are unit cases, not demo fixtures."""
import copy
import hashlib
import json
import shutil
from pathlib import Path
import runpy
import subprocess
import sys

import pytest
from pam.base import yamlish
from pam.tools.skills.skills import Skills
from inspiration_state import assert_state_consistent

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).resolve().parents[1] / 'catalog/inspiration/a-138'
API = runpy.run_path(str(PACKAGE / 'scripts/review_call.py'))
SRT = '1\n00:00:00,000 --> 00:00:02,000\nSales：Hello?\n\n2\n00:00:02,500 --> 00:00:03,500\nBuyer：Yes\n\n3\n00:00:04,000 --> 00:00:07,000\nSales：Which?\n'


def test_package_contract_and_skills_validate():
    d = json.loads((PACKAGE / 'catalog.json').read_text())
    assert set(d) == {'schema_version', 'entry', 'prerequisites', 'fixture', 'media', 'evidence'}
    assert d['schema_version'] == 1 and d['entry']['id'] == PACKAGE.name
    assert d['entry']['name'] == '销售录音教练'
    meta = yamlish.loads((PACKAGE / 'skill.yaml').read_text())
    assert meta['name'] == d['entry']['skill_ref']
    assert Skills.validate(meta, (PACKAGE / 'SKILL.md').read_text()) == []
    assert_state_consistent(PACKAGE)
    from pam.feeds.inspiration_catalog import Catalog
    assert Catalog.validate(PACKAGE) == []


def test_fixture_files_are_existing_material_copies():
    d = json.loads((PACKAGE / 'catalog.json').read_text())
    assert d['fixture'] and d['fixture']['files']
    material = {p['id']: p for p in d['prerequisites'] if p['type'] == 'material'}
    review = json.loads((PACKAGE / 'references/source-review.json').read_text())
    hashes = {f"fixtures/{Path(f['path']).name}": f['sha256'] for f in review['evidence_files']
              if f.get('role') == 'designated_business_input'}
    assert hashes
    assert sorted(f['path'] for f in d['fixture']['files']) == sorted(hashes)
    for f in d['fixture']['files']:
        assert f['public'] is True and f['prerequisite_id'] in material
        assert Path(f['path']).suffix in material[f['prerequisite_id']]['accepts']
        assert hashlib.sha256((PACKAGE / f['path']).read_bytes()).hexdigest() == hashes[f['path']]


def test_accept_script_passes_recorded_run_outputs():
    proc = subprocess.run([sys.executable, '-I', str(PACKAGE / 'scripts/accept.py'), '--outputs', str(PACKAGE / 'evidence/demo-run/outputs')],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout[-2000:]


def test_accept_script_rejects_tampered_outputs(tmp_path):
    out = tmp_path / 'out'
    shutil.copytree(PACKAGE / 'evidence/demo-run/outputs', out)
    report = next(p for p in out.glob('*.json') if 'assessment' in json.loads(p.read_text()))
    data = json.loads(report.read_text())
    data['metrics']['talk_ratio'] = 0.5
    data['assessment']['scores'][0]['evidence'][0]['quote'] = '编造的原话'
    data['assessment']['fixes'][0]['replacement'] = '我给您打个九折，周五 18:30 来体验课'
    report.write_text(json.dumps(data, ensure_ascii=False))
    proc = subprocess.run([sys.executable, '-I', str(PACKAGE / 'scripts/accept.py'), '--outputs', str(out)], capture_output=True, text=True)
    assert proc.returncode == 1
    fails = [ln for ln in proc.stdout.splitlines() if ln.startswith('FAIL')]
    assert any('talk_ratio' in ln for ln in fails) and any('unauthorized' in ln for ln in fails) and any('quotes exact' in ln for ln in fails)


def test_current_speaker_labels_and_metrics():
    cues = API['parse_srt'](SRT, ['Sales', 'Buyer'])
    m = API['metrics'](cues, 'Sales', 'Buyer')
    assert m['speech_seconds'] == {'Sales': 5.0, 'Buyer': 1.0}
    assert m['talk_ratio'] == .833 and m['question_marks'] == 2
    assert m['longest_turn']['elapsed_seconds'] == 3
    assert m['longest_turn']['cue_ids'] == [3]
    assert 'discovery_questions' not in m


@pytest.mark.parametrize('text', ['', SRT.replace('Buyer：', 'Unknown：'), SRT.replace('00:00:02,500', '00:00:01,000'), SRT.replace('00:00:02,000', '00:00:00,000'), SRT.replace('00:00:04,000', '00:70:04,000')])
def test_invalid_transcripts_block(text):
    with pytest.raises(ValueError):
        API['parse_srt'](text, ['Sales', 'Buyer'])


def assessment():
    ev = [{'cue_id': 1, 'speaker': 'Sales', 'quote': 'Hello?'}]
    return {'rubric': ['opening'], 'scores': [{'dimension': 'opening', 'score': 3, 'reason': 'greeting', 'handbook_quote': 'Ask', 'evidence': ev}],
            'fixes': [{'replacement': 'May I?', 'reason': 'consent', 'handbook_quote': 'Ask', 'evidence': copy.deepcopy(ev)} for _ in range(3)], 'practice_focus': 'listen'}


def test_assessment_binds_current_cue_timestamps():
    a = API['validate_assessment'](assessment(), API['parse_srt'](SRT, ['Sales', 'Buyer']), 'Ask permission')
    assert a['scores'][0]['evidence'][0]['start'] == 0
    assert a['scores'][0]['evidence'][0]['end'] == 2


@pytest.mark.parametrize('mutation', ['quote', 'speaker', 'cue', 'score', 'rubric', 'handbook', 'fix'])
def test_bad_assessments_block(mutation):
    a = assessment()
    if mutation in ('quote', 'speaker'):
        a['scores'][0]['evidence'][0][mutation] = 'fabricated'
    elif mutation == 'cue':
        a['scores'][0]['evidence'][0]['cue_id'] = 99
    elif mutation == 'score':
        a['scores'][0]['score'] = 6
    elif mutation == 'rubric':
        a['rubric'].append('missing')
    elif mutation == 'handbook':
        a['scores'][0]['handbook_quote'] = 'not in book'
    else:
        a['fixes'] = []
    with pytest.raises(ValueError):
        API['validate_assessment'](a, API['parse_srt'](SRT, ['Sales', 'Buyer']), 'Ask permission')


def test_cli_does_not_overwrite_input(tmp_path):
    srt = tmp_path / 'call.srt'
    srt.write_text(SRT)
    proc = subprocess.run([sys.executable, '-I', str(PACKAGE / 'scripts/review_call.py'), '--srt', str(srt), '--speaker', 'Sales', '--other', 'Buyer', '--output', str(srt)], capture_output=True, text=True)
    assert proc.returncode == 2 and srt.read_text() == SRT
