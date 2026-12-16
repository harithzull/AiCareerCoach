"""Review diagnostics with hand-labeled outcomes."""
from argparse import Namespace
from contextlib import redirect_stdout
from io import BytesIO
from io import StringIO
import json
from unittest.mock import patch
from zipfile import ZipFile

from django.test import SimpleTestCase
from pypdf import PdfReader

from .benchmark.assignment import maximum_assignment
from .benchmark.diagnostics import evidence_aware_record_matching, strict_skill_support
from .benchmark.dataset import load, partition_hashes
from .benchmark.realistic import ROOT, cases_from, docx_document, fingerprints, html_document
from .benchmark.reserved import DEFAULT_DIR
from .benchmark.scoring import prf, score
from .benchmark.worker import _check_frozen_checkout, _run_case, execute, semantic_hash
from .constants import MAX_FILE_BYTES, MAX_PAGES
from .intelligence.schema import Evidence, Extraction, Suggestion
from .test_benchmark import annotation, expected_skill, fixture, predicted_skill


def work_record(text, title, employer, *, after=0):
    return {'category': 'experience', 'value': title,
            'fields': {'job_title': title, 'organization': employer},
            'evidence': [annotation(text, title, after=after, field='job_title'),
                         annotation(text, employer, after=after, field='organization')]}


def predicted_job(text, line, title, employer=None):
    position = text.index(line)
    fields = {'job_title': title}
    if employer:
        fields['organization'] = employer
    return Suggestion('experience', title, title.casefold(),
                      [Evidence(position, position + len(line), line, 'experience')],
                      'test', fields=fields)


class EvidenceAwareRecordTests(SimpleTestCase):
    def metrics(self, case, actual, *predictions):
        return evidence_aware_record_matching(case, actual, Extraction([], list(predictions), ()))['experience']

    def test_near_label_and_same_employer_with_evidence(self):
        line = 'Software Engineering Intern at Fictional Cedar Systems'
        case = fixture(line, experience=[work_record(line, 'Software Engineering Intern', 'Fictional Cedar Systems')])
        prediction = predicted_job(line, line, 'Software Engineer Intern', 'Fictional Cedar Systems')
        original = score(case, line, Extraction([], [prediction], ()))['metrics']['experience']
        self.assertEqual(original, prf(0, 1, 1))
        result = self.metrics(case, line, prediction)
        self.assertEqual(result['metrics'], prf(1, 0, 0))
        self.assertEqual(result['counts']['partial'], 1)

    def test_wrong_employer_blocks_even_an_exact_title(self):
        line = 'Software Engineering Intern at Fictional Cedar Systems'
        case = fixture(line, experience=[work_record(line, 'Software Engineering Intern', 'Fictional Cedar Systems')])
        for label in ('Software Engineering Intern', 'Software Engineer Intern'):
            with self.subTest(label=label):
                mismatch = predicted_job(line, line, label, 'Fictional Elm Systems')
                self.assertEqual(self.metrics(case, line, mismatch)['metrics'], prf(0, 1, 1))

    def test_missing_employer_requires_exact_title_and_source(self):
        line = 'Software Engineering Intern at Fictional Cedar Systems'
        case = fixture(line, experience=[work_record(line, 'Software Engineering Intern', 'Fictional Cedar Systems')])
        exact = predicted_job(line, line, 'Software Engineering Intern')
        partial = predicted_job(line, line, 'Software Engineer Intern')
        self.assertEqual(self.metrics(case, line, exact)['metrics'], prf(1, 0, 0))
        self.assertEqual(self.metrics(case, line, partial)['metrics'], prf(0, 1, 1))

    def test_same_title_in_reordered_document_uses_correct_source(self):
        one, two = 'Analyst at Example Reed', 'Analyst at Example Alder'
        canonical, actual = f'{one}\n{two}', f'{two}\n{one}'
        rows = [work_record(canonical, 'Analyst', employer, after=position)
                for employer, position in [('Example Reed', 0), ('Example Alder', len(one) + 1)]]
        case = fixture(canonical, experience=rows)
        pair = self.metrics(case, actual, predicted_job(actual, two, 'Analyst'),
                            predicted_job(actual, one, 'Analyst'))
        self.assertEqual(pair['metrics'], prf(2, 0, 0))
        self.assertEqual([(row['expected_index'], row['predicted_index']) for row in pair['matches']], [(0, 1), (1, 0)])

    def test_near_title_at_same_employer_without_correct_statement_is_unrelated(self):
        one, two = 'Workshop Assistant at Example Hills', 'Workshop Aide at Example Hills'
        text = f'{one}\n{two}'
        case = fixture(text, experience=[work_record(text, 'Workshop Assistant', 'Example Hills')])
        prediction = predicted_job(text, two, 'Workshop Assistant', 'Example Hills')
        self.assertEqual(self.metrics(case, text, prediction)['metrics'], prf(0, 1, 1))

    def test_competing_predictions_tied_across_global_optima_are_ambiguous(self):
        line = 'Analyst at Example Birch'
        case = fixture(line, experience=[work_record(line, 'Analyst', 'Example Birch')])
        guess = predicted_job(line, line, 'Analyst', 'Example Birch')
        result = self.metrics(case, line, guess, guess)
        self.assertEqual(result['metrics'], prf(0, 2, 1))
        self.assertEqual(result['ambiguous_expected_indices'], [0])
        self.assertEqual(result['ambiguous_predicted_indices'], [0, 1])
        self.assertEqual(result, self.metrics(case, line, guess, guess))

    def test_optimal_assignment_avoids_greedy_loss(self):
        weights = {(0, 0): 100, (0, 1): 90, (1, 0): 80}
        self.assertEqual(maximum_assignment(2, 2, weights), ([(0, 1), (1, 0)], 170))

    def test_legacy_hash_ignores_diagnostics(self):
        legacy = [{'score': {'value': 2}, 'timing_ms': {'analysis': 1}}]
        review = [{'score': {'value': 2}, 'diagnostics': {'metric': 1}, 'timing_ms': {'analysis': 3}}]
        self.assertEqual(semantic_hash(legacy, []), semantic_hash(review, []))
        self.assertNotEqual(semantic_hash(legacy, [], extended=True), semantic_hash(review, [], extended=True))


