"""In-memory algorithm cases plus the de-identified demo fixture, batch CLI and independent accept.py."""
import copy
import json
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

PACKAGE = Path(__file__).resolve().parents[1] / 'catalog/inspiration/scene-video-sales-inventory'
API = runpy.run_path(str(PACKAGE / 'scripts/check_inventory.py'))
NOW = '2026-11-04T10:00:00+08:00'


def case():
    key = {'sku': 'test-part', 'warehouse': 'test-location', 'unit': 'piece'}
    reservation = dict(key, reservation_id='unit-r1', order_ref='unit-order-1', quantity=4,
                       start='2026-11-04T09:00:00+08:00', end='2026-11-04T18:00:00+08:00', status='reserved')
    return {'source': 'in-memory unit case, not business data', 'snapshot_at': NOW, 'stock_basis': 'gross_before_reservations', 'reservations_complete': True,
            'stock': [dict(key, on_hand=10, protected=2)], 'reservations': [reservation],
            'rules': {'max_age_seconds': 3600, 'allowed_purposes': ['dimension_check'], 'max_loan_quantity': 3, 'max_loan_seconds': 36000},
            'request': dict(key, quantity=3, purpose='dimension_check', start='2026-11-04T11:00:00+08:00', return_by='2026-11-04T16:00:00+08:00')}


def test_package_contract_and_skills_validate():
    d = json.loads((PACKAGE / 'catalog.json').read_text())
    assert set(d) == {'schema_version', 'entry', 'prerequisites', 'fixture', 'media', 'evidence'}
    assert d['entry']['id'] == PACKAGE.name and d['schema_version'] == 1
    assert d['entry']['name'] == '库存借样参谋'
    meta = yamlish.loads((PACKAGE / 'skill.yaml').read_text())
    assert meta['name'] == d['entry']['skill_ref']
    assert Skills.validate(meta, (PACKAGE / 'SKILL.md').read_text()) == []
    assert_state_consistent(PACKAGE)
    assert {f['path'] for f in d['fixture']['files']} == {'fixtures/stock-sh.json', 'fixtures/stock-sz.json', 'fixtures/stock-bj.json'}
    assert all(f['prerequisite_id'] == 'stock_export' and f['public'] for f in d['fixture']['files'])
    assert d['entry']['source'][0]['license'] != 'unknown'
    from pam.feeds.inspiration_catalog import Catalog
    assert Catalog.validate(PACKAGE) == []


def test_available_and_evidence_no_input_mutation():
    data = case()
    before = copy.deepcopy(data)
    r = API['evaluate'](data, NOW)
    assert r['available'] == 4 and r['reserved_for_interval'] == 4 and r['can_borrow']
    assert r['reservation_evidence'][0]['order_ref'] == 'unit-order-1'
    assert data == before


def test_boundary_cancelled_and_fulfilled_do_not_reserve():
    for status in ('cancelled', 'fulfilled'):
        d = case()
        d['reservations'][0]['status'] = status
        assert API['evaluate'](d, NOW)['available'] == 8
    d = case()
    d['reservations'][0]['end'] = d['request']['start']
    assert API['evaluate'](d, NOW)['available'] == 8


def test_overlapping_distinct_orders_are_conservatively_summed():
    d = case()
    d['reservations'].append(dict(d['reservations'][0], reservation_id='unit-r2', order_ref='unit-order-2', quantity=5))
    r = API['evaluate'](d, NOW)
    assert r['raw_available'] == -1 and r['available'] == 0
    assert not r['can_borrow'] and 'stock_overallocated' in r['blockers']


@pytest.mark.parametrize('issue', ['stale', 'purpose', 'quantity', 'duration'])
def test_policy_and_stale_never_allow(issue):
    d = case()
    if issue == 'stale':
        d['snapshot_at'] = '2026-11-04T08:00:00+08:00'
    elif issue == 'purpose':
        d['request']['purpose'] = 'unknown'
    elif issue == 'quantity':
        d['request']['quantity'] = 5
    else:
        d['rules']['max_loan_seconds'] = 60
    r = API['evaluate'](d, NOW)
    assert not r['can_borrow'] and r['blockers']
    if issue == 'stale':
        assert r['decision'] == 'needs_review'


