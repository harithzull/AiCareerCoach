# Resume intelligence benchmark v1

## Baseline design

This benchmark measures the Phase 3B implementation on a versioned, fictional
dataset. It tests the existing `DeterministicExtractor.extract(text)` interface
and the existing bounded `resume.services.extraction.extract_text(bytes, type)`
worker. It never calls upload views or persists resume models. The initial base
is `1b3f9da`, which includes the Phase 3B merge.

The earlier Phase 3B evaluation manually annotated 30 inline synthetic text
fixtures and loaded the checked-in Phase 2A catalog and two reviewed aliases.
It recovered 79 skill mentions and 57 canonical mappings, and missed a tutor
record under a profile heading. This benchmark uses a larger and more varied
set with record fields, support labels, and evidence spans. Its scores measure
different cases and cannot be compared directly with the earlier run.

The evaluation command starts a fresh process with the repository's offline
test settings. That process asserts that SQLite is in memory before migrating
and importing the checked-in catalog, adds a declared fictional collision
fixture for ambiguity tests, and blocks network connections. Independent
annotations and canonical text live in separate development and holdout files.
The manifest pins their hashes and the source catalog. Documents are generated
locally from canonical text using the existing PDF dependency and the standard
library.

Scores separate textual mentions, supported skill claims, catalog identity,
structured records and fields, evidence attribution, and document parsing.
Record matching is one-to-one. PDF and DOCX extraction is scored against the
same semantic ground truth as canonical text, with alignment against the
actual extracted text for evidence.

## Dataset and annotation guide

The dataset contains 100 separately authored fictional resumes with stable IDs
`RBV1-001` through `RBV1-100`. The 70 development cases are available for tuning.
The 30 historical holdout cases were already inspected and serve descriptive
comparisons. See the [separate reserved evaluation policy](resume-benchmark-review.md).

| Profession | Total | Development | Holdout |
| --- | ---: | ---: | ---: |
| IT and software | 25 | 18 | 7 |
| Engineering | 15 | 10 | 5 |
| Business and finance | 15 | 10 | 5 |
| Healthcare and education | 15 | 10 | 5 |
| Marketing and creative | 10 | 7 | 3 |
| Administration and operations | 10 | 7 | 3 |
| Mixed, unusual, and adversarial examples | 10 | 8 | 2 |

The JSON Lines files in `resume/benchmark/data/` contain case metadata, text,
and ground truth. Metadata records profession, experience level, language,
layout, document coverage, difficulty, and evidence scenarios. Employers and
institutions are fictional, and sample links and emails use `.invalid`.
The authored labels and excerpts were specified independently of predictions.

- Annotate named skills and their statement context. Explicit and inferred
  assertions count as supported claims. Learning and exposure can remain
  ambiguous. Job requirements, aspirations, negation, and third-party tools
  are unsupported claims. Skill mentions carry no proficiency rating.
- Map to a catalog concept or reviewed alias only when the identity is clear.
  The catalog identifier is the ESCO URI when available, or `catalog:`
  followed by the SHA-256 of the exact NFC catalog label. Skills with no
  catalog match remain unmatched. Ambiguous names carry no selected identity.
- Annotate education, work, and projects as separate records, with literal
  evidence for each field. A bare education year is a stated date. Use
  explicit graduation or expected-completion wording for the corresponding
  date. Treat the same title at a different employer as a separate record.
- Record half-open character offsets for each excerpt and its source line.
  A controlled field such as current employment can point to a literal cue
  such as `Present`. Retain repeated occurrences as evidence. Preserve
  intentionally empty categories and unfamiliar but genuine section headings.

The validator checks the separate frozen source and annotation hashes, IDs,
section and entity categories, offsets, metadata, catalog identities and
contradictions. The manifest pins the three shipped catalog CSVs and the two
existing reviewed aliases, JS and Postgres. It declares two fictional
case-fold collisions for testing ambiguous matches.

## Reproduce the evaluation

Run the following commands from the repository root with the environment active.

```powershell
python manage.py evaluate_resume_benchmark --validate-only --settings=careercoach.test_settings
python manage.py evaluate_resume_benchmark --partition development --settings=careercoach.test_settings
python manage.py evaluate_resume_benchmark --partition holdout --settings=careercoach.test_settings
python manage.py evaluate_resume_benchmark --all --format pdf docx --settings=careercoach.test_settings
python manage.py evaluate_resume_benchmark --all --format text pdf docx --settings=careercoach.test_settings
```

The default selection is development text. Repeat `--case-id` for specific
cases. With no partition flag, explicit IDs can come from either partition.
Use `--output-dir` to override the ignored default
`reports/resume-benchmark-v1/<partition>-<formats>/`.
`--verbose-diagnostics` prints a short failure list. Outputs are
`report.json`, `cases.csv`, and `report.md`. The semantic result hash
excludes timing and execution environment.

The same 24 cases have PDF and DOCX variants. The generators use pypdf and
the standard library. Column layouts use separate PDF positions and paired
DOCX cells. Table layouts use row cells. The seven independent controls cover
empty bytes, corrupted PDF and DOCX, unsupported type, blank PDF and DOCX,
and an encrypted PDF. Blank files with valid structure should return no
extractable text. The real bounded extraction service runs without upload
requests, user accounts, or private storage.

## Interpret the metrics

- Mention detection matches normalized named mentions, including ambiguous
  and unsupported contexts. The supported-skill metric separately measures
  possession claims. Repeated evidence on one row counts once per normalized
  mention. Duplicate predicted rows count as extras.
- Mapping requires the correct catalog identity for the matched mention.
  A wrong mapped identity contributes a false positive and a false negative
  when the expected row has an identity. The report also counts valid unmatched
  outcomes, ambiguous mappings, and unsupported claims.
