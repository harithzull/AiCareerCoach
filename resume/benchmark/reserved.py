"""Validate the reserved corpus without exposing labels in routine diagnostics."""
import json
from collections import Counter
from pathlib import Path
import re

from recommender.normalization import normalize_label

from .dataset import _validate_case, partition_hashes


DEFAULT_DIR = Path(__file__).with_name('data') / 'reserved'
POLICY = {
    'development': 'Available for debugging and tuning.',
    'holdout': 'Historical holdout already evaluated and inspected. Descriptive comparison only.',
    'reserved': 'Reserved final evaluation. Repository labels are visible and are not independently blinded.',
}


def load_reserved(directory, baseline, lookup, catalog_hash):
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    rows = [json.loads(line) for line in (directory / 'cases.jsonl').read_text(encoding='utf-8').splitlines()]
    version = manifest.get('version', '')
    if not re.fullmatch(r'resume-blind-evaluation-[a-z0-9][a-z0-9-]*', version):
        raise ValueError('Invalid reserved dataset version.')
    if (manifest.get('status') not in ('reserved-visible-labels', 'evaluator-supplied')
            or manifest.get('catalog_sha256') != catalog_hash):
        raise ValueError('Reserved manifest policy or catalog fingerprint differs.')
    if len(rows) < 30 or manifest.get('case_count') != len(rows):
        raise ValueError('The reserved dataset requires at least 30 cases.')
    if any(not isinstance(row, dict) or not isinstance(row.get('metadata'), dict) for row in rows):
        raise ValueError('Malformed reserved dataset case.')
    try:
        if manifest.get('hashes') != partition_hashes(rows):
            raise ValueError('Reserved source, annotation, or case ID fingerprint changed.')
    except (KeyError, TypeError) as exc:
        raise ValueError('Reserved source or annotations are incomplete.') from exc

    seen = {normalize_label(row['text']) for row in baseline}
    ids = set()
    for row in rows:
        case_id = row.get('case_id', '')
        if (not re.fullmatch(r'RBEV[0-9]+-[0-9]{3,}', case_id) or case_id in ids
                or row.get('partition') != 'reserved' or row.get('benchmark_version') != version):
            raise ValueError('Invalid or duplicate reserved case ID, version, or partition.')
        try:
            errors = _validate_case(row, lookup)
            text = normalize_label(row['text'])
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f'{case_id}: malformed reserved annotation.') from exc
        # Review a failing label under the evaluator's control. Routine
        # validation deliberately reports no source or expected values.
        if errors:
            raise ValueError(f'{case_id}: {len(errors)} reserved annotation validation errors.')
        if text in seen:
            raise ValueError(f'{case_id}: duplicate source text.')
        seen.add(text)
        ids.add(case_id)
    professions = Counter(row['metadata']['profession'] for row in rows)
    if dict(professions) != manifest.get('professions') or len(professions) < 3:
        raise ValueError('Reserved profession coverage differs from the manifest.')
    if {row['metadata']['language'] for row in rows} != {'en', 'ms', 'mixed'}:
        raise ValueError('Reserved dataset requires all three language groups.')
    if len({row['metadata']['experience_level'] for row in rows}) < 3:
        raise ValueError('Reserved dataset requires varied experience levels.')
    if any(sum(name in row['metadata']['formats'] for row in rows) < 5 for name in ('pdf', 'docx')):
        raise ValueError('Reserved dataset requires representative PDF and DOCX variants.')
    return rows, manifest