@pytest.mark.parametrize('issue', ['duplicate', 'unit', 'net_stock', 'incomplete', 'future', 'timezone', 'negative', 'unknown_status'])
def test_ambiguous_or_invalid_input_blocks(issue):
    d = case()
    if issue == 'duplicate':
        d['reservations'].append(copy.deepcopy(d['reservations'][0]))
    elif issue == 'unit':
        d['request']['unit'] = 'box'
    elif issue == 'net_stock':
        d['stock_basis'] = 'net_available'
    elif issue == 'incomplete':
        d['reservations_complete'] = False
    elif issue == 'future':
        d['snapshot_at'] = '2026-11-04T11:00:00+08:00'
    elif issue == 'timezone':
        d['request']['start'] = '2026-11-04T11:00:00'
    elif issue == 'negative':
        d['stock'][0]['on_hand'] = -1
    else:
        d['reservations'][0]['status'] = 'mystery'
    with pytest.raises(ValueError):
        API['evaluate'](d, NOW)


def run_batch(tmp_path):
    out = tmp_path / 'result.json'
    cmd = [sys.executable, '-I', str(PACKAGE / 'scripts/check_inventory.py'), '--as-of', '2026-11-04T10:00:00+08:00', '--output', str(out)]
    for name in ('stock-sh.json', 'stock-sz.json', 'stock-bj.json'):
        cmd += ['--input', str(PACKAGE / 'fixtures' / name)]
    subprocess.run(cmd, check=True, capture_output=True)
    return json.loads(out.read_text())


def test_fixture_batch_decisions(tmp_path):
    r = run_batch(tmp_path)
    assert {s['file']: s['status'] for s in r['snapshots']} == {'stock-sh.json': 'ok', 'stock-sz.json': 'stale', 'stock-bj.json': 'blocked'}
    got = {q['request_id']: q for q in r['requests']}
    assert {k: v['decision'] for k, v in got.items()} == {
        'LR-01': 'conditionally_eligible', 'LR-02': 'not_eligible', 'LR-03': 'not_eligible', 'LR-04': 'rejected',
        'LR-05': 'not_eligible', 'LR-06': 'needs_review', 'LR-07': 'blocked'}
    assert got['LR-01']['available'] == 6 and got['LR-01']['reserved_for_interval'] == 11
    assert {e['reservation_id'] for e in got['LR-01']['reservation_evidence']} == {'R-101', 'R-106', 'R-107'}
    assert set(got['LR-03']['blockers']) == {'loan_limit_exceeded', 'insufficient_available_stock'}
    assert got['LR-06']['blockers'] == ['snapshot_stale'] and not got['LR-06']['can_borrow']


def write_outputs(d, result, report):
    d.mkdir()
    (d / 'result.json').write_text(json.dumps(result, ensure_ascii=False))
    (d / 'report.md').write_text(report)


REPORT = """# 借样判断报告（只读，不占用库存）
公式：on_hand 毛库存 - protected 保护量 - 重叠有效占用；cancelled 取消与已履约不计。
- LR-01 条件符合，可用量 6，SO-2026-1188、LN-2026-0045、SO-2026-1210
- LR-02 用途不允许
- LR-03 超限，SO-2026-1220、LN-2026-0050
- LR-04 单位 box 不匹配
- LR-05 借期超长，SO-2026-1199
- LR-06 SZ 快照过期，SO-2026-1150
- LR-07 R-301 重复，拒绝
"""


def test_accept_distinguishes_right_and_wrong(tmp_path):
    result = run_batch(tmp_path)
    accept = [sys.executable, '-I', str(PACKAGE / 'scripts/accept.py'), '--outputs']
    write_outputs(tmp_path / 'good', result, REPORT)
    assert subprocess.run(accept + [str(tmp_path / 'good')], capture_output=True).returncode == 0
    bad = copy.deepcopy(result)
    bad['requests'][5]['decision'] = 'conditionally_eligible'
    write_outputs(tmp_path / 'bad', bad, REPORT)
    assert subprocess.run(accept + [str(tmp_path / 'bad')], capture_output=True).returncode == 1
    write_outputs(tmp_path / 'noreport', result, '# 空\n')
    assert subprocess.run(accept + [str(tmp_path / 'noreport')], capture_output=True).returncode == 1
