# The improvement loop

This note describes `inquiry/improve`, a loop that proposes edits to the
instruction text of one move and keeps an edit only when it scores higher
against gold labels than replay spread can explain. It states what the loop
does, what it measures, what it may not touch, and what it does not yet do.

## 1. Scope

The loop improves one file at a time: `inquiry/skills/<move>.md`, above its
`## Output` section. It works at move level, on frozen inputs, with no
retrieval. It reuses `replay_move.run_samples`, the shared experiment budget
and the rate card.

It is the hand-run cycle of the E-series experiments (hypothesis, edit,
replay, gate, commit) with the steps made explicit and the gate replaced by a
fitness function. A model proposes the edit. Code decides whether it is kept.

It is self-refinement, not yet recursive self-improvement. The improver's own
prompt is fixed. Section 11 says what would have to be true before that
changes.

## 2. The cycle

1. **Baseline.** Replay the move under the current text on every task, three
   times on each provider.
2. **Split.** Take the gold facts that fail in at least half the replays of
   some cell. Divide them at random, by fact, into a half the improver is
   shown and a half the edit is judged on. The split is seeded, recorded, and
   fixed for the run.
3. **Diagnose.** List the failing pairs the improver may see, ordered by mean
   loss. A pair wrong in every replay comes first.
4. **Propose.** An improver model reads the skill text, the policy the
   labels were written to, those failures, and the pairs the move already
   gets right about the same facts. It returns a diagnosis, the general
   principle its edit adds, exact replacements, and a prediction of which
   pairs the edit will fix.
5. **Guard.** Refuse the edit before any replay is paid for if it leaves the
   edit surface or names the tuning material (section 5).
6. **Evaluate.** Replay the move under the candidate text on the tune tasks.
7. **Select.** Keep the candidate only if all of these hold:
   - every constraint is met (section 4);
   - its gain on the failing pairs the improver did not see exceeds the
     spread across replays (section 4);
   - no pair that was right is now wrong, and the other pairs are not harmed
     on average;
   - it does not regress on the validate tasks, which the improver never sees;
   - fresh replays of both parent and candidate show the gain again.
8. **Archive.** Record every candidate, kept or not, with its diff,
   prediction, scores and the reason for the decision, in a hash-chained file.
9. **Measure.** If anything was kept, replay the original and the final text
   on the measure tasks, which took no part in proposing or selecting.

An accepted candidate becomes the parent of the next generation. Its standing
is taken from the replication replays, which played no part in selecting it.

The loop has no schedule. It waits when fewer than two gold facts fail, or
when no recurring failure is left on one side of the split. A new cycle then
needs new labelled failures. Evidence sets the cadence (section 8).

## 3. The fitness function

Each task has gold labels fixed before any output was seen. A label is a
pair: for Appraise, a gold fact and the stance it should give toward one
claim. Each pair has one of four outcomes.

| Outcome | Meaning | Price |
|---|---|---:|
| correct | the labelled answer was given | +1 |
| silent | the fact was not extracted, or no stance was given where the gold gives a direction | 0 |
| undercall | neutral where the gold gives a direction | −0.5 |
| overcall | a direction the gold does not give, or the opposite one | −2 |

The objective of a sample is the mean price of its pairs. Three properties
follow.

- A move that says nothing scores zero.
- A move that asserts everything scores below zero unless it is mostly right.
- Committing beats silence only above a two-in-three chance of being right.
  The price ratio is the fitness function's proof standard, and it is one
  parameter (`--overcall`).

An extracted fact that is given no stance toward a claim counts as neutral
toward it. The skill asks for a stance on each claim an item bears on, so
leaving a claim out asserts no bearing, which is what a neutral label says.
Section 7 shows what happens without this rule. A task can set
`unstated_neutral` to false to require the written word.

A second scorer, `verdicts`, prices evaluated claim statuses (in, out,
undecided, and `not_in` for a trap) the same way. It is built and tested. No
task uses it yet, because no gold verdicts exist.

## 4. Selection and constraints

**Selection.** Scores are grouped into cells, one per task and provider. The
loop runs a one-sided permutation test, with labels permuted inside each
cell, on the mean gain across cells. Small comparisons enumerate all label
allocations exactly; larger comparisons use seeded Monte Carlo draws without
materialising the exhaustive permutation tables. With three replays a side and one
cell, p = 0.05 is reached only when every candidate replay beats every parent
replay. Two providers give two cells and a smallest possible p of 1/400. The
loop refuses to start when the chosen replays cannot reach the chosen alpha.

