# Inquiry battery v1

The first live run is complete; see [observed results](RESULTS.md) for the
unchanged baseline, held-out appraisal weaknesses and final-inquiry diagnostics.

Eight short, synthetic inquiry packets test whether one shared **Appraise**
instruction can improve across different evidence structures. This stays within
the inquiry harness. The model may edit only the Appraise instruction; the
questions, starting claim registry, sources, labels, scorer and downstream
instructions stay fixed. Argue may create scoped claims under its existing
contract; the continuation records that behavior.

| Split | Case | Distinction |
|---|---|---|
| Tune | workplace | Component benefits and harms versus net balance |
| Tune | capacity | Conditional capacity versus fulfilment of assumptions |
| Tune | service | Counts, rates and changing denominators |
| Tune | population | Population, period and outcome scope |
| Validate | recommendation | A recommendation versus a measured effect |
| Validate | measurement | Comparable measurements versus changed definitions |
| Measure | equivalence | Positive practical equivalence versus nonsignificance |
| Measure | system | Component support versus a whole-system conclusion |

Every source is fictional and marked as such. The labels are AI-authored and
remain `reviewed: false`; independent automated review is not human review.
There are no real-world findings to infer from these packets.

## What is measured

The inner loop scores extraction and the direction of each annotated fact toward
specific claims. `for` and `against` mean **partial relevance**, not that the fact
alone settles the claim. A component benefit can support a net-benefit claim,
while a component harm opposes it. Unknown premises, unrelated endpoints and
exact-zero assertions require different treatment.

Correct pairs score +1, silence 0, unsupported neutrality -0.5 and unsupported or
opposite directions -2. The reported objective first averages pairs within a
replay and then weights inquiry/provider cells equally. A blanket-neutral answer
must lose on the positive and negative controls. These are repeated model
responses to eight designed cases, not a representative sample of inquiries.

The existing internal holdout splits failing facts **within tune tasks**. Entire
validate packets test regressions during selection. Entire measure packets are
reserved until the generation is finished. If selection rejects the proposed
edit, the unchanged baseline still completes the final two cases for diagnosis.
Labels and tasks must not be rewritten to create failures after observing them.

For the two measure cases, `continue_inquiries.py` reuses the completed appraisal
graphs and runs the harness's unchanged **Argue → Evaluate → Conclude** moves.
The separate `conclusion_gold.json` files support subsequent review and never
enter model prompts. This is a bounded continuation with fixed framing and
evidence. It does not test retrieval, autonomous framing, source discovery or
the full critique/respond cycle.

## Review before the first model response

Packet authors and separate AI reviewers checked label semantics, graph scope,
source arithmetic and extraction anchors before freezing the inputs. The review
split service counts and rates into separate facts so a correct split extraction
would not be marked missing. It also removed unnecessary raw-count requirements
from the measurement case's equal-rate anchor.

The equivalence case accepts either weak directional support or neutrality where
near-zero estimates leave room for defensible partial-relevance judgments. Its
final-answer rubric remains stricter: practical equivalence needs the bounded
interval result, and neither a broad pilot interval nor a practical-equivalence
finding establishes exact equality. The independent trial and replication are
reported in one source packet, so the harness's source-origin accounting still
treats them as one origin.

## Run

From the repository root, install the project with its `llm` and `dev` extras
in an isolated environment, and supply `ANTHROPIC_API_KEY` through the environment
or a secure prompt. Never put credentials in this directory or in a command
saved to an experiment report. Proxy environments may also need `socksio`.

Preflight makes no model calls:

```bash
python experiments/improve/battery-v1/audit_inputs.py
python -m inquiry.improve check \
  --tasks experiments/improve/battery-v1/tasks --move appraise \
  --provider anthropic:claude-sonnet-5-5 --generations 1 --samples 3
```

Freeze all inputs before the first target-model response and keep the input
manifest with the run. See `protocol.json` for the preregistered split, settings,
decision rules and budget. The reference experiment uses the original live
Appraise skill rather than the accepted edit from the earlier single-packet
trial.

```bash
python experiments/improve/battery-v1/audit_inputs.py \
  --freeze runs/improve/battery-v1-001/input-manifest.json
python -m inquiry.improve run \
  --tasks experiments/improve/battery-v1/tasks --move appraise \
  --provider anthropic:claude-sonnet-5-5 \
  --improver anthropic:claude-sonnet-5-5 \
  --generations 1 --samples 3 --selection holdout --seed 0 \
  --allow-unreviewed --anthropic-budget 2.5428585 \
  --openai-budget 0 --opus-reserve 0 \
  --out runs/improve/battery-v1-001
```

Budget flags are **cumulative ledger limits**. These exact values allow $2.20
for the improvement phase after the prior $0.3428585 trial. The continuation may
use the remaining portion of a $3.00 total incremental cap, with the cumulative
limit of $3.3428585. For a fresh ledger, adjust both values to the intended
incremental caps. Reservations can stop a run before its actual spend reaches
the cap; that is recorded as incomplete rather than bypassed.

Complete the bounded held-out continuations using the same shared ledger:

```bash
python experiments/improve/battery-v1/continue_inquiries.py \
  --loop runs/improve/battery-v1-001 \
  --tasks experiments/improve/battery-v1/tasks \
  --provider anthropic:claude-sonnet-5-5 --samples 3 \
  --budget-file experiments/budget.json --anthropic-budget 3.3428585 \
  --complete-baseline-measure \
  --out runs/improve/battery-v1-001-continuations
```

`--complete-baseline-measure` authorizes the preregistered baseline-only
measurement fallback when no edit was accepted. It does not repair or rerun
failed final measurements of an accepted candidate. The continuation report
states whether an actual original-versus-selected comparison was possible.

The loop writes skill snapshots and a proposed diff under the run directory.
It never promotes that diff into `inquiry/skills/appraise.md` automatically.
Check the archive with:

```bash
python -m inquiry.improve verify --run runs/improve/battery-v1-001
python experiments/improve/battery-v1/audit_inputs.py \
  --verify runs/improve/battery-v1-001/input-manifest.json
```

Retain rejected proposals, per-case scores, raw graphs, prompts/replies, actual
usage, final conclusions and input hashes when reporting the result. A rise in
the Appraise objective alone is not evidence of improved final inquiry answers
or of recursive improvement of the improver itself.
