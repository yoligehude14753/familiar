"""Synthetic receipt conservation checks, independent of report templates and user data."""

import json
import os
import sqlite3

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import billing, census, scan_cache
from pam.annual_report.parsers import iter_files, parse_file
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence, usage_of

TS = '2026-06-15T10:00:00Z'
MS = 1781517600000
MODEL = 'gpt-5.6'


def write(path, *events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(event) + '\n' for event in events), encoding='utf8')
    return path


def collect(root, files, blocked=()):
    rows = census._collect(files, year=2026, tz_name='UTC', workers=1, progress=None,
                           cache=str(root / 'qa.sqlite'), blocked=blocked)
    visible = [row for row in rows if not row.privacy_blocked]
    for row in visible:
        if row.slices:
            assert row.usage == usage_of(row.slices)
    return visible


def call(key, output=3, **fields):
    return dict(type='assistant', timestamp=MS, message=dict(role='assistant', id=key, model=MODEL,
                usage=dict(input_tokens=17, output_tokens=output)), **fields)


def test_seeded_dsh_prefix_cold_warm_and_subset(tmp_path):
    def event(key):
        return dict(type='assistant/message', time=MS, data=dict(message=dict(id=key, role='assistant', model=MODEL),
                    usage=dict(inputTokens=17, outputTokens=3, totalTokens=20)))

    prefix = [event(str(index)) for index in range(256)]
    files = [(BY_ID['dsh'], write(tmp_path / f'{index}.jsonl', *prefix, event(f'own-{index}')))
             for index in range(4)]
    for selected in (files, files[::-1], files[-1:]):
        assert sum(row.usage.total for row in collect(tmp_path, selected)) == 20 * (256 + len(selected))


@pytest.mark.parametrize('source', ['claude', 'workbuddy'])
def test_main_direct_nested_and_clone(tmp_path, monkeypatch, source):
    monkeypatch.setenv('PAM_AGENT_HOME', str(tmp_path))
    monkeypatch.delenv('CODEX_HOME', raising=False)
    root = tmp_path / f'.{source}/projects/demo'

    def message(key):
        if source == 'claude':
            return call(key, cwd='/visible')
        raw = dict(prompt_tokens=17, prompt_cache_hit_tokens=12, prompt_cache_miss_tokens=5,
                   completion_tokens=3, total_tokens=20)
        return dict(type='message', role='assistant', id=key, sessionId='parent', cwd='/visible', timestamp=MS,
                    providerData=dict(model=MODEL, rawUsage=raw, usage=dict(inputTokens=1, outputTokens=1)))

    write(root / 'parent.jsonl', message('parent'))
    children = root / 'parent/subagents'
    write(children / 'agent-a.jsonl', message('parent'), message('child'))
    write(children / 'workflow/agent-b.jsonl', message('child'), message('nested'))
    write(children / 'workflow/agent-copy.jsonl', message('nested'))
    files = list(iter_files(tmp_path, since=0, until=float('inf'), only_source_ids=None))
    assert len(files) == 4
    for order in (files, files[::-1]):
        rows = collect(tmp_path, order)
        assert sum(row.usage.total for row in rows) == 60
        assert sum(row.usage.total for row in rows if not row.human) == 40
        assert not any(row.turns or row.user_texts for row in rows if not row.human)
    assert not collect(tmp_path, files, ('/visible',))


def test_claude_stream_tail_copied_between_files(tmp_path):
    partial = call('same', 1, requestId='request')
    final = call('same', 3, requestId='request')
    files = [(BY_ID['claude'], write(tmp_path / 'partial.jsonl', partial)),
             (BY_ID['claude'], write(tmp_path / 'complete.jsonl', partial, final, call('distinct')))]
    for selected in (files[1:], files, files[::-1]):
        assert sum(row.usage.total for row in collect(tmp_path, selected)) == 40


def test_mixed_cwd_scoped_cache(tmp_path):
    path = write(tmp_path / 'mixed.jsonl', call('a', cwd='/open'), call('b', cwd='/deny'), call('c'),
                 dict(type='user', timestamp=MS, message=dict(content='private-canary')))
    for blocked, expected in [((), 60), (('/deny',), 20), ((), 60)]:
        rows = collect(tmp_path, [(BY_ID['claude'], path)], blocked)
        assert not any(row.user_texts for row in rows)
        assert sum(row.usage.total for row in rows) == expected


