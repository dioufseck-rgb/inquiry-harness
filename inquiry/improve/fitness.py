"""
Fitness for the improvement loop.

A candidate skill text is scored on tasks: a frozen input, a move, and gold
labels fixed before any output was seen. Three things are kept apart.

    objective     one number per sample, the mean price of its gold pairs
    constraints   pass/fail conditions a candidate must meet whatever it scores
    selection     whether the candidate's gain over its parent exceeds the
                  spread across replays (an exact permutation test)

The objective prices both kinds of error. Each gold pair has one of four
outcomes:

    correct     the labelled answer was given                        +1
    silent      nothing was said (fact not extracted, or no stance
                where the gold gives a direction)                      0
    undercall   a hedge where the gold commits (neutral for `for`)   -0.5
    overcall    a commitment the gold does not support               -2

So a move that says nothing scores zero and loses to any move that is right
more often than the commit threshold, and a move that asserts everything
loses to both. The price ratio is the fitness function's proof standard: with
the defaults, committing beats silence only above a two-in-three chance of
being right.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from itertools import combinations, product
from math import comb
import random
import re
from statistics import mean
from typing import Any, Iterable, Optional

OUTCOMES = ("correct", "silent", "undercall", "overcall")
DIRECTIONAL = {"for", "against"}


@dataclass(frozen=True)
class Pricing:
    correct: float = 1.0
    silent: float = 0.0
    undercall: float = -0.5
    overcall: float = -2.0

    def price(self, outcome: str) -> float:
        return getattr(self, outcome)

    @property
    def commit_threshold(self) -> float:
        """Chance of being right above which committing beats staying silent."""
        gain, loss = self.correct - self.silent, self.silent - self.overcall
        return loss / (gain + loss)

    def validate(self) -> None:
        if not (self.correct > self.silent >= self.undercall >= self.overcall):
            raise ValueError("pricing must satisfy correct > silent >= undercall >= overcall")


@dataclass
class PairResult:
    key: str                 # "G3/C9" for a direction pair, "V2" for a verdict
    expected: str
    actual: list[str]
    outcome: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class SampleScore:
    task_id: str
    cell: str                # "<task id>@<provider label>": one stratum of the comparison
    sample: int
    pairs: list[PairResult]
    facts_found: int = 0
    facts_total: int = 0
    required_missing: list[str] = field(default_factory=list)
    error: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    def objective(self, pricing: Pricing) -> float:
        if self.error or not self.pairs:
            return pricing.overcall  # a sample that failed is never better than a wrong one
        return mean(pricing.price(p.outcome) for p in self.pairs)

    def counts(self) -> dict[str, int]:
        return {o: sum(p.outcome == o for p in self.pairs) for o in OUTCOMES}

    def to_dict(self, pricing: Pricing) -> dict[str, Any]:
        return {"task": self.task_id, "cell": self.cell, "sample": self.sample, "objective": self.objective(pricing),
                "counts": self.counts(), "facts_found": self.facts_found, "facts_total": self.facts_total,
                "required_missing": self.required_missing, "error": self.error, "metrics": self.metrics,
                "pairs": [asdict(p) for p in self.pairs]}


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------

def accepted_stances(expected) -> list[str]:
    """A label is one stance, or a list of stances the reviewer accepts as equally defensible."""
    return [expected] if isinstance(expected, str) else list(expected)


def direction_outcome(expected, actual: Iterable[str]) -> str:
    """Compare the stances recorded for one (gold fact, claim) pair with the label."""
    got, accepted = set(actual), set(accepted_stances(expected))
    if not got:
        return "silent"
    if got <= accepted:
        return "correct"
    if (got & DIRECTIONAL) - accepted:
        return "overcall"   # a direction the gold does not give, or the opposite one
    return "undercall"      # the gold commits; the move hedged with neutral


def verdict_outcome(expected: str, statuses: Iterable[str]) -> str:
    """
    Compare the evaluated statuses of the claims a gold verdict matches.

    expected is `in`, `out`, `undecided`, or `not_in` (a trap: the claim must
    not be accepted, and never having proposed it is correct).
    """
    got = set(statuses)
    if expected == "not_in":
        return "overcall" if "in" in got else "correct"
    if not got:
        return "silent"
    if expected == "in":
        return "correct" if "in" in got else ("overcall" if got == {"out"} else "silent")
    if expected == "out":
        return "overcall" if "in" in got else ("correct" if got == {"out"} else "silent")
    if expected == "undecided":
        return "correct" if got == {"undecided"} else "overcall"
    raise ValueError(f"unknown expected verdict: {expected}")


# ---------------------------------------------------------------------------
# Scorers: (gold, evaluated sample) -> pairs
# ---------------------------------------------------------------------------

def _hay(e) -> str:
    return f"{e.text} {e.quote}"


def match_gold_fact(item: dict, evidence: list, split_ok: bool = False) -> tuple[list, bool]:
    """
    Evidence items that state a gold fact: every pattern in `match_all` found
    in one item's text and quote. With `split_ok`, a fact divided between two
    consecutive items is credited when together they satisfy every pattern and
    each supplies a pattern the other lacks. Returns (items, was_split).
    """
    patterns = [re.compile(p, re.I | re.S) for p in item["match_all"]]
    whole = [e for e in evidence if all(p.search(_hay(e)) for p in patterns)]
    if whole or not split_ok:
        return whole, False
    for a, b in zip(evidence, evidence[1:]):
        ha = [bool(p.search(_hay(a))) for p in patterns]
        hb = [bool(p.search(_hay(b))) for p in patterns]
        if all(x or y for x, y in zip(ha, hb)) and any(x and not y for x, y in zip(ha, hb)) \
                and any(y and not x for x, y in zip(ha, hb)):
            return [a, b], True
    return [], False


def stance_outcome(expected: str, actual: Iterable[str], fact_found: bool, unstated_neutral: bool = True) -> str:
    """
    Outcome for one (gold fact, claim) pair of an appraisal.

    The skill asks for a stance on each claim an item bears on. An item that
    was extracted and given no stance toward a claim therefore asserts no
    bearing on it, which is what a neutral label says. With
    `unstated_neutral`, that counts as correct. Without it, only a written
    `neutral` does, and the objective pays a move to write the word.
    """
    got = list(actual)
    if unstated_neutral and "neutral" in accepted_stances(expected) and fact_found and not got:
        return "correct"
    return direction_outcome(expected, got)


def score_appraise_directions(gold: dict, inq, source_id: str, split_ok: Iterable[str] = (),
                              unstated_neutral: bool = True) -> dict[str, Any]:
    """Gold facts found in the appraised source, and the stance each gives toward each labelled claim."""
    evidence = [e for e in inq.graph.evidence if e.source_id == source_id]
    allow = set(split_ok)
    pairs, found, missing_required, splits = [], 0, [], []
    for item in gold["items"]:
        matches, was_split = match_gold_fact(item, evidence, item["id"] in allow)
        found += bool(matches)
        if was_split:
            splits.append(item["id"])
        if not matches and (item.get("required") or item.get("grade_d_required")):
            missing_required.append(item["id"])
        for cid, expected in item.get("directions", {}).items():
            actual = sorted({e.bears_on[cid] for e in matches if cid in e.bears_on})
            pairs.append(PairResult(
                key=f"{item['id']}/{cid}", expected="|".join(accepted_stances(expected)), actual=actual,
                outcome=stance_outcome(expected, actual, bool(matches), unstated_neutral),
                detail={"fact_found": bool(matches), "unstated": bool(matches) and not actual,
                        "evidence": [{"id": e.id, "text": e.text[:240], "stance": e.bears_on.get(cid, "")} for e in matches]}))
    return {"pairs": pairs, "facts_found": found, "facts_total": len(gold["items"]),
            "required_missing": missing_required, "split_matches": splits}


def score_verdicts(gold: dict, inq, evaluation) -> dict[str, Any]:
    """Evaluated claim statuses against gold verdicts. Each item: id, match (regex on claim text), expected."""
    live = [c for c in inq.graph.claims if c.live]
    pairs = []
    for item in gold["items"]:
        pattern = re.compile(item["match"], re.I | re.S)
        matched = [c for c in live if pattern.search(c.text)]
        statuses = sorted({evaluation.status(c.id) for c in matched})
        pairs.append(PairResult(key=item["id"], expected=item["expected"], actual=statuses,
                                outcome=verdict_outcome(item["expected"], statuses),
                                detail={"claims": [{"id": c.id, "text": c.text[:240]} for c in matched]}))
    decided = [p for p in pairs if p.outcome != "silent"]
    return {"pairs": pairs, "facts_found": len(decided), "facts_total": len(pairs),
            "required_missing": [], "split_matches": []}


# ---------------------------------------------------------------------------
# Selection: does the gain exceed the spread across replays?
# ---------------------------------------------------------------------------

@dataclass
class Comparison:
    gain: float
    p_value: float
    min_p: float
    exact: bool
    cells: dict[str, dict[str, float]]


def _splits(pooled: list[float], n_candidate: int) -> list[float]:
    """Mean(candidate) - mean(parent) for every way of labelling n_candidate of the pooled scores as candidate."""
    total, n = sum(pooled), len(pooled)
    out = []
    for chosen in combinations(range(n), n_candidate):
        s = sum(pooled[i] for i in chosen)
        out.append(s / n_candidate - (total - s) / (n - n_candidate))
    return out


def min_p_value(sizes: Iterable[tuple[int, int]]) -> float:
    """Smallest p the test can return for these (parent, candidate) sample counts per cell."""
    labellings = 1
    for n_parent, n_candidate in sizes:
        labellings *= comb(n_parent + n_candidate, n_candidate)
    return 1 / labellings


def compare(parent: dict[str, list[float]], candidate: dict[str, list[float]], *,
            max_exact: int = 200_000, draws: int = 20_000, seed: int = 0) -> Comparison:
    """
    One-sided permutation test that the candidate scores higher than its parent.

    Scores are grouped by cell (task and provider). Labels are permuted within
    each cell, so a hard task or a weaker model cannot pass for an effect. The
    statistic is the mean over cells of the difference in means. With three
    replays a side and one cell, p = 0.05 is reached only when every candidate
    replay beats every parent replay.
    """
    if set(parent) != set(candidate) or not parent:
        raise ValueError("parent and candidate must be scored on the same cells")
    cells = sorted(parent)
    if any(not parent[c] or not candidate[c] for c in cells):
        raise ValueError("every cell needs at least one score on each side")
    per_cell = {c: {"parent": mean(parent[c]), "candidate": mean(candidate[c]),
                    "gain": mean(candidate[c]) - mean(parent[c])} for c in cells}
    observed = mean(v["gain"] for v in per_cell.values())
    labellings = 1
    for c in cells:
        labellings *= comb(len(parent[c]) + len(candidate[c]), len(candidate[c]))
    eps = 1e-12
    if labellings <= max_exact:
        tables = [_splits(parent[c] + candidate[c], len(candidate[c])) for c in cells]
        hits = sum(mean(combo) >= observed - eps for combo in product(*tables))
        p, exact = hits / labellings, True
    else:
        rng = random.Random(seed)
        # Sample labels directly: even one cell can have too many allocations
        # to materialize. Sampling positions preserves the observed group sizes
        # and gives every within-cell labelling equal probability, including
        # when several replay scores have the same value.
        pools = [(parent[c] + candidate[c], len(candidate[c]), len(parent[c])) for c in cells]
        totals = [sum(pool) for pool, _, _ in pools]

        def draw_gain():
            gains = []
            for (pool, n_candidate, n_parent), total in zip(pools, totals):
                selected = sum(pool[i] for i in rng.sample(range(len(pool)), n_candidate))
                gains.append(selected / n_candidate - (total - selected) / n_parent)
            return mean(gains)

        hits = sum(draw_gain() >= observed - eps for _ in range(draws))
        p, exact = (hits + 1) / (draws + 1), False
    return Comparison(gain=observed, p_value=p, min_p=1 / labellings, exact=exact, cells=per_cell)


# ---------------------------------------------------------------------------
# Constraints
# ---------------------------------------------------------------------------

@dataclass
class Limits:
    min_quote_verified: float = 1.0
    facts_tolerance: float = 0.0     # drop in mean gold facts found, per cell, that counts as material
    cell_tolerance: float = 0.05     # drop in mean objective, in any one cell, that counts as material
    harm_alpha: float = 0.2          # a material drop is a failure when replay spread explains it this rarely
    max_cost_ratio: float = 1.5      # candidate mean cost per sample over the parent's


def harm(parent: dict[str, list[float]], candidate: dict[str, list[float]]) -> tuple[float, float]:
    """(drop, p): how far the candidate fell below its parent, and how rarely replay spread alone gives such a drop."""
    reverse = compare(candidate, parent)
    return reverse.gain, reverse.p_value


def is_harm(drop: float, p: float, tolerance: float, limits: "Limits") -> bool:
    """
    A drop fails a candidate when it is material and real: larger than the
    tolerance, and too consistent across replays to be their spread. The bar
    for harm is deliberately lower than the bar for a gain.
    """
    return drop > tolerance + 1e-12 and p <= limits.harm_alpha + 1e-12


def by_cell(scores: list[SampleScore]) -> dict[str, list[SampleScore]]:
    out: dict[str, list[SampleScore]] = {}
    for s in scores:
        out.setdefault(s.cell, []).append(s)
    return out


def objectives(scores: list[SampleScore], pricing: Pricing) -> dict[str, list[float]]:
    return {cell: [s.objective(pricing) for s in group] for cell, group in by_cell(scores).items()}


def constraint_failures(parent: list[SampleScore], candidate: list[SampleScore], pricing: Pricing,
                        limits: Limits, n_requested: int) -> list[str]:
    """Conditions a candidate must meet whatever its objective. Empty list means it passes."""
    failures: list[str] = []
    base, cand = by_cell(parent), by_cell(candidate)
    for cell in sorted(base):
        got = cand.get(cell, [])
        errors = [f"sample {s.sample}: {s.error}" for s in got if s.error]
        if errors:
            failures.append(f"{cell}: {'; '.join(errors)}")
            continue
        if len(got) < n_requested:
            failures.append(f"{cell}: {len(got)} of {n_requested} samples completed")
            continue
        missing = sorted({m for s in got for m in s.required_missing})
        if missing:
            failures.append(f"{cell}: required gold items not found: {', '.join(missing)}")
        low = [s.sample for s in got if s.metrics.get("quote_verified", 1.0) < limits.min_quote_verified]
        if low:
            failures.append(f"{cell}: quote verification below {limits.min_quote_verified:.0%} in samples {low}")
        ok_base = [s for s in base[cell] if not s.error]
        if not ok_base:
            continue
        drop, p = harm({cell: [float(s.facts_found) for s in ok_base]}, {cell: [float(s.facts_found) for s in got]})
        if is_harm(drop, p, limits.facts_tolerance, limits):
            failures.append(f"{cell}: gold facts found fell by {drop:.2f} per sample (p = {p:.2f})")
        drop, p = harm({cell: [s.objective(pricing) for s in ok_base]}, {cell: [s.objective(pricing) for s in got]})
        if is_harm(drop, p, limits.cell_tolerance, limits):
            failures.append(f"{cell}: objective fell by {drop:.3f} (p = {p:.2f})")
        costs_base = [s.metrics.get("cost_usd") for s in ok_base]
        costs_cand = [s.metrics.get("cost_usd") for s in got]
        if all(c is not None for c in costs_base + costs_cand) and mean(costs_base) > 0 \
                and mean(costs_cand) > limits.max_cost_ratio * mean(costs_base):
            failures.append(f"{cell}: cost per sample rose {mean(costs_cand) / mean(costs_base):.2f}x")
    return failures


# ---------------------------------------------------------------------------
# Holdout selection: judge an edit on failures its author never saw
# ---------------------------------------------------------------------------

def fact_of(key: str) -> str:
    """The gold item a pair belongs to: `G3` for `G3/C9`, the key itself for a verdict."""
    return key.split("/", 1)[0]


def recurring_failures(scores: list[SampleScore]) -> dict[str, set[str]]:
    """By task, the pairs that are not correct in at least half the replays of some cell. One stray replay is noise."""
    tally: dict[tuple[str, str, str], list[bool]] = {}
    for s in scores:
        if s.error:
            continue
        for p in s.pairs:
            tally.setdefault((s.task_id, s.cell, p.key), []).append(p.outcome != "correct")
    out: dict[str, set[str]] = {}
    for (task, _, key), wrong in tally.items():
        if 2 * sum(wrong) >= len(wrong):
            out.setdefault(task, set()).add(key)
    return out


def new_recurring_failures(parent: list[SampleScore], candidate: list[SampleScore]) -> list[str]:
    """
    Pairs the parent got right in every replay of a cell and the candidate gets
    wrong in at least half of its replays of that cell. A mean over many pairs
    hides one pair that flips every time; this names it.
    """
    def tally(scores):
        out: dict[tuple[str, str], list[PairResult]] = {}
        for s in scores:
            if not s.error:
                for p in s.pairs:
                    out.setdefault((s.cell, p.key), []).append(p)
        return out
    before, after = tally(parent), tally(candidate)
    found = []
    for (cell, key), results in sorted(after.items()):
        wrong = [p for p in results if p.outcome != "correct"]
        was = before.get((cell, key), [])
        if was and all(p.outcome == "correct" for p in was) and 2 * len(wrong) >= len(results):
            got = "/".join(sorted({a for p in wrong for a in p.actual})) or "no stance"
            found.append(f"{cell} {key}: expected {wrong[0].expected}, now {got} in {len(wrong)} of {len(results)} replays")
    return found


def split_facts(failing: dict[str, set[str]], seed: int = 0) -> dict[str, dict[str, list[str]]]:
    """
    Divide the failing gold facts into a half the improver is shown and a half
    the edit is judged on. The unit is the fact, so two pairs of one fact never
    sit on opposite sides. Facts are shuffled within a task and dealt in turn
    across tasks, shown first.
    """
    rng = random.Random(seed)
    sides: dict[str, dict[str, list[str]]] = {"shown": {}, "held": {}}
    turn = 0
    for task in sorted(failing):
        facts = sorted({fact_of(k) for k in failing[task]})
        rng.shuffle(facts)
        for fact in facts:
            sides["shown" if turn % 2 == 0 else "held"].setdefault(task, []).append(fact)
            turn += 1
    return {side: {task: sorted(facts) for task, facts in by_task.items()} for side, by_task in sides.items()}


def objectives_on(scores: list[SampleScore], pricing: Pricing, keys: dict[str, set[str]]) -> dict[str, list[float]]:
    """Per cell, each sample's mean price over the pairs named for its task. A cell whose task names no pair is left out."""
    out: dict[str, list[float]] = {}
    for s in scores:
        wanted = keys.get(s.task_id)
        if not wanted:
            continue
        chosen = [pricing.price(p.outcome) for p in s.pairs if p.key in wanted]
        out.setdefault(s.cell, []).append(mean(chosen) if chosen and not s.error else pricing.overcall)
    return out