**Holdout selection.** By default the gain is measured on the failing pairs
of the held half, not on all pairs. An edit that only repairs the pairs its
author was shown gains nothing there and is rejected; the archive then
records the gain on the shown pairs beside it, which is the signature of a
patch. Every pair outside the failing set is checked for harm. The unit of
the split is the gold fact, so two pairs of one fact never sit on opposite
sides. `--selection whole` restores selection on the mean of all pairs.

**Constraints.** A candidate fails, whatever it scores, if in any cell:

- a replay errors or does not complete;
- a gold item marked `required` is not found;
- quote verification falls below 100%;
- a pair that was right in every replay of the parent is wrong in at least
  half of the candidate's;
- gold facts found, or the objective, fall by more than the tolerance and
  more consistently than replay spread explains (p ≤ 0.2);
- cost per replay rises more than 1.5 times.

The bar for harm is lower than the bar for a gain, on purpose.

**Replication.** A parent that drew low replays makes any candidate look good
once. So a selected candidate and its parent are both replayed again, and the
gain must reappear. Under no true effect this roughly halves the chance of
keeping an edit.

## 5. What the loop may not touch

The edit surface is one skill file, above `## Output`. Everything else is
frozen. The loop records hashes at the start and checks them at the end:

- gold labels and task specs;
- `argument/evaluate.py`, `argument/schemes.py`, `moves.py`;
- the fitness and guard code, and the improver's prompt;
- every other skill file.

The loop writes only under its run directory. It never writes to
`inquiry/skills/`. Promoting `best/<move>.md` is a human step, after reading
`best/best.diff`.

**Guards.** An edit is refused when it:

- does not apply exactly once, changes the first line, or changes the output
  contract;
- changes more than 30 lines, or grows the file past 1.3 times its original
  length;
- adds a banned term from the task spec, or a number or acronym taken from
  the tuning material (gold, claims, question, source titles).

Guard vocabulary comes only from tune tasks. Validate and measure labels do
not contribute forbidden terms or warnings. Detailed rejection reasons remain
in the archive; feedback to the improver withholds validation labels and the
identities and stances of held tune pairs.

The last guard enforces domain independence. A skill must hold on an
unrelated source in another field, so an edit that restates the answers is a
leak. Topic words that are new to the skill library are reported as warnings
for the reviewer.

**Splits.** A task is `tune`, `validate` or `measure`.

| Split | Shown to the improver | Used to select | Used to report |
|---|---|---|---|
| tune, shown facts | yes | no | no |
| tune, held facts | no | yes: the gain must appear here | no |
| validate | no | yes: no regression allowed | no |
| measure | no | no | yes: replayed once, at the end |

Held-out bench questions are not tasks. A task spec with any other split is
rejected.

## 6. The first task, and what the recorded runs already say

`experiments/improve/tasks/appraise-e5-uspstf.json` is the E5 input: source
S16 of the aspirin run, reappraised against H1's 17 claims, scored on the
gold frozen before E5's outputs. A test checks that the task removes the same
evidence and maps the same claims as E5 recorded. The projection's
fingerprint differs from the `input_sha256` in E5's manifests only because
the state model has gained fields since: under the code at `d71fe6c`, where
E5 ran, the same task reproduces that hash exactly.

Scoring E5's twelve recorded samples with this fitness function costs
nothing and gives the starting position.

| Version | Provider | Objective, mean (range) | Overcalls per replay |
|---|---|---:|---:|
| guarded (current) | gpt-6.1-sol | +0.50 (+0.42 to +0.54) | 4 to 5 |
| guarded (current) | claude-sonnet-5-5 | −0.17 (−0.19 to −0.15) | 10 |
| original | gpt-6.1-sol | +0.15 (+0.08 to +0.19) | 6 to 7 |
| original | claude-sonnet-5-5 | −0.12 (−0.27 to −0.04) | 9 to 10 |

Three observations.

- **The errors sit in one place.** There are no undercalls. Every recurring
  failure is an overcall on a pair the gold labels neutral: a
  recommendation, a result that did not reach significance, or a modelled
  balance given a direction toward a claim the gold says it does not decide.
  Sonnet does this on 10 of the 12 neutral pairs in all three replays, Sol
  on 4.
- **Sonnet's appraisal scores below silence** at these prices.
- **The selection rule is strict.** Applied to E5's own fix (original to
  guarded), it keeps the edit on Sol alone (gain +0.35, p = 0.05), finds no
  gain on Sonnet (−0.05), and narrowly does not keep it on both together
  (gain +0.15, p = 0.058).
- **The picture depends on a few labels.** Three of Sol's four recurring
  overcalls are on G10, whose single label joins two age bands that the
  models extract separately. A fourth is G5 toward "reduces cardiovascular
  death", where both models say *against* in all six replays. With that
  label changed and G10's three neutral pairs set aside, Sol scores +0.96
  with 0 to 1 overcalls per replay, and Sonnet +0.20 with 6. On those labels
  Sol has almost nothing to gain on this task. Sonnet has six pairs where it
  reads a verdict or a null result as support.

These figures use E5's recorded matches, including its manual adjudications.
Live runs match by pattern, with G10 allowed to span two consecutive items as
those adjudications credit.

## 7. Live runs

### Smoke test

On 29 November 2026 the loop ran against claude-sonnet-5-5 on
`experiments/improve/smoke`, a fictional transport evaluation with labels
written alongside it. Thirteen calls cost $0.30. Every reply met its
contract at the first attempt, the improver's included.

Under the scoring then in force, the baseline scored 0.78 in each of three
replays, with no overcalls and two silences. The improver proposed one
sentence telling the move to write `neutral` instead of leaving a claim out.
The candidate scored 1.00 three times, the gain replicated, and the edit was
accepted.

The edit improved nothing. The move had already declined to give the board's
verdict a direction toward the two rival claims. The edit made it write the
word, and the fitness function was paying for the word. The scoring rule was
corrected (section 3). The same samples now score 1.00 before and after, so
the loop would have stopped with nothing to fix. The accepted text was not
promoted.

A second run, under holdout selection, replayed the baseline three times for
$0.07. One replay missed the board's decision and the other two were clean.
No gold fact failed in half the replays, so the loop waited without calling
the improver.

Two things follow.

- The loop finds the cheapest way to raise the objective. Each accepted edit
  has to be read against what it changes in the graph, not only its score.
  `scores.json` records the pair-level outcomes for that purpose.
- On this source Sonnet did not give the verdict a direction, unlike in E5.
  One synthetic source does not settle whether the E5 pattern is specific to
  that input. The verdict here concerns a different question from the
  claims; in E5 it concerns the same one.

### The E5 pattern in another sector

`experiments/improve/replication` is a synthetic road-safety source built to
mirror the E5 source: a graded recommendation against, a no-net-benefit
assessment, a pooled benefit, a pooled null, a pooled harm and a null on
sparse data, set against rival claims on the same question. Labels follow
the draft policy and are unreviewed. Three runs against claude-sonnet-5-5
cost $1.15 in all.

**The pattern reproduced.** Under the current skill, Sonnet marked the
recommendation and the no-net-benefit assessment *for* "no net effect", and
the null on one outcome *for* the compound claim of no effect, in every
replay. The baseline objective was 0.21 to 0.29. This is the E5 behaviour on
a second source. One synthetic source is weak evidence, and it points the
same way.

The split showed the improver the two verdict facts and held back the pooled
null.

| Run | What the improver saw | Result |
|---|---|---|
| 1 | failing pairs only | First edit rejected for harm. Second accepted: it fixed the overcalls and the held pair, but it also turned "the recommendation bears against a net reduction" into *neutral* in every replay. The harm check, a mean over eleven pairs, did not see one pair flip. |
| 2 | the same, with a per-pair check added | Three edits, each rejected for that same flipped pair. Each said that a verdict is neutral toward any claim about an effect. |
| 3 | also the policy, and the pairs already right | First edit accepted. All 14 pairs right in all three replays, the held pair included. Replicated: 1.00, 0.79, 1.00 against 0.14, 0.36, 0.36. |

The accepted edit adds three sentences to step 6. It is saved as
`experiments/improve/replication/proposed-appraise-edit.diff` and has not
been promoted.

> Mark `for` or `against` only when the item discriminates that claim from
> its rivals. A body's verdict, recommendation or 'no net benefit' conclusion
> opposes a claimed benefit, but it is `neutral` toward a claim of exactly
> zero effect and toward a claim of the opposite (harmful) effect, because it
> does not choose between them. Do not read 'not beneficial' as support for
> 'no effect' or as opposition to 'harm'.

Three things follow.

- **Harm has to be checked pair by pair.** A mean hides a single answer that
  flips every time. The per-pair check is now a constraint.
