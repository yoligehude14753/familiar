"""In-memory constraint cases exercise code only; they are not authorized business demo inputs."""
import copy
import json
from pathlib import Path
import runpy

import pytest
from pam.base import yamlish
from pam.tools.skills.skills import Skills
from inspiration_state import assert_state_consistent

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).resolve().parents[1] / 'catalog/inspiration/scene-video-sales-bom'
API = runpy.run_path(str(PACKAGE / 'scripts/compare_bom.py'))


def case():
    price = dict(amount='1.10', currency='CNY', tax_basis='tax_included', unit='piece', quoted_at='2026-11-04', source='unit-test quote')
    candidate = {'part': 'unit-candidate', 'specs': {'voltage': {'value': '24', 'unit': 'V', 'source': 'unit-test datasheet p1'},
                   'certifications': {'value': ['unit-cert-A'], 'unit': 'literal', 'source': 'unit-test cert'}},
                 'origin': {'country': 'CN', 'source': 'unit-test origin'},
                 'compatibility': {'status': 'verified', 'source': 'unit-test engineering record'}, 'price': dict(price, amount='0.90')}
    return {'max_quote_age_days': 30, 'allowed_origins': ['CN'], 'lines': [
        {'line_id': 'unit-line', 'quantity': 3, 'requirements': {'voltage': {'op': 'min', 'value': '24', 'unit': 'V'},
         'certifications': {'op': 'contains', 'value': ['unit-cert-A'], 'unit': 'literal'}},
         'original': {'part': 'unit-original', 'price': price}, 'candidates': [candidate]}]}


def test_package_contract_and_skills_validate():
    d = json.loads((PACKAGE / 'catalog.json').read_text())
    assert set(d) == {'schema_version', 'entry', 'prerequisites', 'fixture', 'media', 'evidence'}
    assert d['schema_version'] == 1 and d['entry']['id'] == PACKAGE.name
    assert d['entry']['name'] == 'BOM降本分析师'
    meta = yamlish.loads((PACKAGE / 'skill.yaml').read_text())
    assert meta['name'] == d['entry']['skill_ref']
    assert Skills.validate(meta, (PACKAGE / 'SKILL.md').read_text()) == []
    assert d['fixture'] is not None and d['fixture']['id'] == 'scene-video-sales-bom-gpu-workstation'
    assert_state_consistent(PACKAGE)


def test_decimal_totals_and_no_input_mutation():
    d = case()
    before = copy.deepcopy(d)
    r = API['compare'](d, '2026-11-04')
    assert r['baseline_total'] == '3.30' and r['proposed_total'] == '2.70' and r['saving'] == '0.60'
    assert r['lines'][0]['proposed_part'] == 'unit-candidate'
    assert d == before


@pytest.mark.parametrize('issue', ['hard_fail', 'missing_spec', 'unit', 'spec_source', 'compatibility', 'failed_compatibility', 'cert', 'origin', 'currency', 'tax', 'stale', 'future', 'missing_price', 'nan'])
def test_invalid_unknown_and_incomparable_candidates_never_pass(issue):
    d = case()
    c = d['lines'][0]['candidates'][0]
    if issue == 'hard_fail':
        c['specs']['voltage']['value'] = '12'
    elif issue == 'missing_spec':
        del c['specs']['voltage']
    elif issue == 'unit':
        c['specs']['voltage']['unit'] = 'mV'
    elif issue == 'spec_source':
        c['specs']['voltage']['source'] = ''
    elif issue in ('compatibility', 'failed_compatibility'):
        c['compatibility']['status'] = 'unknown' if issue == 'compatibility' else 'failed'
    elif issue == 'cert':
        c['specs']['certifications']['value'] = []
    elif issue == 'origin':
        c['origin']['country'] = 'unknown'
    elif issue == 'currency':
        c['price']['currency'] = 'USD'
    elif issue == 'tax':
        c['price']['tax_basis'] = 'tax_excluded'
    elif issue == 'stale':
        c['price']['quoted_at'] = '2025-11-04'
    elif issue == 'future':
        c['price']['quoted_at'] = '2027-11-04'
    elif issue == 'missing_price':
        del c['price']
    else:
        c['specs']['voltage']['value'] = 'NaN'
    r = API['compare'](d, '2026-11-04')
    line = r['lines'][0]
    assert line['proposed_part'] == 'unit-original' and line['saving'] == '0.00'
    assert not line['candidates'][0]['eligible_on_supplied_evidence']
    assert line['candidates'][0]['blockers']
    if issue == 'hard_fail':
        assert line['candidates'][0]['checks'][0]['status'] == 'fail'
    elif issue in ('missing_spec', 'unit', 'spec_source', 'nan'):
        assert line['candidates'][0]['checks'][0]['status'] == 'unknown'


def test_cheapest_qualified_candidate_selected_not_first_or_invalid_cheapest():
    d = case()
    good = copy.deepcopy(d['lines'][0]['candidates'][0])
    good['part'], good['price']['amount'] = 'cheaper-qualified', '.80'
    bad = copy.deepcopy(good)
    bad['part'], bad['price']['amount'], bad['compatibility']['status'] = 'cheap-unverified', '.01', 'unknown'
    d['lines'][0]['candidates'] += [good, bad]
    assert API['compare'](d, '2026-11-04')['lines'][0]['proposed_part'] == 'cheaper-qualified'


@pytest.mark.parametrize('issue', ['empty', 'duplicate', 'missing_original_quote', 'mixed_original_currency'])
def test_baseline_errors_block_calculation(issue):
    d = case()
    if issue == 'empty':
        d['lines'] = []
    elif issue == 'duplicate':
        d['lines'].append(copy.deepcopy(d['lines'][0]))
    elif issue == 'missing_original_quote':
        del d['lines'][0]['original']['price']
    else:
        other = copy.deepcopy(d['lines'][0])
        other['line_id'] = 'other-line'
        other['original']['price']['currency'] = 'USD'
        d['lines'].append(other)
    with pytest.raises((ValueError, KeyError)):
        API['compare'](d, '2026-11-04')