def summarize(scores: list[SampleScore], pricing: Pricing) -> dict[str, Any]:
    cells = {}
    for cell, group in by_cell(scores).items():
        values = [s.objective(pricing) for s in group]
        totals = {o: sum(s.counts()[o] for s in group) for o in OUTCOMES}
        cells[cell] = {"objective": values, "mean": mean(values), "min": min(values), "max": max(values),
                       "outcomes": totals, "facts_found": [s.facts_found for s in group],
                       "errors": [s.error for s in group if s.error]}
    return {"mean": mean(c["mean"] for c in cells.values()) if cells else None, "cells": cells}


def pair_rates(scores: list[SampleScore]) -> dict[str, float]:
    """Share of samples in which each pair was correct, keyed `<task>:<pair>`. Averaged over cells of a task."""
    seen: dict[str, list[int]] = {}
    for s in scores:
        for p in s.pairs:
            seen.setdefault(f"{s.task_id}:{p.key}", []).append(p.outcome == "correct")
    return {k: sum(v) / len(v) for k, v in seen.items()}


def prediction_check(predicted: list[str], parent: list[SampleScore], candidate: list[SampleScore]) -> Optional[dict]:
    """An edit states which pairs it expects to fix. Record how many of those improved."""
    if not predicted:
        return None
    before, after = pair_rates(parent), pair_rates(candidate)
    known = [k for k in predicted if k in before and k in after]
    improved = [k for k in known if after[k] > before[k] + 1e-12]
    worsened = [k for k in known if after[k] < before[k] - 1e-12]
    return {"predicted": predicted, "unknown_keys": [k for k in predicted if k not in known],
            "improved": improved, "worsened": worsened,
            "hit_rate": len(improved) / len(known) if known else None}
