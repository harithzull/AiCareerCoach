"""One-to-one scoring of the production suggestions against authored annotations."""
import re
from collections import Counter
from difflib import SequenceMatcher
from statistics import mean

from recommender.normalization import normalize_label

from .catalog import canonical_identity
from .dataset import CATEGORIES, PRIMARY_FIELD


METRICS = ('skill_mentions', 'supported_skills', 'catalog_mapping', 'education', 'experience', 'project', 'sections')
SUPPORTED = {'explicit', 'inferred'}
HYPOTHESES = {
    'unsupported_claim': 'Check whether the assertion is attributed to the applicant and whether it is prospective.',
    'incorrect_support': 'Check the scope of qualification, negation, and uncertainty cues.',
    'missed_skill': 'Check catalog coverage, token boundaries, and the surrounding skill cue.',
    'incorrect_skill': 'Check whether a recognized phrase or inferred list item is a relevant skill.',
    'incorrect_mapping': 'Check catalog coverage, collisions, verified aliases, and match priority.',
    'missed_mapping': 'Check normalization and verified alias coverage for this explicit label.',
    'missed_record': 'Check section recognition and record boundary rules.',
    'incorrect_record': 'Check whether headings or narrative lines were interpreted as record titles.',
    'incorrect_field': 'Check field boundaries and whether the stated value is copied completely.',
    'missing_field': 'Check whether the corresponding nearby line or inline qualifier was associated.',
    'unexpected_field': 'Check whether this field has enough explicit evidence in the annotated record.',
    'incorrect_grouping': 'Check repeated titles and whether nearby lines are assigned to the correct record.',
    'misattributed_evidence': 'Check whether evidence is from the correct statement and supports the claimed field.',
    'invalid_evidence': 'Check offsets against the exact text passed to the production extractor.',
    'missed_section': 'Check recognition of the authored section heading and its formatting.',
    'unexpected_section': 'Check whether the span is an actual heading.',
    'document_order': 'Check reading order across columns and table cells.',
    'document_text_loss': 'Compare the raw worker output with the canonical lines for altered or missing tokens.',
    'document_rejection': 'Check the bounded document parser status and policy before interpreting semantic results.',
    'negative_document_mismatch': 'Check the expected rejection or empty-text status at the extraction service boundary.',
    'analysis_error': 'Check the existing extractor resource budget and the invocation result.',
}
SEVERITY = {
    'unsupported_claim': (5, 'high', 'medium'), 'incorrect_mapping': (5, 'high', 'medium'),
    'invalid_evidence': (5, 'high', 'medium'), 'incorrect_grouping': (4, 'high', 'high'),
    'document_rejection': (4, 'medium', 'high'), 'negative_document_mismatch': (4, 'high', 'medium'),
    'document_order': (4, 'medium', 'high'), 'document_text_loss': (4, 'medium', 'high'),
    'incorrect_record': (4, 'high', 'medium'), 'incorrect_skill': (4, 'high', 'medium'),
    'misattributed_evidence': (4, 'high', 'medium'), 'incorrect_support': (4, 'high', 'medium'),
    'missed_record': (3, 'medium', 'medium'), 'missed_skill': (3, 'medium', 'medium'),
    'missing_field': (3, 'medium', 'medium'), 'incorrect_field': (3, 'medium', 'medium'),
    'missed_mapping': (3, 'medium', 'low'), 'unexpected_field': (3, 'medium', 'medium'),
    'analysis_error': (4, 'low', 'medium'), 'missed_section': (2, 'medium', 'low'),
    'unexpected_section': (2, 'medium', 'low'),
}


def rate(numerator, denominator):
    return numerator / denominator if denominator else None


def prf(tp=0, fp=0, fn=0):
    return {'tp': tp, 'fp': fp, 'fn': fn, 'precision': rate(tp, tp + fp),
            'recall': rate(tp, tp + fn), 'f1': rate(2 * tp, 2 * tp + fp + fn)}


def failure(kind, category, expected, actual, excerpt):
    severity, risk, complexity = SEVERITY[kind]
    return {'type': kind, 'category': category, 'expected': expected, 'actual': actual,
            'excerpt': excerpt[:250], 'hypothesis': HYPOTHESES[kind], 'severity': severity,
            'false_positive_risk': risk, 'complexity': complexity}


def _comparable(field, value):
    return value.strip() if field == 'project_url' else normalize_label(value)


def _equal(field, left, right):
    return isinstance(left, str) and isinstance(right, str) and _comparable(field, left) == _comparable(field, right)


