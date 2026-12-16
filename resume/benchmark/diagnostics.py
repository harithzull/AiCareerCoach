"""Versioned diagnostics that leave the original score payload intact."""
from collections import Counter
from difflib import SequenceMatcher

from recommender.normalization import normalize_label

from .assignment import maximum_assignment, unambiguous_assignment
from .dataset import PRIMARY_FIELD
from .scoring import _claim_rows, _covers, _equal, _locations, _span_valid, prf


VERSION = 'review-v1'
RECORD_MINIMUM_WEIGHT = 60
RECORD_MINIMUM_SIMILARITY = 0.80
IDENTITY = {'education': 'institution', 'experience': 'organization', 'project': 'project_url'}
STATES = ('explicit', 'inferred', 'ambiguous', 'unsupported')
ACTUAL_STATES = (*STATES, '<missing>')
EXPECTED_STATES = (*STATES, '<extra>')


def _anchors(canonical, actual, gold, guess):
    evidence = [span for span in guess['evidence'] if _span_valid(actual, span)]
    return [anchor for anchor in gold['evidence']
            if any(_covers(span, location) for location in _locations(canonical, actual, anchor) for span in evidence)]


def record_weight(category, canonical, actual, gold, guess):
    expected, predicted = gold['fields'], guess['fields']
    identity = IDENTITY[category]
    expected_identity, predicted_identity = expected.get(identity), predicted.get(identity)
    identity_agrees = _equal(identity, expected_identity, predicted_identity)
    if expected_identity and predicted_identity and not identity_agrees:
        return 0
    if category == 'project' and any(
        expected.get(field) and predicted.get(field) and not _equal(field, expected[field], predicted[field])
        for field in ('project_type',)
    ):
        return 0

    primary = PRIMARY_FIELD[category]
    left, right = normalize_label(gold['value']), normalize_label(guess['value'])
    exact = left == right
    similarity = SequenceMatcher(None, left, right, autojunk=False).ratio()
    anchored = {span['field'] for span in _anchors(canonical, actual, gold, guess)}
    source_confirms_primary = primary in anchored
    source_confirms_identity = identity in anchored and identity_agrees
    supporting = {key for key in expected.keys() - {identity, primary}
                  if _equal(key, expected[key], predicted.get(key)) and key in anchored}

    # A label variant requires an equal employer, institution, or project URL
    # plus independently aligned source evidence. Title similarity alone never
    # admits an edge.
    if not exact and (similarity < RECORD_MINIMUM_SIMILARITY or not identity_agrees
                      or not (source_confirms_primary or source_confirms_identity)):
        return 0
    if not (source_confirms_primary or source_confirms_identity or (identity_agrees and supporting)):
        return 0
    weight = (45 * source_confirms_primary + 35 * source_confirms_identity + 28 * identity_agrees
              + 10 * exact + 5 * min(3, len(supporting)) + int(5 * similarity))
    return weight if weight >= RECORD_MINIMUM_WEIGHT else 0


def evidence_aware_record_matching(case, actual, output):
    predicted = _claim_rows(output.suggestions)
    results = {}
    for category in PRIMARY_FIELD:
        gold, guesses = case['expected'][category], predicted[category]
        weights = {(i, j): weight for i, expected in enumerate(gold) for j, observed in enumerate(guesses)
                   if (weight := record_weight(category, case['text'], actual, expected, observed))}
        pairs, ambiguous_gold, ambiguous_guesses = unambiguous_assignment(len(gold), len(guesses), weights)
        matches = [{'expected_index': i, 'predicted_index': j, 'weight': weights[i, j],
                    'kind': 'exact' if _equal('label', gold[i]['value'], guesses[j]['value']) else 'partial'}
                   for i, j in pairs]
        counts = {
            'exact': sum(match['kind'] == 'exact' for match in matches),
            'partial': sum(match['kind'] == 'partial' for match in matches),
            'ambiguous_expected': len(ambiguous_gold), 'ambiguous_predicted': len(ambiguous_guesses),
            'unmatched_expected': len(gold) - len(pairs) - len(ambiguous_gold),
            'unmatched_predicted': len(guesses) - len(pairs) - len(ambiguous_guesses),
        }
        results[category] = {
            'counts': counts, 'metrics': prf(len(pairs), len(guesses) - len(pairs), len(gold) - len(pairs)),
            'matches': matches, 'ambiguous_expected_indices': sorted(ambiguous_gold),
            'ambiguous_predicted_indices': sorted(ambiguous_guesses),
        }
    return results


