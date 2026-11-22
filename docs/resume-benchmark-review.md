# Phase 3B.1.1 benchmark review

## Implementation plan

1. Add an evidence-aware record diagnostic beside the original exact scorer.
   Use globally optimal one-to-one assignment and report ambiguous assignments.
2. Add strict support classification and joint mention-and-support scores.
3. Evaluate a separate paired suite of authored PDF and DOCX documents.
4. Add a separately versioned reserved set and document the evaluator protocol.
   Validate its structure during this phase and leave its scores unmeasured.

The original dataset and scorer remain the historical baseline. Diagnostics
use separate versioned fields and a separate semantic hash. This work stays
on the open PR #11 branch, reviewed at `da259b2`.

| Original selection | Semantic SHA-256 |
| --- | --- |
| Development text | `04e1a79dce668cc7c8aa4a1e913c63bf1731f29388f73055304ebc3bc0f5ecdd` |
| Historical holdout text | `b272361fedeb10b522fddb8ab1a863add519876cb9df1fa59f4f9a5a512312ef` |
| Original PDF and DOCX | `ea58dd17b8cc95bc29328937c6386c7c8a2482c0eab4b0af7495c3743e1b9ada` |
| All original variants | `0f5d4b21934d8a805f178d7a77e670597e7e6bdf50503dd702c7997b6409bed4` |

## Evidence-aware records

The separate diagnostic requires source evidence. A partial label requires
similarity of at least 0.80 and an equal employer, institution, or project
URL. A conflicting identity blocks the pair even when titles match. A missing
identity can still pair an exact title when the source span supports it.
The minimum heuristic weight is 60. Primary and identity evidence contribute
45 and 35 points, an equal identity contributes 28, and additional anchored
matching fields contribute up to 15. Exact labels add 10 and similarity up to 5.

The assignment maximizes total weight globally. An edge that can be removed
without changing the optimum is ambiguous. Ambiguous endpoints are reported
separately and are excluded from diagnostic true positives. The original
exact-match score remains available, including through `--legacy-only`.

## Strict skill support

The strict diagnostic pairs normalized mentions one-to-one and prioritizes
aligned statements. If the same mention has more than one annotated context,
the evidence must identify the context. Pairing never looks at the expected
support label to improve a score. The four-state confusion matrix includes
missing and extra predictions. Accuracy uses paired claims as its denominator
and reports the missing and extra counts alongside it.

Per-state precision, recall, and F1 count wrong states and extra predictions
as false positives and wrong states and missing predictions as false negatives
for the relevant state. Joint correctness requires both the mention and state.
When an ambiguous or unsupported statement is credited as an explicit or
inferred skill, the report records the statement as an unsafe positive claim.

## Separate document suite

`resume-realistic-documents-v1` uses eight paired cases. Coverage includes
single and two-column layouts, a table, bullets, bold headings, headers and
footers, a text box, two pages, a long project description, and English,
Bahasa Melayu, and mixed text. Each pair has one source and one annotation
set. Solo layout text such as the fictional footer is part of the canonical
document. Paired case IDs use the `RLDV1` prefix.

The PDFs are committed, hashed exports from Chromium printing locally authored
HTML. They are not Word, Canva, or Google Docs exports. The styled DOCX files
use conventional OOXML elements generated with the standard library.
`python-docx` is not needed to reproduce the suite. Browser metadata may
vary when re-exporting the same HTML, so the exact PDF bytes are pinned.
The runner uses those bytes and checks both format hashes before extracting.

```powershell
python manage.py evaluate_resume_benchmark --suite realistic --settings=careercoach.test_settings
```

The realistic reports live under `reports/resume-realistic-documents-v1/`,
separate from the original dataset and its lightweight document fixtures.

| Paired suite measure | Chromium PDF | Styled DOCX |
| --- | ---: | ---: |
| Accepted and extracted | 8/8 | 8/8 |
| Token retention | 225/228 | 225/228 |
| Ordered token recall | 98.7% | 96.9% |
| Sections F1 | 100.0% | 97.0% |
| Supported-skill F1 | 100.0% | 96.6% |
| Education, work, and project record F1 | 100.0% each | 100.0% each |
| Evidence attribution precision | 25/33 | 25/34 |
| Expected evidence anchors covered | 36/47 | 37/47 |

