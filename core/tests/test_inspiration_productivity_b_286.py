import csv
import importlib.util
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'catalog' / 'inspiration' / 'b-286'
SPEC = importlib.util.spec_from_file_location('sales_adapter', ROOT / 'scripts' / 'analyze_sales.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_licensed_fixture_and_alternate_periods_recompute():
    result, clean, _ = MODULE.analyze(ROOT / 'examples' / 'demo' / 'materials',
                                      ('2026-04-01', '2026-06-30'),
                                      ('2025-04-01', '2025-06-30'),
                                      MODULE.date.fromisoformat('2026-10-08'))
    assert result['cleaning'] == {'raw_rows': 3117, 'duplicates': 42, 'test_rows': 2,
                                  'clean_rows': 3073, 'orders': 2672}
    assert result['current']['sales'] == MODULE.D('98138')
    assert result['prior']['sales'] == MODULE.D('86772')
    assert sum((r['单价'] * r['数量'] for r in clean if '2026-04-01' <= r['下单日期'] <= '2026-06-30'), MODULE.D(0)) == result['current']['sales']
    assert '无成本，不能算毛利' in result['limits']


def test_recorded_default_run_is_not_familiar_run():
    receipt = json.loads((ROOT / 'evidence' / 'local' / 'receipt.json').read_text())
    assert receipt['execution_kind'] == 'local_adapter'
    assert receipt['familiar_run_id'] is None
    with (ROOT / 'evidence' / 'local' / 'clean.csv').open(encoding='utf-8-sig', newline='') as f:
        assert len(list(csv.DictReader(f))) == 3073


def test_changed_order_input_recomputes_sales(tmp_path):
    materials = tmp_path / 'materials'
    shutil.copytree(ROOT / 'examples' / 'demo' / 'materials', materials)
    orders_path = materials / 'orders_2024-10_2026-09.csv'
    with orders_path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)
    changed_row = next(r for r in rows if r['下单日期'] == '2025-10-01')
    quantity = int(changed_row['数量'])
    changed_row['单价'] = str(MODULE.D(changed_row['单价']) + MODULE.D('1'))
    with orders_path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    baseline, _, _ = MODULE.analyze(ROOT / 'examples' / 'demo' / 'materials',
                                     MODULE.DEFAULT_CURRENT, MODULE.DEFAULT_PRIOR,
                                     MODULE.date.fromisoformat('2026-10-08'))
    changed, _, _ = MODULE.analyze(materials, MODULE.DEFAULT_CURRENT, MODULE.DEFAULT_PRIOR,
                                    MODULE.date.fromisoformat('2026-10-08'))
    assert changed['current']['sales'] == baseline['current']['sales'] + quantity
    assert changed['inputs']['orders_2024-10_2026-09.csv'] != baseline['inputs']['orders_2024-10_2026-09.csv']