class StrictSupportTests(SimpleTestCase):
    def test_statement_support_joint_errors_extras_and_missing(self):
        text = (
            'I developed a Python application.\n'
            'Currently learning Docker.\n'
            'I have no experience with AWS.\n'
            'Our vendor uses PostgreSQL.\n'
            'Interested in learning Kubernetes.\n'
            'My colleague manages the SQL database.\n'
            'Used Django during my internship.'
        )
        expected = [
            ('Python', 'explicit'), ('Docker', 'ambiguous'), ('AWS', 'unsupported'),
            ('PostgreSQL', 'unsupported'), ('Kubernetes', 'unsupported'), ('SQL', 'unsupported'),
            ('Django', 'explicit'),
        ]
        sql_offset = text.index('My colleague')
        gold = [expected_skill(text, label, support=state, after=sql_offset if label == 'SQL' else 0)
                for label, state in expected]
        predicted = [('Python', 'inferred'), ('Docker', 'explicit'), ('AWS', 'unsupported'),
                     ('PostgreSQL', 'explicit'), ('SQL', 'explicit'), ('Django', 'explicit'),
                     ('Django', 'explicit')]
        guesses = [predicted_skill(text, label, support=state, after=sql_offset if label == 'SQL' else 0)
                   for label, state in predicted]
        output = Extraction([], guesses, ())
        case = fixture(text, skill=gold)
        result = strict_skill_support(case, text, output)
        self.assertEqual(result['joint'], prf(2, 5, 5))
        self.assertEqual(result['accuracy'], 2 / 6)
        self.assertEqual(result['missing_predictions'], 1)
        self.assertEqual(result['extra_predictions'], 1)
        self.assertEqual(result['confusion']['explicit']['inferred'], 1)
        self.assertEqual(result['confusion']['unsupported']['<missing>'], 1)
        self.assertEqual(result['confusion']['<extra>']['explicit'], 1)
        self.assertEqual(result['per_state']['ambiguous'], prf(0, 0, 1))
        self.assertEqual(result['per_state']['unsupported'], prf(1, 0, 3))
        self.assertEqual({row['mention'] for row in result['unsafe_positive_claims']}, {'Docker', 'PostgreSQL', 'SQL'})
        self.assertEqual(score(case, text, output)['metrics']['supported_skills']['tp'], 2)

    def test_repeated_skill_is_paired_by_the_statement_even_if_state_is_wrong(self):
        text = 'No experience with SQL.\nUsed SQL on placement.'
        placement = text.index('Used')
        gold = [expected_skill(text, 'SQL', support='unsupported'),
                expected_skill(text, 'SQL', support='explicit', after=placement)]
        guesses = [predicted_skill(text, 'SQL', support='unsupported', after=placement),
                   predicted_skill(text, 'SQL', support='explicit')]
        result = strict_skill_support(fixture(text, skill=gold), text, Extraction([], guesses, ()))
        self.assertEqual(result['joint'], prf(0, 2, 2))
        self.assertEqual(result['confusion']['unsupported']['explicit'], 1)
        self.assertEqual(result['unsafe_positive_claims'][0]['statement'], 'No experience with SQL.')

    def test_empty_diagnostic_has_no_undefined_scores_set_to_perfect(self):
        result = strict_skill_support(fixture('No skills named.'), 'No skills named.', Extraction([], [], ()))
        self.assertIsNone(result['accuracy'])
        self.assertIsNone(result['joint']['f1'])
        self.assertEqual(len(result['confusion']), 5)


class RealisticDocumentTests(SimpleTestCase):
    def test_paired_fixtures_match_frozen_hashes_and_have_layout_features(self):
        _, splits = load()
        cases = cases_from([case for rows in splits.values() for case in rows])
        manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(cases), 8)
        self.assertEqual({case['metadata']['language'] for case in cases}, {'en', 'ms', 'mixed'})
        for case in cases:
            kind = case['metadata']['layout']
            with self.subTest(kind=kind):
                pdf = (ROOT / (case['case_id'] + '.pdf')).read_bytes()
                docx = docx_document(case)
                self.assertEqual(fingerprints(case, pdf), manifest['cases'][case['case_id']])
                self.assertEqual(docx, docx_document(case))
                self.assertTrue(all(0 < len(data) <= MAX_FILE_BYTES for data in (pdf, docx)))
                reader = PdfReader(BytesIO(pdf), strict=True)
                self.assertLessEqual(len(reader.pages), MAX_PAGES)
                self.assertNotIn('/OpenAction', reader.root_object)
                self.assertNotIn('/EmbeddedFiles', reader.root_object.get('/Names', {}))
                self.assertIn('Synthetic résumé', html_document(case))
                with ZipFile(BytesIO(docx)) as archive:
                    body = archive.read('word/document.xml')
                    self.assertIn(b'<w:sectPr>', body)
                    self.assertNotIn(b'TargetMode="External"', archive.read('word/_rels/document.xml.rels'))
                    if kind == 'header_footer':
                        self.assertIn('word/header1.xml', archive.namelist())
                        self.assertIn('word/footer1.xml', archive.namelist())
                    elif kind == 'multi_page':
                        self.assertGreaterEqual(len(reader.pages), 2)
                        self.assertIn(b'w:type="page"', body)
                    elif kind == 'text_box':
                        self.assertIn(b'w:txbxContent', body)
                    elif kind == 'bullets':
                        self.assertIn(b'w:numPr', body)

    def test_document_generation_failure_is_reported_as_a_case_variant(self):
        def unavailable(case, fmt):
            raise ValueError('Synthetic rendering failure.')

        with patch('resume.services.extraction.extract_text') as extract:
            result = _run_case(fixture('Test copy'), 'pdf', None, document_factory=unavailable)
        extract.assert_not_called()
        self.assertEqual(result['document']['status'], 'fixture_generation_failed')
        self.assertEqual(result['failures'][0]['type'], 'document_rejection')


class ReservedPolicyTests(SimpleTestCase):
    def test_bundled_dataset_is_separate_and_hash_pinned(self):
        manifest = json.loads((DEFAULT_DIR / 'manifest.json').read_text(encoding='utf-8'))
        cases = [json.loads(line) for line in (DEFAULT_DIR / 'cases.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(len(cases), 30)
        self.assertEqual({row['partition'] for row in cases}, {'reserved'})
        self.assertEqual({row['metadata']['language'] for row in cases}, {'en', 'ms', 'mixed'})
        self.assertEqual(manifest['status'], 'reserved-visible-labels')
        self.assertEqual(partition_hashes(cases), manifest['hashes'])

    def test_frozen_checkout_requires_exact_sha_and_clean_tree(self):
        sha = 'a' * 40
        with patch('resume.benchmark.worker._git', side_effect=[sha, '']):
            _check_frozen_checkout(None, sha)
        with patch('resume.benchmark.worker._git', side_effect=[sha, ' M candidate.py']):
            with self.assertRaisesRegex(ValueError, 'clean checkout'):
                _check_frozen_checkout(None, sha)
        with patch('resume.benchmark.worker._git', return_value=sha):
            with self.assertRaisesRegex(ValueError, 'exact HEAD SHA'):
                _check_frozen_checkout(None, sha[:7])

    def test_reserved_validation_never_scores_or_prints_labels(self):
        secret_label = 'validation-test-label'
        args = Namespace(suite='reserved', reserved_data_dir=None, frozen_commit=None, case_id=None, all=False,
                         partition=None, formats=None, output_dir=None, legacy_only=False, verbose_diagnostics=False,
                         validate_only=True)
        with patch('resume.benchmark.worker.load', return_value=({'catalog': {}}, {})), \
                patch('resume.benchmark.worker.validate', return_value=[]), \
                patch('resume.benchmark.catalog.build_catalog', return_value=({}, {'sha256': 'catalog'})), \
                patch('resume.benchmark.reserved.load_reserved',
                      return_value=([{'expected': secret_label}], {'version': 'resume-blind-evaluation-v1'})), \
                patch('resume.benchmark.worker._run_case') as scorer, redirect_stdout(StringIO()) as printed:
            execute(args)
        scorer.assert_not_called()
        self.assertNotIn(secret_label, printed.getvalue())