- **The improver needs the standard, not only the errors.** Shown failures
  alone, it generalised to the simpler rule three times. Shown the policy and
  the right answers, it wrote the rule the labels follow.
- **The reading of *for* is not inferable.** The simpler rule, that a verdict
  is neutral toward every claim about an effect, is coherent, and it is what
  the model reaches for. Whichever reading is chosen has to be stated in the
  gold's policy line and in the skill.

The edit is a hypothesis about E5. It predicts that Sonnet's overcalls on G1
and G2 go, and perhaps those on G5 and G8, without disturbing Sol. That test
needs the E5 source text and both providers.

## 8. Cadence

`experiments/improve/cadence` holds a stylised simulation of how often a
loop of this kind should test edits, relative to how fast labelled evidence
arrives. Three of its results shaped the design.

- A faster cadence buys little real quality and a growing gap between the
  labelled score and the truth. With selection on all cases, sixteen times
  the tests add 7 to 12 points of true quality while the labelled score
  rises faster.
- Selecting on failing cases the proposer did not see keeps almost only real
  fixes, and the loop then idles until a failure class has a second example.
  Allowed 384 tests, it ran about a hundred or fewer.
- Even a loop that keeps only real fixes flatters its own labelled score,
  because it fixes what its sample happens to show. Progress has to be read
  on cases the loop never used.

Hence holdout selection, the measure split, and no schedule. The model is not
calibrated to this harness; the note in that folder lists its assumptions.

## 9. Before the first run on real tasks

1. **Review the twelve neutral labels in `experiments/E5/gold.json`.** All of
   the headroom sits on them, and they are judgement calls. The gold is a
   Codex annotation. It has not had human review. A proposed reading:

   | Gold fact | Toward | Proposed |
   |---|---|---|
   | G1 recommendation against, Grade D | increases net harm; no net effect | keep neutral: the grade covers both |
   | G2 no net benefit | increases net harm | keep neutral |
   | G2 no net benefit | no net effect | keep neutral; the closest call |
   | G5 no significant mortality effect | reduces cardiovascular death | change to against |
   | G5 no significant mortality effect | no effect on three outcomes | keep neutral |
   | G8 fatal bleeding, sparse data | increases fatal bleeding; does not increase bleeding | keep neutral |
   | G9 absolute harm rises with age | does not increase bleeding | accept neutral or against |
   | G10 lifetime model, two age bands | all three net-harm claims | split into one gold item per band |

   G1 and G2 turn on what *for* means. If it means "raises the claim's
   probability", a verdict against starting bears for both rivals of
   "reduces harm". If it means "supports this claim over its rivals", it is
   neutral toward each. Argue builds arguments from *for* hints, which
   points to the second reading. The choice is a policy and belongs in the
   gold file's `policy` line.

   `experiments/improve/drafts/appraise-e5-gold-v2-draft.json` writes this
   proposal down. It takes the second reading, changes G5 toward "reduces
   cardiovascular death" to *against*, accepts *neutral* or *against* for G9,
   and replaces G10 with one item per age band. Each change carries its
   reason. The frozen gold is untouched, and a test checks its hash. The
   draft says `"reviewed": false`, and `run` refuses such a file unless
   `--allow-unreviewed` is passed. To adopt it, correct the labels, fill in
   `reviewed_by`, and set `reviewed` to true.

   On the draft, with G10 set aside because the recorded stances pool its two
   bands, the recorded samples score +1.00 for Sol on all 21 pairs in every
   replay, and +0.13 for Sonnet with six overcalls per replay. What is left to
   improve on this task is one model's habit, and the constraint is that an
   edit must not disturb the other.
2. **Add a validate task and a measure task.** With one labelled document,
   an edit is proposed, judged and replicated on facts from the same source.
   Holdout selection stops a patch of the shown facts; it does not show that
   the edit carries to another source. One labelled source from another
   sector for each role is enough to start.
3. **Run `check`.** It makes no model call.

## 10. Running it

From a fresh checkout, the bundled synthetic tasks include their source text
and can be checked without credentials or model calls:

```powershell
python -m inquiry.improve check --tasks experiments/improve/replication/task.json --move appraise `
  --provider anthropic:claude-sonnet-5-5
