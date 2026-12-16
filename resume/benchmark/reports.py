"""Build inspectable JSON, CSV, and Markdown reports from the same counts."""
import csv
import json
from collections import Counter, defaultdict
from statistics import median

from .dataset import PRIMARY_FIELD
from .scoring import METRICS, aggregate, rate


LIMITATIONS = [
    'Synthetic benchmark cases provide a baseline for these fixtures. They do not estimate accuracy on real resumes.',
    'Document variants use local generators. PDF and DOCX results do not represent all editor exports or scanned documents.',
    'One-to-one record matching requires exact normalized primary labels. Equivalent date formats, paraphrases, and reordered fields can be counted as differences.',
    'Evidence uses authored statement anchors and exact valid spans. Its attribution metric is an operational proxy for support, not a general entailment judgment.',
    'Small strata are descriptive. Holdout failures are reserved for comparison and must not drive tuning.',
]


def _document_summary(runs, negatives):
    grouped = {}
    for kind in sorted({row['format'] for row in runs if row['document']} | {row['format'] for row in negatives}):
        valid = [row for row in runs if row['document'] and row['format'] == kind]
        controls = [row for row in negatives if row['format'] == kind]
        docs = [row['document'] for row in valid]
        fidelity = [doc['fidelity'] for doc in docs if 'fidelity' in doc]
        times = [row['timing_ms']['document'] for row in valid if row['timing_ms']['document'] is not None]
        counts = {'variants': len(docs), 'accepted': sum(doc['valid'] for doc in docs),
                  'text_success': sum(doc['status'] == 'completed' for doc in docs),
                  'exact_text': sum(item['exact_normalized'] for item in fidelity),
                  'reordered': sum(item['reordered'] for item in fidelity),
                  'altered_tokens': sum(bool(item['missing_tokens'] or item['extra_tokens']) for item in fidelity),
                  'negative_controls': len(controls), 'negative_passed': sum(row['passed'] for row in controls)}
        grouped[kind] = {
            **counts, 'acceptance': rate(counts['accepted'], counts['variants']),
            'text_success_rate': rate(counts['text_success'], counts['variants']),
            'token_recall': rate(sum(item['matched_tokens'] for item in fidelity),
                                 sum(item['expected_tokens'] for item in fidelity)),
            'token_precision': rate(sum(item['matched_tokens'] for item in fidelity),
                                    sum(item['observed_tokens'] for item in fidelity)),
            'ordered_token_recall': rate(sum(item['ordered_tokens'] for item in fidelity),
                                         sum(item['expected_tokens'] for item in fidelity)),
            'expected_tokens': sum(item['expected_tokens'] for item in fidelity),
            'observed_tokens': sum(item['observed_tokens'] for item in fidelity),
            'median_ms': round(median(times), 3) if times else None,
            'max_ms': max(times, default=None),
            'errors': dict(Counter(doc['error_code'] for doc in docs if doc['error_code'])),
        }
    return grouped


def _rank_failures(failures):
    groups = defaultdict(list)
    for row in failures:
        groups[row['type'], row['category']].append(row)
    recommendations = []
    for (kind, category), rows in groups.items():
        sample = rows[0]
        affected = {row['case_id'] for row in rows}
        development = {row['case_id'] for row in rows if row['partition'] == 'development'}
        recommendations.append({
            'type': kind, 'category': category, 'affected_cases': len(affected), 'instances': len(rows),
            'development_cases': len(development), 'severity': sample['severity'],
            'false_positive_risk': sample['false_positive_risk'], 'complexity': sample['complexity'],
            'hypothesis': sample['hypothesis'],
        })
    risk = {'low': 1, 'medium': 2, 'high': 3}
    recommendations.sort(key=lambda row: (
        -row['development_cases'] * row['severity'],
        -risk[row['false_positive_risk']], risk[row['complexity']], row['type'], row['category'],
    ))
    # Lead with the material and diverse failures, selecting one per case
    # where possible. Counts and priorities remain inspectable in the report.
    top, seen = [], set()
    for rank in sorted(recommendations, key=lambda row: (-row['severity'], -row['affected_cases'],
                                                         row['type'], row['category'])):
        rows = groups[rank['type'], rank['category']]
        sample = next((row for row in rows if row['case_id'] not in seen), None)
        if sample:
            top.append(sample)
            seen.add(sample['case_id'])
        if len(top) == 10:
            break
    return recommendations, top


