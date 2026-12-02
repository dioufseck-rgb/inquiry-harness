"""
Cadence of a self-improvement loop under a noisy, finite evaluator.

The system has latent defects. Defect j appears in a share pi_j of cases, with
pi_j falling as a power law: a few common defects, many rare ones. True
quality is the share of cases that show no unfixed defect.

Each period a batch of labelled cases arrives. The loop sees a defect only
when a labelled case shows it. It tests k candidate edits per period. Each
candidate targets the visible defect that fails the most labelled cases. With
probability rho the edit is a real fix. Otherwise it only patches the labelled
cases that show the defect (an overfit): the labelled score rises, the true
score does not. With rho_half > 0 a fix proposed from few examples is more
likely to be a patch. When no untried defect is visible the candidate is empty.
Every candidate may carry a side effect: a new rare defect.

A candidate is kept when its measured gain beats replay noise at one-sided
alpha, and shows a gain again on fresh replays. Two evaluators are compared:

    whole     the gain is measured on all labelled cases
    targeted  the gain is measured on the cases the edit says it will fix,
              with a separate check for harm on the rest
    holdout   targeted, but the proposer sees only half of a defect's failing
              cases and the gain is measured on the other half. A defect with
              fewer than two failing cases is not attempted, and the loop
              idles when no defect qualifies.

Run:  python cadence_sim.py
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math

import numpy as np


@dataclass(frozen=True)
class Params:
    defects: int = 40          # latent defects at the start
    pi1: float = 0.15          # prevalence of the most common defect
    a: float = 1.0             # power-law exponent of prevalence
    batch: int = 10            # labelled cases arriving per period
    periods: int = 24
    k: float = 1.0             # candidates tested per period
    rho: float = 0.7           # chance a proposed fix is real, not a patch of the labelled cases
    rho_half: float = 0.0      # examples at which that chance is halved: rho * m / (m + rho_half); 0 = constant
    eta: float = 0.10          # chance a candidate carries a new rare defect
    side: tuple = (0.005, 0.03)
    sigma: float = 0.25        # replay noise per case (standard deviation)
    replays: int = 3
    z: float = 1.645           # one-sided 5%
    z_harm: float = 0.842      # one-sided 20%, the lower bar for harm
    replicate: bool = True
    targeted: bool = False
    holdout: bool = False      # targeted only: the proposer sees half of a defect's failing cases, selection uses the other half


def run(p: Params, rng: np.random.Generator, trace: bool = False) -> dict:
    pi = list(p.pi1 / np.arange(1, p.defects + 1) ** p.a)
    fixed = [False] * p.defects
    present = np.zeros((0, p.defects), dtype=bool)
    patched = np.zeros((0, p.defects), dtype=bool)
    out = dict(tests=0, real=0, patch=0, empty=0, side_added=0, attempts=0)
    credits, quality, fixes_by_period = 0.0, [], []

    def true_quality() -> float:
        return float(np.prod([1 - x for x, f in zip(pi, fixed) if not f]))

    def se(n: int) -> float:
        return p.sigma * math.sqrt(2 / (n * p.replays))

    for _ in range(p.periods):
        new = rng.random((p.batch, len(pi))) < np.array(pi)
        present = np.vstack([present, new])
        patched = np.vstack([patched, np.zeros_like(new)])
        tried: set[int] = set()
        credits += p.k
        while credits >= 1 - 1e-9:
            credits -= 1
            n = present.shape[0]
            unfixed = ~np.array(fixed)
            active = present & unfixed & ~patched
            wrong = active.sum(1)
            counts = active.sum(0)
            counts[list(tried)] = 0
            need = 2 if p.holdout else 1
            target = int(counts.argmax()) if counts.max() >= need else None
            if p.holdout and target is None:
                credits = 0.0          # nothing has two examples yet: wait for evidence
                break
            out["tests"] += 1
            # side effect carried by this candidate
            side_pi = rng.uniform(*p.side) if rng.random() < p.eta else 0.0
            side_hits = rng.random(n) < side_pi
            if target is None:
                kind, hit = "empty", np.zeros(n, dtype=bool)
            else:
                tried.add(target)
                out["attempts"] += 1
                hit = active[:, target]
                shown = hit
                if p.holdout:
                    idx = rng.permutation(np.flatnonzero(hit))
                    shown = np.zeros(n, dtype=bool)
                    shown[idx[: (len(idx) + 1) // 2]] = True
                m_hit = int(shown.sum())
                kind = "real" if rng.random() < p.rho * m_hit / (m_hit + p.rho_half) else "patch"
            repaired = hit & (wrong == 1) & ~side_hits          # cases that become correct
            broken = side_hits & (wrong == 0)                    # correct cases the side effect breaks
            if p.targeted and target is not None:
                scored = hit & ~shown if p.holdout else hit       # holdout: only cases the proposer did not see
                m = int(scored.sum())
                gain = (repaired & scored).sum() / m if kind == "real" or not p.holdout else 0.0
                noise = se(m)
                rest = n - m
                harm = broken[~hit].sum() / rest if rest else 0.0
                harmed = rest > 0 and (-harm + rng.normal(0, se(rest))) < -p.z_harm * se(rest)
                keep = (gain + rng.normal(0, noise)) > p.z * noise and not harmed
                if keep and p.replicate:
                    keep = (gain + rng.normal(0, noise)) > 0
            else:
                gain, noise = (repaired.sum() - broken.sum()) / n, se(n)
                keep = (gain + rng.normal(0, noise)) > p.z * noise
                if keep and p.replicate:
                    keep = (gain + rng.normal(0, noise)) > 0
            if not keep:
                continue
            out[kind] += 1
            if kind == "real":
                fixed[target] = True
            elif kind == "patch":
                patched[shown, target] = True
            if side_pi > 0:
                pi.append(side_pi)
                fixed.append(False)
                present = np.hstack([present, side_hits[:, None]])
                patched = np.hstack([patched, np.zeros((n, 1), dtype=bool)])
                out["side_added"] += 1
        quality.append(true_quality())
        fixes_by_period.append(out["real"])
    active = present & ~np.array(fixed) & ~patched
    out.update(true_final=quality[-1], true_mean=float(np.mean(quality)),
               measured_final=float(1 - active.any(1).mean()), start=float(np.prod(1 - p.pi1 / np.arange(1, p.defects + 1) ** p.a)))
    if trace:
        out["fixes_by_period"] = fixes_by_period
    return out


def mean_runs(p: Params, reps: int, seed: int = 0, trace: bool = False) -> dict:
    rng = np.random.default_rng(seed)
    runs = [run(p, rng, trace) for _ in range(reps)]
    keys = [k for k in runs[0] if k != "fixes_by_period"]
    m = {k: float(np.mean([r[k] for r in runs])) for k in keys}
    accepted = m["real"] + m["patch"] + m["empty"]
    m["accepted"] = accepted
    m["share_real"] = m["real"] / accepted if accepted else float("nan")
    m["true_gain_per_test"] = (m["true_final"] - m["start"]) / m["tests"]
    if trace:
        m["fixes_by_period"] = list(np.mean([r["fixes_by_period"] for r in runs], axis=0))
    return m


CADENCES = [0.25, 0.5, 1, 2, 4, 8, 16]


def sweep(base: Params, reps: int, seed: int = 0) -> list[dict]:
    return [{"k": k, **mean_runs(replace(base, k=k), reps, seed)} for k in CADENCES]


def growth_exponent(p: Params, reps: int, seed: int = 0) -> tuple[float, list[float]]:
    """Slope of log(real fixes) on log(labelled cases), over the second half of the horizon."""
    m = mean_runs(p, reps, seed, trace=True)
    fixes = np.array(m["fixes_by_period"])
    cases = p.batch * np.arange(1, p.periods + 1)
    lo = p.periods // 4
    ok = fixes[lo:] > 0
    slope = float(np.polyfit(np.log(cases[lo:][ok]), np.log(fixes[lo:][ok]), 1)[0])
    return slope, [float(fixes[i]) for i in (9, 24, 49, 99) if i < len(fixes)]


def show(title: str, rows: list[dict]) -> None:
    print(f"\n{title}")
    print(f"{'tests/batch':>11} {'tests':>6} {'true end':>9} {'true avg':>9} {'measured':>9} {'kept':>6} {'real':>6} {'patch':>6} {'empty':>6} {'% real':>7} {'gain/test':>10}")
    for r in rows:
        print(f"{r['k']:>11g} {r['tests']:>6.0f} {r['true_final']:>9.3f} {r['true_mean']:>9.3f} {r['measured_final']:>9.3f} {r['accepted']:>6.1f} "
              f"{r['real']:>6.1f} {r['patch']:>6.1f} {r['empty']:>6.1f} {100 * r['share_real']:>6.0f}% {r['true_gain_per_test']:>10.4f}")


if __name__ == "__main__":
    import sys
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 400
    base = Params()
    results = {"params": base.__dict__, "reps": reps}
    print(f"start quality {float(np.prod(1 - base.pi1 / np.arange(1, base.defects + 1) ** base.a)):.3f}; {reps} runs per setting")
    results["whole"] = sweep(base, reps)
    show("Whole-set evaluator (base case)", results["whole"])
    results["targeted"] = sweep(replace(base, targeted=True), reps)
    show("Targeted evaluator", results["targeted"])
    for name, change in [("proposer rarely right (rho 0.4)", dict(rho=0.4)), ("side effects common (eta 0.3)", dict(eta=0.3)),
                         ("noisier replays (sigma 0.4)", dict(sigma=0.4)), ("no replication", dict(replicate=False))]:
        results[name] = sweep(replace(base, **change), reps)
        show(f"Whole-set evaluator, {name}", results[name])
    few = dict(rho=0.9, rho_half=2.0)   # 30% real from one example, 64% from five, 75% from ten
    results["whole, few examples overfit"] = sweep(replace(base, **few), reps)
    show("Whole-set evaluator, fixes from few examples tend to be patches", results["whole, few examples overfit"])
    results["targeted, few examples overfit"] = sweep(replace(base, targeted=True, **few), reps)
    show("Targeted evaluator, fixes from few examples tend to be patches", results["targeted, few examples overfit"])
    hold = dict(targeted=True, holdout=True)
    results["holdout"] = sweep(replace(base, **hold), reps)
    show("Holdout evaluator (base case)", results["holdout"])
    results["holdout, few examples overfit"] = sweep(replace(base, **hold, **few), reps)
    show("Holdout evaluator, fixes from few examples tend to be patches", results["holdout, few examples overfit"])
    results["holdout, few defects"] = sweep(replace(base, defects=6, **hold), reps)
    show("Holdout evaluator, only six defects to find", results["holdout, few defects"])
    poor = dict(defects=6)
    results["whole, few defects"] = sweep(replace(base, **poor), reps)
    show("Whole-set evaluator, only six defects to find", results["whole, few defects"])
    results["targeted, few defects"] = sweep(replace(base, targeted=True, **poor), reps)
    show("Targeted evaluator, only six defects to find", results["targeted, few defects"])
    long = replace(base, defects=300, periods=100, k=6, rho=1.0, eta=0.0)
    for label, p in (("whole", long), ("targeted", replace(long, targeted=True))):
        slope, at = growth_exponent(p, max(40, reps // 8))
        results[f"growth_{label}"] = {"exponent": slope, "fixes_at_100_250_500_1000_cases": at}
        print(f"\nReal fixes against labelled cases, {label}: exponent {slope:.2f}; fixes at 100, 250, 500, 1000 cases: {[round(x, 1) for x in at]}")
    json.dump(results, open("cadence_results.json", "w"), indent=1, default=str)
