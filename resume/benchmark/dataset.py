"""Load the versioned cases, pin their content, and validate their annotations."""
import hashlib
import json
from collections import Counter
from pathlib import Path

from recommender.normalization import normalize_label
from resume.constants import MAX_TEXT_CHARS


VERSION = 'resume-benchmark-v1'
DATA_DIR = Path(__file__).with_name('data')
PARTITIONS = {'development': 70, 'holdout': 30}
PROFESSIONS = {'it': 25, 'engineering': 15, 'finance': 15, 'care': 15,
               'creative': 10, 'operations': 10, 'mixed': 10}
LANGUAGES = {'en', 'ms', 'mixed'}
LAYOUTS = {'single', 'minimal', 'dense', 'columns', 'table', 'unusual',
           'bullets', 'whitespace', 'missing', 'repeated'}
LEVELS = {'student', 'graduate', 'intern_applicant', 'junior', 'mid', 'changer', 'gap', 'limited'}
FORMATS = ('text', 'pdf', 'docx')
SECTIONS = {'skills', 'education', 'experience', 'projects', 'certifications', 'summary', 'excluded', 'other'}
SUPPORT = {'explicit', 'inferred', 'ambiguous', 'unsupported'}
PRIMARY_FIELD = {'education': 'qualification', 'experience': 'job_title', 'project': 'project_name'}
CATEGORIES = ('skill', *PRIMARY_FIELD)
FIELDS = {
    'education': {'qualification', 'institution', 'field_of_study', 'stated_date',
                  'graduation_date', 'expected_graduation_date', 'study_status'},
    'experience': {'job_title', 'organization', 'start_date', 'end_date', 'current_employment',
                   'employment_type', 'description', 'technologies_or_skills', 'stated_date'},
    'project': {'project_name', 'project_type', 'description', 'technologies', 'role_or_contributions', 'project_url'},
}


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def partition_hashes(cases):
    return {
        'case_ids': [case['case_id'] for case in cases],
        'source_sha256': digest([{k: v for k, v in case.items() if k != 'expected'} for case in cases]),
        'ground_truth_sha256': digest([(case['case_id'], case['expected']) for case in cases]),
    }


def load(data_dir=DATA_DIR):
    manifest = json.loads((data_dir / 'manifest.json').read_text(encoding='utf-8'))
    parts = {name: [json.loads(line) for line in (data_dir / f'{name}.jsonl').read_text(encoding='utf-8').splitlines()]
             for name in PARTITIONS}
    return manifest, parts


def _span_valid(text, anchor):
    start, end = anchor['start'], anchor['end']
    left, right = anchor['statement_start'], anchor['statement_end']
    return (all(type(index) is int for index in (left, right, start, end))
            and 0 <= left <= start < end <= right <= len(text)
            and (left == 0 or text[left - 1] == '\n')
            and (right == len(text) or text[right] == '\n')
            and '\n' not in text[left:right]
            and text[start:end] == anchor['excerpt'])


def _mention_boundary(text, span):
    start, end = span['start'], span['end']
    neighbors = text[max(0, start - 1):start] + text[end:end + 1]
    return all(not (char.isalnum() or char in '_+#') for char in neighbors)


