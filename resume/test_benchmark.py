"""Handcrafted scores and offline integration checks for resume-benchmark-v1."""
import csv
from copy import deepcopy
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase
from pypdf import PdfReader

from recommender.normalization import normalize_label
from resume.benchmark.catalog import canonical_identity
from resume.benchmark.dataset import CATEGORIES, PROFESSIONS, load, validate
from resume.benchmark.documents import generate, NEGATIVE_SPECS
from resume.benchmark.scoring import aggregate, fidelity, prf, score
from resume.benchmark.worker import _negative_runs, _run_case, network_blocked
from resume.constants import MAX_FILE_BYTES, MAX_PAGES, MAX_UNCOMPRESSED_BYTES, MAX_ZIP_ENTRIES
from resume.intelligence.schema import Evidence, Extraction, Suggestion


def annotation(text, literal, *, after=0, field=None):
    start = text.index(literal, after)
    end = start + len(literal)
    left = text.rfind('\n', 0, start) + 1
    right = text.find('\n', end)
    return {'start': start, 'end': end, 'excerpt': literal, 'field': field,
            'statement_start': left, 'statement_end': len(text) if right == -1 else right}


def fixture(text, **expected):
    return {'case_id': 'test-case', 'partition': 'development', 'text': text, 'metadata': {'layout': 'single'},
            'expected': {**{category: [] for category in (*CATEGORIES, 'sections')}, **expected}}


def expected_skill(text, value, *, support='explicit', canonical=None, after=0):
    return {'category': 'skill', 'value': value, 'support': support,
            'canonical_id': canonical_identity(canonical) if canonical else None,
            'mapping': 'mapped' if canonical else 'not_applicable' if support == 'unsupported' else 'unmatched',
            'evidence': [annotation(text, value, after=after)]}


def predicted_skill(text, value, *, support='explicit', canonical=None, after=0):
    start = text.index(value, after)
    return Suggestion('skill', value, normalize_label(value),
                      [Evidence(start, start + len(value), value, 'skills')],
                      'exact_match' if canonical else 'unmatched', support,
                      canonical={'name': canonical} if canonical else {})


class BenchmarkDataTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manifest, cls.parts = load()
        cls.lookup = {}
        path = settings.BASE_DIR / 'data' / 'skills_clean (1).csv'
        with path.open(encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                value = row['name']
                cls.lookup.setdefault(normalize_label(value), set()).add(canonical_identity(value))
        for label in cls.manifest['catalog']['fictional_labels']:
            cls.lookup.setdefault(normalize_label(label), set()).add(canonical_identity(label))
        for alias, label in cls.manifest['catalog']['aliases'].items():
            cls.lookup[normalize_label(alias)] = {canonical_identity(label)}

    def test_counts_partitions_and_full_ground_truth(self):
        cases = validate(self.manifest, self.parts, self.lookup)
        self.assertEqual(len(cases), 100)
        self.assertEqual(len({case['case_id'] for case in cases}), 100)
        self.assertEqual({key: len(rows) for key, rows in self.parts.items()}, {'development': 70, 'holdout': 30})
        self.assertEqual({key: sum(case['metadata']['profession'] == key for case in cases) for key in PROFESSIONS},
                         PROFESSIONS)
        self.assertEqual({case['metadata']['language'] for case in cases}, {'en', 'ms', 'mixed'})
        self.assertEqual(sum('pdf' in case['metadata']['formats'] for case in cases), 24)
        self.assertEqual(sum('docx' in case['metadata']['formats'] for case in cases), 24)

    def test_holdout_hash_prevents_silent_annotation_edits(self):
        changed = deepcopy(self.parts)
        changed['holdout'][0]['expected']['skill'].pop()
        with self.assertRaisesRegex(ValueError, 'holdout: partition size, IDs, or frozen content hashes differ'):
            validate(self.manifest, changed, self.lookup)

    def test_validator_detects_skill_anchor_inside_a_longer_term(self):
        changed = deepcopy(self.parts)
        case = changed['development'][6]
        row = next(row for row in case['expected']['skill'] if row['value'] == 'SQL')
        mistaken = case['text'].index('SQL')
        row['evidence'][0].update(start=mistaken, end=mistaken + 3)
        with self.assertRaisesRegex(ValueError, 'mismatched skill evidence'):
            validate(self.manifest, changed, self.lookup)

    def test_validator_reports_missing_and_conflicting_annotations(self):
        changed = deepcopy(self.parts)
        one, two, three, four, five, *_ = changed['development']
        one['expected']['skill'][0]['evidence'][0]['start'] = -9
        one['expected']['skill'][1]['canonical_id'] = 'catalog:nonexistent'
        one['expected']['project'][0]['category'] = 'unknown'
        one['metadata']['layout'] = 'unknown'
        two['case_id'] = one['case_id']
        three.pop('partition')
        four.pop('expected')
        five['expected']['skill'].append(deepcopy(five['expected']['skill'][0]))
        with self.assertRaises(ValueError) as failed:
            validate(self.manifest, changed, self.lookup)
        for message in ('broken skill evidence offsets', 'nonexistent or contradictory catalog identity',
                        'invalid project label or category', 'invalid metadata layout',
                        'duplicate ID, wrong version, or missing partition assignment', 'malformed annotation',
                        'duplicate, contradictory, or mismatched skill evidence'):
            self.assertIn(message, str(failed.exception))

    def test_all_generated_variants_are_stable_and_fit_document_limits(self):
        for rows in self.parts.values():
            for case in rows:
                if 'pdf' not in case['metadata']['formats']:
                    continue
                for fmt in ('pdf', 'docx'):
                    with self.subTest(case=case['case_id'], format=fmt):
                        data = generate(case, fmt)
                        self.assertEqual(data, generate(case, fmt))
                        self.assertLessEqual(len(data), MAX_FILE_BYTES)
                        if fmt == 'pdf':
                            reader = PdfReader(BytesIO(data), strict=True)
                            self.assertLessEqual(len(reader.pages), MAX_PAGES)
                            self.assertFalse(reader.is_encrypted)
                            self.assertNotIn('/OpenAction', reader.root_object)
                        else:
                            with ZipFile(BytesIO(data)) as archive:
                                entries = archive.infolist()
                                self.assertLessEqual(len(entries), MAX_ZIP_ENTRIES)
                                self.assertLessEqual(sum(row.file_size for row in entries), MAX_UNCOMPRESSED_BYTES)
                                self.assertNotIn(b'TargetMode="External"', archive.read('_rels/.rels'))


class BenchmarkScoringTests(SimpleTestCase):
    def test_precision_recall_f1_and_empty_denominators(self):
        self.assertEqual(prf(2, 1, 2),
                         {'tp': 2, 'fp': 1, 'fn': 2, 'precision': 2 / 3, 'recall': 0.5, 'f1': 4 / 7})
        self.assertIsNone(prf()['f1'])
        self.assertIsNone(prf(0, 0, 1)['precision'])
        self.assertEqual(prf(0, 0, 1)['f1'], 0)
        self.assertIsNone(aggregate([])['metrics']['experience']['macro']['f1']['value'])

    def test_duplicates_unsupported_claims_and_wrong_mapping_are_counted_independently(self):
        text = 'Skills: SQL, CSS\nNo experience with PHP.'
        case = fixture(text, skill=[expected_skill(text, 'SQL', canonical='SQL'), expected_skill(text, 'CSS', canonical='CSS'),
                                  expected_skill(text, 'PHP', support='unsupported')])
        suggestions = [predicted_skill(text, 'SQL', canonical='PostgreSQL'),
                       predicted_skill(text, 'SQL', canonical='PostgreSQL'),
                       predicted_skill(text, 'PHP', canonical='PHP')]
        result = score(case, text, Extraction([], suggestions, ()))
        self.assertEqual(result['metrics']['skill_mentions'], prf(2, 1, 1))
        self.assertEqual(result['metrics']['supported_skills'], prf(1, 2, 1))
        self.assertEqual(result['metrics']['catalog_mapping'], prf(0, 3, 2))
        self.assertEqual(result['support_confusion']['unsupported -> explicit'], 1)
        self.assertIn('unsupported_claim', {row['type'] for row in result['failures']})

    def test_record_pairing_prefers_correct_employer_and_never_reuses_prediction(self):
        text = 'Analyst at Alder Lab\nAnalyst at Oak Lab'
        second = text.index('Analyst', 1)

        def row(employer, after):
            return {'category': 'experience', 'value': 'Analyst',
                    'fields': {'job_title': 'Analyst', 'organization': employer},
                    'evidence': [annotation(text, 'Analyst', after=after, field='job_title'),
                                 annotation(text, employer, field='organization')]}
        theory = fixture(text, experience=[row('Alder Lab', 0), row('Oak Lab', second)])
        prediction = Suggestion('experience', 'Analyst', 'analyst',
                                [Evidence(second, len(text), text[second:], 'experience')], 'pattern',
                                fields={'job_title': 'Analyst', 'organization': 'Oak Lab'})
        result = score(theory, text, Extraction([], [prediction], ()))
        self.assertEqual(result['metrics']['experience'], prf(1, 0, 1))
        self.assertEqual(result['fields']['experience']['correct'], 2)
        self.assertEqual(result['fields']['experience']['missing'], 2)

    def test_wrong_statement_evidence_fails_despite_valid_offsets(self):
        text = 'No experience with SQL.\nUsed SQL for reports.'
        case = fixture(text, skill=[expected_skill(text, 'SQL', after=text.index('\n'))])
        guess = predicted_skill(text, 'SQL')
        result = score(case, text, Extraction([], [guess], ()))
        self.assertEqual(result['evidence'], {'predicted': 1, 'valid': 1, 'attributed': 0,
                                              'expected': 1, 'covered': 0})
        self.assertIn('misattributed_evidence', {row['type'] for row in result['failures']})

    def test_document_reordering_does_not_reuse_canonical_offsets(self):
        text = 'Unused line\nUsed SQL with reports.'
        actual = 'Used SQL with\nreports.\nUnused line'
        case = fixture(text, skill=[expected_skill(text, 'SQL')])
        result = score(case, actual, Extraction([], [predicted_skill(actual, 'SQL')], ()))
        self.assertEqual(result['evidence']['covered'], 1)
        result = fidelity(text, actual)
        self.assertTrue(result['reordered'])
        self.assertEqual(result['matched_tokens'], result['expected_tokens'])

    def test_document_rejection_is_reported_separately(self):
        case = fixture('Skills: SQL')
        response = {'status': 'failed', 'valid': False, 'error_code': 'invalid_pdf', 'text': ''}
        with patch('resume.services.extraction.extract_text', return_value=response):
            row = _run_case(case, 'pdf', None)
        self.assertEqual(row['document']['error_code'], 'invalid_pdf')
        self.assertIsNone(row['score'])
        self.assertEqual(row['failures'][0]['type'], 'document_rejection')

    def test_negative_control_documents_are_deterministic_and_match_worker(self):
        for case_id, _, _, generate_negative in NEGATIVE_SPECS:
            with self.subTest(case=case_id):
                self.assertEqual(generate_negative(), generate_negative())
        results = _negative_runs(['pdf', 'docx'])
        self.assertEqual(len(results), 7)
        self.assertTrue(all(row['passed'] for row in results), results)


class BenchmarkCommandTests(SimpleTestCase):
    def test_command_is_offline_reproducible_and_writes_required_reports(self):
        with self.assertRaisesRegex(RuntimeError, 'Network access is disabled'):
            network_blocked(('example.invalid', 443))

        def refuse_sql(*args, **kwargs):
            self.fail('The parent management command attempted database access.')

        with TemporaryDirectory() as temporary, connection.execute_wrapper(refuse_sql):
            summaries = []
            for run in ('one', 'two'):
                output = Path(temporary) / run
                stdout = StringIO()
                call_command('evaluate_resume_benchmark', '--case-id', 'RBV1-001', '--case-id', 'RBV1-072',
                             '--output-dir', str(output), stdout=stdout)
                self.assertIn('Validated resume-benchmark-v1: 100 cases', stdout.getvalue())
                report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
                self.assertEqual(report['counts']['cases'], 2)
                self.assertEqual(report['counts']['development'], 1)
                self.assertEqual(report['counts']['holdout'], 1)
                self.assertEqual(report['metadata']['environment']['database'], 'SQLite :memory:')
                self.assertIn('git', report['metadata'])
                self.assertIn('sha256', report['metadata']['catalog'])
                self.assertIn('holdout', report['metadata']['partitions'])
                self.assertIn('supported_skills', report['summary']['metrics'])
                self.assertIn('Top failures', (output / 'report.md').read_text(encoding='utf-8'))
                with (output / 'cases.csv').open(encoding='utf-8', newline='') as handle:
                    case_rows = list(csv.DictReader(handle))
                self.assertEqual(len(case_rows), 2)
                self.assertIn('evidence_covered', case_rows[0])
                summaries.append((report['metadata']['semantic_sha256'], report['summary']))
            self.assertEqual(summaries[0], summaries[1])
