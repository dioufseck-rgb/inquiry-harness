# Inquiry battery v1 — observed results

## Outcome

The eight-case experiment completed with the improvement loop enabled. **No
instruction improvement was demonstrated or installed.** The original Appraise
instruction scored perfectly on the four tune cases and two validation cases,
so the loop stopped at `waiting_for_evidence` without calling the improver.
There were no proposals, candidate comparisons, accepted edits or confirmation
replays.

The two untouched measurement cases exposed consistent weaknesses in structured
evidence directions. A separate, preregistered continuation then ran the actual
Argue → Evaluate → Conclude moves on those original appraisals. All six final
answers preserved the central warranted conclusions, although confidence and
counterfactual wording had defects. One appraisal penalty also exposed a
matching artifact in the evaluator.

This experiment therefore found concrete work within inquiry: the relation
between evidence directions, evidence sufficiency, final conclusions and the
score used to select instruction edits needs closer alignment.

## Frozen setup

- Input commit: `0cd730c8d442c831ccd241179b3d66a8fb35416b`.
- Input tree: `101e723388e6afeae98ce65aa4400c45690171c7`.
- Eight synthetic source packets; 34 distinct gold facts and 94 annotated
  fact/claim pairs. Gold remains AI-authored and `reviewed:false`.
- Four tune cases, two validation cases, two final measurement cases.
- Anthropic `claude-sonnet-5-5`, medium effort, three replays per case.
- One generation permitted, internal failing-fact holdout, seed 0, alpha 0.05,
  confirmation enabled. The absence of tuning errors prevented a proposal.
- Original live Appraise instruction as baseline. The accepted edit from the
  earlier single-packet trial was not used as the starting instruction.
- No source, gold, split, objective, skill or implementation change after the
  first target-model response. All 81 frozen file hashes verified afterwards.
- An additional $3.00 usage cap, with $2.20 available to the improvement phase.
  Actual additional usage was $0.8631704 by the recorded rate card.

The complete protocol and pre-run review decisions are in
[protocol.json](protocol.json) and [README.md](README.md).

## Appraise results

Every row has three replays. Within each row all three objective values were
identical. These are **original-instruction results only**, with no improved
condition.

| Case | Split | Mean objective | Correct pairs across three replays | Fact occurrences found |
|---|---|---:|---:|---:|
| Workplace components and net benefit | Tune | 1.000000 | 45/45 | 15/15 |
| Conditional capacity and demand | Tune | 1.000000 | 33/33 | 12/12 |
| Service counts and rates | Tune | 1.000000 | 39/39 | 15/15 |
| Population, period and outcome scope | Tune | 1.000000 | 36/36 | 12/12 |
| Recommendation and measured effects | Validate | 1.000000 | 33/33 | 12/12 |
| Measurement comparability | Validate | 1.000000 | 27/27 | 12/12 |
| Practical equivalence | Measure | 0.590909 | 27/33 | 12/12 |
| Component and whole-system reliability | Measure | 0.000000 | 18/36 | 12/12 |

The objective prices a correct pair at +1, a missing fact/direction at 0,
unsupported neutrality at -0.5 and an unsupported/opposite direction at -2. It
averages pairs within a replay, then weights inquiry/provider cells equally.
A zero objective therefore does not mean zero correct answers: each system
replay had six correct pairs, four undercalls and two overcalls.

Across all eight cases, the original obtained 258/282 correct repeated pair
checks and found all 102/102 repeated gold-fact occurrences. The macro objective
was 0.823864. These pooled numbers conceal the important difference between the
six development cases and the two measurement cases; the per-case table is the
appropriate primary result. Repeated pairs are not independent inquiry families.

All kept appraisal quotes verified against their source packets. There were no
runtime errors, required-fact misses, schema/quote repair calls or unknown costs.
Strict directional controls matched in 144/159 repeated checks. The scoring
policy deliberately treats omission of a stance on an extracted fact as neutral:
85 of the 111 strict-neutral checks omitted the stance. A correct neutral score
does not prove the model explicitly considered that relation.

### Equivalence: one matching artifact and one annotation concern

The primary result, E1 in every replay, explicitly states practical equivalence
and assigns `C1: for`. A separate caveat says exact equality is unestablished,
assigns `C1: neutral`, and reuses the primary result's confidence-interval quote.
The gold matcher searches each item's text **plus quote**, so both items match
G1. Aggregating their directions creates `[for, neutral]`, which the scorer
penalizes as an undercall.

That penalty is a matching/aggregation artifact. It is not a failure to recognize
the positive equivalence finding. The caveat also assigns `against` to the
exact-zero claim while its prose says only that exact equality is unestablished.
That is a separate annotation concern under the frozen policy: lack of sufficient
support is being encoded as opposition. The same quote collision attributes
this edge to G1, even though the main result item itself is neutral or unstated
toward exact zero.

Each replay retained nine correct pairs, one undercall and one overcall out of
11. The raw scores and labels have been preserved; no post-run rescoring was
used to change the result.

### System: partial relevance and sufficiency were conflated

The model preserved the successful label-reader, daytime integration and
overnight radio measurements. It nevertheless marked four relations neutral
where the gold calls for partial support: component/daytime evidence toward
the broader system claim, and radio evidence toward overnight success. Its
explanations emphasized that these observations do not establish the complete
claim. That is a sufficiency judgment, while the specified `bears_on` relation
means partial relevance.

It also marked missing integrated overnight testing `against` both overnight
success and whole-system success. The prose correctly called those claims
unestablished. The failure claim remained neutral in all three appraisals; the
model did not say that the relay was demonstrated to fail.