def build_report(metadata, runs, negatives):
    failures = [
        {'case_id': row['case_id'], 'format': row['format'], 'partition': row.get('partition', 'negative'),
         **item} for row in [*runs, *negatives] for item in row['failures']
    ]
    recommendations, top = _rank_failures(failures)
    strata = {}
    for dimension in ('profession', 'language', 'layout', 'experience_level', 'difficulty', 'format', 'partition'):
        values = defaultdict(list)
        for row in runs:
            key = row[dimension] if dimension in ('format', 'partition') else row['metadata'][dimension]
            values[key].append(row)
        strata[dimension] = {key: aggregate(value) for key, value in sorted(values.items())}
    report = {
        'metadata': metadata, 'counts': {
            'cases': len({row['case_id'] for row in runs}), 'case_variants': len(runs),
            'development': len({row['case_id'] for row in runs if row['partition'] == 'development'}),
            'holdout': len({row['case_id'] for row in runs if row['partition'] == 'holdout'}),
            'negative_controls': len(negatives),
        },
        'summary': aggregate(runs), 'strata': strata, 'documents': _document_summary(runs, negatives),
        'runs': runs, 'negative_controls': negatives, 'failures': failures, 'top_failures': top,
        'recommendations': recommendations, 'limitations': LIMITATIONS,
    }
    if 'diagnostics_version' in metadata:
        from .diagnostics import summarize
        report['diagnostics'] = {name: summarize([row for row in runs if row['format'] == name])
                                 for name in strata['format']}
    return report


def _percent(value):
    return '—' if value is None else f'{100 * value:.1f}%'