def _pair(expected, predicted, affinity):
    """Return maximum-cardinality matches by exact normalized primary label.

    Duplicate labels form complete matching groups. Candidate edges within
    each group are ordered by evidence and field agreement, then input order.
    """
    edges = [(affinity(gold, guess), i, j) for i, gold in enumerate(expected)
             for j, guess in enumerate(predicted) if normalize_label(gold['value']) == normalize_label(guess['value'])]
    used_gold, used_guess, pairs = set(), set(), []
    for _, i, j in sorted(edges, key=lambda row: (-row[0], row[1], row[2])):
        if i not in used_gold and j not in used_guess:
            used_gold.add(i)
            used_guess.add(j)
            pairs.append((expected[i], predicted[j]))
    return (pairs, [row for i, row in enumerate(expected) if i not in used_gold],
            [row for j, row in enumerate(predicted) if j not in used_guess])


def _span_valid(text, span):
    return (type(span.start) is int and type(span.end) is int and 0 <= span.start < span.end <= len(text)
            and text[span.start:span.end] == span.excerpt)


def _pattern(part):
    return ''.join(r'\s+' if piece.isspace() else re.escape(piece) for piece in re.split(r'(\s+)', part))


def _locations(canonical, actual, anchor):
    if canonical == actual:
        return [(anchor['start'], anchor['end'])]
    left = canonical[anchor['statement_start']:anchor['start']].lstrip()
    target = canonical[anchor['start']:anchor['end']]
    right = canonical[anchor['end']:anchor['statement_end']].rstrip()
    pattern = rf'(?<!\w){_pattern(left)}({_pattern(target)}){_pattern(right)}(?!\w)'
    return [match.span(1) for match in re.finditer(pattern, actual, flags=re.IGNORECASE)]


def _covers(span, location):
    return span.start <= location[0] and span.end >= location[1]


def _claim_rows(suggestions):
    categories = {category: [] for category in CATEGORIES}
    for row in suggestions:
        if row.category not in categories:
            continue
        if row.category == 'skill':
            by_mention = {}
            for span in row.evidence:
                if span.excerpt.strip():
                    by_mention.setdefault(normalize_label(span.excerpt), []).append(span)
            if not by_mention:
                by_mention[normalize_label(row.value)] = list(row.evidence)
            identity = (canonical_identity(row.canonical['name'], row.canonical.get('esco_uri'))
                        if row.canonical else None)
            for mention, evidence in by_mention.items():
                categories['skill'].append({
                    'value': mention, 'support': row.support, 'canonical_id': identity, 'method': row.method,
                    'evidence': evidence,
                })
        else:
            categories[row.category].append({'value': row.value, 'fields': row.fields, 'evidence': row.evidence})
    return categories


def _gold_excerpt(text, row):
    if not row or not row['evidence']:
        return ''
    anchor = row['evidence'][0]
    return text[anchor['statement_start']:anchor['statement_end']]


def _guess_excerpt(text, row):
    if not row or not row['evidence']:
        return ''
    span = row['evidence'][0]
    if not _span_valid(text, span):
        return span.excerpt
    left = text.rfind('\n', 0, span.start) + 1
    right = text.find('\n', span.end)
    return text[left:right if right >= 0 else len(text)]


def _field_scores(category, paired, missed, extras, expected, canonical, failures):
    result = dict(expected=sum(len(row['fields']) for row in expected), paired_expected=0,
                  correct=0, missing=0, incorrect=0, unexpected=0, grouping=0)
    for gold, guess in paired:
        result['paired_expected'] += len(gold['fields'])
        excerpt = _gold_excerpt(canonical, gold)
        for field, value in gold['fields'].items():
            actual = guess['fields'].get(field)
            if _equal(field, value, actual):
                result['correct'] += 1
                continue
            kind = 'missing_field' if actual is None else 'incorrect_field'
            result['missing' if actual is None else 'incorrect'] += 1
            if field != PRIMARY_FIELD[category] and any(
                other is not gold and _equal(field, other['fields'].get(field), actual) for other in expected
            ):
                kind = 'incorrect_grouping'
                result['grouping'] += 1
            failures.append(failure(kind, category, {field: value}, {field: actual}, excerpt))
        for field in sorted(guess['fields'].keys() - gold['fields'].keys()):
            result['unexpected'] += 1
            failures.append(failure('unexpected_field', category, {}, {field: guess['fields'][field]}, excerpt))
    result['missing'] += sum(len(row['fields']) for row in missed)
    result['unexpected'] += sum(len(row['fields']) for row in extras)
    return result


