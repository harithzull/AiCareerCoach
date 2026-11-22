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
