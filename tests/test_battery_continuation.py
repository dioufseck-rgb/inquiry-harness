"""Input identity, gold separation, and spending gates for bounded continuation."""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

from inquiry import moves
from inquiry.experiment_budget import ExperimentBudget
from inquiry.improve.loop import Archive, ImprovementLoop, LoopConfig, Runner, sha256_file
from inquiry.improve.tasks import evaluate, load_tasks, prepare
from inquiry.llm import FakeLLM
from inquiry.state import Inquiry


SPEC = importlib.util.spec_from_file_location(
    "battery_continuation", Path(__file__).resolve().parents[1] / "experiments/improve/battery-v1/continue_inquiries.py")
continuation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(continuation)
RATE = {"input": 1, "cached_input": 1, "cache_write": 1, "output": 1}


@pytest.fixture
def frozen_loop(tmp_path):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    for split in ("tune", "measure"):
        directory = tmp_path / split
        (directory / "sources").mkdir(parents=True)
        inq = Inquiry(id=split, question=f"Did the {split} value rise?")
        q = inq.graph.add_issue(inq.question)
        inq.graph.add_claim("The value rose", issue_id=q.id)
        inq.graph.add_source(url="https://example.invalid/record", title="Record")
        (directory / "inquiry.json").write_text(inq.model_dump_json())
        (directory / "sources/S1.txt").write_text("The value rose.")
        continuation.write_json(directory / "gold.json", {"policy": "APPRAISAL_GOLD_SENTINEL", "items": [
            {"id": "G1", "text": "The value rose", "match_all": ["The value rose"], "directions": {"C1": "for"}}]})
        continuation.write_json(directory / "conclusion_gold.json", {"secret": "CONCLUSION_GOLD_SENTINEL"})
        continuation.write_json(tasks / f"{split}.json", {"id": split, "move": "appraise", "split": split,
            "run": str(directory), "gold": str(directory / "gold.json"), "source": "S1"})
    handles = []

    def factory():
        llm = FakeLLM({"appraise": {"kind": "primary", "evidence": [{"text": "The value rose",
            "quote": "The value rose.", "bears_on": {"C1": "for"}}]},
            "argue": {}, "conclude": {"answer": "The record reports a rise; causal attribution remains unresolved."}})
        handles.append(llm)
        return llm

    runner = Runner("fake:fake", factory, RATE)
    budget = ExperimentBudget(tmp_path / "budget.json", {"fake": 1})
    prepared = [prepare(t) for t in load_tasks(tasks)]
    loop = tmp_path / "loop"
    summary = ImprovementLoop(LoopConfig("appraise", generations=0, samples=1, alpha=.5,
                                        selection="whole", confirm=False), prepared, [runner], runner,
                              loop, budget=budget, log=lambda _: None).run()
    assert not summary["accepted"] and summary["measure"] is None
    return loop, tasks, runner, budget, handles


def test_baseline_fallback_is_diagnostic_and_gold_never_enters_prompts(frozen_loop, tmp_path):
    loop, tasks, runner, budget, handles = frozen_loop
    original_skills = moves.SKILLS_DIR
    result = continuation.run(loop, tasks, runner, budget, tmp_path / "continuation", n=1,
                              complete_baseline_measure=True)
    assert result["status"] == "complete" and result["completed"] == 1
    assert result["comparison"] == "diagnostic_original_only_no_accepted_edit"
    assert result["conditions"] == {"original": "g0"} and result["complete_pairs"] == 0
    assert result["additional_api_calls"] == 3  # one Appraise, one Argue, one Conclude
    assert result["samples"][0]["conclusion"]["answer"].startswith("The record")
    assert moves.SKILLS_DIR == original_skills
    prompts = "\n".join(system + user for llm in handles for system, user in llm.calls)
    assert "APPRAISAL_GOLD_SENTINEL" not in prompts and "CONCLUSION_GOLD_SENTINEL" not in prompts


def test_missing_measure_without_fallback_makes_no_calls(frozen_loop, tmp_path):
    loop, tasks, runner, budget, handles = frozen_loop
    count = len(handles)
    result = continuation.run(loop, tasks, runner, budget, tmp_path / "no-fallback", n=1)
    assert result["status"] == "incomplete" and result["completed"] == 0
    assert result["samples"][0]["reason"] == "missing_measure_sample"
    assert result["additional_api_calls"] == 0 and len(handles) == count


