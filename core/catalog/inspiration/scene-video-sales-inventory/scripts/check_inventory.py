# Read stock and reservation exports; compute conservative availability for a sample-loan interval.
# Run: python3 -I check_inventory.py --input A.json [--input B.json ...] --as-of ISO_WITH_OFFSET --output RESULT.json
#      Each input holds one snapshot with either "request" (single) or "requests" (list, each with request_id).
# Requires Python 3 standard library; a coherent stock/reservation snapshot and explicit loan rules.
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path


class RequestError(ValueError):
    """A problem with one loan request only; the snapshot itself stays usable."""


def instant(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError('timestamps require timezone offsets')
    return dt


def quantity(value, name, positive=False):
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError(name + ' must be a nonnegative integer' + (' greater than zero' if positive else ''))
    return value


def stock_key(row):
    values = tuple(row[k] for k in ('sku', 'warehouse', 'unit'))
    if any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError('sku, warehouse and unit are required')
    return values


def snapshot_context(data, as_of):
    now = instant(as_of)
    snapshot = instant(data['snapshot_at'])
    if not str(data['source']).strip() or data.get('reservations_complete') is not True:
        raise ValueError('source and explicit complete reservation export required')
    if data.get('stock_basis') != 'gross_before_reservations':
        raise ValueError('gross stock before reservations required; net available stock would be deducted twice')
    age = (now - snapshot).total_seconds()
    if age < 0:
        raise ValueError('snapshot is in the future')
    rules = data['rules']
    ttl = quantity(rules['max_age_seconds'], 'max_age_seconds', True)
    stock = {}
    for row in data['stock']:
        k = stock_key(row)
        if k in stock:
            raise ValueError('duplicate stock key; aggregate authorized lots before use')
        stock[k] = {'on_hand': quantity(row['on_hand'], 'on_hand'),
                    'protected': quantity(row['protected'], 'protected')}
    rows, seen = [], set()
    for row in data['reservations']:
        rid = row['reservation_id']
        if not isinstance(rid, str) or not rid or rid in seen:
            raise ValueError('missing or duplicate reservation_id')
        seen.add(rid)
        k = stock_key(row)
        if k not in stock:
            raise ValueError('reservation key absent from stock; export inconsistent')
        qty = quantity(row['quantity'], 'reservation.quantity')
        rstart, rend = instant(row['start']), instant(row['end'])
        if rend <= rstart or row['status'] not in ('reserved', 'borrowed', 'cancelled', 'fulfilled') or not str(row['order_ref']).strip():
            raise ValueError('invalid reservation dates, status or order reference')
        rows.append((k, rstart, rend, {'reservation_id': rid, 'order_ref': row['order_ref'], 'quantity': qty,
                                       'start': row['start'], 'end': row['end'], 'status': row['status']}))
    allowed = rules['allowed_purposes']
    if not isinstance(allowed, list) or not allowed or any(not isinstance(x, str) or not x.strip() for x in allowed):
        raise ValueError('allowed_purposes must be an explicit nonempty list')
    for name in ('max_loan_quantity', 'max_loan_seconds'):
        quantity(rules[name], name, True)
    return now, snapshot, age, ttl, rules, stock, rows


def judge(data, request, ctx):
    now, snapshot, age, ttl, rules, stock, rows = ctx
    try:
        key = stock_key(request)
        amount = quantity(request['quantity'], 'request.quantity', True)
        start, end = instant(request['start']), instant(request['return_by'])
    except (ValueError, KeyError, TypeError) as exc:
        raise RequestError('invalid request: ' + str(exc))
    if start < now or end <= start:
        raise RequestError('loan start must not precede as-of; return must follow start')
    if key not in stock:
        raise RequestError('requested SKU/warehouse/unit absent from stock; units are never converted or mixed')
    reservations = [ev for k, rs, re_, ev in rows
                    if k == key and ev['status'] in ('reserved', 'borrowed') and rs < end and re_ > start]
    selected = stock[key]
    reserved = sum(r['quantity'] for r in reservations)
    raw = selected['on_hand'] - selected['protected'] - reserved
    available = max(0, raw)
    reasons = []
    if age > ttl:
        reasons.append('snapshot_stale')
    if request['purpose'] not in rules['allowed_purposes']:
        reasons.append('purpose_not_allowed')
    if amount > quantity(rules['max_loan_quantity'], 'max_loan_quantity', True):
        reasons.append('loan_limit_exceeded')
    if (end - start).total_seconds() > quantity(rules['max_loan_seconds'], 'max_loan_seconds', True):
        reasons.append('loan_duration_exceeded')
    if raw < 0:
        reasons.append('stock_overallocated')
    if amount > available:
        reasons.append('insufficient_available_stock')
    return {'decision': 'needs_review' if 'snapshot_stale' in reasons else ('not_eligible' if reasons else 'conditionally_eligible'),
            'can_borrow': not reasons, 'blockers': reasons, 'snapshot_at': data['snapshot_at'], 'as_of': now.isoformat(),
            'snapshot_age_seconds': age, 'request': request, 'on_hand': selected['on_hand'], 'protected': selected['protected'],
            'reserved_for_interval': reserved, 'available': available, 'raw_available': raw, 'reservation_evidence': reservations,
            'source': data['source'], 'rules': rules,
            'calculation': 'on_hand - protected - SUM(all active reservations overlapping [start,return_by)); conservative whole-interval sum, not peak concurrency',
            'limits': ['Does not reserve stock, change orders or place loans.', 'No replenishment assumption; snapshot and complete reservations must describe the same inventory pool.', 'Conditional eligibility is not an operational loan approval.']}


def evaluate(data, as_of):
    """Single-request form kept for callers that pass data['request']."""
    return judge(data, data['request'], snapshot_context(data, as_of))


def batch(path, as_of):
    """Judge every request in one snapshot file; snapshot-level problems block the whole file."""
    raw = Path(path).read_bytes()
    snap = {'file': Path(path).name, 'input_sha256': hashlib.sha256(raw).hexdigest(), 'source': None,
            'snapshot_at': None, 'snapshot_age_seconds': None, 'status': 'blocked', 'error': None}
    try:
        data = json.loads(raw)
        snap['source'], snap['snapshot_at'] = data.get('source'), data.get('snapshot_at')
        requests = data['requests'] if 'requests' in data else [data['request']]
        if not isinstance(requests, list) or not requests:
            raise ValueError('requests must be a nonempty list')
        ctx = snapshot_context(data, as_of)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        snap['error'] = 'snapshot blocked: ' + str(exc)
        reqs = data.get('requests', []) if isinstance(locals().get('data'), dict) else []
        return snap, [{'request_id': r.get('request_id'), 'file': snap['file'], 'decision': 'blocked', 'can_borrow': False,
                       'available': None, 'blockers': ['snapshot_blocked'], 'reservation_evidence': [], 'error': snap['error'],
                       **{k: r.get(k) for k in ('sku', 'warehouse', 'unit', 'quantity', 'purpose', 'start', 'return_by')}}
                      for r in reqs if isinstance(r, dict)]
    snap['snapshot_age_seconds'] = ctx[2]
    snap['status'] = 'stale' if ctx[2] > ctx[3] else 'ok'
    results = []
    for r in requests:
        base = {'request_id': r.get('request_id'), 'file': snap['file'],
                **{k: r.get(k) for k in ('sku', 'warehouse', 'unit', 'quantity', 'purpose', 'start', 'return_by')}}
        try:
            out = judge(data, r, ctx)
            results.append(base | {k: out[k] for k in ('decision', 'can_borrow', 'on_hand', 'protected', 'reserved_for_interval',
                                                        'available', 'raw_available', 'blockers', 'reservation_evidence',
                                                        'snapshot_age_seconds')} | {'error': None})
        except RequestError as exc:
            results.append(base | {'decision': 'rejected', 'can_borrow': False, 'available': None, 'blockers': ['request_invalid'],
                                   'reservation_evidence': [], 'error': str(exc)})
    return snap, results


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--input', required=True, action='append')
    p.add_argument('--as-of', required=True)
    p.add_argument('--output', required=True)
    a = p.parse_args()
    try:
        if any(Path(i).resolve() == Path(a.output).resolve() for i in a.input):
            raise ValueError('output must differ from input')
        instant(a.as_of)
        snapshots, requests = [], []
        for path in a.input:
            snap, results = batch(path, a.as_of)
            snapshots.append(snap)
            requests.extend(results)
        result = {'as_of': a.as_of, 'snapshots': snapshots, 'requests': requests,
                  'calculation': 'available = max(0, on_hand - protected - SUM(active reserved/borrowed reservations overlapping [start,return_by))); conservative whole-interval sum, not peak concurrency',
                  'limits': ['Read-only: does not reserve stock, change orders or place loans.', 'No replenishment assumption.',
                             'Conditional eligibility is a snapshot-based suggestion that the business owner must confirm against live stock.']}
        Path(a.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding="utf-8")
        print(json.dumps({'snapshots': [{s['file']: s['status']} for s in snapshots],
                          'requests': [{r['request_id']: r['decision']} for r in requests]}, ensure_ascii=False))
    except (ValueError, OSError) as exc:
        p.exit(2, 'blocked: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
