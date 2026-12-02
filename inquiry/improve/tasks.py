"""
Tasks: what a candidate skill text is evaluated on.

A task names a move, a saved run to project the pre-move state from, the gold
labels to score against, and a split. `tune` tasks are diagnosed and shown to
the improver. `validate` tasks are never shown; a candidate must not regress
on them. `measure` tasks take no part in proposing or selecting: they are
replayed once the loop has finished, to report progress on cases it never
used. Held-out bench questions are none of these: the loop does not read them.

Evaluation reuses `replay_move.run_samples`, so one evaluation is n replays
of one move on a deterministic projection, with no retrieval, under the
shared experiment budget.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Optional

from .. import moves
from ..llm import LLM
from ..replay_move import apply_evidence_map, load_run, local_source_text, reconstruct_pre_move, run_samples
from ..state import Inquiry
from .fitness import SampleScore, score_appraise_directions, score_verdicts

SCORERS = ("appraise_directions", "verdicts")
SPLITS = ("tune", "validate", "measure")


@dataclass
class Task:
    id: str
    move: str
    run: Path
    gold: Path
    scorer: str = "appraise_directions"
    split: str = "tune"
    source: Optional[str] = None
    claims_from: Optional[Path] = None
    source_root: Optional[Path] = None
    evidence_map: Optional[Path] = None
    split_ok: list[str] = field(default_factory=list)
    banned_terms: list[str] = field(default_factory=list)
    unstated_neutral: bool = True    # an extracted fact given no stance toward a claim counts as neutral toward it
    spec_path: Optional[Path] = None

    def __post_init__(self) -> None:
        # IDs become directory names and are embedded in task:pair and task@runner keys.
        if not isinstance(self.id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", self.id):
            raise ValueError("task id must start with a letter or number and contain only letters, numbers, '.', '_' or '-'")


@dataclass
class Prepared:
    task: Task
    inq: Inquiry
    preparation: dict
    source_text: str
    gold: dict
    gold_sha256: str
    unreviewed: bool = False     # the gold file says `"reviewed": false`: a draft, not yet a standard

    def material(self) -> list[str]:
        """Text that identifies this task's subject; an edit that repeats it has leaked the tuning material."""
        g = self.inq.graph
        out = [self.inq.question] + [c.text for c in g.claims] + [i.text for i in g.issues] + [s.title for s in g.sources]
        for item in self.gold.get("items", []):
            out.append(item.get("text", ""))
            out.extend(item.get("match_all", []))
            out.append(item.get("match", ""))
        return [t for t in out if t]


def _path(value: Any, base: Path) -> Optional[Path]:
    return (base / value) if value else None


def load_tasks(path: Path | str, move: Optional[str] = None, root: Path | str = ".") -> list[Task]:
    """Read one task file or every *.json in a directory. Paths inside a spec are relative to `root`."""
    path, root = Path(path), Path(root)
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    tasks = []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        for spec in data if isinstance(data, list) else [data]:
            unknown = set(spec) - {"id", "move", "run", "gold", "scorer", "split", "source", "claims_from",
                                   "source_root", "evidence_map", "split_ok", "banned_terms", "unstated_neutral", "notes"}
            if unknown:
                raise ValueError(f"{f}: unknown task fields {sorted(unknown)}")
            t = Task(id=spec["id"], move=spec["move"], run=root / spec["run"], gold=root / spec["gold"],
                     scorer=spec.get("scorer", "appraise_directions"), split=spec.get("split", "tune"),
                     source=spec.get("source"), claims_from=_path(spec.get("claims_from"), root),
                     source_root=_path(spec.get("source_root"), root), evidence_map=_path(spec.get("evidence_map"), root),
                     split_ok=list(spec.get("split_ok", [])), banned_terms=list(spec.get("banned_terms", [])),
                     unstated_neutral=bool(spec.get("unstated_neutral", True)), spec_path=f)
            if t.scorer not in SCORERS:
                raise ValueError(f"{f}: scorer must be one of {SCORERS}")
            if t.split not in SPLITS:
                raise ValueError(f"{f}: split must be one of {SPLITS}; held-out questions are not tasks")
            if t.scorer == "appraise_directions" and (t.move != "appraise" or not t.source):
                raise ValueError(f"{f}: appraise_directions needs move=appraise and a source id")
            if move is None or t.move == move:
                tasks.append(t)
    if len({t.id for t in tasks}) != len(tasks):
        raise ValueError("task ids must be unique")
    return tasks


