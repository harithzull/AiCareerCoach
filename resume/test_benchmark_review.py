"""Review diagnostics with hand-labeled outcomes."""
from django.test import SimpleTestCase

from .benchmark.assignment import maximum_assignment
from .benchmark.diagnostics import evidence_aware_record_matching
from .benchmark.scoring import prf, score
from .benchmark.worker import semantic_hash
from .intelligence.schema import Evidence, Extraction, Suggestion
from .test_benchmark import annotation, fixture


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
