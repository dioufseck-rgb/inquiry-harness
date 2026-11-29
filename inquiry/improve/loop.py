"""
The improvement loop for one move's skill text.

    baseline   replay the move under the current text on every task, n times
    diagnose   list the gold pairs it gets wrong, recurring failures first
    propose    an improver model reads the text and the failures and returns
               an edit, the principle behind it, and a prediction
    guard      refuse edits that leave the edit surface or name the tuning
               material, before anything is paid for
    evaluate   replay the move under the candidate text on the tune tasks
    select     keep the candidate only if it meets every constraint, its gain
               over the parent exceeds the spread across replays, it does not
               regress on the validate tasks, and fresh replays of both parent
               and candidate show the gain again. Under holdout selection, the
               default, the improver is shown half of the failing gold facts
               and the gain is measured on the other half, so an edit that
               repairs only what its author saw cannot pass, and the loop
               waits when no failure is left to show or to judge on
    archive    record every candidate, kept or not, in a hash-chained file

The loop writes only inside its own run directory. It never edits the live
skills, the gold, the evaluator, the move contracts or its own prompt; it
records their hashes at the start and checks them at the end. Promoting an
accepted text into `inquiry/skills/` is a human step.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import shutil
from statistics import mean
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field, ValidationError

from .. import moves
from ..experiment_budget import BudgetExceeded
from ..llm import LLM
from ..replay_move import RecordingLLM
from ..state import now_iso
from . import fitness as F
from .guards import GuardError, GuardReport, apply_edits, check_candidate, leak_vocabulary, unified
from .tasks import Prepared, evaluate, safe_name


# ---------------------------------------------------------------------------
# Configuration and contracts
# ---------------------------------------------------------------------------

@dataclass
class LoopConfig:
    move: str
    generations: int = 3
    samples: int = 3
    alpha: float = 0.05              # largest permutation p at which a gain counts
    min_gain: float = 0.0            # smallest mean gain worth keeping
    confirm: bool = True             # replicate a selected gain on fresh replays of parent and candidate
    guard_retries: int = 1           # extra proposals allowed in a generation after a guard refusal
    validation_tolerance: float = 0.0  # drop in mean validation objective that counts as material
    max_growth: float = 1.3
    max_changed_lines: int = 30
    max_failures_shown: int = 12
    selection: str = "holdout"       # "holdout": gain on failing facts the improver did not see; "whole": gain on all pairs
    seed: int = 0                    # for the shown/held split
    pricing: F.Pricing = F.Pricing()
    limits: F.Limits = field(default_factory=F.Limits)


@dataclass
class Runner:
    """A model the move is replayed on, or the improver. `label` is provider:model."""
    label: str
    factory: Callable[[], LLM]
    rate: Optional[dict] = None


class Edit(BaseModel):
    old: str
    new: str


class Prediction(BaseModel):
    fixes: list[str] = Field(default_factory=list)
    may_worsen: list[str] = Field(default_factory=list)


class Proposal(BaseModel):
    diagnosis: str = ""
    principle: str = ""
    edits: list[Edit] = Field(default_factory=list)
    prediction: Prediction = Field(default_factory=Prediction)


# ---------------------------------------------------------------------------
# Archive
# ---------------------------------------------------------------------------

class Archive:
    """Append-only, hash-chained record of the loop, in the manner of the inquiry ledger."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def append(self, kind: str, data: dict[str, Any]) -> dict:
        events = self.events()
        event = {"ts": now_iso(), "seq": len(events), "kind": kind, "data": data,
                 "prev_hash": events[-1]["hash"] if events else "0" * 64}
        event["hash"] = hashlib.sha256(json.dumps(event, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def verify(self) -> bool:
        prev = "0" * 64
        for i, event in enumerate(self.events()):
            claimed = event.pop("hash")
            if event["prev_hash"] != prev or event["seq"] != i:
                return False
            if hashlib.sha256(json.dumps(event, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() != claimed:
                return False
            prev = claimed
        return True


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Diagnosis and the improver's view
# ---------------------------------------------------------------------------

def _label_text(prepared: Prepared, key: str) -> dict[str, str]:
    items = {item["id"]: item for item in prepared.gold["items"]}
    if "/" in key:
        gid, cid = key.split("/", 1)
        claim = prepared.inq.graph.claim(cid)
        return {"gold_fact": items[gid].get("text", ""), "claim": claim.text if claim else ""}
    item = items[key]
    return {"gold_verdict": item.get("text", item.get("match", ""))}


def diagnose(scores: list[F.SampleScore], tasks: dict[str, Prepared], pricing: F.Pricing, limit: int = 12,
             hide: Optional[dict[str, set[str]]] = None) -> list[dict]:
    """
    Gold pairs the move gets wrong, ordered by mean loss, so failures that
    recur in every replay come first. `hide` names gold facts, by task, whose
    pairs are left out: the half an edit is judged on.
    """
    groups: dict[tuple[str, str], list[tuple[str, F.PairResult]]] = {}
    for s in scores:
        if s.error:
            continue
        hidden = (hide or {}).get(s.task_id, set())
        for p in s.pairs:
            if F.fact_of(p.key) not in hidden:
                groups.setdefault((s.task_id, p.key), []).append((s.cell, p))
    records = []
    for (task_id, key), results in groups.items():
        loss = mean(pricing.correct - pricing.price(p.outcome) for _, p in results)
        if loss <= 0:
            continue
        outcomes = Counter(p.outcome for _, p in results)
        cell, worst = max(results, key=lambda r: pricing.correct - pricing.price(r[1].outcome))
        records.append({"pair": f"{task_id}:{key}", "expected": worst.expected,
                        "outcomes": {o: outcomes[o] for o in F.OUTCOMES if outcomes[o]}, "replays": len(results),
                        "mean_loss": round(loss, 3), **_label_text(tasks[task_id], key),
                        "example": {"cell": cell, "actual": worst.actual, **worst.detail}})
    records.sort(key=lambda r: (-r["mean_loss"], r["pair"]))
    return records[:limit]


def kept_right(scores: list[F.SampleScore], tasks: dict[str, Prepared], failures: list[dict],
               hide: Optional[dict[str, set[str]]] = None) -> list[dict]:
    """
    The pairs the move gets right in every replay, for the gold facts that
    also have a failing pair. They show the improver the whole label pattern
    of a fact, so an edit that fixes one pair of it need not break another.
    """
    facts = {(r["pair"].split(":", 1)[0], F.fact_of(r["pair"].split(":", 1)[1])) for r in failures}
    groups: dict[tuple[str, str], list[F.PairResult]] = {}
    for s in scores:
        if s.error:
            continue
        hidden = (hide or {}).get(s.task_id, set())
        for p in s.pairs:
            fact = F.fact_of(p.key)
            if fact not in hidden and (s.task_id, fact) in facts:
                groups.setdefault((s.task_id, p.key), []).append(p)
    return [{"pair": f"{task}:{key}", "expected": results[0].expected, "given": sorted({a for p in results for a in p.actual}) or ["no stance"],
             **_label_text(tasks[task], key)}
            for (task, key), results in sorted(groups.items()) if all(p.outcome == "correct" for p in results)]


def improver_view(config: LoopConfig, skill_text: str, failures: list[dict], history: list[dict],
                  standing: dict[str, Any], held_back: bool = False, right: Optional[list[dict]] = None,
                  policies: Optional[list[str]] = None) -> str:
    p = config.pricing
    parts = [
        f"# Move under improvement\n\n{config.move}",
        "# Current skill text\n\nThis is the only text you may edit. Everything from `## Output` on is fixed.\n\n"
        f"<skill>\n{skill_text}\n</skill>",
        "# Prices\n\n"
        f"correct {p.correct:+g}, silent {p.silent:+g}, undercall {p.undercall:+g}, overcall {p.overcall:+g}. "
        f"Committing beats silence only above a {p.commit_threshold:.0%} chance of being right.",
        "# Standing of the current text\n\n" + json.dumps(standing, ensure_ascii=False, indent=1),
        "# Where it falls short (tune tasks, largest mean loss first)\n\n"
        "`outcomes` counts replays. A pair wrong in every replay is the instruction's doing.\n\n"
        + json.dumps(failures, ensure_ascii=False, indent=1),
    ]
    if policies:
        parts.append("# Labelling policy\n\nThe labels were written to this policy. It is the standard the skill is being "
                     "brought to, and it is general: the skill may state the same rule in its own words.\n\n" + "\n\n".join(policies))
    if right:
        parts.append("# What the move already gets right about the same facts\n\nAn edit that turns any of these wrong is "
                     "rejected, whatever else it fixes. Read them with the failures: together they show the whole label "
                     "pattern of each fact.\n\n" + json.dumps(right, ensure_ascii=False, indent=1))
    if held_back:
        parts.append("# Failures are held back\n\nYou are shown about half of the failing gold facts. The edit is judged on "
                     "the failing pairs you have not been shown, and on doing no harm to every other pair. An edit that "
                     "repairs only the pairs listed above will be rejected.")
    if history:
        parts.append("# Earlier attempts on this text\n\n" + json.dumps(history[-6:], ensure_ascii=False, indent=1))
    parts.append("# Limits\n\n"
                 f"At most {config.max_changed_lines} changed lines. The skill may not exceed "
                 f"{config.max_growth:.2f}x its original length. No term, number or acronym from the inputs or labels.")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

class ImprovementLoop:
    def __init__(self, config: LoopConfig, tasks: list[Prepared], runners: list[Runner], improver: Runner,
                 out: Path | str, *, skills_dir: Path | str | None = None, budget=None,
                 improver_text: Optional[str] = None, log: Callable[[str], None] = print):
        config.pricing.validate()
        if any(t.task.move != config.move for t in tasks):
            raise ValueError("every task must be for the move under improvement")
        self.config, self.runners, self.improver, self.budget, self.log = config, runners, improver, budget, log
        if config.selection not in ("holdout", "whole"):
            raise ValueError("selection must be holdout or whole")
        self.tune = [t for t in tasks if t.task.split == "tune"]
        self.val = [t for t in tasks if t.task.split == "validate"]
        self.measure = [t for t in tasks if t.task.split == "measure"]
        if not self.tune or not runners:
            raise ValueError("the loop needs at least one tune task and one runner")
        self.split: Optional[dict] = None                      # shown and held gold facts, by task
        self.keys: dict[str, dict[str, set[str]]] = {}         # pair keys on each side, by task
        self.tasks = {t.task.id: t for t in tasks}
        self.out = Path(out)
        self.skills_dir = Path(skills_dir) if skills_dir else Path(moves.SKILLS_DIR)
        self.skill_name = f"{config.move}.md"
        self.original = (self.skills_dir / self.skill_name).read_text(encoding="utf-8")
        self.improver_path = Path(__file__).parent / "improver.md"
        self.improver_text = improver_text if improver_text is not None else self.improver_path.read_text(encoding="utf-8")
        self.archive = Archive(self.out / "archive.jsonl")
        self.spent, self.unknown_costs, self.budget_stop = 0.0, 0, False
        self.rejected: Counter = Counter()

    # -- set-up ------------------------------------------------------------------

    def feasibility(self) -> dict[str, Any]:
        cells = len(self.tune) * len(self.runners)
        min_p = F.min_p_value([(self.config.samples, self.config.samples)] * cells)
        return {"cells": cells, "samples": self.config.samples, "min_p": min_p, "alpha": self.config.alpha,
                "feasible": min_p <= self.config.alpha + 1e-12}

    def frozen(self) -> dict[str, str]:
        """Hashes of everything the loop must leave untouched."""
        package = Path(moves.__file__).parent
        out = {"improver": sha256_text(self.improver_text)}
        for rel in ("argument/evaluate.py", "argument/schemes.py", "moves.py", "improve/fitness.py", "improve/guards.py"):
            out[f"code:{rel}"] = sha256_file(package / rel)
        for path in sorted(self.skills_dir.glob("*.md")):
            out[f"skill:{path.name}"] = sha256_file(path)
        for prepared in self.tasks.values():
            out[f"gold:{prepared.task.id}"] = sha256_file(prepared.task.gold)
            if prepared.task.spec_path:
                out[f"task:{prepared.task.id}"] = sha256_file(prepared.task.spec_path)
        return out

    def vocabulary(self) -> dict[str, set[str]]:
        library = [p.read_text(encoding="utf-8") for p in sorted(self.skills_dir.glob("*.md"))]
        curriculum = Path(moves.__file__).parent / "CURRICULUM.md"
        if curriculum.exists():
            library.append(curriculum.read_text(encoding="utf-8"))
        # A held-out task must not influence which proposals the guard accepts.
        material = [text for t in self.tune for text in t.material()]
        banned = [term for t in self.tune for term in t.task.banned_terms]
        return leak_vocabulary(material, library, banned)

    # -- evaluation --------------------------------------------------------------

    def _write_skills(self, cand_id: str, text: str) -> Path:
        target = self.out / "candidates" / cand_id / "skills"
        shutil.copytree(self.skills_dir, target)
        (target / self.skill_name).write_text(text, encoding="utf-8", newline="\n")
        return target

    def _evaluate(self, cand_id: str, tag: str, tasks: list[Prepared], skill_dir: Path) -> list[F.SampleScore]:
        scores: list[F.SampleScore] = []
        for prepared in tasks:
            for runner in self.runners:
                if self.budget_stop:
                    return scores
                out = self.out / "candidates" / cand_id / tag / f"{prepared.task.id}@{safe_name(runner.label)}"
                got = evaluate(prepared, runner.label, runner.factory, out, n=self.config.samples,
                               skill_dir=skill_dir, rate=runner.rate, budget=self.budget)
                (out / "scores.json").write_text(
                    json.dumps([s.to_dict(self.config.pricing) for s in got], indent=2, ensure_ascii=False), encoding="utf-8")
                for s in got:
                    cost = s.metrics.get("cost_usd")
                    self.spent += cost or 0.0
                    self.unknown_costs += cost is None
                    if "BudgetExceeded" in s.error or "budget would exceed" in s.error:
                        self.budget_stop = True
                scores.extend(got)
        return scores

    def _standing(self, scores: list[F.SampleScore], hide: Optional[dict[str, set[str]]] = None) -> dict[str, Any]:
        """What the improver is told about the current text. Pairs of hidden facts are left out of the count."""
        cells: dict[str, dict[str, Any]] = {}
        for s in scores:
            hidden = (hide or {}).get(s.task_id, set())
            pairs = [p for p in s.pairs if F.fact_of(p.key) not in hidden]
            if s.error or not pairs:
                continue
            cell = cells.setdefault(s.cell, {"values": [], "outcomes": Counter()})
            cell["values"].append(mean(self.config.pricing.price(p.outcome) for p in pairs))
            cell["outcomes"].update(p.outcome for p in pairs)
        out = {c: {"mean": round(mean(v["values"]), 4), "outcomes": {o: v["outcomes"][o] for o in F.OUTCOMES}}
               for c, v in cells.items()}
        return {"mean_objective": round(mean(v["mean"] for v in out.values()), 4) if out else None, "cells": out}

    # -- holdout selection ---------------------------------------------------------

    def _make_split(self, baseline: list[F.SampleScore]) -> dict[str, Any]:
        """Fix, for this run, which failing gold facts the improver sees and which the edit is judged on."""
        failing = F.recurring_failures(baseline)
        self.split = F.split_facts(failing, self.config.seed)
        every: dict[str, set[str]] = {}
        for s in baseline:
            every.setdefault(s.task_id, set()).update(p.key for p in s.pairs)
        side = lambda name: {task: {k for k in failing.get(task, set()) if F.fact_of(k) in facts}
                             for task, facts in self.split[name].items()}
        shown, held = side("shown"), side("held")
        rest = {task: keys - shown.get(task, set()) - held.get(task, set()) for task, keys in every.items()}
        self.keys = {"shown": shown, "held": held, "rest": {t: k for t, k in rest.items() if k}}
        cells = len(F.objectives_on(baseline, self.config.pricing, held))
        min_p = F.min_p_value([(self.config.samples, self.config.samples)] * cells) if cells else 1.0
        return {"seed": self.config.seed, "shown": self.split["shown"], "held": self.split["held"],
                "shown_pairs": {t: sorted(k) for t, k in shown.items()}, "held_pairs": {t: sorted(k) for t, k in held.items()},
                "held_cells": cells, "min_p": min_p, "feasible": bool(cells) and min_p <= self.config.alpha + 1e-12}

    def _hidden(self) -> Optional[dict[str, set[str]]]:
        return {task: set(facts) for task, facts in self.split["held"].items()} if self.split else None

    def _judge(self, parent: list[F.SampleScore], candidate: list[F.SampleScore]) -> dict[str, Any]:
        """Constraints and the selection comparison for one batch of replays of parent and candidate."""
        cfg, pricing = self.config, self.config.pricing
        failed = F.constraint_failures(parent, candidate, pricing, cfg.limits, cfg.samples)
        out: dict[str, Any] = {"constraints": failed, "on": "all pairs"}
        if failed:
            return out
        broken = F.new_recurring_failures(parent, candidate)
        if broken:
            failed.append("pairs that were right are now wrong: " + "; ".join(broken))
            return out
        if cfg.selection == "whole":
            out["comparison"] = asdict(F.compare(F.objectives(parent, pricing), F.objectives(candidate, pricing)))
            return out
        on = lambda scores, name: F.objectives_on(scores, pricing, self.keys[name])
        rest_parent, rest_candidate = on(parent, "rest"), on(candidate, "rest")
        for cell in sorted(rest_parent):
            drop, p = F.harm({cell: rest_parent[cell]}, {cell: rest_candidate[cell]})
            if F.is_harm(drop, p, cfg.limits.cell_tolerance, cfg.limits):
                failed.append(f"{cell}: pairs outside the failing set fell by {drop:.3f} (p = {p:.2f})")
        if failed:
            return out
        shown_parent, shown_candidate = on(parent, "shown"), on(candidate, "shown")
        out["on"] = "held failing pairs"
        out["shown_gain"] = mean(mean(shown_candidate[c]) - mean(shown_parent[c]) for c in shown_parent) if shown_parent else None
        out["comparison"] = asdict(F.compare(on(parent, "held"), on(candidate, "held")))
        return out

    def _mean(self, scores: list[F.SampleScore]) -> float:
        return mean(mean(v) for v in F.objectives(scores, self.config.pricing).values())

    def _history_entry(self, record: dict[str, Any]) -> dict[str, Any]:
        """Feedback for the improver, excluding labels kept for selection only.

        The archive retains the complete record. Detailed rejection reasons
        can name validation or held facts and their expected stances, so they
        must not become training examples in the next proposal's context.
        """
        reason = record["reason"]
        stage = record.get("stage")
        if stage == "validation":
            reason = "validation constraints were not met; detailed labels are withheld"
        elif self.config.selection == "holdout" and stage in ("constraints", "confirmation"):
            reason = f"{stage} requirements were not met; detailed held-pair results are withheld"

        prediction = record.get("prediction")
        if prediction:
            tune_ids = {t.task.id for t in self.tune}
            hidden = self._hidden() or {}

            def visible(key: str) -> bool:
                task, separator, pair = key.partition(":")
                return bool(separator) and task in tune_ids and F.fact_of(pair) not in hidden.get(task, set())

            prediction = {name: [key for key in prediction[name] if visible(key)]
                          for name in ("predicted", "unknown_keys", "improved", "worsened")}
            known = len(prediction["predicted"]) - len(prediction["unknown_keys"])
            prediction["hit_rate"] = len(prediction["improved"]) / known if known else None

        return {"id": record.get("id"), "principle": (record.get("proposal") or {}).get("principle", ""),
                "diff": record.get("diff", ""), "decision": record["decision"], "reason": reason,
                "prediction": prediction}

    # -- proposal ----------------------------------------------------------------

    def _propose(self, view: str, cand_id: str) -> Proposal:
        llm = RecordingLLM(self.improver.factory(), self.improver.rate, self.budget)
        try:
            return llm.complete_json(self.improver_text, view, Proposal, max_tokens=8000)
        finally:
            for call in llm.calls:
                self.spent += call["cost_usd"] or 0.0
                self.unknown_costs += call["cost_usd"] is None
            folder = self.out / "candidates" / cand_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "proposal-calls.json").write_text(json.dumps(llm.calls, indent=2, ensure_ascii=False), encoding="utf-8")

    # -- one generation ----------------------------------------------------------

    def _generation(self, gen: int, parent: dict[str, Any], history: list[dict], vocabulary: dict[str, set[str]]) -> dict:
        cfg, pricing = self.config, self.config.pricing
        holdout, hide = cfg.selection == "holdout", self._hidden()
        failures = diagnose(parent["tune"], self.tasks, pricing, cfg.max_failures_shown, hide)
        record: dict[str, Any] = {"generation": gen, "parent": parent["id"], "decision": "rejected"}
        if holdout:
            live = F.recurring_failures(parent["tune"])
            left = {name: sorted(f"{t}:{k}" for t, keys in self.keys[name].items() for k in keys & live.get(t, set()))
                    for name in ("shown", "held")}
            if not left["shown"] or not left["held"]:
                missing = "to show the improver" if not left["shown"] else "to judge an edit on"
                return {**record, "id": f"g{gen}", "stage": "diagnose", "stop": "waiting_for_evidence",
                        "reason": f"no recurring failure left {missing}; a new cycle needs new labelled failures"}
        if not failures:
            return {**record, "id": f"g{gen}", "stage": "diagnose", "reason": "no failing pairs left on the tune tasks", "stop": "no_failures"}

        # propose, with one more try if the guard refuses
        proposal, text, report, cand_id = None, "", None, f"g{gen}"
        for attempt in range(cfg.guard_retries + 1):
            cand_id = f"g{gen}" if attempt == 0 else f"g{gen}r{attempt}"
            policies = sorted({t.gold["policy"] for t in self.tune if t.gold.get("policy")})
            view = improver_view(cfg, parent["text"], failures, history, self._standing(parent["tune"], hide), holdout,
                                 kept_right(parent["tune"], self.tasks, failures, hide), policies)
            try:
                proposal = self._propose(view, cand_id)
            except BudgetExceeded as exc:
                self.budget_stop = True
                return {**record, "id": cand_id, "stage": "propose", "reason": str(exc), "stop": "budget"}
            except (ValidationError, ValueError, KeyError) as exc:
                return {**record, "id": cand_id, "stage": "propose", "reason": f"improver reply unusable: {str(exc)[:200]}"}
            except Exception as exc:  # a provider failure would repeat; stop rather than spend on it again
                return {**record, "id": cand_id, "stage": "propose", "stop": "improver_error",
                        "reason": f"improver call failed: {type(exc).__name__}: {str(exc)[:200]}"}
            record.update(id=cand_id, proposal=proposal.model_dump())
            if not proposal.edits:
                return {**record, "stage": "propose", "reason": "the improver proposed no edit: " + proposal.diagnosis[:200]}
            try:
                text = apply_edits(parent["text"], [(e.old, e.new) for e in proposal.edits])
                report = check_candidate(self.original, parent["text"], text, vocabulary=vocabulary,
                                         max_growth=cfg.max_growth, max_changed_lines=cfg.max_changed_lines)
            except GuardError as exc:
                report = GuardReport(ok=False, errors=[str(exc)])
            record["guard"] = asdict(report)
            if report.ok:
                break
            refusal = {**record, "stage": "guard", "reason": "; ".join(report.errors)}
            if attempt == cfg.guard_retries:
                return refusal
            self.archive.append("candidate", refusal)
            self.rejected["guard"] += 1
            history.append({"id": cand_id, "principle": proposal.principle, "decision": "rejected", "reason": refusal["reason"]})
            self.log(f"improve {cand_id}: refused by guard ({refusal['reason']}); asking once more")

        record.update(diff=unified(parent["text"], text, f"skills/{self.skill_name}"), skill_sha256=sha256_text(text))
        skill_dir = self._write_skills(cand_id, text)

        # evaluate on the tune tasks
        tune = self._evaluate(cand_id, "tune", self.tune, skill_dir)
        record["tune"] = F.summarize(tune, pricing)
        record["prediction"] = F.prediction_check(proposal.prediction.fixes, parent["tune"], tune)
        judged = self._judge(parent["tune"], tune)
        failed = judged["constraints"]
        if failed:
            return {**record, "stage": "constraints", "reason": "; ".join(failed), "constraints": failed,
                    **({"stop": "budget"} if self.budget_stop else {})}
        comparison = judged["comparison"]
        gain, p_value, shown_gain = comparison["gain"], comparison["p_value"], judged.get("shown_gain")
        record["comparison"] = {**comparison, "on": judged["on"], "shown_gain": shown_gain}
        where = " on failing pairs the improver did not see" if holdout else ""
        if gain <= cfg.min_gain + 1e-12:
            patch = holdout and shown_gain is not None and shown_gain > cfg.min_gain + 1e-12
            return {**record, "stage": "selection",
                    "reason": f"gain{where} {gain:+.3f} does not exceed {cfg.min_gain:+.3f}"
                              + (f"; the pairs it was shown gained {shown_gain:+.3f}, so the edit repairs what it saw" if patch else "")}
        if p_value > cfg.alpha + 1e-12:
            return {**record, "stage": "selection",
                    "reason": f"gain{where} {gain:+.3f} is within the spread across replays (p = {p_value:.3f} > {cfg.alpha})"}

        # the candidate must not regress on tasks the improver never saw
        validation = parent["validate"]
        if self.val:
            validation = self._evaluate(cand_id, "validate", self.val, skill_dir)
            record["validate"] = F.summarize(validation, pricing)
            failed = F.constraint_failures(parent["validate"], validation, pricing, cfg.limits, cfg.samples)
            if not failed:
                broken = F.new_recurring_failures(parent["validate"], validation)
                if broken:
                    failed.append("pairs that were right are now wrong: " + "; ".join(broken))
            if not failed:
                drop, p = F.harm(F.objectives(parent["validate"], pricing), F.objectives(validation, pricing))
                record["validate"]["drop"], record["validate"]["p_harm"] = drop, p
                if F.is_harm(drop, p, cfg.validation_tolerance, cfg.limits):
                    failed.append(f"validation objective fell by {drop:.3f} (p = {p:.2f})")
            if failed:
                return {**record, "stage": "validation", "reason": "; ".join(failed), "constraints": failed,
                        **({"stop": "budget"} if self.budget_stop else {})}

        # replicate: fresh replays of parent and candidate that played no part in the selection.
        # A parent that drew low replays makes any candidate look good once; it cannot do so twice.
        kept = tune
        if cfg.confirm:
            again = self._evaluate(cand_id, "confirm-parent", self.tune, parent["skill_dir"])
            kept = self._evaluate(cand_id, "confirm", self.tune, skill_dir)
            record["confirm"] = {"parent": F.summarize(again, pricing), "candidate": F.summarize(kept, pricing)}
            failed = [f"parent replication, {s.cell} sample {s.sample}: {s.error}" for s in again if s.error]
            rejudged = self._judge(again, kept) if not failed else {"constraints": failed}
            failed = rejudged["constraints"]
            again_gain = rejudged["comparison"]["gain"] if not failed else 0.0
            record["confirm"]["gain"], record["confirm"]["on"] = again_gain, rejudged.get("on")
            if failed or again_gain <= cfg.min_gain + 1e-12:
                reason = "; ".join(failed) if failed else f"fresh replays did not confirm the gain ({again_gain:+.3f})"
                return {**record, "stage": "confirmation", "reason": reason,
                        **({"stop": "budget"} if self.budget_stop else {})}

        return {**record, "decision": "accepted", "stage": "accepted",
                "reason": f"gain{where} {gain:+.3f}, p = {p_value:.3f}",
                "_next": {"id": cand_id, "text": text, "tune": kept, "validate": validation, "skill_dir": skill_dir}}

    # -- the run -----------------------------------------------------------------

    def run(self) -> dict[str, Any]:
        cfg, pricing = self.config, self.config.pricing
        if self.archive.path.exists():
            raise FileExistsError(f"refusing to overwrite improvement run: {self.out}")
        feasibility = self.feasibility()
        if not feasibility["feasible"]:
            raise ValueError(
                f"{cfg.samples} replays on {feasibility['cells']} cell(s) cannot reach p <= {cfg.alpha}: the smallest "
                f"possible p is {feasibility['min_p']:.3f}. Raise --samples, add a task or a provider, or raise --alpha.")
        self.out.mkdir(parents=True, exist_ok=True)
        frozen_before, vocabulary = self.frozen(), self.vocabulary()
        self.archive.append("config", {
            "move": cfg.move, "generations": cfg.generations, "samples": cfg.samples, "alpha": cfg.alpha,
            "min_gain": cfg.min_gain, "confirm": cfg.confirm, "selection": cfg.selection, "seed": cfg.seed,
            "measure": [t.task.id for t in self.measure], "pricing": asdict(pricing),
            "unreviewed_gold": sorted(t.task.id for t in self.tasks.values() if t.unreviewed),
            "commit_threshold": pricing.commit_threshold, "limits": asdict(cfg.limits),
            "max_growth": cfg.max_growth, "max_changed_lines": cfg.max_changed_lines,
            "tune": [t.task.id for t in self.tune], "validate": [t.task.id for t in self.val],
            "runners": [r.label for r in self.runners], "improver": self.improver.label,
            "feasibility": feasibility, "frozen": frozen_before, "skill_sha256": sha256_text(self.original),
            "leak_vocabulary": {k: sorted(v) for k, v in vocabulary.items() if k != "soft"}})

        skill_dir = self._write_skills("g0", self.original)
        parent = {"id": "g0", "text": self.original, "skill_dir": skill_dir,
                  "tune": self._evaluate("g0", "tune", self.tune, skill_dir),
                  "validate": self._evaluate("g0", "validate", self.val, skill_dir) if self.val else []}
        baseline = {"tune": F.summarize(parent["tune"], pricing),
                    "validate": F.summarize(parent["validate"], pricing) if self.val else None}
        broken = [f"{s.cell} sample {s.sample}: {s.error}" for s in parent["tune"] + parent["validate"] if s.error]
        expected = (len(self.tune) + len(self.val)) * len(self.runners) * cfg.samples
        if not broken and len(parent["tune"]) + len(parent["validate"]) < expected:
            broken = ["the baseline did not complete every replay"]
        self.archive.append("baseline", {**baseline, "errors": broken})
        self.log(f"improve g0: baseline objective {baseline['tune']['mean']}")
        g0 = parent

        history: list[dict] = []
        accepted: list[str] = []
        stop = "baseline_failed" if broken else "generations"
        waiting = False
        if cfg.selection == "holdout" and not broken:
            split = self._make_split(parent["tune"])
            self.archive.append("split", split)
            if not split["held_cells"]:
                stop, waiting = "waiting_for_evidence", True
                self.log("improve: fewer than two failing gold facts; nothing to judge an edit on until new failures are labelled")
            elif not split["feasible"]:
                stop, waiting = "too_few_replays", True
                self.log(f"improve: {cfg.samples} replays on {split['held_cells']} held cell(s) cannot reach p <= {cfg.alpha}")
        for gen in range(1, cfg.generations + 1):
            if broken or waiting:
                break
            if self.budget_stop:
                stop = "budget"
                break
            record = self._generation(gen, parent, history, vocabulary)
            nxt = record.pop("_next", None)
            halt = record.pop("stop", None)
            record["spent_usd"] = round(self.spent, 6)
            self.archive.append("candidate", record)
            history.append(self._history_entry(record))
            self.log(f"improve {record.get('id')}: {record['decision']} at {record['stage']} ({record['reason']})")
            if nxt:
                parent = nxt
                accepted.append(nxt["id"])
            else:
                self.rejected[record["stage"]] += 1
            if halt:
                stop = halt
                break

        best = self.out / "best"
        best.mkdir(exist_ok=True)
        (best / self.skill_name).write_text(parent["text"], encoding="utf-8", newline="\n")
        (best / "best.diff").write_text(unified(self.original, parent["text"], f"inquiry/skills/{self.skill_name}"),
                                        encoding="utf-8", newline="\n")
        # progress on cases that took no part in proposing or selecting
        measured = None
        if self.measure and accepted and not self.budget_stop:
            before = self._evaluate("g0", "measure", self.measure, g0["skill_dir"])
            after = self._evaluate(parent["id"], "measure", self.measure, parent["skill_dir"])
            if not any(s.error for s in before + after) and len(before) == len(after):
                c = F.compare(F.objectives(before, pricing), F.objectives(after, pricing))
                measured = {"baseline": self._mean(before), "final": self._mean(after), "gain": c.gain, "p_value": c.p_value}
            else:
                measured = {"errors": [f"{s.cell} sample {s.sample}: {s.error}" for s in before + after if s.error]}
            self.archive.append("measure", measured)
        held = None
        if self.split and self.keys.get("held") and g0["tune"] and parent["tune"]:
            on = lambda scores: F.objectives_on(scores, pricing, self.keys["held"])
            if on(g0["tune"]):
                held = {"baseline": mean(mean(v) for v in on(g0["tune"]).values()), "final": mean(mean(v) for v in on(parent["tune"]).values())}
        frozen_ok = self.frozen() == frozen_before
        final = F.summarize(parent["tune"], pricing) if parent["tune"] else {"mean": None, "cells": {}}
        summary = {
            "move": cfg.move, "stop_reason": stop, "best": parent["id"], "accepted": accepted,
            "rejected_by_stage": dict(self.rejected), "baseline_objective": baseline["tune"]["mean"],
            "final_objective": final["mean"], "final_cells": {c: v["mean"] for c, v in final["cells"].items()},
            "selection": cfg.selection, "split": self.split, "held_objective": held, "measure": measured,
            "unreviewed_gold": sorted(t.task.id for t in self.tasks.values() if t.unreviewed),
            "validated": bool(self.val), "confirmed": cfg.confirm, "alpha": cfg.alpha,
            "min_p": feasibility["min_p"], "commit_threshold": pricing.commit_threshold,
            "spent_usd": round(self.spent, 6), "calls_with_unknown_cost": self.unknown_costs,
            "frozen_ok": frozen_ok, "best_skill": str(best / self.skill_name), "best_diff": str(best / "best.diff"),
        }
        self.archive.append("final", summary)
        summary["archive_ok"] = self.archive.verify()
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary
