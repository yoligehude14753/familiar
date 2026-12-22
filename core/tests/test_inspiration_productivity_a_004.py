from pathlib import Path
from inspiration_state import assert_state_consistent
from pam.feeds.inspiration_catalog import Catalog

ROOT = Path(__file__).resolve().parents[1] / 'catalog' / 'inspiration' / 'a-004'


def test_opportunity_package_has_fixture_and_ready_state():
    assert Catalog.validate(ROOT) == []
    entry = assert_state_consistent(ROOT)
    assert entry['fixture'] and entry['fixture']['files']
