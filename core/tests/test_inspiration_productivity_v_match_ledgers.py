import importlib.util
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'catalog' / 'inspiration' / 'v-match-ledgers'
SPEC = importlib.util.spec_from_file_location('ledger_adapter', ROOT / 'scripts' / 'reconcile.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_authorized_fixture_conserves_both_sides_and_retains_source_rows():
    invoices, bank = MODULE.load(ROOT / 'examples' / 'demo' / 'materials')
    result = MODULE.reconcile(invoices, bank, date_days=7)
    assert result['invoice_total'] == Decimal('64800.00')
    assert result['bank_income'] == Decimal('29073.21')
    assert result['allocated'] == Decimal('24700.00')
    assert result['allocated'] + result['unallocated_income'] == result['bank_income']
    assert result['allocated'] + sum((x['amount'] for x in result['outstanding']), Decimal(0)) == result['invoice_total']
    assert all(a['bank_row'] >= 2 for a in result['allocations'])
    assert all(a['invoice_row'] is None or a['invoice_row'] >= 2 for a in result['allocations'])
    shared = [a for a in result['allocations'] if a['bank_row'] == 11]
    assert {x['invoice_id'] for x in shared} == {'TEST-2026-007', 'TEST-2026-008'}
    assert sum((x['amount'] for x in shared), Decimal(0)) == Decimal('7300.00')
    pending = [a for a in result['allocations'] if a['status'] == 'pending_review']
    assert len(pending) == 1
    assert pending[0]['invoice_id'] == 'TEST-2026-004'
    assert pending[0]['amount'] == Decimal(0) and pending[0]['difference'] == Decimal('30.00')


def test_changed_amount_and_duplicate_candidate_change_reconciliation():
    invoices, bank = MODULE.load(ROOT / 'examples' / 'demo' / 'materials')
    baseline = MODULE.reconcile(invoices, bank, date_days=7)

    changed_bank = [dict(row) for row in bank]
    changed_transaction = next(row for row in changed_bank if row['收入'] == Decimal('3600.00'))
    changed_transaction['收入'] = Decimal('3500.00')
    changed = MODULE.reconcile(invoices, changed_bank, date_days=7)
    assert changed['allocated'] == baseline['allocated'] - Decimal('3600.00')
    assert any(a['status'] == 'pending_review' and a.get('difference') == Decimal('100.00')
               for a in changed['allocations'])

    duplicate_invoice = dict(invoices[2], 账单号='TEST-2026-013')
    ambiguous = MODULE.reconcile(invoices + [duplicate_invoice], bank, date_days=7)
    assert any(a['bank_row'] == 6 and a['status'] == 'ambiguous' and a['amount'] == Decimal(0)
               for a in ambiguous['allocations'])
