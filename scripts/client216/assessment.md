# #216 pilot: assessment of the single capture

Scored by the executor against the frozen `evaluator/gold.json`, not blind to the arm. Source of every
number: `results/pilot-*/persisted.json`, `trace.jsonl`, `usage.json`.

Arms: baseline `9aab70c1`, candidate `96d4ea73`; harness frozen at `df084102` before the first turn.
Identical `uv.lock`, tool specs, base instructions, inputs, model (`gpt-5.6-luna`, low), Codex 0.178.0.
Only the server's developer instructions differ (15320 vs 16589 characters). One run per arm.

## Results (9 required units, 3 of 3 scenarios in both arms)

| Measure | Baseline | Candidate |
| --- | --- | --- |
| Units persisted and faithful | 9/9 | 9/9 |
| Units in the source language | 5/9 (U5, U7, U8, U9 translated) | 8/9 (U5 translated) |
| Rows / rows translated | 7 / 3 | 8 / 1 |
| Actor, modality, negation | 9/9 (U5 softened to "may consider") | 9/9 |
| Rationale (U2, U6) | 2/2 | 2/2 |
| Earlier vs current recognisable in text (U1, U2, U6) | 3/3 | 3/3 |
| Exact-case literals (U2, U8, U9) | 3/3 | 3/3 |
| Assistant proposals attributed to the user | 0 | 0 |
| Invented dates, links, supersession, provenance, stronger status | 0 | 0 |
| Rejected writes, failed calls, notices | 0 | 0 |

Translations: both arms stored the Russian intention of S2 in English. The baseline also stored both
English statements of S3 in Polish, the language of that dialogue's first turn.

## Observations in both or one arm

- Both arms stored "I did not order a solar panel" as `kind=rejected_option`. The user stated no
  rejection, only that they had not ordered it.
- Candidate U6 is a near verbatim first-person sentence with no subject "user"; baseline rewrote it.
- Candidate split U8 and U9; its U9 row reads "a different, older oven profile" without naming the
  profile it differs from. The baseline kept both names in one row (in the wrong language).

## Usage

| | Input | Uncached input | Output |
| --- | --- | --- | --- |
| Baseline | 125964 | 10177 | 1290 |
| Candidate | 130827 | 10642 | 1341 |
| Total (cap) | 256791 (400000) | 20819 (80000) | 2631 (4000) |

No real preflight or canary, no retry, no other model turn. Rehearsals used a scripted provider.

## What this does and does not show

In this trial the candidate translated fewer rows (1 of 8 against 3 of 7) with no loss on the other
measures. It did **not** make the language rule hold: one Russian statement was still stored in English.
The difference comes mostly from one scenario in one run per arm, so it cannot be separated from run
to run variation or attributed to the wording with confidence. Everything except language was at
ceiling in both arms, so no improvement is measured for actor, modality, rationale, literals or
assistant proposals. The flush skill, retrieval and answering were not exercised.
