# Compare BOM substitutions against supplied hard constraints and comparable dated quotes.
# Run: python3 -I compare_bom.py --input AUTHORIZED.json --as-of YYYY-MM-DD --output RESULT.json
# Requires Python 3 standard library; BOM, candidate specifications, compatibility evidence and prices.
import argparse
import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


def number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError('finite numeric value required')
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError('nonfinite number')
    return n


def source(value):
    return isinstance(value, str) and bool(value.strip())


def price(quote, now, max_age):
    if not isinstance(quote, dict):
        raise ValueError('missing price')
    cost = number(quote['amount'])
    age = (now - date.fromisoformat(quote['quoted_at'])).days
    if cost < 0 or age < 0 or age > max_age or not source(quote.get('source')):
        raise ValueError('negative/future/stale/unsourced price')
    if not source(quote.get('unit')) or quote['tax_basis'] not in ('tax_included', 'tax_excluded'):
        raise ValueError('price unit and explicit tax basis required')
    if not isinstance(quote['currency'], str) or len(quote['currency']) != 3 or not quote['currency'].isupper():
        raise ValueError('explicit ISO currency required')
    return cost, (quote['currency'], quote['tax_basis'], quote['unit'])


def check_spec(specs, requirements):
    results = []
    for field, rule in requirements.items():
        op = rule['op']
        if op not in ('min', 'max', 'eq', 'contains') or not source(rule.get('unit')):
            raise ValueError('invalid hard requirement operator or unit')
        if op in ('min', 'max'):
            number(rule['value'])
        if op == 'contains' and not isinstance(rule['value'], list):
            raise ValueError('contains requirement needs a list')
        spec = specs.get(field)
        status, why = 'unknown', 'missing specification or source'
        if isinstance(spec, dict) and source(spec.get('source')) and 'value' in spec:
            if spec.get('unit') != rule['unit']:
                why = 'unit mismatch; no implicit conversion'
            else:
                try:
                    if op == 'min':
                        passed = number(spec['value']) >= number(rule['value'])
                    elif op == 'max':
                        passed = number(spec['value']) <= number(rule['value'])
                    elif op == 'contains':
                        if not isinstance(spec['value'], list):
                            raise ValueError('list specification required')
                        passed = all(v in spec['value'] for v in rule['value'])
                    else:
                        if type(spec['value']) is not type(rule['value']):
                            raise ValueError('equality types differ')
                        passed = spec['value'] == rule['value']
                    status, why = ('pass' if passed else 'fail'), 'compared supplied evidence'
                except (ValueError, InvalidOperation, TypeError):
                    why = 'unreadable or nonfinite specification'
        results.append({'field': field, 'status': status, 'reason': why, 'required': rule, 'supplied': spec})
    return results


def compare(data, as_of):
    now = date.fromisoformat(as_of)
    max_age = data['max_quote_age_days']
    if type(max_age) is not int or max_age < 0:
        raise ValueError('nonnegative quote age limit required')
    origins = data['allowed_origins']
    if not isinstance(origins, list) or not origins or any(not source(x) for x in origins):
        raise ValueError('explicit allowed_origins required')
    if not isinstance(data['lines'], list) or not data['lines']:
        raise ValueError('nonempty BOM required')
    out, seen, baseline, proposed, currency_basis = [], set(), Decimal(0), Decimal(0), None
    for line in data['lines']:
        ref = line['line_id']
        if not source(ref) or ref in seen:
            raise ValueError('unique nonempty BOM line_id required')
        seen.add(ref)
        qty = line['quantity']
        if type(qty) is not int or qty <= 0:
            raise ValueError('BOM quantity must be positive integer')
        requirements = line['requirements']
        if not isinstance(requirements, dict) or not requirements:
            raise ValueError('explicit hard requirements required')
        original = line['original']
        if not source(original.get('part')):
            raise ValueError('original part required')
        original_cost, basis = price(original['price'], now, max_age)
        if currency_basis is None:
            currency_basis = basis[:2]
        if currency_basis != basis[:2]:
            raise ValueError('mixed currencies/tax bases require explicit normalized quotes')
        candidates, candidate_ids, best = [], set(), None
        for c in line['candidates']:
            part = c['part']
            if not source(part) or part in candidate_ids or part == original['part']:
                raise ValueError('distinct nonempty candidate part required')
            candidate_ids.add(part)
            checks = check_spec(c.get('specs', {}), requirements)
            blockers = ['hard_constraint_failed'] if any(r['status'] == 'fail' for r in checks) else []
            if any(r['status'] == 'unknown' for r in checks):
                blockers.append('hard_constraint_unknown')
            origin = c.get('origin', {})
            if not source(origin.get('source')) or origin.get('country') not in origins:
                blockers.append('origin_unverified_or_disallowed')
            compatibility = c.get('compatibility', {})
            if compatibility.get('status') != 'verified' or not source(compatibility.get('source')):
                blockers.append('compatibility_failed' if compatibility.get('status') == 'failed' else 'compatibility_pending_test')
            cost = None
            try:
                cost, cbasis = price(c.get('price'), now, max_age)
                if cbasis != basis:
                    blockers.append('quote_basis_mismatch')
            except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
                blockers.append('price_not_comparable: ' + str(exc))
            eligible = not blockers
            record = {'part': part, 'checks': checks, 'origin': origin, 'compatibility': compatibility,
                      'price': c.get('price'), 'eligible_on_supplied_evidence': eligible,
                      'unit_cost': str(cost) if cost is not None else None, 'blockers': blockers}
            candidates.append(record)
            if eligible and cost < original_cost and (best is None or cost < best[0]):
                best = (cost, part)
        selected_cost, selected_part = best if best else (original_cost, original['part'])
        before, after = qty * original_cost, qty * selected_cost
        baseline += before
        proposed += after
        out.append({'line_id': ref, 'quantity': qty, 'original': original, 'candidates': candidates,
                    'proposed_part': selected_part, 'substitution_proposed': best is not None,
                    'baseline_cost': str(before), 'proposed_cost': str(after), 'saving': str(before - after),
                    'decision': 'engineering_review_before_change' if best else 'keep_original_no_qualified_cheaper_candidate'})
    return {'as_of': as_of, 'currency': currency_basis[0], 'tax_basis': currency_basis[1], 'lines': out,
            'baseline_total': str(baseline), 'proposed_total': str(proposed), 'saving': str(baseline - proposed),
            'saving_pct': str(((baseline - proposed) / baseline * 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)) if baseline else None,
            'limits': ['Based only on supplied evidence; source authenticity and engineering compatibility require review.',
                       'Unknown compatibility never passes. No orders, supplier contact or guaranteed 15% saving.',
                       'Per-line substitutions only; no claim of validating cross-component interactions.']}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--input', required=True)
    p.add_argument('--as-of', required=True)
    p.add_argument('--output', required=True)
    a = p.parse_args()
    try:
        if Path(a.input).resolve() == Path(a.output).resolve():
            raise ValueError('output must differ from input')
        raw = Path(a.input).read_bytes()
        result = compare(json.loads(raw), a.as_of)
        result['input_sha256'] = hashlib.sha256(raw).hexdigest()
        Path(a.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding="utf-8")
        print(json.dumps({'baseline_total': result['baseline_total'], 'proposed_total': result['proposed_total']}))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, InvalidOperation) as exc:
        p.exit(2, 'blocked: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