```

The E5 commands below require the original local `S16.txt`, which is not
committed. Restore it under
`runs/bench/health-aspirin-tonight-openai-t7/sources/S16.txt`, or set the
task JSON's `source_root` to a directory containing `S16.txt`. The synthetic
tasks can be used while that source is unavailable.

```powershell
python -m inquiry.improve check --tasks experiments/improve/tasks --move appraise `
  --provider openai:gpt-6.1-sol --provider anthropic:claude-sonnet-5-5

python -m inquiry.improve run --tasks experiments/improve/tasks --move appraise `
  --provider openai:gpt-6.1-sol --provider anthropic:claude-sonnet-5-5 `
  --improver anthropic:claude-sonnet-5-5 --generations 3 --out runs/improve/appraise-001

python -m inquiry.improve verify --run runs/improve/appraise-001

# the smoke test: one provider, a few cents; its gold is synthetic, hence the flag
python -m inquiry.improve run --tasks experiments/improve/smoke/task.json --move appraise `
  --provider anthropic:claude-sonnet-5-5 --generations 1 --allow-unreviewed --out runs/improve/smoke-001
```

`--selection whole` selects on the mean of all pairs instead of the held
failing pairs. `--seed` changes the draw of the split.

`run` returns a nonzero exit status if the baseline or improver fails, if the
held comparison has too few replays, or if an integrity check fails. Exhausting
the configured budget is a recorded, bounded stop; inspect `stop_reason` and
the accepted edits in `summary.json` before interpreting the result.

A gold label is one stance or a list of stances the reviewer accepts, for
example `["neutral", "against"]`. A gold file that says `"reviewed": false`
is a draft: `check` reports it and `run` refuses it without
`--allow-unreviewed`.

The run directory holds:

```
archive.jsonl                       config, baseline, split, every candidate, measure, final; hash-chained
summary.json                        what was kept, the split, objectives before and after, spend
best/appraise.md, best/best.diff    the accepted text and its diff against the live skill
candidates/<id>/skills/             the full skill directory the candidate was replayed under
candidates/<id>/<stage>/<cell>/     moves.json, sample graphs, scores.json (pair-level outcomes)
candidates/<id>/proposal-calls.json the improver's prompt and reply
```

**Cost.** E5's appraise replays cost $0.02 to $0.08 each; on the short smoke
source a Sonnet replay cost $0.02 and the improver call $0.01. With two providers,
the baseline is 6 replays. A candidate rejected at selection costs 6 more and
one improver call. A candidate that reaches replication costs 18. Every call
goes through the shared budget file, and the loop stops when a reservation is
refused.

## 11. Limits and next stages

- **Multiplicity.** Each generation is a new test at alpha. Over several
  generations the chance of keeping one edit by luck grows roughly in
  proportion. Replication reduces it; it does not remove it.
- **Three replays is a filter, not a measurement.** It separates large
  effects from noise. It cannot rank two edits of similar size.
- **Pattern matching of gold facts** can miss a fact stated in other words.
  A missed fact counts as silent, which is the cheaper error.
- **Holdout assumes a shared cause.** If the held failures have a different
  cause from the shown ones, a real fix gains nothing on them and is
  rejected. With few failing facts the held side is one or two pairs, and the
  test is coarse.
- **The split is drawn once per run.** A second run on the same gold redraws
  it, and facts held in one run may be shown in the next. Each redraw spends
  some of the gold's value as unseen evidence.
- **Greedy.** The loop climbs from the current parent. The archive keeps
  every candidate, so a later version can select parents from it.
- **Other moves need gold.** Argue, Critique and Respond can be replayed
  today but have no labels. On the same evidence the two providers produced
  no comparable argument pairs (N1), so labels for those moves have to be at
  the level of claim verdicts, not argument structure. The `verdicts` scorer
  takes them. The traps in `bench/questions.yaml` translate directly into
  `not_in` items.

Stages toward recursion, in order:

1. **This loop**, on one move with a validate task.
2. **Several moves**, each with gold. This is the precondition for stage 3.
3. **The improver's prompt enters the edit surface.** Its fitness is the
   gain it produces per dollar on moves it was not tuned on. That needs
   stage 2; with one move the improver would be tuned and judged on the same
   task.
4. **The harness proposes its own edits.** "Which change would most improve
   this move?" is an inquiry question. The diagnosis step would become an
   inquiry over the run ledgers, with the proposed edit as a claim that must
   clear a proof standard before it is replayed.

## 12. References

Schmidhuber (2007), Gödel machines; Zhang, Hu, Lu, Lange and Clune (2025),
Darwin Gödel Machine (empirical validation in place of proof; archive of
candidates); Lin et al. (2026), Agentic Harness Engineering (each edit
carries a prediction checked against the next evaluation); Fisher (1935) and
Pitman (1937), permutation tests.
