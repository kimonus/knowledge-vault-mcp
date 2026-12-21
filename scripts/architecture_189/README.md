# Architecture lab #189

Neither pair projection passed the frozen shortlist screen. Max-member sharing (C) recovered
both required rows in 81/200 high-density growth queries. The stronger flat control (B)
recovered both rows in 0/200 and discovered the decision more often, 137/200 versus C's
136/200. Equalizing pair degree preserved a complete-pool gain for C and reduced decision
discovery to 126/200. The independent corpus had zero eligible pairs. Retain the flat baseline
for this decision. [Frozen method and hashes](https://github.com/kimonus/knowledge-vault-mcp/issues/189#issuecomment-7925170954)

The [method](METHOD.md) describes the scope, scores, controls, screen and reproduction steps.
The [results](results.json) preserve counts across all densities, slices, costs and held-out
query ranks. Each arm's metrics, work and slice arrays use the named column lists in
`metadata.arm_columns`. The uncompressed runner output uses named objects. The checked-in
[holdout](holdout189.json) is byte-for-byte identical to the frozen synthetic input.
A second full run reproduced every field other than timing and peak RSS. The original two
NPZ caches are required inputs, available separately from the prior synthetic lab.
[SHA-256 manifest](SHA256SUMS)

## Cached-vector growth

All 200 natural formulations had an exact cached vector in each of the 18 primary cells.
Another 40 exact-route cases per cell were outside the protocol. Each query used one existing
query vector, 50 returned raw rows and no deduplication or downstream fusion. Each cell excluded
80 superseded rows before scoring. At density 145, fixed and growing converge on the same
5,920 visible rows and the same metrics. The ten growth domains use a shared fixture template.

| Arm at density 145 | Decision in pool / 200 | Required rows in pool / 400 | Both rows in pool / 200 | Decision@5 / 200 | Both@5 / 200 |
|---|---:|---:|---:|---:|---:|
| A · Flat cosine | 81 | 81 | 0 | 38 | 0 |
| B · Flat with prior | 137 | 137 | 0 | 101 | 0 |
| C · Pair max with prior | 136 | 217 | 81 | 101 | 34 |
| H · Pair centroid with prior | 1 | 1 | 0 | 1 | 0 |

| High-density control | A decision / both | B decision / both | C decision / both | H decision / both |
|---|---:|---:|---:|---:|
| Clean | 81 / 0 | 137 / 0 | 136 / 81 | 1 / 0 |
| All kinds missing | 81 / 0 | 81 / 0 | 81 / 81 | 0 / 0 |
| 14 decisions hidden, 882 nondecisions mislabeled | 81 / 0 | 109 / 0 | 109 / 83 | 1 / 0 |
| Degree-preserving shuffle of the 40 exact pairs | 81 / 0 | 137 / 0 | 136 / 0 | 7 / 0 |
| Equalized with 2,920 artificial competitor pairs | 81 / 0 | 137 / 0 | 126 / 65 | 7 / 0 |

C passed the +10 percentage-point complete-pool gates in both size regimes, with +40.5
points clean and +32.5 points equalized. Shuffling eliminated the complete-pool gain while
retaining the degree of every row. Equalization placed the cutoff inside a score tie for 87/200
C queries at rank 50 and 108/200 at rank 5. C's stable cutoff can retain one pair member.
The equalized control gives artificial pair treatment to every visible competitor. It has no
semantic relation labels. B consistently separates the discovery contribution of the kind prior.
H diluted decision discovery on these inputs. At peak density its clean complete-pool count
was zero and its decision pool count was 1/200.

At maximum density, C's complete@50 ranged from 2/20 for scanner and tablet to 15/20 for
projector. C recovered both rows at rank 5 for 19/120 direct English, Polish and Russian
formulations, 15/40 indirect queries and 0/40 short queries. A post-hoc check found that the
81 queries with complete evidence under C were exactly the 81 where raw cosine A found the
decision. None of B's 56 additional decision hits became complete pools under C. The prior
contributes only to the decision row's score after sharing the cosine.

Stage C's best pool found the decision in 85/200 peak-density queries and both rows in 0/200.
Its SQL and retrieval arms differ from the offline comparisons here. These counts are historical
context. [Stage C acceptance](https://github.com/kimonus/knowledge-vault-mcp/issues/187#issuecomment-7914265410)

## Independent lexical probe

The frozen input has 49 rows, of which 40 are visible. All three exact codes collide across
visible rows. DR-6 and FH-15 each occur in four visible rows, and MT-24 in eight. Four of the
eight decision questions depend on no shared code. Exact eligible pair coverage is 0/40.
Consequently, C and H act as B on every query. Matching complete@5 passes the formal gate
without exercising either pair mechanism on this corpus.

| Arm | Decision@5 / 8 | Decision complete@5 / 8 | Decision complete@10 / 8 | Denial@5 / 2 | Denial@10 / 2 |
|---|---:|---:|---:|---:|---:|
| A | 8 | 4 | 6 | 2 | 2 |
| B | 8 | 4 | 5 | 2 | 2 |
| C | 8 | 4 | 5 | 2 | 2 |
| H | 8 | 4 | 5 | 2 | 2 |

All arms missed the planetarium and greenhouse supporting rows at rank 10. With the prior,
the Bellwether supporting row fell from rank 9 to outside the first 10. The labels designate
the decision and a supporting row. Some supporting rows describe observed trials and leave
causal attribution unresolved. Seven queries per arm had tied scores across
rank 10. At rank 5, A had three such ties and B/C/H had zero.

Both annotated explicit denials were retrieved at rank 1 by all four arms. The four unknown
queries asked for facts absent from the annotations and still had 9–16 visible rows with
positive lexical overlap. The two ambiguous queries had 15 and 19 such rows. The scoped
choir decision and the underspecified choir query illustrate different judgments from
similar words. Both choir decisions can rank at the top for the underspecified question.
These matches leave missing details and contextual ambiguity unresolved. Answer generation
and abstention were outside the protocol.

## Work and scope

| Arm at density 145, clean | Scoring groups | Row cosines/query | Centroid cosines/query | Pair max reductions/query | Rows ranked/query | CPU s / wall s for 200 queries, fixed |
|---|---:|---:|---:|---:|---:|---:|
| A | 5,920 | 5,920 | 0 | 0 | 5,920 | 0.637 / 0.639 |
| B | 5,920 | 5,920 | 0 | 0 | 5,920 | 0.720 / 0.722 |
| C | 5,880 | 5,920 | 0 | 40 | 5,920 | 0.712 / 0.712 |
| H | 5,880 | 0 | 5,880 | 0 | 5,920 | 0.822 / 0.822 |

In the equalized control, H scores 2,960 centroids and still ranks 5,920 rows. The clean
maximum-density numeric arrays occupy 18,186,240 bytes for original rows and 18,063,360
additional bytes for the H layout, including copied singletons. C uses original vectors and
its pair map. The full first process recorded 59.611 CPU seconds, 59.689 wall seconds and
126,746,624 bytes peak RSS with Python 3.12.16 and NumPy 2.3.5. Local work includes full
row sorting, and timings vary. String matching, pair projection and matrix construction
are included in the total process timing. The per-arm table covers only score/rank work.

No scope or raw-slot violations were detected. Seven stdlib regressions cover scope and
hidden-row invariance, exact identifier collisions, the prior, pair slot costs, stable ties,
perturbations and fixture shape. The two protocols use different scorers and corpus
structures. Repeated growth formulations share targets. With zero pair coverage on the
independent probe, transfer, production recall and the safety of storing inferred links
as facts remain unverified.
