import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from inspiration_state import assert_state_consistent

ROOT = Path(__file__).resolve().parents[1] / 'catalog' / 'inspiration' / 'scope-auto-accounting'
SCRIPTS = ROOT / 'scripts'

# dumpsys notification 的最小片段：两条测试付款通知和一条促销
DUMP = """
    NotificationRecord(0x1: pkg=com.android.shell user=UserHandle{0} id=2020 tag=wxpay_demo_001 importance=3 key=x: Notification())
      key=0|com.android.shell|2020|wxpay_demo_001|2000
            when=1793850000000/1793850000000
                android.title=String (微信支付)
                android.text=String (微信支付凭证　已支付¥28.50　商户：瑞幸咖啡（望京SOHO店）　支付方式：零钱)
    NotificationRecord(0x2: pkg=com.android.shell user=UserHandle{0} id=2020 tag=promo_demo_003 importance=3 key=x: Notification())
      key=0|com.android.shell|2020|promo_demo_003|2000
            when=1793850001000/1793850001000
                android.title=String (淘宝)
                android.text=String (双11返场　满300减50　券已到账)
"""


def load_script(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_state_matches_evidence_and_upstream_is_reference_only():
    assert_state_consistent(ROOT)
    contract = json.loads((ROOT / 'references' / 'work-contract.json').read_text())
    review = json.loads((ROOT / 'references' / 'source-review.json').read_text())
    assert contract['id'] == review['catalog_id'] == ROOT.name
    assert review['schema_version'] == 'source-review-v1'
    upstream = contract['upstream']
    assert upstream['repository'] == review['upstream']['repository']
    assert upstream['commit'] == review['upstream']['pinned_commit']
    assert len(upstream['commit']) == 40 and all(c in '0123456789abcdef' for c in upstream['commit'])
    # 许可说明前的 SPDX 标识是枚举，后面的证据说明可改措辞。
    assert upstream['code_license'].split()[0] in {'GPL-3.0'}
    for key in ('inputs', 'outputs', 'acceptance', 'blockers'):
        assert isinstance(contract[key], list) and contract[key]
        assert all(isinstance(value, str) and value for value in contract[key])
    assert isinstance(review['upstream']['license_headers_conflict'], str)
    assert review['upstream']['license_headers_conflict']



def test_ledger_dedupes_ignores_other_sources_and_reads_back(tmp_path):
    notes = load_script('capture_notifications').parse(DUMP)
    capture = tmp_path / 'capture.json'
    capture.write_text(json.dumps({'status': 'captured', 'serial': 'emulator-5600', 'captured_at': 'x', 'notifications': notes}))
    ledger = tmp_path / 'ledger.sqlite'
    args = [sys.executable, '-I', str(SCRIPTS / 'record_ledger.py'), '--capture', str(capture),
            '--rules', str(ROOT / 'fixtures/demo/rules.json'), '--ledger', str(ledger)]
    subprocess.run(args + ['--readback', str(tmp_path / 'a.json')], check=True, capture_output=True)
    subprocess.run(args + ['--readback', str(tmp_path / 'b.json')], check=True, capture_output=True)
    first, second = (json.loads((tmp_path / f).read_text()) for f in ('a.json', 'b.json'))
    assert first['status'] == 'verified' and len(first['inserted']) == 1
    assert second['inserted'] == [] and second['duplicates_skipped'] == first['inserted']
    assert [i['source_key'].split('|')[3] for i in first['ignored']] == ['promo_demo_003']
    row = sqlite3.connect(ledger).execute('SELECT merchant, amount_cents, category FROM entries').fetchone()
    assert row == ('瑞幸咖啡（望京SOHO店）', 2850, '餐饮')