def test_accepted_candidate_reuses_both_measure_graphs(frozen_loop, tmp_path):
    loop, tasks, runner, budget, handles = frozen_loop
    selected = loop / "candidates/g1/skills"
    shutil.copytree(loop / "candidates/g0/skills", selected)
    appraise = selected / "appraise.md"
    appraise.write_text(appraise.read_text() + "\n<!-- Test-only frozen candidate. -->\n")
    shutil.copy2(appraise, loop / "best/appraise.md")
    archive = Archive(loop / "archive.jsonl")
    events = archive.events()
    archive.path.unlink()
    for event in events[:-1]:
        archive.append(event["kind"], event["data"])
    archive.append("candidate", {"id": "g1", "decision": "accepted", "skill_sha256": sha256_file(appraise)})
    summary = continuation.read_json(loop / "summary.json")
    summary.update(accepted=["g1"], best="g1")
    archive.append("final", summary)
    continuation.write_json(loop / "summary.json", summary)
    prepared = prepare(next(t for t in load_tasks(tasks) if t.split == "measure"))
    before = {}
    for candidate in ("g0", "g1"):
        directory = loop / "candidates" / candidate / "measure/measure@fake-fake"
        evaluate(prepared, runner.label, runner.factory, directory, n=1,
                 skill_dir=loop / "candidates" / candidate / "skills", rate=RATE, budget=budget)
        path = directory / "sample-001/inquiry.json"
        before[path] = path.read_bytes()
    handle_count = len(handles)
    result = continuation.run(loop, tasks, runner, budget, tmp_path / "comparison", n=1,
                              complete_baseline_measure=True)
    assert result["status"] == "complete" and result["comparison"] == "original_vs_selected"
    assert result["complete_pairs"] == 1 and result["additional_api_calls"] == 4
    assert result["baseline_measure"] == []
    assert all("# SKILL: appraise" not in system for llm in handles[handle_count:] for system, _ in llm.calls)
    assert all(path.read_bytes() == content for path, content in before.items())
    appraise.write_text(appraise.read_text() + "\n<!-- Changed after selection. -->\n")
    shutil.copy2(appraise, loop / "best/appraise.md")
    handle_count = len(handles)
    with pytest.raises(ValueError, match="archived frozen selection"):
        continuation.run(loop, tasks, runner, budget, tmp_path / "tampered", n=1)
    assert len(handles) == handle_count and not (tmp_path / "tampered").exists()


def test_mismatched_sample_or_case_graph_is_rejected(frozen_loop, tmp_path):
    loop, tasks, runner, budget, _ = frozen_loop
    output = tmp_path / "continuation"
    continuation.run(loop, tasks, runner, budget, output, n=1, complete_baseline_measure=True)
    directory = output / "baseline-measure/measure@fake-fake"
    manifest_path = directory / "moves.json"
    manifest = json.loads(manifest_path.read_text())
    prepared = prepare(next(t for t in load_tasks(tasks) if t.split == "measure"))
    skills = loop / "candidates/g0/skills"
    original = manifest["samples"][0]["graph"]
    manifest["samples"][0]["graph"] = "sample-002/inquiry.json"
    continuation.write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="replay number"):
        continuation.measured_inputs(prepared, directory, skills, runner.label, 1)
    manifest["samples"][0]["graph"] = original
    continuation.write_json(manifest_path, manifest)
    graph_path = directory / original
    graph = json.loads(graph_path.read_text())
    graph["id"] = "different-case"
    continuation.write_json(graph_path, graph)
    manifest["samples"][0]["graph_sha256"] = continuation.fingerprint(graph)
    continuation.write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="identity, hash, claims"):
        continuation.measured_inputs(prepared, directory, skills, runner.label, 1)


def test_budget_preflight_stops_downstream_without_sending_request(frozen_loop, tmp_path):
    loop, tasks, runner, budget, handles = frozen_loop
    output = tmp_path / "continuation"
    continuation.run(loop, tasks, runner, budget, output, n=1, complete_baseline_measure=True)
    prepared = prepare(next(t for t in load_tasks(tasks) if t.split == "measure"))
    skills = loop / "candidates/g0/skills"
    item = continuation.measured_inputs(prepared, output / "baseline-measure/measure@fake-fake", skills, runner.label, 1)[1]
    empty_budget = ExperimentBudget(tmp_path / "empty-budget.json", {"fake": 0})
    result = continuation.continue_one(item, skills, runner, empty_budget, tmp_path / "blocked", 16000)
    assert result["status"] == "incomplete" and result["error"]["type"] == "BudgetExceeded"
    assert result["api_calls"] == 0 and not handles[-1].calls
    assert not empty_budget.status()["calls"] and not empty_budget.status()["pending"]
