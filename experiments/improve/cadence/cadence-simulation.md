# Cadence of a self-improvement loop: a simulation

This note reports a small simulation of how often a self-improvement loop
should test candidate edits, relative to how fast labelled evidence arrives.
The model is stylised. It is not calibrated to the inquiry harness. The code
is `cadence_sim.py`; every figure below is the mean of 400 runs.

## Model

- The system has 40 latent defects. Defect *j* appears in a share of cases
  that falls as 1/*j*: a few common defects, many rare ones. True quality is
  the share of cases with no unfixed defect. It starts at 0.52.
- Each period, 10 labelled cases arrive, for 24 periods. The loop sees a
  defect only when a labelled case shows it.
- The loop may test *k* candidate edits per period. Each targets the visible
  defect that fails the most labelled cases. An edit is either a real fix or
  a patch that only repairs the labelled cases it was shown. A patch raises
  the labelled score and leaves true quality where it was. With no untried
  defect in view, the candidate is empty.
- One candidate in ten carries a side effect: a new rare defect.
- A candidate is kept when its measured gain beats replay noise at a
  one-sided 5%, and shows a gain again on fresh replays.

Three evaluators are compared.

| Evaluator | Where the gain is measured |
|---|---|
| Whole-set | on all labelled cases |
| Targeted | on the cases the edit says it will fix, with a harm check on the rest |
| Holdout | as targeted, but the proposer sees half of a defect's failing cases and the gain is measured on the other half; a defect needs two failing cases to be attempted |

## Findings

1. **A faster cadence buys little real quality.** Under whole-set scoring,
   going from 1 to 16 tests per batch adds 7 to 12 points of true quality
   for sixteen times the tests. Gain per test falls by a factor of about
   thirty across the range.
2. **What grows with cadence is the distance between the labelled score and
   the truth.** It widens in every variant. Where fixes proposed from few
   examples tend to be patches, it widens most: a fast loop attempts a
   defect as soon as one case shows it, and the share of kept edits that are
   real falls from 72% to 42%.
3. **With few defects to find, a fast loop fills up with empty edits.** Real
   fixes stop once the visible defects are gone. Every further kept edit is
   an accident of noise.
4. **A holdout evaluator sets its own cadence.** It keeps almost only real
   fixes, and it idles when no defect has two failing cases. Allowed 384
   tests, it ran about a hundred or fewer. Evidence sets the pace by
   construction.
5. **Even a loop that keeps only real fixes flatters its own score.** It
   fixes the defects its sample happens to show, so the sample stops being a
   fair sample of what remains. Under the holdout evaluator the labelled
   score still exceeds true quality by about six points. Progress has to be
   read on cases the loop has never used for proposing or selecting.
6. **Lucky acceptances were a minor cost.** Empty edits kept by noise matter
   only when the loop has run out of visible defects. The main costs of a
   fast cadence were wasted tests and a flattering score.

## Results

### Fixes proposed from few examples tend to be patches

The chance that a proposed fix is real rises with the number of failing
cases the proposer saw: 30% from one, 64% from five, 75% from ten.

| Tests allowed per batch | 1/4 | 1/2 | 1 | 2 | 4 | 8 | 16 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Whole-set** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.67 | 0.70 | 0.72 | 0.75 | 0.77 | 0.78 | 0.79 |
| labelled score | 0.70 | 0.74 | 0.78 | 0.82 | 0.86 | 0.89 | 0.92 |
| edits kept | 4 | 6 | 9 | 13 | 19 | 26 | 34 |
| of which real | 72% | 67% | 61% | 57% | 52% | 47% | 42% |
| **Targeted** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.68 | 0.73 | 0.77 | 0.80 | 0.83 | 0.83 | 0.83 |
| labelled score | 0.71 | 0.78 | 0.86 | 0.93 | 0.98 | 0.99 | 0.99 |
| edits kept | 5 | 9 | 18 | 33 | 52 | 62 | 67 |
| of which real | 71% | 64% | 55% | 45% | 37% | 34% | 31% |
| **Holdout** | | | | | | | |
| tests run | 6 | 12 | 24 | 46 | 83 | 100 | 101 |
| true quality | 0.68 | 0.72 | 0.77 | 0.82 | 0.86 | 0.88 | 0.87 |
| labelled score | 0.69 | 0.74 | 0.80 | 0.87 | 0.91 | 0.94 | 0.94 |
| edits kept | 3 | 5 | 8 | 14 | 20 | 23 | 23 |
| of which real | 99% | 98% | 97% | 96% | 95% | 95% | 94% |

### Base case: 70% of proposed fixes are real, whatever the examples

| Tests allowed per batch | 1/4 | 1/2 | 1 | 2 | 4 | 8 | 16 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Whole-set** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.66 | 0.70 | 0.73 | 0.77 | 0.80 | 0.83 | 0.85 |
| labelled score | 0.70 | 0.74 | 0.78 | 0.83 | 0.88 | 0.92 | 0.94 |
| edits kept | 4 | 6 | 9 | 13 | 18 | 25 | 32 |
| of which real | 67% | 69% | 70% | 70% | 70% | 69% | 65% |
| **Targeted** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.67 | 0.73 | 0.80 | 0.88 | 0.92 | 0.92 | 0.92 |
| labelled score | 0.71 | 0.78 | 0.88 | 0.96 | 1.00 | 1.00 | 1.00 |
| edits kept | 5 | 9 | 18 | 32 | 43 | 46 | 51 |
| of which real | 70% | 70% | 70% | 69% | 69% | 66% | 61% |
| **Holdout** | | | | | | | |
| tests run | 6 | 12 | 24 | 44 | 58 | 58 | 59 |
| true quality | 0.68 | 0.74 | 0.80 | 0.87 | 0.89 | 0.89 | 0.89 |
| labelled score | 0.69 | 0.76 | 0.83 | 0.92 | 0.95 | 0.95 | 0.95 |
| edits kept | 3 | 6 | 11 | 19 | 24 | 24 | 24 |
| of which real | 99% | 99% | 99% | 99% | 99% | 99% | 98% |

### Only six defects to find

True quality starts at 0.68.

| Tests allowed per batch | 1/4 | 1/2 | 1 | 2 | 4 | 8 | 16 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Whole-set** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.91 | 0.94 | 0.97 | 0.98 | 0.99 | 0.98 | 0.98 |
| labelled score | 0.94 | 0.98 | 0.99 | 1.00 | 1.00 | 1.00 | 1.00 |
| edits kept | 5 | 7 | 8 | 9 | 10 | 12 | 17 |
| of which real | 70% | 69% | 70% | 67% | 59% | 50% | 37% |
| **Targeted** | | | | | | | |
| tests run | 6 | 12 | 24 | 48 | 96 | 192 | 384 |
| true quality | 0.89 | 0.97 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| labelled score | 0.93 | 0.99 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| edits kept | 5 | 8 | 10 | 10 | 11 | 14 | 18 |
| of which real | 69% | 70% | 69% | 65% | 59% | 49% | 37% |
| **Holdout** | | | | | | | |
| tests run | 6 | 11 | 12 | 12 | 13 | 13 | 13 |
| true quality | 0.91 | 0.98 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| labelled score | 0.91 | 0.98 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| edits kept | 3 | 6 | 6 | 6 | 6 | 6 | 6 |
| of which real | 99% | 99% | 99% | 99% | 99% | 99% | 99% |

### Real fixes against evidence

With a proposer that is always right, no side effects, and six tests allowed
per batch over 1,000 labelled cases:

| Evaluator | Real fixes at 100 / 250 / 500 / 1,000 cases | Growth exponent |
|---|---|---:|
| Whole-set | 9 / 18 / 32 / 55 | 0.82 |
| Targeted | 20 / 47 / 95 / 187 | 1.02 |

Measuring the gain where the edit claims it turns sublinear growth in real
fixes into linear growth. A rare defect moves the whole-set mean by too
little to clear the noise.

### Sensitivity, whole-set evaluator at 1 and 16 tests per batch

| Variant | True quality | Labelled score | Of kept edits, real |
|---|---|---|---|
| Base case | 0.73 → 0.85 | 0.78 → 0.94 | 70% → 65% |
| Proposer right 40% of the time | 0.67 → 0.76 | 0.75 → 0.91 | 39% → 38% |
| Side effects on three candidates in ten | 0.72 → 0.81 | 0.76 → 0.91 | 71% → 66% |
| Noisier replays | 0.70 → 0.81 | 0.74 → 0.89 | 69% → 66% |
| No replication step | 0.74 → 0.87 | 0.79 → 0.95 | 70% → 59% |

The pattern holds in each variant: true quality rises slowly with cadence and
the labelled score rises faster.

## What this implies for the loop

- **Select on failing pairs the improver did not see.** Split the failing
  pairs by gold fact. Show the improver half. Require the gain on the other
  half, and no harm elsewhere. A patch cannot pass, and the loop has nothing
  to test until a failure class has two examples.
- **Keep a third split for measurement.** Tune pairs propose, held-out
  failing pairs select, and a set that is never used for either reports
  progress. Retire it once it has been read a few times.
- **Do not set a cadence.** With the two splits above, a cycle runs when new
  evidence gives a failure class its second example.

## Limits

- Defects are independent and each has one cause. Real failures overlap, and
  a held-out failure may have a different cause from the ones shown, in
  which case a real fix is rejected.
- The proposer's skill does not change over time, and edits do not interfere
  with one another beyond the side-effect term. A skill text that has
  absorbed thirty edits is not modelled.
- Replay noise is the same for every case.
- Evidence arrives at a constant rate, and review costs nothing.
- The power law for defect prevalence is an assumption. A flatter one makes
  rare defects more numerous and slows every evaluator.
