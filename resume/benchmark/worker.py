"""Independent benchmark process. Database and network safeguards precede ORM work."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from importlib.metadata import version as package_version
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch

from .dataset import FORMATS, PARTITIONS, VERSION, digest, load, validate


def network_blocked(*args, **kwargs):
    raise RuntimeError('Network access is disabled in the resume benchmark.')


def _select(cases, args):
    separate = args.suite != 'original'
    partition = args.partition or ('all' if args.all or args.case_id or separate else 'development')
    selected = [case for case in cases if partition == 'all' or case['partition'] == partition]
    if args.case_id:
        ids = set(args.case_id)
        missing = ids - {case['case_id'] for case in selected}
        if missing:
            raise ValueError('Unknown or unselected case IDs: ' + ', '.join(sorted(missing)))
        selected = [case for case in selected if case['case_id'] in ids]
    defaults = {'realistic': ['pdf', 'docx'], 'reserved': FORMATS}.get(args.suite, ['text'])
    formats = [name for name in FORMATS if name in (args.formats or defaults)]
    return partition, selected, formats


def _git(root, *args):
    result = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def _check_frozen_checkout(root, frozen_commit):
    if (not frozen_commit or frozen_commit != _git(root, 'rev-parse', 'HEAD')
            or _git(root, 'status', '--porcelain') != ''):
        raise ValueError('Reserved evaluation requires --frozen-commit with the exact HEAD SHA and a clean checkout.')


def _run_case(case, format_name, extractor, *, diagnostics=False, document_factory=None):
    from hashlib import sha256

    from resume.intelligence.pipeline import AnalysisUnavailable, UnsupportedText
    from resume.services.extraction import extract_text
    from .documents import generate
    from .scoring import failure, fidelity, score

    row = {
        'case_id': case['case_id'], 'partition': case['partition'], 'metadata': case['metadata'],
        'format': format_name, 'canonical_text': case['text'], 'actual_text': None,
        'document': None, 'score': None, 'predictions': [], 'notices': [], 'failures': [],
        'timing_ms': {'document': None, 'analysis': None},
    }
    actual = case['text']
    if format_name != 'text':
        try:
            data = (document_factory or generate)(case, format_name)
        except (ValueError, UnicodeError) as exc:
            row['document'] = {'status': 'fixture_generation_failed', 'valid': False, 'error_code': type(exc).__name__,
                               'expected': 'completed'}
            row['failures'].append(failure('document_rejection', 'document', 'completed',
                                           row['document'], case['text']))
            return row
        start = perf_counter()
        result = extract_text(data, format_name)
        row['timing_ms']['document'] = round((perf_counter() - start) * 1000, 3)
        actual = result['text']
        row['actual_text'] = actual
        row['document'] = {
            'expected': 'completed', 'bytes': len(data), 'sha256': sha256(data).hexdigest(),
            'valid': result['valid'], 'status': result['status'], 'error_code': result['error_code'],
            'fidelity': fidelity(case['text'], actual),
        }
        if result['status'] != 'completed':
            row['failures'].append(failure('document_rejection', 'document', 'completed',
                                           result['error_code'] or result['status'], case['text']))
            return row
        measured = row['document']['fidelity']
        if measured['reordered']:
            row['failures'].append(failure('document_order', 'document', 'canonical token order',
                                           actual[:250], case['text']))
        if measured['missing_tokens'] or measured['extra_tokens']:
            row['failures'].append(failure('document_text_loss', 'document', 'canonical token multiset',
                                           {key: measured[key] for key in ('missing_tokens', 'extra_tokens')},
                                           case['text']))
    row['actual_text'] = actual
    start = perf_counter()
    try:
        extracted = extractor.extract(actual)
    except (AnalysisUnavailable, UnsupportedText) as exc:
        row['failures'].append(failure('analysis_error', 'analysis', 'completed', type(exc).__name__, actual))
        return row
    finally:
        row['timing_ms']['analysis'] = round((perf_counter() - start) * 1000, 3)
    summary = score(case, actual, extracted)
    row['predictions'] = [asdict(item) for item in extracted.suggestions]
    row['sections'] = [asdict(section) for section in extracted.sections]
    row['notices'] = list(extracted.notices)
    row['failures'].extend(summary.pop('failures'))
    row['score'] = summary
    if diagnostics:
        from .diagnostics import diagnose
        row['diagnostics'] = diagnose(case, actual, extracted)
    return row


def _negative_runs(formats):
    from hashlib import sha256

    from resume.services.extraction import extract_text
    from .documents import NEGATIVE_SPECS
    from .scoring import failure

    rows = []
    for case_id, format_name, expected, generator in NEGATIVE_SPECS:
        if format_name not in formats and not (format_name == 'txt' and {'pdf', 'docx'} <= set(formats)):
            continue
        data = generator()
        start = perf_counter()
        result = extract_text(data, format_name)
        elapsed = round((perf_counter() - start) * 1000, 3)
        observed = result['error_code'] if not result['valid'] else result['status']
        row = {'case_id': case_id, 'format': format_name, 'expected': expected, 'observed': observed,
               'passed': expected == observed, 'sha256': sha256(data).hexdigest(),
               'timing_ms': elapsed, 'failures': []}
        if not row['passed']:
            row['failures'].append(failure('negative_document_mismatch', 'document', expected, observed, case_id))
        rows.append(row)
    return rows


def semantic_hash(runs, negatives, *, extended=False):
    omitted = {'timing_ms'} if extended else {'timing_ms', 'diagnostics'}
    return digest({
        'runs': [{key: value for key, value in row.items() if key not in omitted} for row in runs],
        'negative': [{key: value for key, value in row.items() if key != 'timing_ms'} for row in negatives],
    })


def execute(args):
    import django
    from django.conf import settings

    from resume.intelligence.schema import EXTRACTOR_VERSION
    from .catalog import build_catalog
    from .reports import build_report, write_reports

    if args.suite != 'reserved' and (args.reserved_data_dir or args.frozen_commit):
        raise ValueError('Reserved dataset options require --suite reserved.')
    if args.suite == 'reserved':
        if args.partition or args.case_id or args.formats or args.legacy_only or args.verbose_diagnostics:
            raise ValueError('Use the full reserved suite without partition, case, format, legacy, or verbose overrides.')
        if not args.validate_only:
            _check_frozen_checkout(settings.BASE_DIR, args.frozen_commit)
    manifest, parts = load()
    lookup, catalog = build_catalog(manifest['catalog'])
    cases = validate(manifest, parts, lookup)
    print(f'Validated {VERSION}: {len(cases)} cases (70 development, 30 holdout).')
    benchmark_version, fixture_manifest, document_factory = VERSION, None, None
    if args.suite == 'realistic':
        from .realistic import VERSION as REALISTIC_VERSION, load_realistic
        if args.partition or args.legacy_only or 'text' in (args.formats or []):
            raise ValueError('The realistic suite uses paired PDF/DOCX fixtures and diagnostic reporting.')
        benchmark_version = REALISTIC_VERSION
        cases, fixture_manifest, documents = load_realistic(cases, lookup)

        def document_factory(case, fmt):
            return documents[case['case_id'], fmt]

        print(f'Validated {benchmark_version}: {len(cases)} paired cases.')
    elif args.suite == 'reserved':
        from .documents import pdf_bytes
        from .realistic import docx_document
        from .reserved import DEFAULT_DIR, load_reserved
        from resume.constants import MAX_FILE_BYTES

        cases, fixture_manifest = load_reserved(args.reserved_data_dir or DEFAULT_DIR, cases, lookup, catalog['sha256'])
        benchmark_version = fixture_manifest['version']

        def document_factory(case, fmt):
            data = docx_document(case) if fmt == 'docx' else pdf_bytes(case['text'], case['metadata']['layout'])
            if not 0 < len(data) <= MAX_FILE_BYTES:
                raise ValueError('Reserved document exceeds fixture limits.')
            return data

        print(f'Validated {benchmark_version}: {len(cases)} reserved cases. Labels are excluded from validation output.')
    if args.validate_only:
        return
    from resume.intelligence.pipeline import DeterministicExtractor

    partition, selected, formats = _select(cases, args)
    extractor = DeterministicExtractor()
    runs = [_run_case(case, name, extractor, diagnostics=not args.legacy_only, document_factory=document_factory)
            for name in formats for case in selected
            if name in case['metadata']['formats']]
    if not runs:
        raise ValueError('No document or text variants match this selection.')
    negatives = _negative_runs(formats) if args.suite == 'original' else []
    metadata = {
        'benchmark_version': benchmark_version, 'extractor_version': EXTRACTOR_VERSION, 'scorer_version': 'v1',
        'selection': {'partition': partition, 'formats': formats, 'requested_case_ids': args.case_id or []},
        'git': {'commit': _git(settings.BASE_DIR, 'rev-parse', 'HEAD'),
                'dirty': bool(_git(settings.BASE_DIR, 'status', '--porcelain'))},
        'environment': {'python': platform.python_version(), 'django': django.get_version(),
                        'pypdf': package_version('pypdf'), 'platform': platform.platform(),
                        'database': 'SQLite :memory:', 'working_mode': 'offline'},
        'catalog': catalog, 'partitions': manifest['partitions'],
        'semantic_sha256': semantic_hash(runs, negatives),
    }
    if fixture_manifest:
        metadata['fixture_manifest'] = fixture_manifest
        metadata['selection']['suite'] = args.suite
        metadata['partitions'] = {}
    if not args.legacy_only:
        from .diagnostics import VERSION as DIAGNOSTICS_VERSION
        from .reserved import POLICY
        metadata.update(report_schema_version=2, diagnostics_version=DIAGNOSTICS_VERSION,
                        extended_semantic_sha256=semantic_hash(runs, negatives, extended=True),
                        partition_policy=POLICY)
        metadata['environment']['scipy'] = package_version('scipy')
    if args.suite == 'reserved':
        metadata['frozen_commit'] = args.frozen_commit
    report = build_report(metadata, runs, negatives)
    suffix = partition + '-' + '-'.join(formats) + ('-legacy' if args.legacy_only else '')
    output = args.output_dir or settings.BASE_DIR / 'reports' / benchmark_version / suffix
    write_reports(report, output)
    print(f'Wrote {len(runs)} case variants and {len(negatives)} negative controls to {output}.')
    if args.verbose_diagnostics:
        for row in report['top_failures']:
            print(f'{row["case_id"]} [{row["format"]}] {row["type"]}: {row["excerpt"]}')


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--partition', choices=tuple(PARTITIONS))
    group.add_argument('--all', action='store_true')
    parser.add_argument('--case-id', action='append')
    parser.add_argument('--format', dest='formats', nargs='+', choices=FORMATS)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--verbose-diagnostics', action='store_true')
    parser.add_argument('--validate-only', action='store_true')
    parser.add_argument('--legacy-only', action='store_true')
    parser.add_argument('--suite', choices=('original', 'realistic', 'reserved'), default='original')
    parser.add_argument('--reserved-data-dir', type=Path)
    parser.add_argument('--frozen-commit')
    args = parser.parse_args()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'careercoach.test_settings'
    try:
        with ExitStack() as guard:
            for target in ('socket.socket.connect', 'socket.socket.connect_ex',
                           'socket.create_connection', 'socket.getaddrinfo'):
                guard.enter_context(patch(target, side_effect=network_blocked))
            import django
            django.setup()
            execute(args)
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
