"""Calculator and real-browser tests; memory-only counts are unit cases, not demo material."""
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

PACKAGE = Path(__file__).resolve().parents[1] / 'catalog/inspiration/a-172'
API = runpy.run_path(str(PACKAGE / 'scripts/analyze_funnel.py'))


def test_package_contract_and_skills_validate():
    d = json.loads((PACKAGE / 'catalog.json').read_text())
    assert set(d) == {'schema_version', 'entry', 'prerequisites', 'fixture', 'media', 'evidence'}
    assert d['schema_version'] == 1 and d['entry']['id'] == PACKAGE.name
    assert d['entry']['name'] == '转化漏斗分析师'
    meta = yamlish.loads((PACKAGE / 'skill.yaml').read_text())
    assert meta['name'] == d['entry']['skill_ref']
    assert Skills.validate(meta, (PACKAGE / 'SKILL.md').read_text()) == []
    assert_state_consistent(PACKAGE)


def test_default_formulas_and_separate_rankings():
    r = API['compute']([1000, 200, 80, 20])
    assert [x['conversion_pct'] for x in r['rows']] == ['20.0', '40.0', '25.0']
    assert [x['lost'] for x in r['rows']] == [800, 120, 60]
    assert r['overall_pct'] == '2.0'
    changed = API['compute']([300, 200, 80, 20])['rows']
    assert [i for i, x in enumerate(changed) if x['most_lost']] == [1]
    assert [i for i, x in enumerate(changed) if x['highest_loss_rate']] == [2]


def test_ties_zero_and_small_samples():
    rows = API['compute']([1000, 600, 200, 0])['rows']
    assert [r['most_lost'] for r in rows] == [True, True, False]
    r = API['compute']([0, 0, 0])
    assert r['overall_pct'] is None and r['rows'][0]['conversion_pct'] is None
    assert r['rows'][0]['sample_insufficient'] and not any(x['most_lost'] for x in r['rows'])
    assert API['compute']([50, 50, 50])['rows'][0]['highest_loss_rate'] is False


@pytest.mark.parametrize('counts', [[], [1], [1, 2], [1, -1], [True, 0], [10, 1.5], [10, float('nan')], [9007199254740992, 0]])
def test_invalid_counts_block(counts):
    with pytest.raises(ValueError):
        API['compute'](counts)


def test_browser_live_updates_invalid_input_and_safe_text():
    from playwright.sync_api import sync_playwright
    rows = [dict(step=str(i+1), metric=name, users=str(n), note='') for i, (name, n) in enumerate(zip(['访客', '加购', '下单', '支付'], [1000, 200, 80, 20]))]
    context = dict(start='2026-10-01', end='2026-10-31', cohort='</script><script>window.injected=true</script>')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        requests = []
        page.on('request', lambda req: requests.append(req.url))
        page.set_content(API['page'](rows, context, 30))
        assert page.locator('#overall').inner_text() == '整体转化率 2.0%'
        assert page.evaluate('window.injected') is None
        page.get_by_label('访客', exact=True).fill('300')
        assert page.locator('#overall').inner_text() == '整体转化率 6.7%'
        assert '流失人数最多' in page.locator('tbody tr').nth(1).inner_text()
        assert '流失比例最高' in page.locator('tbody tr').nth(2).inner_text()
        page.get_by_label('支付', exact=True).fill('100')
        assert '结论已暂停' in page.locator('#error').inner_text()
        assert page.locator('#body').inner_text() == ''
        assert page.locator('#overall').inner_text() == ''
        page.get_by_label('支付', exact=True).fill('20')
        assert page.locator('#overall').inner_text() == '整体转化率 6.7%'
        page.set_viewport_size({'width': 375, 'height': 812})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert requests == []
        browser.close()
