"""Versioned diagnostics that leave the original score payload intact."""
from collections import Counter
from difflib import SequenceMatcher

from recommender.normalization import normalize_label

from .assignment import unambiguous_assignment
from .dataset import PRIMARY_FIELD
from .scoring import _claim_rows, _covers, _equal, _locations, _span_valid, prf


VERSION = 'review-v1'
RECORD_MINIMUM_WEIGHT = 60
RECORD_MINIMUM_SIMILARITY = 0.80
IDENTITY = {'education': 'institution', 'experience': 'organization', 'project': 'project_url'}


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


def diagnose(case, actual, output):
    return {'evidence_aware_record_matching': evidence_aware_record_matching(case, actual, output)}


def summarize(rows):
    data = [row['diagnostics']['evidence_aware_record_matching'] for row in rows if row.get('diagnostics')]
    results = {}
    for category in PRIMARY_FIELD:
        counts, metrics = Counter(), Counter()
        for result in data:
            counts.update(result[category]['counts'])
            metrics.update({key: result[category]['metrics'][key] for key in ('tp', 'fp', 'fn')})
        results[category] = {'counts': dict(counts), 'metrics': prf(**metrics)}
    return {'evidence_aware_record_matching': results}
