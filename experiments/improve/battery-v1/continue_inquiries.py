"""Bounded Argue -> deterministic Evaluate -> Conclude after frozen MEASURE.

Reuses the improvement loop's appraised graphs and complete skill snapshots.
There is no retrieval, proposal, selection, critique, or final-answer feedback.
The separate conclusion_gold.json rubrics are deliberately never read here.
Run serially: inquiry.moves.SKILLS_DIR is process-global.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

# Also support direct invocation from the repository root without installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from inquiry import moves
from inquiry.experiment_budget import BudgetExceeded, ExperimentBudget, token_counts
from inquiry.improve.__main__ import _runner
from inquiry.improve.fitness import Pricing
from inquiry.improve.loop import Archive, Runner, sha256_file
from inquiry.improve.tasks import Prepared, evaluate, load_tasks, prepare, safe_name
from inquiry.replay_move import RecordingLLM, claim_fingerprint, fingerprint, load_run


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def measured_inputs(prepared: Prepared, directory: Path, skills: Path, label: str, n: int) -> dict[int, dict]:
    """Bind each graph to its frozen task, skill, provider, and replay number."""
    manifest = read_json(directory / "moves.json")
    provider, model = label.split(":", 1)
    expected = {"move": "appraise", "run_id": prepared.inq.id,
                "input_sha256": fingerprint(prepared.inq.model_dump()),
                "skill_sha256": sha256_file(skills / "appraise.md"), "provider": provider, "model": model}
    if any(manifest.get(key) != value for key, value in expected.items()):
        raise ValueError(f"MEASURE manifest does not match frozen task/skill/provider: {prepared.task.id}")
    samples = manifest.get("samples", [])
    if len({s["sample"] for s in samples}) != len(samples):
        raise ValueError("duplicate MEASURE sample numbers")
    inputs = {}
    for sample in samples:
        index = sample["sample"]
        if not isinstance(index, int) or index < 1:
            raise ValueError("invalid MEASURE sample number")
        if index > n:
            continue
        if sample.get("error") or sample.get("cost_usd") is None:
            inputs[index] = {"error": "upstream_appraisal_error_or_unknown_cost"}
            continue
        relative = Path(f"sample-{index:03d}/inquiry.json")
        if sample.get("graph", "").replace("\\", "/") != relative.as_posix():
            raise ValueError("MEASURE graph does not match its replay number")
        path = directory / relative
        inq, _ = load_run(path)
        if (fingerprint(inq.model_dump()) != sample.get("graph_sha256")
                or inq.id != prepared.inq.id or inq.question != prepared.inq.question
                or claim_fingerprint(inq) != claim_fingerprint(prepared.inq)
                or inq.graph.validate_refs() or not sample.get("references_valid")):
            raise ValueError(f"MEASURE graph identity, hash, claims, or references differ: {prepared.task.id}/{index}")
        inputs[index] = {"path": path, "inq": inq, "sha256": sample["graph_sha256"]}
    return inputs


def continue_one(item: dict, skills: Path, runner: Runner, budget: ExperimentBudget,
                 out: Path, max_output_tokens: int) -> dict:
    """Continue exactly one measured graph; retain partial results on any error."""
    out.mkdir(parents=True, exist_ok=False)
    inq = item["inq"].model_copy(deep=True)
    (out / "input-inquiry.json").write_text(inq.model_dump_json(indent=2), encoding="utf-8")
    old_skills, llm, error, summaries = moves.SKILLS_DIR, None, None, {}
    stage, started = "factory", time.monotonic()
    try:
        moves.SKILLS_DIR = skills.resolve()
        llm = RecordingLLM(runner.factory(), runner.rate, budget, max_output_tokens=max_output_tokens)
        stage = "initial_evaluate"
        moves.evaluate_move(inq)
        stage = "argue"
        summaries[stage] = moves.argue(inq, llm)
        stage = "evaluate"
        ev = moves.evaluate_move(inq)
        summaries[stage] = {"accepted": ev.issues, "flags": [f.model_dump() for f in ev.flags],
                            "converged": ev.converged}
        stage = "conclude"
        summaries[stage] = moves.conclude(inq, llm)
        stage = "complete"
    except Exception as exc:
        # Provider exception text may contain request details. Retain only safe metadata.
        error = {"type": type(exc).__name__, "stage": stage, "status": getattr(exc, "status_code", None)}
        if isinstance(exc, BudgetExceeded):
            error["reason"] = "preflight_budget_limit_no_request_sent"
    finally:
        moves.SKILLS_DIR = old_skills
    calls, usage = (llm.calls, llm.usage) if llm else ([], [])
    inq.llm_usage = list(usage)
    if llm:
        inq.llm_config["continuation"] = {"provider": llm.provider, "model": llm.model, "effort": llm.effort}
    costs = [c["cost_usd"] for c in calls]
    counts = [token_counts(u, runner.rate.get("input_includes_cache", False)) for u in usage]
    references_valid = not inq.graph.validate_refs()
    ev = inq.evaluation
    result = {"status": "complete" if not error and references_valid and all(c is not None for c in costs) else "incomplete",
              "error": error, "input_graph": str(item["path"]), "input_graph_sha256": item["sha256"],
              "graph": str(out / "inquiry.json"), "graph_sha256": fingerprint(inq.model_dump()),
              "responses": str(out / "responses.json"), "references_valid": references_valid,
              "api_calls": len(calls), "cost_usd": sum(costs) if all(c is not None for c in costs) else None,
              "tokens_in": sum(sum(c[:3]) for c in counts), "tokens_out": sum(c[3] for c in counts),
              "seconds": round(time.monotonic() - started, 2), "move_summaries": summaries,
              "main_claims": [{"id": c.id, "text": c.text, "live": c.live, "answers_issue": c.answers_issue,
                               "status": ev.status(c.id) if ev else None,
                               "label": ev.claims[c.id].label if ev and c.id in ev.claims else None}
                              for c in inq.main_claims()],
              "conclusion": inq.conclusion.model_dump() if inq.conclusion else None}
    (out / "inquiry.json").write_text(inq.model_dump_json(indent=2), encoding="utf-8")
    write_json(out / "responses.json", calls)
    write_json(out / "result.json", result)
    return result


def run(loop_out: Path, tasks_dir: Path, runner: Runner, budget: ExperimentBudget, out: Path, *,
        root: Path = Path("."), n: int = 3, max_output_tokens: int = 16000,
        complete_baseline_measure: bool = False) -> dict:
    if n < 1 or max_output_tokens < 1 or not runner.rate:
        raise ValueError("positive sample/token limits and a price card are required")
    loop_out, out = loop_out.resolve(), out.resolve()
    summary = read_json(loop_out / "summary.json")
    archive = Archive(loop_out / "archive.jsonl")
    events = archive.events()
    if not archive.verify() or not summary.get("frozen_ok") or not summary.get("archive_ok"):
        raise ValueError("improvement archive/frozen invariants did not pass")
    if not events or events[-1]["kind"] != "final":
        raise ValueError("candidate selection has not been frozen")
    if any(events[-1]["data"].get(k) != summary.get(k) for k in ("accepted", "best", "frozen_ok")):
        raise ValueError("summary does not match archived frozen selection")
    config = events[0]["data"]
    if config.get("move") != "appraise" or runner.label not in config.get("runners", []):
        raise ValueError("continuation requires this provider's Appraise improvement run")
    prepared = [prepare(t) for t in load_tasks(tasks_dir, "appraise", root) if t.split == "measure"]
    if not prepared or set(config["measure"]) != {p.task.id for p in prepared}:
        raise ValueError("MEASURE tasks differ from the frozen loop")
    if n > config["samples"]:
        raise ValueError("cannot request more continuations than frozen appraisal replays")
    frozen = config["frozen"]
    for p in prepared:
        if (p.gold_sha256 != frozen[f"gold:{p.task.id}"]
                or sha256_file(p.task.spec_path) != frozen[f"task:{p.task.id}"]):
            raise ValueError("MEASURE task/gold changed after selection")
    package = Path(moves.__file__).parent
    for name in ("moves.py", "argument/evaluate.py", "argument/schemes.py"):
        if sha256_file(package / name) != frozen[f"code:{name}"]:
            raise ValueError("downstream implementation changed after selection")
    accepted = bool(summary["accepted"])
    if (accepted and summary["best"] not in summary["accepted"]) or (not accepted and summary["best"] != "g0"):
        raise ValueError("selected candidate is inconsistent with accepted candidates")
    conditions = {"original": "g0", **({"selected": summary["best"]} if accepted else {})}
    snapshots = {role: loop_out / "candidates" / candidate / "skills" for role, candidate in conditions.items()}
    for role, skills in snapshots.items():
        for name in ("argue.md", "conclude.md"):
            if sha256_file(skills / name) != frozen[f"skill:{name}"]:
                raise ValueError(f"{role} downstream skill changed: {name}")
    if sha256_file(snapshots["original"] / "appraise.md") != config["skill_sha256"]:
        raise ValueError("original Appraise snapshot changed")
    if accepted:
        selection = next((e["data"] for e in reversed(events) if e["kind"] == "candidate"
                          and e["data"].get("id") == summary["best"] and e["data"].get("decision") == "accepted"), None)
        if (not selection or sha256_file(snapshots["selected"] / "appraise.md") != selection["skill_sha256"]
                or sha256_file(loop_out / "best/appraise.md") != selection["skill_sha256"]):
            raise ValueError("selected Appraise snapshot differs from archived frozen selection")

    out.mkdir(parents=True, exist_ok=False)
    before = budget.status()
    report = {"scope": "bounded Argue/Evaluate/Conclude on frozen MEASURE appraisal outputs; no retrieval",
              "comparison": "original_vs_selected" if accepted else "diagnostic_original_only_no_accepted_edit",
              "selection_frozen": True, "selection_uses_final_answers": False,
              "conclusion_gold_read": False, "loop": str(loop_out), "loop_archive_sha256": sha256_file(archive.path),
              "provider": runner.label, "conditions": conditions, "samples_per_case": n,
              "tasks": [p.task.id for p in prepared], "max_output_tokens": max_output_tokens,
              "baseline_measure_fallback_authorized": complete_baseline_measure,
              "budget_limits_usd": budget.limits, "budget_start_spent": before["spent"],
              "downstream_skills": {r: {name: sha256_file(s / name) for name in ("argue.md", "conclude.md")}
                                    for r, s in snapshots.items()},
              "baseline_measure": [], "samples": [], "input_problems": [], "status": "running"}
    write_json(out / "continuation.json", report)
    inputs, halt = {}, None
    for p in prepared:
        for role, candidate in conditions.items():
            cell = f"{p.task.id}@{safe_name(runner.label)}"
            directory = loop_out / "candidates" / candidate / "measure" / cell
            if not directory.exists() and not accepted and complete_baseline_measure and not halt:
                # Explicit baseline-only fallback: never reappraise a completed graph
                # or fill in missing selected measurements after a budget stop.
                directory = out / "baseline-measure" / cell
                try:
                    scores = evaluate(p, runner.label, runner.factory, directory, n=n, skill_dir=snapshots[role],
                                      rate=runner.rate, budget=budget, max_output_tokens=max_output_tokens)
                    write_json(directory / "scores.json", [s.to_dict(Pricing(**config["pricing"])) for s in scores])
                    report["baseline_measure"].append({"task": p.task.id, "directory": str(directory),
                                                       "completed": sum(not s.error for s in scores)})
                    if any(s.error or s.metrics.get("cost_usd") is None for s in scores) or len(scores) < n:
                        halt = "baseline_appraisal_incomplete"
                except Exception as exc:
                    halt = "baseline_appraisal_failed"
                    report["input_problems"].append({"task": p.task.id, "condition": role,
                                                       "error": {"type": type(exc).__name__}})
            if (directory / "moves.json").exists():
                try:
                    inputs[p.task.id, role] = measured_inputs(p, directory, snapshots[role], runner.label, n)
                except (ValueError, KeyError, OSError) as exc:
                    report["input_problems"].append({"task": p.task.id, "condition": role,
                                                       "error": {"type": type(exc).__name__, "reason": "input_validation_failed"}})
            else:
                report["input_problems"].append({"task": p.task.id, "condition": role, "error": "missing_measure_manifest"})
            write_json(out / "continuation.json", report)

    # Interleave replay numbers and cases; every request remains serial.
    for index in range(1, n + 1):
        for p in prepared:
            for role in conditions:
                identity = {"task": p.task.id, "condition": role, "sample": index}
                item = inputs.get((p.task.id, role), {}).get(index)
                if halt or not item or item.get("error"):
                    result = {"status": "not_run", "reason": halt or (item or {}).get("error", "missing_measure_sample")}
                else:
                    sample_out = out / "samples" / p.task.id / role / f"sample-{index:03d}"
                    result = continue_one(item, snapshots[role], runner, budget, sample_out, max_output_tokens)
                    if result["status"] != "complete":
                        halt = "continuation_incomplete"
                    print(f"continue {p.task.id} {role} {index}/{n}: {result['status']}; calls={result['api_calls']}", flush=True)
                report["samples"].append({**identity, **result})
                write_json(out / "continuation.json", report)
    after = budget.status()
    new_calls = after["calls"][len(before["calls"]):]
    report.update(status="complete" if all(s["status"] == "complete" for s in report["samples"])
                  and not report["input_problems"] and not after["pending"]
                  and not any(c["cost_usd"] is None for c in new_calls) else "incomplete",
                  halt_reason=halt, completed=sum(s["status"] == "complete" for s in report["samples"]),
                  requested=n * len(prepared) * len(conditions), additional_api_calls=len(new_calls),
                  cost_usd=sum(c["cost_usd"] for c in new_calls) if all(c["cost_usd"] is not None for c in new_calls) else None,
                  budget_debit_usd={p: after["spent"].get(p, 0) - before["spent"].get(p, 0) for p in budget.limits},
                  budget_end_spent=after["spent"], pending_reservations=len(after["pending"]),
                  calls_with_unknown_cost=sum(c["cost_usd"] is None for c in new_calls))
    report["complete_pairs"] = sum(all(any(s["task"] == p.task.id and s["sample"] == i
        and s["condition"] == role and s["status"] == "complete" for s in report["samples"])
        for role in conditions) for p in prepared for i in range(1, n + 1)) if accepted else 0
    write_json(out / "continuation.json", report)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loop", type=Path, required=True)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--provider", default="anthropic:claude-sonnet-5-5")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--pricing", type=Path, default=Path("experiments/pricing.json"))
    parser.add_argument("--budget-file", type=Path, required=True)
    parser.add_argument("--anthropic-budget", type=float, required=True, help="Cumulative shared-ledger USD limit, not a new allowance")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--samples", "-n", type=int, default=3)
    parser.add_argument("--max-output-tokens", type=int, default=16000)
    parser.add_argument("--complete-baseline-measure", action="store_true")
    args = parser.parse_args(argv)
    if not args.provider.startswith("anthropic:") or args.anthropic_budget <= 0:
        parser.error("this bounded battery requires an Anthropic provider and positive cumulative budget")
    runner = _runner(args.provider, args.effort, read_json(args.pricing), parser)
    budget = ExperimentBudget(args.budget_file, {"anthropic": args.anthropic_budget})
    result = run(args.loop, args.tasks, runner, budget, args.out, root=args.root, n=args.samples,
                 max_output_tokens=args.max_output_tokens, complete_baseline_measure=args.complete_baseline_measure)
    print(json.dumps({k: result[k] for k in ("status", "comparison", "completed", "requested", "additional_api_calls", "cost_usd")}))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