def snapshot(total, last, timestamp=TS):
    def counts(amount):
        return dict(input_tokens=amount, cached_input_tokens=0, output_tokens=0, total_tokens=amount)

    info = dict(total_token_usage=counts(total), last_token_usage=counts(last))
    return dict(timestamp=timestamp, type='event_msg', payload=dict(type='token_count', info=info))


def rollout(root, sid, *events, **meta):
    return BY_ID['codex'], write(root / f'rollout-{sid}.jsonl',
        dict(timestamp=TS, type='session_meta', payload=dict(id=sid, source='cli', cwd='/open', **meta)),
        dict(timestamp=TS, type='turn_context', payload=dict(model=MODEL)), *events)


def test_codex_first_last_not_inherited_total(tmp_path):
    first = snapshot(1013, 13)
    file = rollout(tmp_path, 'child', first, first, snapshot(1026, 13), forked_from='old')
    assert sum(row.usage.total for row in collect(tmp_path, [file])) == 26


def test_codex_fork_exact_replayed_event(tmp_path):
    first = snapshot(13, 13)
    parent = rollout(tmp_path, 'parent', first, snapshot(18, 5, '2026-06-15T10:01:00Z'))
    child = rollout(tmp_path, 'child', first, snapshot(20, 7, '2026-06-15T10:02:00Z'), forked_from='parent')
    for order in ([parent, child], [child, parent]):
        assert sum(row.usage.total for row in collect(tmp_path, order)) == 25