def _score_skills(pairs, missed, extras, canonical, actual, failures):
    claims = Counter(tp=0, fp=0, fn=0)
    mapping = Counter(tp=0, fp=0, fn=0)
    outcomes = Counter()
    support = Counter()
    for gold, guess in [*pairs, *((row, None) for row in missed), *((None, row) for row in extras)]:
        gold_support = gold['support'] if gold else '<none>'
        guess_support = guess['support'] if guess else '<none>'
        support[f'{gold_support} -> {guess_support}'] += 1
        expected_claim, actual_claim = gold_support in SUPPORTED, guess_support in SUPPORTED
        if expected_claim and actual_claim:
            claims['tp'] += 1
        elif actual_claim:
            claims['fp'] += 1
        elif expected_claim:
            claims['fn'] += 1

        expected_id = gold['canonical_id'] if gold else None
        actual_id = guess['canonical_id'] if guess else None
        excerpt = _gold_excerpt(canonical, gold) or _guess_excerpt(actual, guess)
        if expected_id and expected_id == actual_id:
            mapping['tp'] += 1
            outcomes['correctly_mapped'] += 1
        else:
            if expected_id:
                mapping['fn'] += 1
            if actual_id:
                mapping['fp'] += 1
                outcomes['incorrectly_mapped'] += 1
                failures.append(failure('incorrect_mapping', 'skill', expected_id, actual_id, excerpt))
            elif expected_id:
                outcomes['missed_mapping'] += 1
                failures.append(failure('missed_mapping', 'skill', expected_id, None, excerpt))
        if gold and guess and not expected_id and not actual_id:
            if gold['mapping'] == 'unmatched' and guess['method'] == 'unmatched':
                outcomes['unmatched_but_valid'] += 1
            elif gold['mapping'] == 'ambiguous' and guess['method'] in ('ambiguous', 'unverified_alias'):
                outcomes['ambiguous_mapping'] += 1
            elif gold['mapping'] in ('unmatched', 'ambiguous'):
                outcomes['incorrect_no_mapping_state'] += 1
                failures.append(failure('incorrect_mapping', 'skill', gold['mapping'], guess['method'], excerpt))
        if gold and guess and gold_support != guess_support:
            kind = 'unsupported_claim' if actual_claim and gold_support == 'unsupported' else 'incorrect_support'
            if kind == 'unsupported_claim':
                outcomes['unsupported_possession_claim'] += 1
            failures.append(failure(kind, 'skill', gold_support, guess_support, excerpt))
    return prf(**claims), prf(**mapping), dict(outcomes), dict(support)


def score(case, actual, output):
    canonical, golden = case['text'], case['expected']
    predicted = _claim_rows(output.suggestions)
    failures, metrics, field_scores = [], {}, {}
    evidence = dict(predicted=0, valid=0, attributed=0, expected=0, covered=0)
    lookup = {}

    def locations(anchor):
        key = (anchor['start'], anchor['end'], anchor['statement_start'], anchor['statement_end'])
        if key not in lookup:
            lookup[key] = _locations(canonical, actual, anchor)
        return lookup[key]

    for category in CATEGORIES:
        expected, guesses = golden[category], predicted[category]

        def affinity(gold, guess):
            hits = sum(any(_covers(span, place) for span in guess['evidence'] if _span_valid(actual, span)
                           for place in locations(anchor)) for anchor in gold['evidence'])
            return 100 * hits + sum(_equal(field, value, guess.get('fields', {}).get(field))
                                   for field, value in gold.get('fields', {}).items())

        pairs, missed, extras = _pair(expected, guesses, affinity)
        metric = 'skill_mentions' if category == 'skill' else category
        metrics[metric] = prf(len(pairs), len(extras), len(missed))
        if category == 'skill':
            (metrics['supported_skills'], metrics['catalog_mapping'], mapping_outcomes,
             support_confusion) = _score_skills(pairs, missed, extras, canonical, actual, failures)
        else:
            field_scores[category] = _field_scores(category, pairs, missed, extras, expected, canonical, failures)

        evidence['expected'] += sum(len(row['evidence']) for row in expected)
        for row in missed:
            failures.append(failure('missed_skill' if category == 'skill' else 'missed_record', category,
                                    row.get('fields', {'mention': row['value'], 'support': row.get('support')}),
                                    None, _gold_excerpt(canonical, row)))
        for row in extras:
            failures.append(failure('incorrect_skill' if category == 'skill' else 'incorrect_record', category,
                                    None, row.get('fields', {'mention': row['value'], 'support': row.get('support')}),
                                    _guess_excerpt(actual, row)))
        for gold, guess in [*pairs, *((None, row) for row in extras)]:
            valid = [span for span in guess['evidence'] if _span_valid(actual, span)]
            evidence['predicted'] += len(guess['evidence'])
            evidence['valid'] += len(valid)
            anchors = [
                anchor for anchor in gold['evidence'] if (
                    guess['support'] == gold['support'] if category == 'skill' else
                    _equal(anchor['field'], gold['fields'].get(anchor['field']), guess['fields'].get(anchor['field']))
                )
            ] if gold else []
            evidence['attributed'] += sum(any(_covers(span, place) for anchor in anchors for place in locations(anchor))
                                          for span in valid)
            covered = sum(any(_covers(span, place) for place in locations(anchor) for span in valid)
                          for anchor in anchors)
            evidence['covered'] += covered
            if len(valid) != len(guess['evidence']):
                failures.append(failure('invalid_evidence', category, 'valid source offsets', guess['value'],
                                        _guess_excerpt(actual, guess)))
            if gold and covered < len(anchors):
                failures.append(failure('misattributed_evidence', category,
                                        [anchor['excerpt'] for anchor in anchors], [span.excerpt for span in valid],
                                        _gold_excerpt(canonical, gold)))

    expected_sections = Counter(row['kind'] for row in golden['sections'])
    found_sections = Counter(row.kind for row in output.sections if row.kind != 'unclassified')
    metrics['sections'] = prf(sum((expected_sections & found_sections).values()),
                              sum((found_sections - expected_sections).values()),
                              sum((expected_sections - found_sections).values()))
    for kind in expected_sections - found_sections:
        row = next(row for row in golden['sections'] if row['kind'] == kind)
        failures.append(failure('missed_section', 'section', kind, None, row['label']))
    for kind in found_sections - expected_sections:
        row = next(row for row in output.sections if row.kind == kind)
        failures.append(failure('unexpected_section', 'section', None, kind, row.label))
    return {'metrics': metrics, 'fields': field_scores, 'support_confusion': support_confusion,
            'mapping_outcomes': mapping_outcomes, 'evidence': evidence, 'failures': failures}