def prepare(task: Task) -> Prepared:
    """Build the frozen pre-move state. No model call, no retrieval."""
    final, run_dir = load_run(task.run)
    other = load_run(task.claims_from)[0] if task.claims_from else None
    inq, preparation = reconstruct_pre_move(final, task.move, claims_from=other, source_id=task.source)
    if task.evidence_map:
        apply_evidence_map(inq, json.loads(task.evidence_map.read_text(encoding="utf-8")))
        preparation["requires_evidence_map"] = False
    if preparation.get("requires_evidence_map"):
        raise ValueError(f"task {task.id}: changed claims need a reviewed evidence_map before any request is made")
    text = local_source_text(run_dir, final, task.source, task.source_root) if task.move == "appraise" else ""
    raw = task.gold.read_bytes()
    gold = json.loads(raw.decode("utf-8"))
    if not gold.get("items"):
        raise ValueError(f"task {task.id}: gold has no items")
    if len({item["id"] for item in gold["items"]}) != len(gold["items"]):
        raise ValueError(f"task {task.id}: gold item ids must be unique")
    if task.scorer == "appraise_directions":
        known = {c.id for c in inq.graph.claims}
        strays = sorted({cid for item in gold["items"] for cid in item.get("directions", {}) if cid not in known})
        if strays:
            raise ValueError(f"task {task.id}: gold names claims the prepared graph does not hold: {strays}")
        from .fitness import accepted_stances
        odd = sorted({str(v) for item in gold["items"] for v in item.get("directions", {}).values()
                      if not accepted_stances(v) or set(accepted_stances(v)) - {"for", "against", "neutral"}})
        if odd:
            raise ValueError(f"task {task.id}: gold directions must be for, against, neutral, or a list of those: {odd}")
    return Prepared(task=task, inq=inq, preparation=preparation, source_text=text, gold=gold,
                    gold_sha256=hashlib.sha256(raw).hexdigest(), unreviewed=gold.get("reviewed") is False)


def safe_name(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-")


def score_sample(prepared: Prepared, inq: Inquiry) -> dict[str, Any]:
    task = prepared.task
    if task.scorer == "appraise_directions":
        return score_appraise_directions(prepared.gold, inq, task.source, task.split_ok, task.unstated_neutral)
    return score_verdicts(prepared.gold, inq, moves.evaluate_move(inq))


def evaluate(prepared: Prepared, label: str, factory: Callable[[], LLM], out: Path, *, n: int,
             skill_dir: Optional[Path] = None, rate: Optional[dict] = None, budget=None,
             max_output_tokens: int = 16000) -> list[SampleScore]:
    """Replay the task's move n times under `skill_dir` and score every sample against gold."""
    task = prepared.task
    manifest = run_samples(prepared.inq, task.move, factory, out, n=n, skill_dir=skill_dir, rate=rate, budget=budget,
                           max_output_tokens=max_output_tokens, source_id=task.source,
                           source_text=prepared.source_text, preparation=prepared.preparation)
    cell, scores = f"{task.id}@{label}", []
    for sample in manifest["samples"]:
        summary = sample.get("move_summary") or {}
        metrics = {"cost_usd": sample["cost_usd"], "tokens_in": sample["tokens_in"], "tokens_out": sample["tokens_out"],
                   "api_calls": sample["api_calls"], "skill_sha256": manifest.get("skill_sha256", "")}
        if "quote_verified" in sample["metrics"]:
            metrics["quote_verified"] = sample["metrics"]["quote_verified"]
            metrics["evidence"] = sample["metrics"]["evidence"]
            metrics["quotes_dropped"] = sum(r.get("attempt") == 2 for r in summary.get("rejected_quotes", []))
        error = sample["error"] or ("" if sample["references_valid"] else "invalid references in the sample graph")
        if error:
            scores.append(SampleScore(task.id, cell, sample["sample"], [], error=error, metrics=metrics))
            continue
        inq, _ = load_run(out / Path(sample["graph"].replace("\\", "/")))
        scored = score_sample(prepared, inq)
        metrics["split_matches"] = scored["split_matches"]
        scores.append(SampleScore(task.id, cell, sample["sample"], scored["pairs"], scored["facts_found"],
                                  scored["facts_total"], scored["required_missing"], metrics=metrics))
    return scores
