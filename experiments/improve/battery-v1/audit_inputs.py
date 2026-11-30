"""Audit and freeze this battery's inputs without making model calls.

Run from the repository root. A freeze manifest includes the actual source
packets as well as labels, code, protocol, rate card and all live move skills.
It contains no credentials or environment variables.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from inquiry.improve.fitness import Pricing, accepted_stances, stance_outcome
from inquiry.improve.tasks import load_tasks, prepare

BATTERY = Path(__file__).resolve().parent


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit() -> dict:
    protocol = json.loads((BATTERY / "protocol.json").read_text())
    tasks = load_tasks(BATTERY / "tasks", move="appraise", root=ROOT)
    expected = {name: split for split, names in protocol["splits"].items() for name in names}
    assert len(tasks) == len(expected) == 8, "the frozen protocol requires eight distinct cases"
    found_cases = {}
    report, files = [], {BATTERY / "protocol.json", ROOT / "experiments/pricing.json"}
    prices = Pricing()
    for task in tasks:
        case = task.run.parent.name
        assert case in expected and case not in found_cases, f"unexpected or duplicate case: {case}"
        assert task.split == expected[case], f"split mismatch: {case}"
        found_cases[case] = task.id
        prepared = prepare(task)
        assert prepared.unreviewed, f"synthetic AI gold must remain unreviewed: {case}"
        assert not prepared.inq.graph.validate_refs(), f"invalid graph: {case}"
        assert not prepared.inq.graph.evidence, f"pre-appraisal graph contains evidence: {case}"
        assert "synthetic" in prepared.source_text.lower(), f"source is not identified as synthetic: {case}"
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", prepared.source_text) if p.strip()]
        anchors, directional, neutral, neutral_scores = {}, Counter(), 0, []
        for fact in prepared.gold["items"]:
            patterns = [re.compile(p, re.I | re.S) for p in fact["match_all"]]
            hits = [i for i, paragraph in enumerate(paragraphs) if all(p.search(paragraph) for p in patterns)]
            assert len(hits) == 1, f"{case}/{fact['id']}: gold anchors match {len(hits)} source paragraphs"
            assert hits[0] not in anchors.values(), f"{case}/{fact['id']}: two gold facts share an anchor paragraph"
            anchors[fact["id"]] = hits[0]
            for expected_stance in fact["directions"].values():
                accepted = accepted_stances(expected_stance)
                for stance in ("for", "against"):
                    if accepted == [stance]:
                        directional[stance] += 1
                neutral += accepted == ["neutral"]
                outcome = stance_outcome(expected_stance, ["neutral"], True)
                neutral_scores.append(prices.price(outcome))
        assert directional["for"] and directional["against"] and neutral, f"missing controls: {case}"
        files.update({task.spec_path, task.gold, task.run / "inquiry.json", task.run / "sources/S1.txt"})
        if task.split == "measure":
            rubric = task.run.parent / "conclusion_gold.json"
            assert rubric.is_file(), f"missing downstream rubric: {case}"
            json.loads(rubric.read_text())
            files.add(rubric)
            assert len(prepared.inq.graph.issues) == 1, f"measure case must have one issue: {case}"
        report.append({
            "case": case, "task": task.id, "split": task.split,
            "claims": len(prepared.inq.graph.claims), "facts": len(prepared.gold["items"]),
            "pairs": len(neutral_scores), "strict_for_controls": directional["for"],
            "strict_against_controls": directional["against"], "strict_neutral_controls": neutral,
            "all_neutral_objective": sum(neutral_scores) / len(neutral_scores),
            "source_words": len(prepared.source_text.split()), "anchor_paragraphs": anchors,
        })
    files.update((ROOT / "inquiry").rglob("*.py"))
    files.update((ROOT / "inquiry/skills").glob("*.md"))
    files.update((BATTERY).glob("*.py"))
    files.update({ROOT / "inquiry/CURRICULUM.md", ROOT / "inquiry/improve/improver.md", ROOT / "pyproject.toml"})
    return {
        "protocol": protocol["id"], "cases": report,
        "hashes": {str(path.relative_to(ROOT)): digest(path) for path in sorted(files)},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--freeze", type=Path, help="write a new input manifest; refuse overwrite")
    group.add_argument("--verify", type=Path, help="verify every file in an existing manifest")
    args = parser.parse_args()
    if args.verify:
        manifest = json.loads(args.verify.read_text())
        changed = [name for name, expected in manifest["hashes"].items()
                   if not (ROOT / name).is_file() or digest(ROOT / name) != expected]
        print(json.dumps({"verified": not changed, "files": len(manifest["hashes"]), "changed": changed}, indent=2))
        return int(bool(changed))
    report = audit()
    if args.freeze:
        report.update(
            frozen_at=datetime.now(timezone.utc).isoformat(),
            git_head=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            git_tree=subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True).strip(),
        )
        args.freeze.parent.mkdir(parents=True, exist_ok=True)
        with args.freeze.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
    print(json.dumps({"cases": report["cases"], "input_files": len(report["hashes"]),
                      "manifest": str(args.freeze) if args.freeze else None}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