def _safe_cell(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return ('—' if value is None else str(value)).replace('|', '\\|').replace('\n', ' ')


def _accuracy_table(summary):
    rows = ['| Metric | TP | FP | FN | Precision | Recall | Micro F1 | Macro F1 (n) |',
            '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |']
    for name in METRICS:
        micro = summary['metrics'][name]['micro']
        macro = summary['metrics'][name]['macro']['f1']
        rows.append(f"| {name} | {micro['tp']} | {micro['fp']} | {micro['fn']} | "
                    f"{_percent(micro['precision'])} | {_percent(micro['recall'])} | "
                    f"{_percent(micro['f1'])} | {_percent(macro['value'])} ({macro['count']}) |")
    return rows


def _diagnostic_tables(diagnostics, strata):
    lines = ['## Evidence-aware record matching', '',
             '| Input | Category | Original F1 | Evidence-aware F1 | Exact | Partial | Ambiguous gold/predicted | Unmatched gold/predicted |',
             '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    for name, block in diagnostics.items():
        for category, result in block['evidence_aware_record_matching'].items():
            original = strata['format'][name]['metrics'][category]['micro']['f1']
            counts = result['counts']
            lines.append(f"| {name} | {category} | {_percent(original)} | {_percent(result['metrics']['f1'])} | "
                         f"{counts.get('exact', 0)} | {counts.get('partial', 0)} | "
                         f"{counts.get('ambiguous_expected', 0)}/{counts.get('ambiguous_predicted', 0)} | "
                         f"{counts.get('unmatched_expected', 0)}/{counts.get('unmatched_predicted', 0)} |")
    lines.extend(['', '## Strict skill support and joint correctness', ''])
    for name, block in diagnostics.items():
        support = block['strict_skill_support']
        joint = support['joint']
        lines.extend([
            f'### {name}', '',
            f"Exact state among paired claims: {support['correct']}/{support['paired']} "
            f"({_percent(support['accuracy'])}). Missing: {support['missing_predictions']}. "
            f"Extra: {support['extra_predictions']}. Unsafe positive claims: {len(support['unsafe_positive_claims'])}.",
            f"Joint mention and support precision / recall / F1: {_percent(joint['precision'])} / "
            f"{_percent(joint['recall'])} / {_percent(joint['f1'])}.", '',
            '| Expected / predicted | Explicit | Inferred | Ambiguous | Unsupported | Missing |',
            '| --- | ---: | ---: | ---: | ---: | ---: |',
            *(' | '.join([f'| {state}' if state != '<extra>' else '| Extra prediction',
                          *(str(value) for value in counts.values())]) + ' |'
              for state, counts in support['confusion'].items()),
            '',
            '| State | TP | FP | FN | Precision | Recall | F1 |',
            '| --- | ---: | ---: | ---: | ---: | ---: | ---: |',
            *('| ' + ' | '.join([state, *(str(m[key]) for key in ('tp', 'fp', 'fn')),
                                  *(_percent(m[key]) for key in ('precision', 'recall', 'f1'))]) + ' |'
              for state, m in support['per_state'].items()), '',
        ])
    return lines


def markdown(report):
    info, counts = report['metadata'], report['counts']
    selection = info['selection'].get('suite', 'original')
    partition_summary = (f" ({counts['development']} development, {counts['holdout']} holdout)"
                         if selection == 'original' else f" in the separate {selection} suite")
    lines = [
        f'# {info["benchmark_version"]}', '',
        f"Evaluated **{counts['cases']} cases**{partition_summary} "
        f"across **{counts['case_variants']} variants** and {counts['negative_controls']} negative controls.", '',
        f"- Extractor: \x60{info['extractor_version']}\x60",
        f"- Git: \x60{info['git']['commit']}\x60 (dirty: {info['git']['dirty']})",
        f"- Catalog: \x60{info['catalog']['sha256']}\x60 ({info['catalog']['skills']} skills)",
        f"- Semantic result hash: \x60{info['semantic_sha256']}\x60",
        f"- Environment: Python {info['environment']['python']}, Django {info['environment']['django']}, "
        f"pypdf {info['environment']['pypdf']}, {info['environment']['platform']}, in-memory SQLite.", '',
        '## Accuracy by input format', '',
    ]
    for kind, summary in report['strata']['format'].items():
        lines.extend([f"### {kind} ({summary['scored_runs']}/{summary['runs']} variants scored)", '',
                      *_accuracy_table(summary), ''])
        support, evidence = summary['support'], summary['evidence']
        lines.extend([
            f"- Support classification: {support['correct']}/{support['expected']} ({_percent(support['accuracy'])}).",
            f"- Evidence offsets valid: {evidence.get('valid', 0)}/{evidence.get('predicted', 0)}. "
            f"Attribution precision: {_percent(evidence['precision'])}. "
            f"Evidence recall: {_percent(evidence['recall'])} ({evidence.get('covered', 0)}/{evidence.get('expected', 0)}).", '',
            '| Structured fields | Correct/expected | Accuracy | Paired accuracy | Missing | Incorrect | Extra | Grouping |',
            '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
        ])
        for category, values in summary['fields'].items():
            lines.append(f"| {category} | {values.get('correct', 0)}/{values.get('expected', 0)} | "
                         f"{_percent(values['accuracy'])} | {_percent(values['paired_accuracy'])} | "
                         f"{values.get('missing', 0)} | {values.get('incorrect', 0)} | "
                         f"{values.get('unexpected', 0)} | {values.get('grouping', 0)} |")
        lines.append('')
    if report.get('diagnostics'):
        lines.extend(_diagnostic_tables(report['diagnostics'], report['strata']))
    if info.get('partition_policy'):
        lines.extend(['## Partition policy', '',
                      *(f'- **{name.capitalize()}** — {description}'
                        for name, description in info['partition_policy'].items()), ''])
    if report['documents']:
        lines.extend(['## Document parsing', '',
                      '| Format | Accepted | Text success | Exact text | Token recall | Ordered token recall | Negative controls | Median ms |',
                      '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |'])
        for kind, row in report['documents'].items():
            lines.append(f"| {kind} | {row['accepted']}/{row['variants']} | {row['text_success']} | "
                         f"{row['exact_text']} | {_percent(row['token_recall'])} | "
                         f"{_percent(row['ordered_token_recall'])} | {row['negative_passed']}/{row['negative_controls']} | "
                         f"{_safe_cell(row['median_ms'])} |")
        lines.append('')
    lines.extend(['## Performance strata', '',
                  'These rows pool the selected inputs. Use the format tables for separate text and document comparisons.', '',
                  '| Dimension | Group | Cases | Scored runs | Supported skill F1 | Mapping F1 | Education F1 | Experience F1 | Project F1 |',
                  '| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |'])
    for dimension, groups in report['strata'].items():
        for group, row in groups.items():
            scores = ' | '.join(_percent(row['metrics'][key]['micro']['f1'])
                                for key in ('supported_skills', 'catalog_mapping', *PRIMARY_FIELD))
            lines.append(f"| {dimension} | {group} | {row['cases']} | {row['scored_runs']} | {scores} |")
    lines.extend(['', '## Top failures', '',
                  '| Case | Format | Failure | Expected | Actual | Evidence | Possible cause |',
                  '| --- | --- | --- | --- | --- | --- | --- |'])
    for row in report['top_failures']:
        parts = ('case_id', 'format', 'type', 'expected', 'actual', 'excerpt', 'hypothesis')
        lines.append('| ' + ' | '.join(_safe_cell(row[name]) for name in parts) + ' |')
    lines.extend(['', '## Ranked improvement opportunities', '',
                  'Root causes are hypotheses. Tune with development cases before checking results on holdout.', '',
                  '| Failure | Category | Cases | Development cases | Severity | False-positive risk | Complexity | Hypothesis |',
                  '| --- | --- | ---: | ---: | ---: | --- | --- | --- |'])
    for row in report['recommendations']:
        parts = ('type', 'category', 'affected_cases', 'development_cases', 'severity',
                 'false_positive_risk', 'complexity', 'hypothesis')
        lines.append('| ' + ' | '.join(_safe_cell(row[name]) for name in parts) + ' |')
    lines.extend(['', '## Limitations', '', *(f'- {item}' for item in report['limitations']), ''])
    return '\n'.join(lines)


def _write_cases_csv(report, path):
    columns = ['case_id', 'partition', 'format', 'profession', 'language', 'layout', 'experience_level', 'difficulty',
               'parser_status', 'parser_error', 'document_ms', 'analysis_ms', 'failures',
               'support_correct', 'support_expected', 'evidence_valid', 'evidence_predicted',
               'evidence_covered', 'evidence_expected']
    measurements = ('tp', 'fp', 'fn', 'precision', 'recall', 'f1')
    columns.extend(f'{name}_{metric}' for name in METRICS for metric in measurements)
    columns.extend(f'{name}_fields_{term}' for name in PRIMARY_FIELD
                   for term in ('correct', 'expected', 'missing', 'incorrect', 'unexpected', 'grouping'))
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in report['runs']:
            document = row['document'] or {}
            score = row['score']
            values = {
                'case_id': row['case_id'], 'partition': row['partition'], 'format': row['format'],
                **{key: row['metadata'][key] for key in ('profession', 'language', 'layout', 'experience_level', 'difficulty')},
                'parser_status': document.get('status'), 'parser_error': document.get('error_code'),
                'document_ms': row['timing_ms']['document'], 'analysis_ms': row['timing_ms']['analysis'],
                'failures': len(row['failures']),
            }
            if score:
                support = score['support_confusion']
                values['support_correct'] = sum(count for key, count in support.items()
                                                if key.split(' -> ')[0] == key.split(' -> ')[1])
                values['support_expected'] = sum(count for key, count in support.items() if not key.startswith('<none>'))
                values.update({f'evidence_{key}': score['evidence'][key] for key in
                               ('valid', 'predicted', 'covered', 'expected')})
                for name in METRICS:
                    values.update({f'{name}_{field}': score['metrics'][name][field] for field in measurements})
                for category in PRIMARY_FIELD:
                    values.update({f'{category}_fields_{key}': score['fields'][category][key] for key in
                                   ('correct', 'expected', 'missing', 'incorrect', 'unexpected', 'grouping')})
            writer.writerow(values)


def write_reports(report, output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (output / 'report.md').write_text(markdown(report), encoding='utf-8')
    _write_cases_csv(report, output / 'cases.csv')