def _empty_matrix():
    return {gold: {guess: 0 for guess in ACTUAL_STATES} for gold in EXPECTED_STATES}


def _support_results(matrix, unsafe):
    correct = sum(matrix[state][state] for state in STATES)
    paired = sum(matrix[gold][guess] for gold in STATES for guess in STATES)
    missing = sum(matrix[gold]['<missing>'] for gold in STATES)
    extra = sum(matrix['<extra>'][guess] for guess in STATES)
    state_metrics = {}
    for state in STATES:
        tp = matrix[state][state]
        state_metrics[state] = prf(tp, sum(matrix[row][state] for row in EXPECTED_STATES) - tp,
                                   sum(matrix[state].values()) - tp)
    return {
        'confusion': matrix, 'correct': correct, 'paired': paired,
        'accuracy': correct / paired if paired else None,
        'missing_predictions': missing, 'extra_predictions': extra,
        'per_state': state_metrics, 'joint': prf(correct, paired + extra - correct, paired + missing - correct),
        'unsafe_positive_claims': unsafe,
    }


def strict_skill_support(case, actual, output):
    gold = case['expected']['skill']
    guesses = _claim_rows(output.suggestions)['skill']
    expected_counts = Counter(normalize_label(row['value']) for row in gold)
    weights = {}
    for i, annotated in enumerate(gold):
        label = normalize_label(annotated['value'])
        for j, observed in enumerate(guesses):
            if normalize_label(observed['value']) != label:
                continue
            anchors = _anchors(case['text'], actual, annotated, observed)
            if anchors or expected_counts[label] == 1:
                weights[i, j] = 1 + 100 * len(anchors)
    pairs, _ = maximum_assignment(len(gold), len(guesses), weights)
    matched_gold = {i for i, _ in pairs}
    matched_guesses = {j for _, j in pairs}
    matrix = _empty_matrix()
    unsafe = []
    for i, j in pairs:
        expected, observed = gold[i]['support'], guesses[j]['support']
        matrix[expected][observed] += 1
        if expected in ('ambiguous', 'unsupported') and observed in ('explicit', 'inferred'):
            anchor = gold[i]['evidence'][0]
            unsafe.append({'mention': gold[i]['value'], 'expected': expected, 'predicted': observed,
                           'statement': case['text'][anchor['statement_start']:anchor['statement_end']]})
    for i, row in enumerate(gold):
        if i not in matched_gold:
            matrix[row['support']]['<missing>'] += 1
    for j, row in enumerate(guesses):
        if j not in matched_guesses:
            matrix['<extra>'][row['support']] += 1
    return _support_results(matrix, unsafe)


def diagnose(case, actual, output):
    return {'evidence_aware_record_matching': evidence_aware_record_matching(case, actual, output),
            'strict_skill_support': strict_skill_support(case, actual, output)}


def summarize(rows):
    data = [row['diagnostics']['evidence_aware_record_matching'] for row in rows if row.get('diagnostics')]
    results = {}
    for category in PRIMARY_FIELD:
        counts, metrics = Counter(), Counter()
        for result in data:
            counts.update(result[category]['counts'])
            metrics.update({key: result[category]['metrics'][key] for key in ('tp', 'fp', 'fn')})
        results[category] = {'counts': dict(counts), 'metrics': prf(**metrics)}
    matrix = _empty_matrix()
    unsafe = []
    for row in rows:
        if not row.get('diagnostics'):
            continue
        support = row['diagnostics']['strict_skill_support']
        for expected in EXPECTED_STATES:
            for observed in ACTUAL_STATES:
                matrix[expected][observed] += support['confusion'][expected][observed]
        unsafe.extend({'case_id': row['case_id'], **claim} for claim in support['unsafe_positive_claims'])
    return {'evidence_aware_record_matching': results, 'strict_skill_support': _support_results(matrix, unsafe)}