def fidelity(canonical, actual):
    expected, observed = normalize_label(canonical).split(), normalize_label(actual).split()
    expected_bag, observed_bag = Counter(expected), Counter(observed)
    overlap = expected_bag & observed_bag
    expected_set, observed_set = sum(expected_bag.values()), sum(observed_bag.values())
    ordered = sum(block.size for block in SequenceMatcher(None, expected, observed, autojunk=False).get_matching_blocks())
    return {
        'expected_tokens': expected_set, 'observed_tokens': observed_set, 'matched_tokens': sum(overlap.values()),
        'ordered_tokens': ordered, 'reordered': ordered < sum(overlap.values()),
        'exact_normalized': expected == observed,
        'missing_tokens': dict(expected_bag - observed_bag), 'extra_tokens': dict(observed_bag - expected_bag),
    }


def _sum_dicts(rows, name):
    counts = Counter()
    for row in rows:
        counts.update(row[name])
    return dict(counts)


def aggregate(rows):
    scored = [row for row in rows if row.get('score') is not None]
    result = {'runs': len(rows), 'cases': len({row['case_id'] for row in rows}),
              'scored_runs': len(scored), 'metrics': {}, 'fields': {}}
    for name in METRICS:
        values = [row['score']['metrics'][name] for row in scored]
        micro = prf(**{term: sum(item[term] for item in values) for term in ('tp', 'fp', 'fn')})
        macro = {}
        for term in ('precision', 'recall', 'f1'):
            samples = [item[term] for item in values if item[term] is not None]
            macro[term] = {'value': mean(samples) if samples else None, 'count': len(samples)}
        result['metrics'][name] = {'micro': micro, 'macro': macro}
    for category in PRIMARY_FIELD:
        counter = Counter()
        for row in scored:
            counter.update(row['score']['fields'][category])
        result['fields'][category] = {
            **counter, 'accuracy': rate(counter['correct'], counter['expected']),
            'paired_accuracy': rate(counter['correct'], counter['paired_expected']),
        }
    support = Counter(_sum_dicts([row['score'] for row in scored], 'support_confusion'))
    result['support'] = {
        'confusion': dict(support),
        'expected': sum(value for key, value in support.items() if not key.startswith('<none>')),
        'correct': sum(support[f'{state} -> {state}'] for state in ('explicit', 'inferred', 'ambiguous', 'unsupported')),
    }
    result['support']['accuracy'] = rate(result['support']['correct'], result['support']['expected'])
    result['mapping_outcomes'] = _sum_dicts([row['score'] for row in scored], 'mapping_outcomes')
    evidence = Counter(_sum_dicts([row['score'] for row in scored], 'evidence'))
    result['evidence'] = {
        **evidence, 'validity': rate(evidence['valid'], evidence['predicted']),
        'precision': rate(evidence['attributed'], evidence['predicted']),
        'recall': rate(evidence['covered'], evidence['expected']),
    }
    return result