The record scores measure primary record detection. They coexist with
incorrect and extra fields in the long-description and bilingual fixtures.
The DOCX header and footer order differed from the canonical source in one
case. This small simulated authoring suite supports regression comparisons
on these exact paired inputs.

## Partition and evaluator policy

| Partition | Policy |
| --- | --- |
| Development | Tune and debug here before freezing a candidate. |
| Historical holdout | The 30 original cases have been run and inspected. Use their scores for descriptive comparison. |
| Reserved | The separate `resume-blind-evaluation-v1` corpus has 30 independently authored fictional resumes, seven professions, three language groups, and 16 paired PDF/DOCX configurations. Its repository labels are accessible to developers. It is a reserved set with visible labels. |

The reserved manifest pins source text, gold labels, case membership, and
the effective catalog. It is outside ordinary selections. The following
command checks its schema and hashes without constructing documents or
invoking the extractor.

```powershell
python manage.py evaluate_resume_benchmark --suite reserved --validate-only --settings=careercoach.test_settings
```

For a genuinely blinded experiment, a separate evaluator should author
and retain labels outside this repository with access controlled by the
team's existing permissions. The evaluator can provide a separate bundle
using the reserved `cases.jsonl` and `manifest.json` schema and a unique
dataset version. `--reserved-data-dir` selects that bundle. The flag
selects data and does not enforce who can see it.

Tune with development cases, freeze the extractor and its configuration,
record the full Git SHA and catalog fingerprint, then run the historical
holdout for comparison. The separate evaluator can then run the final set
once from the clean candidate checkout, using their controlled report
destination.

```powershell
python manage.py evaluate_resume_benchmark --suite reserved --frozen-commit FULL_CANDIDATE_SHA --reserved-data-dir EVALUATOR_BUNDLE --output-dir EVALUATOR_REPORTS --settings=careercoach.test_settings
```

Report the candidate, dataset and environment identifiers and the observed
limitations. If final failures drive a subsequent tuning cycle, mark the
corpus exposed and commission another final set. No reserved scores were
computed in this phase.

## Review measurements

The report schema is version 2 and the diagnostic scorer is `review-v1`.
`semantic_sha256` continues to hash the original semantic payload.
`extended_semantic_sha256` also covers the diagnostics. Use
`--legacy-only` for the original report shape and select a distinct
`--output-dir` to compare reports side by side.

| Original input | Education exact / evidence-aware F1 | Work exact / evidence-aware F1 | Project exact / evidence-aware F1 |
| --- | ---: | ---: | ---: |
| Canonical text (100) | 94.4% / 94.4% | 93.8% / 93.8% | 93.6% / 93.6% |
| Lightweight PDF (24) | 71.4% / 42.9% | 50.0% / 33.3% | 40.0% / 40.0% |
| Lightweight DOCX (24) | 93.3% / 93.3% | 87.5% / 87.5% | 80.0% / 80.0% |

The canonical diagnostic matched 17 education, 38 work, and 22 project
records. It recorded zero partial and zero ambiguous assignments on this
corpus. Handcrafted tests cover both outcomes. The stricter evidence checks
leave more PDF records unpaired, which is an attribution finding rather
than a change to the original exact-match scores.

On canonical text the strict support diagnostic was correct on 171 of
179 paired mentions (95.5%). It counted 18 missing and one extra prediction
separately and flagged seven unsupported statements as positive claims.
Joint precision, recall, and F1 were 95.0%, 86.8%, and 90.7%. Per-state F1
was 95.8% for explicit, 88.9% for ambiguous, and 75.9% for unsupported.
The inferred class had no evaluable mentions on this selection.

Local verification passed all 379 Django tests, the system and migration
checks, deployment checks, and dependency consistency. The advisory audit
reported no known vulnerabilities in the pinned requirements. The reserved
manifest and annotations validated without evaluation. The four original
semantic hashes above were reproduced in legacy mode.