def _validate_case(case, lookup):
    errors = []
    metadata, expected, text = case['metadata'], case['expected'], case['text']
    choices = {'profession': PROFESSIONS, 'language': LANGUAGES, 'experience_level': LEVELS,
               'layout': LAYOUTS, 'difficulty': {'easy', 'medium', 'hard'}}
    for field, valid in choices.items():
        if metadata[field] not in valid:
            errors.append(f'invalid metadata {field}')
    formats = metadata['formats']
    if (not isinstance(formats, list) or 'text' not in formats or len(set(formats)) != len(formats)
            or set(formats) - set(FORMATS)):
        errors.append('invalid format coverage')
    scenarios = metadata['scenarios']
    if (not isinstance(scenarios, list) or not scenarios or len(scenarios) != len(set(scenarios))
            or not all(isinstance(tag, str) and tag for tag in scenarios)):
        errors.append('invalid evidence scenarios')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
        return [*errors, 'missing or oversized canonical text']
    if set(expected) != {'sections', *CATEGORIES} or not all(isinstance(rows, list) for rows in expected.values()):
        return [*errors, 'missing or invalid annotation categories']
    if not any(expected.values()) and 'negative_control' not in scenarios:
        errors.append('no annotations')
    for section in expected['sections']:
        if section['kind'] not in SECTIONS or not _span_valid(text, section['evidence']):
            errors.append('invalid section annotation')
        elif section['label'] != section['evidence']['excerpt']:
            errors.append('section evidence does not match the label')
    skill_spans = set()
    for category in CATEGORIES:
        for row in expected[category]:
            if row['category'] != category or not isinstance(row['value'], str) or not row['value'].strip():
                errors.append(f'invalid {category} label or category')
                continue
            if not row['evidence'] or not all(_span_valid(text, span) for span in row['evidence']):
                errors.append(f'broken {category} evidence offsets')
                continue
            if category == 'skill':
                for span in row['evidence']:
                    identity = (span['start'], span['end'])
                    if (identity in skill_spans or not _mention_boundary(text, span)
                            or normalize_label(span['excerpt']) != normalize_label(row['value'])):
                        errors.append('duplicate, contradictory, or mismatched skill evidence')
                    skill_spans.add(identity)
                if row['support'] not in SUPPORT:
                    errors.append('invalid skill support state')
                options = lookup.get(normalize_label(row['value']), set())
                canonical, mapping = row['canonical_id'], row['mapping']
                valid = {
                    'mapped': len(options) == 1 and canonical in options and row['support'] != 'unsupported',
                    'unmatched': not options and canonical is None and row['support'] != 'unsupported',
                    'ambiguous': len(options) >= 2 and canonical is None and row['support'] == 'ambiguous',
                    'not_applicable': canonical is None and row['support'] == 'unsupported',
                }
                if not valid.get(mapping):
                    errors.append(f'nonexistent or contradictory catalog identity for {row["value"]}')
            else:
                fields = row['fields']
                anchors = [span['field'] for span in row['evidence']]
                if (set(fields) - FIELDS[category] or fields.get(PRIMARY_FIELD[category]) != row['value']
                        or not all(isinstance(value, str) and value for value in fields.values())
                        or Counter(anchors) != Counter(fields.keys())):
                    errors.append(f'invalid {category} fields or field evidence')
                for span in row['evidence']:
                    if (span['field'] in fields and span['field'] not in {'study_status', 'current_employment', 'project_type'}
                            and normalize_label(fields[span['field']]) != normalize_label(span['excerpt'])):
                        errors.append(f'{category} field differs from its annotated source')
                if ('graduation_date' in fields and ('expected_graduation_date' in fields
                                                     or fields.get('study_status') == 'Currently studying')):
                    errors.append('contradictory education date and status')
    return errors


def validate(manifest, parts, lookup):
    errors = []
    seen = set()
    if manifest.get('benchmark_version') != VERSION or manifest.get('professions') != PROFESSIONS:
        errors.append('invalid manifest version or profession distribution')
    if set(parts) != set(PARTITIONS) or set(manifest.get('partitions', {})) != set(PARTITIONS):
        raise ValueError('Missing development or holdout partition')
    cases = []
    for name, wanted in PARTITIONS.items():
        rows = parts[name]
        try:
            frozen = manifest['partitions'][name] == partition_hashes(rows)
        except (KeyError, TypeError, AttributeError):
            frozen = False
        if len(rows) != wanted or not frozen:
            errors.append(f'{name}: partition size, IDs, or frozen content hashes differ')
        for row in rows:
            if not isinstance(row, dict):
                errors.append(f'{name}: case object required')
                continue
            case_id = row.get('case_id', '<missing case ID>')
            try:
                if case_id in seen or row.get('partition') != name or row.get('benchmark_version') != VERSION:
                    errors.append(f'{case_id}: duplicate ID, wrong version, or missing partition assignment')
                seen.add(case_id)
                errors.extend(f'{case_id}: {error}' for error in _validate_case(row, lookup))
            except (KeyError, TypeError, AttributeError) as exc:
                errors.append(f'{case_id}: malformed annotation ({exc})')
            cases.append(row)
    if seen != {f'RBV1-{index:03d}' for index in range(1, 101)}:
        errors.append('expected unique stable case IDs RBV1-001 through RBV1-100')
    valid_metadata = [case['metadata'] for case in cases if isinstance(case.get('metadata'), dict)]
    counts = Counter(meta.get('profession') for meta in valid_metadata if isinstance(meta.get('profession'), str))
    if counts != PROFESSIONS:
        errors.append('case profession distribution differs from the manifest')
    for format_name in ('pdf', 'docx'):
        if sum(format_name in meta['formats'] for meta in valid_metadata if isinstance(meta.get('formats'), list)) < 20:
            errors.append(f'insufficient {format_name} coverage')
    if errors:
        raise ValueError('\n'.join(errors))
    return cases