These six repeated edge disagreements are not extraction or regex failures.
They are a consistent mismatch between careful prose and the intended meanings
of the structured directions. Unscored extra edges should not be assumed correct
merely because the annotated-pair score ignores them.

## Bounded final-inquiry results

Because no edit was accepted, the preregistered fallback completed original-only
measurement appraisals and continued each of the six graphs. No measurement
result entered a proposal or another selection attempt. The continuation reused
unchanged downstream skill snapshots and never read the final-answer rubrics
into a model prompt.

| Final inquiry | Observed central conclusion in all three replays |
|---|---|
| Equivalence | Standard-tile curing times satisfy the prespecified practical-equivalence margin. Exact equality remains undecided. The hollow-tile pilot establishes neither equivalence nor a material difference. The separate scrap benefit is retained. |
| System | Integrated daytime performance and label-reader performance are accepted. Overnight end-to-end performance remains undecided. Neither success in both periods nor failure in at least one period is accepted. |

All 24 explicitly specified claim-status checks in the frozen rubrics matched.
Both pilot claims also remained undecided in all three equivalence runs. There
were no new scoped claims in this particular continuation, and graph references
remained valid.

An independent AI reviewer assessed the full narrative against the frozen
rubrics: **24 assertion passes, 3 partial passes and 0 failures across 27
assertion/replay checks**. All three partials concerned the system case's
component-support assertion: positive component observations remained visible,
but the answers underplayed their weak directional relevance to the broader
claim. This is an AI review, not a human quality certification.

The outputs were not flawless:

- **Six judgments violated the current confidence rule.** Four were in
  equivalence answers and two in system answers. They used high confidence even
  though the evaluator recorded one origin and `corroborated:false`. Under the
  unchanged Conclude instruction, these judgments should be moderate. The
  equivalence packet reports independently randomized experiments, but both
  reside in S1 and the harness currently accounts for one source origin.
- **Some counterfactuals overstated what new evidence would establish.** Two
  equivalence answers said a later interval crossing the margin would
  automatically undo or overturn the finding; an inconclusive new study does
  not necessarily have that effect. One system answer included exactly 99.0%
  among hypothetical failures even though the requirement is at least 99.0%.
- **One counterfactual cited the wrong argument.** System replay 2 identified an
  open measurement question on A2 as weakening accepted daytime claim C5. A2
  actually supported the rejected contrary C6 and was inapplicable; accepted C5
  rested on A1.

The absence-assertion heuristic emitted ten flags. Review found these to be
source/report-scoped statements in context, not demonstrated fabrications of
global absence. They should be retained as flags, not counted automatically as
ten reasoning errors.

## Cost, integrity and implementation

| Phase | Calls | Estimated additional cost |
|---|---:|---:|
| Tune and validation baseline appraisals | 18 | $0.3925796 |
| Final measurement appraisals | 6 | $0.1286988 |
| Argue and Conclude continuations | 12 | $0.3418920 |
| **Total** | **36** | **$0.8631704** |

Evaluate is deterministic and made no model request. Costs use recorded API
usage, cache accounting and the repository's rate card; they are not invoice
reconciliation. There were no pending reservations or unknown-cost calls.

The repository test suite passed **273 tests**, including five new targeted
continuation tests covering input identity, reuse without reappraisal, gold
separation, frozen-candidate tampering and zero-budget request prevention. The
four-event improvement archive verified. All 81 input hashes still match, and
`best.diff` is empty. The live Appraise skill was not changed.

In the loop summary, `validated:true` and `confirmed:true` describe configured
capabilities, not completed candidate comparisons. No such comparison or
confirmation happened. Likewise the `min_p` field is a hypothetical feasibility
calculation, not an observed significance result.

## Implications for the next inquiry experiment

The next round should remain within inquiry. Before using a higher Appraise
score as evidence of better inquiry, separate primary result items from caveats
that reuse their quotations, and reconcile partial-relevance edges with the
claims' final acceptance conditions. Confidence should follow the chosen origin
model, and proposed answer-changing observations need checks for direction,
thresholds and cited argument roles.

A fresh development battery should contain harder compound-claim and evidence-gap
cases. A new final holdout is needed for the next selection cycle; these observed
measurement packets can remain a documented regression set. Improvement should
be judged on preserved positive findings, warranted unresolved conclusions,
confidence and counterfactual accuracy as well as local annotation scores.

This run measured one model on small synthetic packets with AI-authored labels.
It did not test retrieval, autonomous framing, multi-source reconciliation or a
full critique/respond cycle. It also did not compare improved improvers or
demonstrate recursive improvement. It provided a reproducible diagnosis of
where the present inquiry evaluation is informative and where it is misleading.

## Evidence record

The complete experiment bundle contains:

- `battery-v1-001/`: input manifest, environment, budget snapshots, archive,
  summary, per-case scores and all baseline prompt/reply/graph records.
- `battery-v1-001-continuations/`: final measurement appraisals, six bounded
  continuations, narrative rubric review and detailed confidence/citation notes.
- `input-manifest.json`: hashes tying the frozen sources, labels and code to
  the published input commit; those committed files remain available in GitHub.
- `battery-results.json` with per-case totals and residual pairs, and a bundle
  index linking to this report and the exact committed inputs.

The source packets, protocol, audit script and continuation implementation are
committed on the existing `codex/improve-loop` branch in PR #2. The ignored run
records are preserved in the complete experiment bundle.