- Structured extraction pairs records one-to-one by normalized exact primary
  label. Duplicate labels are paired by source-anchor and field agreement.
  Field accuracy is reported across all expected fields and separately on
  paired records. A field from another expected record is flagged as a possible
  grouping error. Whitespace and label case are normalized. Dates and URL
  path case retain their distinctions.
- Evidence validity checks the snippet against the exact extractor input.
  Attribution additionally requires a matching field or support state and an
  excerpt from its authored statement. For parsed inputs the scorer finds
  the statement in the extracted text, allowing for whitespace and line wraps.
  This measures attribution to known anchors and does not establish general
  semantic entailment.
- Document metrics separate acceptance, text completion, token retention,
  and token order. Reports retain both source and extracted text and show
  missing or extra tokens. Duration includes parser worker startup. Semantic
  results are presented separately for text, PDF, and DOCX.
- Micro metrics pool the counts. Macro metrics average defined case metrics
  and include the contributing sample counts. A zero denominator yields
  null. Strata are descriptive, particularly when samples are small.

## Versions, privacy, and future comparisons

Author new cases and evidence independently, validate their metadata and
offsets, and review changes to the frozen hashes. Publish changes to
benchmark inputs as a new version and preserve the older version for
comparison. Tune on development cases. Use the historical holdout for
descriptive comparison after finalizing a change.

For future rule or model comparisons, reuse identical text or document bytes,
ground truth, catalog, and metrics. Record the model version, prompt,
parameters, and failure policy when applicable. Compare runs with a different
text parser or catalog as separate experiments.

The benchmark process forces offline test settings and verifies SQLite
`:memory:` before any migration or import. It blocks socket connections and
DNS, and the parser worker keeps its existing restrictions. The runner has
no provider calls or credential access and uses fictional data only.
Synthetic results provide a reproducible baseline for this corpus.

## Measured baseline

The corpus contains 77 English-only, 9 Bahasa Melayu, and 14 mixed-language
cases. It covers eight experience levels and ten layouts, including 13
two-column and 14 table cases. There are 24 paired document cases, split
16 development and 8 holdout. The baseline below uses the Phase 3B
`deterministic-1` extractor, Python 3.13.2, Django 6.0.10, and pypdf 7.0.0
on Windows. The loaded catalog contains 4,360 skills, including the two
fictional collision labels, and two reviewed aliases.

### Canonical text

| Metric | TP | FP | FN | Precision | Recall | F1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Skill mention | 179 | 1 | 18 | 99.4% | 90.9% | 95.0% |
| Supported skill claim | 126 | 8 | 3 | 94.0% | 97.7% | 95.8% |
| Catalog mapping | 106 | 7 | 1 | 93.8% | 99.1% | 96.4% |
| Education record | 17 | 1 | 1 | 94.4% | 94.4% | 94.4% |
| Work record | 38 | 0 | 5 | 100.0% | 88.4% | 93.8% |
| Project record | 22 | 0 | 3 | 100.0% | 88.0% | 93.6% |

Supported-skill F1 was 97.8% on development and 90.9% on holdout.
Catalog mapping F1 was 96.8% and 95.2%, respectively. Support state was
correct for 171 of 197 annotated mentions. Expected structured fields
recovered were 66/69 for education, 158/177 for work, and 72/78 for projects.
All 295 returned evidence spans had valid offsets. The attribution check
credited 267 of the returned spans and recovered 453 of 527 gold anchors.
These are descriptive fixture results.

### Paired PDF and DOCX inputs

The worker accepted and extracted text from all 24 PDFs and 24 DOCX files.
All seven negative controls returned their expected status or error code
at the extraction service boundary. Each format retained all 416 expected
tokens, while nine cases per format showed a reading-order difference.
The PDF and DOCX semantic results differ despite equal token retention.

| Input | Supported skill F1 | Education F1 | Work F1 | Project F1 |
| --- | ---: | ---: | ---: | ---: |
| PDF | 82.5% | 71.4% | 50.0% | 40.0% |
| DOCX | 94.1% | 93.3% | 87.5% | 80.0% |

The source text and expected answers are shared across the formats.
Column interleaving and line wrapping can disrupt section and record
boundaries even when the words are still present. These variants represent
the local generators and do not cover arbitrary document editors.

### Development priorities

1. Check attribution before promoting catalogue matches to applicant skill
   claims. `RBV1-012` and `RBV1-025` credit third-party tools to the applicant.
   These are higher-risk errors than unresolved mappings.
2. Measure line and section boundaries on paired PDF and DOCX variants.
   `RBV1-002` interleaves the education and technical-skills blocks in its PDF.
3. Improve handling of unfamiliar section headings and whitespace-only field
   separators. `RBV1-005` loses its project under a novel heading, and
   `RBV1-027` merges a qualification with an institution name.
4. Preserve the supporting heading or line when a structured field derives
   from it. `RBV1-001` supplies academic project type from the heading, but
   the returned evidence omits that heading.

The pre-release verification caught an authored offset for the standalone
`SQL` in development case `RBV1-007` pointing inside `NoSQL`. The offset and
development annotation hash were corrected, and the validator now catches
this defect. The canonical text, expected labels, and holdout files were
preserved. The encrypted synthetic control was also made byte-reproducible.

### Validation

All 363 Django tests passed, including the benchmark tests and the existing
resume and recommendation tests. Django system and migration checks, the
local deployment check, dependency consistency, syntax, annotation integrity,
and report-format checks passed. The development, holdout, document-only,
and combined runs produced their JSON, CSV, and Markdown reports. Hosted
CI and network advisory checks are outside this offline validation.
