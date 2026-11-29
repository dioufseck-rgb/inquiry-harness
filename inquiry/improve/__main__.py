"""
Improve one move's skill text against gold-labelled tasks.

    python -m inquiry.improve check  --tasks experiments/improve/tasks --move appraise
    python -m inquiry.improve run    --tasks experiments/improve/tasks --move appraise \
        --provider openai:gpt-6.1-sol --provider anthropic:claude-sonnet-5-5 \
        --improver anthropic:claude-sonnet-5-5 --out runs/improve/appraise-001
    python -m inquiry.improve verify --run runs/improve/appraise-001

`check` makes no model call: it prepares every task, reports what the loop
would spend its replays on, and says whether the chosen number of replays can
reach the chosen alpha at all. `run` writes only under --out. `verify`
recomputes the archive's hash chain.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ..experiment_budget import ExperimentBudget
from . import fitness as F
from .loop import Archive, ImprovementLoop, LoopConfig, Runner
from .tasks import load_tasks, prepare


def _runner(spec: str, effort: str, card: dict, parser: argparse.ArgumentParser) -> Runner:
    if ":" not in spec:
        parser.error("providers are written provider:model")
    provider, model = spec.split(":", 1)
    if provider not in ("anthropic", "openai"):
        parser.error("provider must be anthropic or openai")
    rate = card["models"].get(spec)
    if rate is None:
        parser.error(f"{spec} has no verified rate card in the pricing file; add one before making requests")

    def factory():
        from ..llm import AnthropicLLM, OpenAILLM
        llm = AnthropicLLM(model, effort=effort) if provider == "anthropic" else OpenAILLM(model, reasoning_effort=effort)
        llm.client = llm.client.with_options(max_retries=0)
        return llm
    return Runner(label=spec, factory=factory, rate=rate)


def _config(args) -> LoopConfig:
    return LoopConfig(move=args.move, generations=args.generations, samples=args.samples, alpha=args.alpha,
                      min_gain=args.min_gain, confirm=not args.no_confirm, selection=args.selection, seed=args.seed,
                      pricing=F.Pricing(undercall=args.undercall, overcall=args.overcall),
                      max_growth=args.max_growth, max_changed_lines=args.max_changed_lines)


def _prepared(args, parser):
    tasks = load_tasks(args.tasks, move=args.move)
    if not tasks:
        parser.error(f"no task for move {args.move} under {args.tasks}")
    try:
        return [prepare(t) for t in tasks]
    except FileNotFoundError as exc:
        parser.error(f"a task input is missing on this machine: {exc}")


def check(args, parser) -> int:
    prepared = _prepared(args, parser)
    providers = args.provider or ["<provider>"]
    loop = ImprovementLoop(_config(args), prepared, [Runner(p, lambda: None) for p in providers],
                           Runner(args.improver or providers[0], lambda: None), args.out or Path("runs/improve/_check"))
    feasibility, vocabulary = loop.feasibility(), loop.vocabulary()
    cells = len(providers)
    per_candidate = len(loop.tune) * cells * args.samples * (1 if args.no_confirm else 3) + len(loop.val) * cells * args.samples
    report = {
        "move": args.move, "skill_sha256": loop.frozen()[f"skill:{args.move}.md"],
        "tasks": [{"id": p.task.id, "split": p.task.split, "scorer": p.task.scorer, "gold_items": len(p.gold["items"]),
                   "gold_reviewed": not p.unreviewed,
                   "gold_pairs": sum(len(i.get("directions", {})) or 1 for i in p.gold["items"]),
                   "gold_sha256": p.gold_sha256, "source_chars": len(p.source_text)} for p in prepared],
        "validated": bool(loop.val), "measured": bool(loop.measure), "selection": args.selection, "feasibility": feasibility,
        "commit_threshold": round(loop.config.pricing.commit_threshold, 3),
        "replays": {"baseline": (len(loop.tune) + len(loop.val)) * cells * args.samples,
                    "per_candidate_at_most": per_candidate, "improver_calls_per_generation_at_most": 2,
                    "measure_at_end": 2 * len(loop.measure) * cells * args.samples},
        "leak_vocabulary": {k: len(v) for k, v in vocabulary.items()},
    }
    print(json.dumps(report, indent=2))
    drafts = [p.task.id for p in prepared if p.unreviewed]
    if drafts:
        print(f"note: the gold for {', '.join(drafts)} is marked unreviewed. `run` refuses it without --allow-unreviewed.", file=sys.stderr)
    if not loop.val:
        print("note: no validate task. An accepted edit is tuned and confirmed on the same inputs; treat it as a "
              "hypothesis until it holds on a task the improver never saw.", file=sys.stderr)
    return 0 if feasibility["feasible"] else 1


def run(args, parser) -> int:
    if not args.provider:
        parser.error("run needs at least one --provider")
    if not args.out:
        parser.error("run needs --out")
    prepared = _prepared(args, parser)
    drafts = [p.task.id for p in prepared if p.unreviewed]
    if drafts and not args.allow_unreviewed:
        parser.error(f"the gold for {', '.join(drafts)} is marked unreviewed. The loop tunes toward its labels: review them and "
                     "set `reviewed` to true, or pass --allow-unreviewed for a trial run.")
    from dotenv import load_dotenv
    load_dotenv(args.env_file)
    card = json.loads(args.pricing.read_text(encoding="utf-8"))
    runners = [_runner(p, args.effort, card, parser) for p in args.provider]
    improver = _runner(args.improver or args.provider[0], args.improver_effort, card, parser)
    budget = ExperimentBudget(args.budget_file, {"anthropic": args.anthropic_budget, "openai": args.openai_budget},
                              {"anthropic": args.opus_reserve})
    loop = ImprovementLoop(_config(args), prepared, runners, improver, args.out, budget=budget)
    summary = loop.run()
    print(json.dumps(summary, indent=2))
    completed = summary["stop_reason"] in {"generations", "no_failures", "waiting_for_evidence", "budget"}
    return 0 if completed and summary["frozen_ok"] and summary["archive_ok"] else 1


def verify(args, parser) -> int:
    archive = Archive(args.run / "archive.jsonl")
    events = archive.events()
    ok = bool(events) and archive.verify()
    kinds = [e["kind"] for e in events]
    print(json.dumps({"events": len(events), "candidates": kinds.count("candidate"), "chain_ok": ok,
                      "finished": "final" in kinds}, indent=2))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m inquiry.improve", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "run"):
        p = sub.add_parser(name)
        p.add_argument("--tasks", type=Path, required=True, help="a task file or a directory of task files")
        p.add_argument("--move", required=True)
        p.add_argument("--provider", action="append", default=[], help="provider:model the move is replayed on; repeatable")
        p.add_argument("--improver", help="provider:model that proposes edits; defaults to the first --provider")
        p.add_argument("--out", type=Path)
        p.add_argument("--generations", type=int, default=3)
        p.add_argument("--samples", type=int, default=3)
        p.add_argument("--alpha", type=float, default=0.05)
        p.add_argument("--min-gain", type=float, default=0.0)
        p.add_argument("--no-confirm", action="store_true", help="skip the replication of a selected gain on fresh replays")
        p.add_argument("--selection", choices=("holdout", "whole"), default="holdout",
                       help="holdout: the improver sees half the failing gold facts and the edit is judged on the rest")
        p.add_argument("--seed", type=int, default=0, help="seed of the shown/held split")
        p.add_argument("--allow-unreviewed", action="store_true", help="run on gold marked `reviewed: false`")
        p.add_argument("--undercall", type=float, default=-0.5)
        p.add_argument("--overcall", type=float, default=-2.0)
        p.add_argument("--max-growth", type=float, default=1.3)
        p.add_argument("--max-changed-lines", type=int, default=30)
        p.add_argument("--effort", default="medium")
        p.add_argument("--improver-effort", default="medium")
        p.add_argument("--env-file", type=Path, default=Path.cwd() / ".env")
        p.add_argument("--pricing", type=Path, default=Path("experiments/pricing.json"))
        p.add_argument("--budget-file", type=Path, default=Path("experiments/budget.json"))
        p.add_argument("--anthropic-budget", type=float, default=50.0)
        p.add_argument("--openai-budget", type=float, default=16.0)
        p.add_argument("--opus-reserve", type=float, default=20.0)
    v = sub.add_parser("verify")
    v.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    return {"check": check, "run": run, "verify": verify}[args.command](args, parser)


if __name__ == "__main__":
    sys.exit(main())