@pytest.mark.parametrize('source', ['pi', 'qoder', 'antigravity', 'devin'])
def test_fresh_input_is_not_cache_inclusive(tmp_path, source):
    path = tmp_path / 'transcript.jsonl'
    metrics = dict(input_tokens=17, cache_read_tokens=12, output_tokens=3)
    if source == 'antigravity':
        write(path, dict(step_index=1, source='MODEL', type='PLANNER_RESPONSE', status='done',
                         created_at=TS, model='gemini-3.5-pro', **metrics))
    elif source == 'devin':
        path = tmp_path / 'sessions.db'
        payload = dict(message_id='one', role='assistant', content='ok',
                       metadata=dict(created_at=TS, generation_model='swe-2-high', metrics=metrics))
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE sessions(id, working_directory, backend_type, model, created_at)')
            db.execute('INSERT INTO sessions VALUES (?,?,?,?,?)', ('sid', '/open', 'openai', 'other', MS))
            db.execute('CREATE TABLE message_nodes(session_id, node_id, chat_message, created_at)')
            db.execute('INSERT INTO message_nodes VALUES (?,?,?,?)', ('sid', 1, json.dumps(payload), MS // 1000))
    else:
        event = call('one')
        event['message']['usage'] = (dict(input=17, cacheRead=12, output=3) if source == 'pi' else
                                     dict(input_tokens=17, cache_read_input_tokens=12, output_tokens=3))
        write(path, event)
    row, = parse_file(BY_ID[source], path, year=2026)
    assert row.usage == Usage(input=17, cached_input=12, output=3)
    assert row.measured_usage() == row.usage
    assert billing.build_tokens([row])['measured_cached_input'] == 12
    if source == 'devin':
        assert row.slices[0].model == 'swe-2-high'


@pytest.mark.parametrize('noise', ['cursor', 'unverified', 'estimated_slice'])
def test_pricing_population(noise):
    book = PriceBook.load(with_override=False)
    good = Session('claude', 'claude', 'a', '', 1, 2)
    good.push_slice(Usage(input=100000, output=5000, reasoning=1000), model=MODEL)
    good.push_slice(Usage(input=3000), model='qa-unknown')
    extra = Session(noise, noise, 'b', '', 1, 2, model=MODEL)
    if noise == 'cursor':
        extra.estimated = True
        extra.usage = Usage(input=999999)
    else:
        evidence = UsageEvidence(parser='qa', unverified=noise == 'unverified', estimated=noise == 'estimated_slice')
        extra.push_slice(Usage(input=999999, evidence=evidence), model=MODEL)
    tokens, cost = billing.build_billing([good, extra], book)
    assert tokens['dimensions']['total']['known_sum'] == 108000
    assert cost['usd'] == billing.build_cost([good], book)['usd'] > 0
    assert cost['priced_tokens'] == 105000 and cost['unpriced_tokens'] == 3000
    assert tokens['total'] == 108000


def test_stale_scan_and_census_invalidated():
    assert scan_cache.CACHE_SCHEMA > 8 and census.CENSUS_VERSION > 11
    assert not census.census_is_current({'censused_with': 11})


def test_old_cache_payload_cannot_survive_upgrade(tmp_path, monkeypatch):
    path = tmp_path / 'session.jsonl'
    files = [(BY_ID['claude'], write(path, call('one', 1)))]
    with monkeypatch.context() as old:
        old.setattr(scan_cache, 'CACHE_SCHEMA', 8)
        assert collect(tmp_path, files)[0].usage.total == 18
    stamp = path.stat()
    write(path, call('one', 3))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert collect(tmp_path, files)[0].usage.total == 20


def test_codex_transitive_fork_and_identical_stranger(tmp_path):
    first, second = snapshot(13, 13), snapshot(18, 5)
    files = [rollout(tmp_path, 'a', first), rollout(tmp_path, 'b', first, second, forked_from_id='a'),
             rollout(tmp_path, 'c', first, second, snapshot(25, 7), forked_from='b'),
             rollout(tmp_path, 'd', first, second)]
    for order in (files, files[::-1]):
        assert sum(row.usage.total for row in collect(tmp_path, order)) == 43


@pytest.mark.parametrize('last,hit', [(101, 0), (50, 0), (5, 40)])
def test_codex_first_bounds(tmp_path, last, hit):
    event = snapshot(100, last)
    info = event['payload']['info']
    info['total_token_usage']['cached_input_tokens'] = 90
    info['last_token_usage']['cached_input_tokens'] = hit
    rows = collect(tmp_path, [rollout(tmp_path, 'one', event)])
    measured = sum((row.measured_usage() for row in rows), Usage())
    assert measured.input <= 10 and measured.total <= min(100, last)


def test_claude_conflict_cannot_resurrect_or_swallow_reused_local_id(tmp_path):
    events = [call('msg_stream', size) for size in (1, 5, 6, 7)] + [call('local'), call('local')]
    events[2]['message']['usage']['input_tokens'] = 16
    for index, event in enumerate(events):
        event['timestamp'] += index * 1000
    files = [(BY_ID['claude'], write(tmp_path / f'{index}.jsonl', event)) for index, event in enumerate(events)]
    for selected, expected in [(files[:2], 22), (files[4:], 40), (files, 40), (files[::-1], 40)]:
        assert sum(row.measured_usage().total for row in collect(tmp_path, selected)) == expected


def test_workbuddy_inconsistent_raw_cannot_displace_summary(tmp_path):
    raw = dict(prompt_tokens=90, prompt_cache_hit_tokens=80, prompt_cache_miss_tokens=10,
               completion_tokens=10, total_tokens=999)
    provider = dict(model=MODEL, rawUsage=raw, usage=dict(inputTokens=17, outputTokens=3))
    event = dict(type='message', role='assistant', id='one', timestamp=MS, providerData=provider)
    row, = parse_file(BY_ID['workbuddy'], write(tmp_path / 'one.jsonl', event), year=2026)
    assert row.measured_usage().total == 20


def test_proxy_model_is_priced_and_unknown_stays_unpriced_no_dash_note():
    book = PriceBook.load(with_override=False)
    row = Session('claude', 'claude', 'one', '', 1, 2)
    row.push_slice(Usage(input=900000, evidence=UsageEvidence(parser='qa', estimated=True)), model=MODEL)
    row.push_slice(Usage(input=800000), model='claude-opus-5-5-high')
    row.push_slice(Usage(input=700000), model='qa-unknown')
    tokens, cost = billing.build_billing([row], book)
    assert tokens['total'] == tokens['measured_tokens'] == tokens['dimensions']['total']['known_sum'] == 1500000
    # proxy 参考价（4 维齐全）直接算钱，不再整项归零；只剩真正查不到族的未收录模型记 unpriced。
    assert cost['proxy_tokens'] == 0
    assert cost['priced_tokens'] == 800000 and cost['unpriced_tokens'] == 700000
    assert cost['usd'] == 4.0 and cost['by_model'][0]['name'] == 'Claude Opus 5.5'
    assert cost['price_basis'] == 'family-proxy' and cost['priced_subtotal'] == 4.0
    view = billing.present(tokens, cost)['cost']
    assert view['available'] is True and view['amount'] == 4.0 and view['display'] == '$4.00'
    assert view['known_subtotal'] == 4.0 and view['known_subtotal_display'] == '$4.00'
    assert view['note'] == '' and '未计价' not in view['note']
