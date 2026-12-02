"""The improvement loop on fakes: fitness, selection, guards, and whole runs. No model call, no network."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from inquiry import moves
from inquiry.improve import fitness as F
from inquiry.improve.__main__ import main as improve_main
from inquiry.improve.guards import GuardError, apply_edits, check_candidate, leak_vocabulary
from inquiry.improve.guards import leaks as guards_leaks
from inquiry.improve.loop import Archive, ImprovementLoop, LoopConfig, Runner, diagnose
from inquiry.improve.tasks import Prepared, Task, load_tasks, safe_name
from inquiry.llm import LLM, FakeLLM
from inquiry.replay_move import load_run, reconstruct_pre_move
from inquiry.state import Inquiry

SOURCE = ("The panel recommends against routine use. In the trial the rate fell from 12 to 9 per 1000. "
          "The difference in deaths was not statistically significant.")
RULE = "A verdict, or a result that did not reach significance, does not by itself bear for or against a claim about an effect; mark it neutral."
ANCHOR = "This is a hint for the argue move, not an argument."


# ---------------------------------------------------------------------------
# Fitness
# ---------------------------------------------------------------------------

def test_prices_order_the_outcomes_and_set_the_commit_threshold():
    p = F.Pricing()
    assert p.commit_threshold == pytest.approx(2 / 3)
    assert F.Pricing(overcall=-1).commit_threshold == pytest.approx(.5)
    with pytest.raises(ValueError):
        F.Pricing(overcall=.5).validate()


@pytest.mark.parametrize("expected, actual, outcome", [
    ("for", ["for"], "correct"), ("neutral", ["neutral"], "correct"),
    ("for", [], "silent"), ("neutral", [], "silent"),
    ("for", ["neutral"], "undercall"), ("against", ["against", "neutral"], "undercall"),
    ("neutral", ["for"], "overcall"), ("for", ["against"], "overcall"),
    ("for", ["against", "for"], "overcall"), ("neutral", ["against", "neutral"], "overcall"),
])
def test_direction_outcomes(expected, actual, outcome):
    assert F.direction_outcome(expected, actual) == outcome


@pytest.mark.parametrize("expected, statuses, outcome", [
    ("in", ["in"], "correct"), ("in", ["undecided"], "silent"), ("in", [], "silent"), ("in", ["out"], "overcall"),
    ("out", ["out"], "correct"), ("out", ["in"], "overcall"), ("out", ["undecided"], "silent"),
    ("undecided", ["undecided"], "correct"), ("undecided", ["in"], "overcall"), ("undecided", [], "silent"),
    ("not_in", [], "correct"), ("not_in", ["undecided"], "correct"), ("not_in", ["in", "out"], "overcall"),
])
def test_verdict_outcomes(expected, statuses, outcome):
    assert F.verdict_outcome(expected, statuses) == outcome


def test_an_extracted_fact_with_no_stance_counts_as_neutral_unless_the_task_says_otherwise():
    assert F.stance_outcome("neutral", [], fact_found=True) == "correct"
    assert F.stance_outcome("neutral", [], fact_found=False) == "silent"            # the fact was never extracted
    assert F.stance_outcome("for", [], fact_found=True) == "silent"                 # the gold commits; silence is not credit
    assert F.stance_outcome("neutral", ["for"], fact_found=True) == "overcall"
    assert F.stance_outcome("neutral", [], fact_found=True, unstated_neutral=False) == "silent"

    class E:
        def __init__(self, text, bears_on): self.text, self.quote, self.source_id, self.bears_on, self.id = text, "", "S1", bears_on, "E1"
    class G:
        evidence = [E("The board recommends against extension.", {"C1": "against"})]
    class Inq:
        graph = G
    gold = {"items": [{"id": "V", "match_all": ["recommends against"], "directions": {"C1": "against", "C2": "neutral"}}]}
    lenient = F.score_appraise_directions(gold, Inq, "S1")["pairs"]
    strict = F.score_appraise_directions(gold, Inq, "S1", unstated_neutral=False)["pairs"]
    assert [p.outcome for p in lenient] == ["correct", "correct"] and lenient[1].detail["unstated"]
    assert [p.outcome for p in strict] == ["correct", "silent"]


def test_a_label_may_accept_more_than_one_stance():
    either = ["neutral", "against"]
    assert F.direction_outcome(either, ["against"]) == F.direction_outcome(either, ["neutral"]) == "correct"
    assert F.direction_outcome(either, ["neutral", "against"]) == "correct"
    assert F.direction_outcome(either, ["for"]) == "overcall" and F.direction_outcome(either, []) == "silent"
    assert F.direction_outcome(["for", "against"], ["neutral"]) == "undercall"
    assert F.stance_outcome(either, [], fact_found=True) == "correct"          # unstated, and neutral is accepted
    assert F.stance_outcome(["for", "against"], [], fact_found=True) == "silent"
    assert F.accepted_stances("for") == ["for"]


def test_saying_nothing_scores_zero_and_asserting_everything_scores_below_it():
    pairs = lambda outcomes: [F.PairResult(f"G{i}", "neutral", [], o) for i, o in enumerate(outcomes)]
    silent = F.SampleScore("t", "t@m", 1, pairs(["silent"] * 6))
    reckless = F.SampleScore("t", "t@m", 1, pairs(["correct"] * 3 + ["overcall"] * 3))
    careful = F.SampleScore("t", "t@m", 1, pairs(["correct"] * 3 + ["silent"] * 3))
    p = F.Pricing()
    assert reckless.objective(p) < silent.objective(p) == 0 < careful.objective(p)
    assert F.SampleScore("t", "t@m", 1, [], error="boom").objective(p) == p.overcall


def test_a_gold_fact_split_over_two_consecutive_items_is_credited_only_when_allowed():
    class E:
        def __init__(self, text): self.text, self.quote = text, ""
    item = {"id": "G", "match_all": ["60.{0,6}69", "70.{0,6}79", "negative"]}
    split = [E("At 60 to 69 the balance is negative."), E("At 70 to 79 the balance is negative."), E("Unrelated.")]
    assert F.match_gold_fact(item, split) == ([], False)
    found, was_split = F.match_gold_fact(item, split, split_ok=True)
    assert found == split[:2] and was_split
    apart = [split[0], split[2], split[1]]                # not consecutive: no credit
    assert F.match_gold_fact(item, apart, split_ok=True) == ([], False)
    whole = [E("Negative at 60-69 and at 70-79.")]
    assert F.match_gold_fact(item, whole, split_ok=True) == (whole, False)


def test_permutation_test_is_exact_and_stratified():
    apart = F.compare({"a": [0.0, 0.1, 0.2]}, {"a": [0.5, 0.6, 0.7]})
    assert apart.exact and apart.p_value == pytest.approx(1 / 20) == apart.min_p and apart.gain == pytest.approx(.5)
    overlap = F.compare({"a": [0.0, 0.3, 0.6]}, {"a": [0.2, 0.4, 0.7]})
    assert overlap.gain > 0 and overlap.p_value > .05
    same = F.compare({"a": [0.2, 0.2, 0.2]}, {"a": [0.2, 0.2, 0.2]})
    assert same.gain == 0 and same.p_value == 1
    two = F.compare({"a": [0, 0, 0], "b": [0, 0, 0]}, {"a": [1, 1, 1], "b": [1, 1, 1]})
    assert two.min_p == pytest.approx(1 / 400) == two.p_value
    # a gain in one cell and a loss of the same size in the other is no gain
    mixed = F.compare({"a": [0, 0, 0], "b": [1, 1, 1]}, {"a": [1, 1, 1], "b": [0, 0, 0]})
    assert mixed.gain == 0 and mixed.p_value > .4
    sampled = F.compare({"a": [0.0, 0.1, 0.2]}, {"a": [0.5, 0.6, 0.7]}, max_exact=1, draws=2000, seed=1)
    assert not sampled.exact and 0 < sampled.p_value < .15
    with pytest.raises(ValueError):
        F.compare({"a": [0]}, {"b": [1]})
    assert F.min_p_value([(2, 2)]) == pytest.approx(1 / 6)


def test_a_drop_fails_a_candidate_only_when_it_is_material_and_beyond_replay_spread():
    p, limits = F.Pricing(), F.Limits()
    def scores(values, facts=(3, 3, 3)):
        # six pairs per sample; build the outcome mix that gives each requested objective
        mixes = {1.0: ["correct"] * 6, 0.0: ["correct"] * 4 + ["overcall"] * 2, -0.5: ["correct"] * 3 + ["overcall"] * 3}
        return [F.SampleScore("t", "t@m", i, [F.PairResult(f"G{k}", "neutral", [], o) for k, o in enumerate(mixes[v])],
                              facts_found=f, facts_total=3, metrics={"cost_usd": 0.0}) for i, (v, f) in enumerate(zip(values, facts), 1)]
    failures = lambda parent, candidate: F.constraint_failures(parent, candidate, p, limits, 3)
    assert failures(scores([0.0, 1.0, 0.0]), scores([1.0, 0.0, 0.0])) == []                 # same scores, reshuffled
    assert failures(scores([1.0, 0.0, 0.0]), scores([0.0, 0.0, 0.0])) == []                 # a drop, but one replay explains it
    assert "objective fell by 1.000" in failures(scores([1.0, 1.0, 1.0]), scores([0.0, 0.0, 0.0]))[0]
    assert failures(scores([0.0] * 3), scores([0.0] * 3, facts=(3, 3, 2))) == []            # one fact lost once is spread
    assert "gold facts found fell by 0.67" in failures(scores([0.0] * 3), scores([0.0] * 3, facts=(2, 2, 3)))[0]
    assert "2 of 3 samples completed" in failures(scores([0.0] * 3), scores([0.0] * 3)[:2])[0]
    assert F.harm({"a": [1.0, 1.0, 1.0]}, {"a": [0.0, 0.0, 0.0]}) == (pytest.approx(1.0), pytest.approx(.05))


def test_fitness_reproduces_the_recorded_e5_agreement_flags():
    """Every pair E5 recorded as agreeing is `correct` here, and no other pair is."""
    analysis = json.loads(Path("experiments/E5/analysis.json").read_text(encoding="utf-8"))
    pairs = [p for cell in analysis["cells"] for s in cell["samples"] for p in s["directions"]]
    assert len(pairs) == 12 * 26
    assert all((F.direction_outcome(p["expected"], p["actual"]) == "correct") == p["agree"] for p in pairs)


def test_e5_task_spec_projects_the_recorded_e5_input():
    task = load_tasks(Path("experiments/improve/tasks"), move="appraise")[0]
    final, _ = load_run(task.run)
    inq, preparation = reconstruct_pre_move(final, "appraise", claims_from=load_run(task.claims_from)[0], source_id=task.source)
    recorded = json.loads(Path("experiments/E5/guarded/sol/moves.json").read_text(encoding="utf-8"))["preparation"]
    assert preparation["removed_evidence"] == recorded["removed_evidence"] and preparation["claim_map"] == recorded["claim_map"]
    gold = json.loads(task.gold.read_text(encoding="utf-8"))
    known = {c.id for c in inq.graph.claims}
    assert all(cid in known for item in gold["items"] for cid in item["directions"])
    assert task.split == "tune" and task.split_ok == ["G10"]


def test_the_frozen_e5_gold_is_untouched_and_the_draft_second_version_is_marked_unreviewed():
    frozen = Path("experiments/E5/gold.json").read_bytes()
    recorded = json.loads(Path("experiments/E5/analysis.json").read_text(encoding="utf-8"))["gold_sha256"]
    assert hashlib.sha256(frozen).hexdigest() == recorded
    task = load_tasks(Path("experiments/improve/drafts/appraise-e5-uspstf-v2.json"))[0]
    draft = json.loads(task.gold.read_text(encoding="utf-8"))
    assert draft["reviewed"] is False and not draft["reviewed_by"] and draft["derived_sha256"] == recorded
    final, _ = load_run(task.run)
    inq, _ = reconstruct_pre_move(final, "appraise", claims_from=load_run(task.claims_from)[0], source_id=task.source)
    known = {c.id for c in inq.graph.claims}
    by_id = {item["id"]: item for item in draft["items"]}
    assert all(cid in known for item in draft["items"] for cid in item["directions"])
    assert set(by_id) == {"G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9", "G10a", "G10b"}
    assert by_id["G5"]["directions"] == {"C11": "against", "C12": "neutral"} and by_id["G9"]["directions"]["C17"] == ["neutral", "against"]
    assert by_id["G1"]["required"] and by_id["G1"]["directions"] == json.loads(frozen)["items"][0]["directions"]

    class E:
        def __init__(self, text): self.text, self.quote = text, ""
    younger = E("Lifetime model, ages 60-69: QALYs slightly negative to positive; life-years generally negative.")
    older = E("Lifetime model, ages 70-79: QALYs and life-years negative across modelled risks.")
    joint = E("At 60-69 QALYs range from slightly negative to positive; at 70-79 both QALYs and life-years are negative.")
    assert F.match_gold_fact(by_id["G10a"], [younger, older, joint])[0] == [younger]      # only the item about 60-69 alone
    assert F.match_gold_fact(by_id["G10b"], [younger, older, joint])[0] == [older, joint]


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

SKILL = "# SKILL: demo\n\nState what the source says.\nSet the stance.\n\n## Output\n\n{\"evidence\": []}\n"
VOCAB = leak_vocabulary(["Does the widget reduce churn? USPSTF found OR 0.88 in 2019."], [SKILL], ["widget"])


def test_edits_must_match_exactly_once():
    assert apply_edits(SKILL, [("Set the stance.", "Set the stance.\nUse neutral when unsure.")]).count("neutral") == 1
    with pytest.raises(GuardError, match="0 times"):
        apply_edits(SKILL, [("not there", "x")])
    with pytest.raises(GuardError, match="2 times"):
        apply_edits(SKILL + "Set the stance.\n", [("Set the stance.", "x")])
    with pytest.raises(GuardError, match="empty"):
        apply_edits(SKILL, [("  ", "x")])


def test_guard_accepts_a_general_edit_and_refuses_the_rest():
    check = lambda text, **kw: check_candidate(SKILL, SKILL, text, vocabulary=VOCAB, **kw)
    good = check(SKILL.replace("Set the stance.", "Set the stance.\nUse neutral when the passage does not decide it."), max_growth=2)
    assert good.ok and len(good.added) == 1 and not good.removed
    assert "changes nothing" in check(SKILL).errors[0]
    assert any("first line" in e for e in check(SKILL.replace("# SKILL: demo", "# SKILL: other")).errors)
    assert any("output contract" in e for e in check(SKILL.replace('{"evidence": []}', '{"evidence": [], "x": 1}')).errors)
    assert any("length" in e for e in check(SKILL.replace("Set the stance.", "Set the stance.\n" + "Be careful. " * 20)).errors)
    many = SKILL.replace("Set the stance.", "\n".join(f"Rule {i}." for i in range(5)))
    assert any("lines changed" in e for e in check(many, max_changed_lines=3, max_growth=9).errors)


@pytest.mark.parametrize("added, leaked", [
    ("For a widget, prefer the vendor's figure.", "widget"),
    ("Treat an odds ratio near 0.88 as weak.", "0.88"),
    ("Follow the USPSTF wording.", "USPSTF"),
    ("Reports from 2019 are current.", "2019"),
])
def test_guard_refuses_text_that_names_the_tuning_material(added, leaked):
    report = check_candidate(SKILL, SKILL, SKILL.replace("Set the stance.", "Set the stance.\n" + added), vocabulary=VOCAB, max_growth=9)
    assert not report.ok and leaked in report.errors[-1]


def test_banned_terms_match_whole_words_or_marked_stems():
    vocabulary = leak_vocabulary(["x"], ["y"], ["bus", "bleed*", "task force"])
    hard = lambda text: guards_leaks([text], vocabulary)[0]
    assert hard("Prefer robust evidence from a business.") == []            # `bus` inside other words is not a leak
    assert hard("Count each bus.") == ["bus"] and hard("Two buses.") == ["bus"]
    assert hard("Note any bleeding.") == ["bleed*"] and hard("The task forces agreed.") == ["task force"]


def test_guard_warns_on_topic_words_and_ignores_numbers_the_library_already_uses():
    vocabulary = leak_vocabulary(["Quotes under 300 characters; churn modelling in 2019."], ["Keep quotes under 300 characters."])
    assert "300" not in vocabulary["numbers"] and "2019" in vocabulary["numbers"] and "modelling" in vocabulary["soft"]
    report = check_candidate(SKILL, SKILL, SKILL.replace("Set the stance.", "Set the stance.\nIgnore modelling of 300 cases."),
                             vocabulary=vocabulary, max_growth=9)
    assert report.ok and "modelling" in report.warnings[0]


# ---------------------------------------------------------------------------
# The loop, end to end on fakes
# ---------------------------------------------------------------------------

GOLD = {"items": [
    {"id": "F1", "text": "The panel recommends against routine use.", "required": True,
     "match_all": ["recommends against"], "directions": {"C1": "against", "C2": "neutral"}},
    {"id": "F2", "text": "The rate fell.", "match_all": ["fell", "12", "9"], "directions": {"C1": "for", "C3": "against"}},
    {"id": "F3", "text": "No significant difference in deaths.", "match_all": ["not statistically significant"],
     "directions": {"C2": "neutral", "C3": "neutral"}},
]}


def prepared_task(tmp_path, task_id="demo", split="tune") -> Prepared:
    inq = Inquiry(id=task_id, question="Does the scheme reduce the rate?", phase="inquiring")
    q = inq.graph.add_issue(inq.question)
    for text in ("The scheme reduces the rate.", "The scheme raises the rate.", "The scheme has no effect on the rate."):
        inq.graph.add_claim(text, issue_id=q.id)
    inq.graph.add_source(url="https://panel.example/report", title="Panel report")
    gold_path = tmp_path / f"{task_id}-gold.json"
    gold_path.write_text(json.dumps(GOLD), encoding="utf-8")
    task = Task(id=task_id, move="appraise", run=tmp_path, gold=gold_path, split=split, source="S1", banned_terms=["scheme"])
    return Prepared(task=task, inq=inq, preparation={}, source_text=SOURCE, gold=GOLD,
                    gold_sha256=hashlib.sha256(gold_path.read_bytes()).hexdigest())


class Appraiser(LLM):
    """A stand-in for the model under the appraise skill. `behave(system, call_index)` returns the reply."""
    name = model = provider = "fake"

    def __init__(self, behave, counter):
        super().__init__()
        self.behave, self.counter = behave, counter

    def complete(self, system, user, max_tokens=4000):
        self.counter.append(system)
        self.usage.append({"provider": "fake", "model": "fake", "input_tokens": 0, "output_tokens": 0})
        return json.dumps(self.behave(system, len(self.counter)))


def reply(verdict="for", insignificant="for", keep_verdict=True, fell_c3="against", fell_c1="for"):
    evidence = []
    if keep_verdict:
        evidence.append({"text": "The panel recommends against routine use.", "quote": "The panel recommends against routine use.",
                         "kind": "testimonial", "bears_on": {"C1": "against", "C2": verdict}})
    stance = {"C1": fell_c1, **({"C3": fell_c3} if fell_c3 else {})}
    evidence.append({"text": "The rate fell from 12 to 9 per 1000.", "quote": "the rate fell from 12 to 9 per 1000", "bears_on": stance})
    evidence.append({"text": "The difference in deaths was not statistically significant.",
                     "quote": "The difference in deaths was not statistically significant.",
                     "bears_on": {"C2": "neutral", "C3": insignificant}})
    return {"kind": "primary", "evidence": evidence}


def over_attributes_until_told(system, n):
    """Reads a verdict and a null result as support, unless the skill carries the rule. Every other replay drops a stance."""
    noisy = None if n % 2 == 0 else "against"
    if RULE in system:
        return reply("neutral", "neutral", fell_c3=noisy)
    return reply(fell_c3=noisy)


def proposal(new_text=RULE, fixes=("demo:F1/C2", "demo:F3/C3")):
    return {"diagnosis": "The skill never says when an item is neutral.", "principle": "A verdict is not a measured effect.",
            "edits": [{"old": ANCHOR, "new": f"{ANCHOR}\n   {new_text}"}], "prediction": {"fixes": list(fixes)}}


def make_loop(tmp_path, tasks, behave=over_attributes_until_told, improver=None, **config):
    calls: list[str] = []
    improver = improver if improver is not None else FakeLLM({"improve": proposal()})
    loop = ImprovementLoop(LoopConfig(move="appraise", **{"generations": 1, "selection": "whole", **config}), tasks,
                           [Runner("fake:model", lambda: Appraiser(behave, calls))], Runner("fake:improver", lambda: improver),
                           tmp_path / "run", log=lambda _: None)
    return loop, calls, improver


def events(loop, kind="candidate"):
    return [e["data"] for e in loop.archive.events() if e["kind"] == kind]


def test_loop_keeps_an_edit_that_fixes_recurring_overcalls(tmp_path):
    live = (moves.SKILLS_DIR / "appraise.md").read_bytes()
    loop, calls, improver = make_loop(tmp_path, [prepared_task(tmp_path)])
    summary = loop.run()
    assert summary["accepted"] == ["g1"] and summary["best"] == "g1" and summary["stop_reason"] == "generations"
    assert summary["baseline_objective"] < 0 < summary["final_objective"]
    assert summary["frozen_ok"] and summary["archive_ok"] and not summary["validated"] and summary["confirmed"]
    assert (moves.SKILLS_DIR / "appraise.md").read_bytes() == live          # the live skill is never written
    best = Path(summary["best_skill"]).read_text(encoding="utf-8")
    assert RULE in best and best.split("## Output")[1] == loop.original.split("## Output")[1]
    assert f"+   {RULE}" in Path(summary["best_diff"]).read_text(encoding="utf-8")
    record = events(loop)[0]
    assert record["decision"] == "accepted" and record["comparison"]["p_value"] == pytest.approx(.05)
    assert record["prediction"]["improved"] == ["demo:F1/C2", "demo:F3/C3"] and record["prediction"]["hit_rate"] == 1
    assert record["confirm"]["gain"] > 0 and record["guard"]["ok"]
    assert len(calls) == 12                                                 # baseline, selection, then parent and candidate again
    view = improver.calls[0][1]
    assert "demo:F1/C2" in view and "overcall" in view and "67%" in view
    assert json.loads((tmp_path / "run/summary.json").read_text())["accepted"] == ["g1"]
    scores = json.loads((tmp_path / "run/candidates/g1/tune" / f"demo@{safe_name('fake:model')}" / "scores.json").read_text())
    assert len(scores) == 3 and all(s["counts"]["overcall"] == 0 for s in scores)
    with pytest.raises(FileExistsError):
        loop.run()


def test_loop_rejects_an_edit_that_changes_nothing_in_the_scores(tmp_path):
    loop, calls, _ = make_loop(tmp_path, [prepared_task(tmp_path)],
                               improver=FakeLLM({"improve": proposal("Read the passage twice before deciding.")}))
    summary = loop.run()
    record = events(loop)[0]
    assert summary["accepted"] == [] and summary["best"] == "g0" and summary["rejected_by_stage"] == {"selection": 1}
    assert record["stage"] == "selection" and record["prediction"]["hit_rate"] == 0
    assert summary["final_objective"] == summary["baseline_objective"]
    assert Path(summary["best_diff"]).read_text(encoding="utf-8") == ""
    assert len(calls) == 6                                                  # no confirmation replays for a rejected edit


def test_loop_refuses_a_leaking_edit_before_paying_for_any_replay(tmp_path):
    leaky = FakeLLM({"improve": proposal("For the scheme, a panel verdict is neutral toward the rate claims.")})
    loop, calls, improver = make_loop(tmp_path, [prepared_task(tmp_path)], improver=leaky)
    summary = loop.run()
    refusals = events(loop)
    assert [r["id"] for r in refusals] == ["g1", "g1r1"] and all(r["stage"] == "guard" for r in refusals)
    assert "scheme" in refusals[0]["reason"] and summary["accepted"] == [] and summary["rejected_by_stage"] == {"guard": 2}
    assert len(improver.calls) == 2 and "names the tuning material" in improver.calls[1][1]   # the retry is told why
    assert len(calls) == 3 and not (tmp_path / "run/candidates/g1/tune").exists()


def test_loop_refuses_an_edit_to_the_output_contract(tmp_path):
    tamper = {"diagnosis": "d", "principle": "p", "prediction": {},
              "edits": [{"old": '"derived_from": "",', "new": '"derived_from": "", "confidence": 1,'}]}
    loop, calls, _ = make_loop(tmp_path, [prepared_task(tmp_path)], improver=FakeLLM({"improve": tamper}), guard_retries=0)
    loop.run()
    assert "output contract" in events(loop)[0]["reason"] and len(calls) == 3


def test_loop_rejects_a_higher_score_that_loses_a_required_fact(tmp_path):
    def drops_the_verdict(system, n):
        return reply("neutral", "neutral", keep_verdict=False) if RULE in system else over_attributes_until_told(system, n)
    loop, _, _ = make_loop(tmp_path, [prepared_task(tmp_path)], behave=drops_the_verdict)
    summary = loop.run()
    record = events(loop)[0]
    assert summary["accepted"] == [] and record["stage"] == "constraints"
    assert "required gold items not found: F1" in record["reason"] and "gold facts found fell" in record["reason"]


def test_loop_rejects_a_gain_that_fresh_replays_do_not_confirm(tmp_path):
    def lucky_once(system, n):   # the rule helps on replays 4 to 6 only, which are the selection replays
        return reply("neutral", "neutral") if RULE in system and n <= 6 else reply()
    live = (moves.SKILLS_DIR / "appraise.md").read_text(encoding="utf-8")
    loop, calls, _ = make_loop(tmp_path, [prepared_task(tmp_path)], behave=lucky_once)
    summary = loop.run()
    record = events(loop)[0]
    assert summary["accepted"] == [] and record["stage"] == "confirmation" and "did not confirm" in record["reason"]
    assert record["comparison"]["p_value"] == pytest.approx(.05) and len(calls) == 12
    assert record["confirm"]["gain"] == 0 and RULE not in calls[6] and RULE in calls[9]     # parent again, then candidate
    assert calls[6].strip() == live.strip()
    loop2, _, _ = make_loop(tmp_path / "again", [prepared_task(tmp_path, "demo")], behave=lucky_once, confirm=False)
    assert loop2.run()["accepted"] == ["g1"]                                # without confirmation the lucky edit is kept


def test_loop_rejects_an_edit_that_regresses_on_a_task_the_improver_never_saw(tmp_path):
    class Seeing(Appraiser):
        """Sees which input it is on: the rule helps on the tune input and hurts on the validation input."""

        def complete(self, system, user, max_tokens=4000):
            on_validation, has_rule = "Does the plan" in user, RULE in system
            self.behave = lambda *_: reply("neutral", "neutral") if has_rule != on_validation else reply("for", "for")
            return super().complete(system, user, max_tokens)

    held = prepared_task(tmp_path, "held", split="validate")
    held.inq.question = "Does the plan reduce the rate?"
    held.inq.graph.issues[0].text = held.inq.question
    calls: list[str] = []
    factory = lambda: Seeing(None, calls)
    improver = FakeLLM({"improve": proposal()})
    loop = ImprovementLoop(LoopConfig(move="appraise", generations=1, selection="whole"), [prepared_task(tmp_path), held],
                           [Runner("fake:model", factory)], Runner("fake:improver", lambda: improver),
                           tmp_path / "run", log=lambda _: None)
    summary = loop.run()
    record = events(loop)[0]
    assert summary["validated"] and summary["accepted"] == [] and record["stage"] == "validation"
    assert "held@fake:model" in record["reason"]
    assert "held" not in improver.calls[0][1] and "Does the plan" not in improver.calls[0][1]   # never shown to the improver


def test_validation_rejects_a_pair_regression_even_when_another_fix_offsets_it(tmp_path):
    class TradingValidationErrors(Appraiser):
        def complete(self, system, user, max_tokens=4000):
            has_rule = RULE in system
            if "Does the plan" in user:
                # Fixing F1/C2 exactly offsets breaking the previously correct F3/C3.
                result = reply("neutral", "for") if has_rule else reply("for", "neutral")
            else:
                result = reply("neutral", "neutral") if has_rule else reply("for", "for")
            self.behave = lambda *_: result
            return super().complete(system, user, max_tokens)

    held = prepared_task(tmp_path, "held", split="validate")
    held.gold = deepcopy(held.gold)
    for item in held.gold["items"]:
        item["id"] = "PRIVATE_VALIDATION_" + item["id"]
    held.task.gold.write_text(json.dumps(held.gold), encoding="utf-8")
    held.inq.question = "Does the plan reduce the rate?"
    held.inq.graph.issues[0].text = held.inq.question
    calls: list[str] = []
    improver = FakeLLM({"improve": proposal()})
    loop = ImprovementLoop(LoopConfig(move="appraise", generations=2, selection="whole"),
                           [prepared_task(tmp_path), held],
                           [Runner("fake:model", lambda: TradingValidationErrors(None, calls))],
                           Runner("fake:improver", lambda: improver), tmp_path / "run", log=lambda _: None)
    summary = loop.run()
    record = events(loop)[0]
    baseline = events(loop, "baseline")[0]
    assert record["validate"]["mean"] == baseline["validate"]["mean"]
    assert summary["accepted"] == [] and record["stage"] == "validation"
    assert "held@fake:model PRIVATE_VALIDATION_F3/C3" in record["reason"]
    assert "in 3 of 3 replays" in record["reason"]
    assert len(calls) == 18  # both candidates are rejected before tune confirmation
    assert len(improver.calls) == 2
    assert "PRIVATE_VALIDATION" not in improver.calls[1][1]
    assert "held@fake:model" not in improver.calls[1][1]
    assert "validation constraints were not met" in improver.calls[1][1]


# ---------------------------------------------------------------------------
# Holdout selection and the measure split
# ---------------------------------------------------------------------------

def test_recurring_failures_ignore_a_stray_replay_and_the_split_keeps_a_fact_on_one_side():
    pair = lambda key, outcome: F.PairResult(key, "neutral", [], outcome)
    def sample(i, f2):
        return F.SampleScore("t", "t@m", i, [pair("G1/C1", "correct"), pair("G1/C2", "overcall"), pair("G1/C3", "overcall"),
                                           pair("G2/C1", f2), pair("G3/C1", "overcall"), pair("G4/C1", "silent")])
    scores = [sample(1, "overcall"), sample(2, "correct"), sample(3, "correct")]
    failing = F.recurring_failures(scores)
    assert failing == {"t": {"G1/C2", "G1/C3", "G3/C1", "G4/C1"}}                 # G2 failed once in three: noise
    split = F.split_facts(failing, seed=0)
    assert split == F.split_facts(failing, seed=0) and sorted(split["shown"]["t"] + split["held"]["t"]) == ["G1", "G3", "G4"]
    assert len(split["shown"]["t"]) == 2 and len(split["held"]["t"]) == 1          # shown takes the odd one
    assert {tuple(F.split_facts(failing, seed=i)["held"]["t"]) for i in range(20)} == {("G1",), ("G3",), ("G4",)}
    assert F.split_facts({"t": {"G1/C2"}}) == {"shown": {"t": ["G1"]}, "held": {}}
    on = F.objectives_on(scores, F.Pricing(), {"t": {"G1/C2", "G1/C3"}})
    assert on == {"t@m": [-2.0, -2.0, -2.0]} and F.objectives_on(scores, F.Pricing(), {"other": {"G1/C2"}}) == {}
    assert F.fact_of("G3/C9") == "G3" and F.fact_of("V2") == "V2"


def holdout_loop(tmp_path, behave, improver=None, tasks=None, **config):
    box: dict = {}
    loop, calls, improver = make_loop(tmp_path, tasks or [prepared_task(tmp_path)], behave=lambda system, n: behave(system, n, box),
                                      improver=improver, selection="holdout", **config)
    box["loop"] = loop
    return loop, calls, improver


def test_holdout_keeps_a_general_edit_and_shows_the_improver_half_the_failures(tmp_path):
    loop, calls, improver = holdout_loop(tmp_path, lambda system, n, box: over_attributes_until_told(system, n))
    summary = loop.run()
    split = events(loop, "split")[0]
    shown, held = split["shown"]["demo"], split["held"]["demo"]
    assert sorted(shown + held) == ["F1", "F3"] and len(shown) == len(held) == 1 and split["feasible"]
    assert split["held_pairs"]["demo"] == [{"F1": "F1/C2", "F3": "F3/C3"}[held[0]]]
    view = improver.calls[0][1]
    assert f"demo:{shown[0]}/" in view and f"demo:{held[0]}/" not in view and "Failures are held back" in view
    assert GOLD["items"][{"F1": 0, "F3": 2}[held[0]]]["text"] not in view              # the held fact's label is not shown
    right_pair = {"F1": "demo:F1/C1", "F3": "demo:F3/C2"}                                # the pair each fact already gets right
    assert "already gets right about the same facts" in view and right_pair[shown[0]] in view and right_pair[held[0]] not in view
    assert "Labelling policy" not in view                                                 # this gold states none
    record = events(loop)[0]
    assert summary["accepted"] == ["g1"] and record["comparison"]["on"] == "held failing pairs"
    assert record["comparison"]["gain"] == 3 and record["comparison"]["p_value"] == pytest.approx(.05)   # overcall to correct
    assert record["comparison"]["shown_gain"] == 3 and record["confirm"]["on"] == "held failing pairs"
    assert summary["selection"] == "holdout" and summary["split"]["held"] == {"demo": held}
    assert summary["held_objective"] == {"baseline": -2, "final": 1} and summary["archive_ok"] and len(calls) == 12


def test_the_improver_is_shown_the_labelling_policy_when_the_gold_states_one(tmp_path):
    prepared = prepared_task(tmp_path)
    prepared.gold = {**GOLD, "policy": "A verdict is neutral between the rivals it does not choose between."}
    loop, _, improver = holdout_loop(tmp_path, lambda system, n, box: over_attributes_until_told(system, n), tasks=[prepared])
    loop.run()
    assert "# Labelling policy" in improver.calls[0][1] and "does not choose between" in improver.calls[0][1]


def test_holdout_rejects_an_edit_that_repairs_only_what_the_improver_saw(tmp_path):
    def patches_the_shown_fact(system, n, box):
        if RULE not in system:
            return reply()
        shown = box["loop"].split["shown"]["demo"]
        return reply(verdict="neutral") if shown == ["F1"] else reply(insignificant="neutral")
    loop, calls, _ = holdout_loop(tmp_path, patches_the_shown_fact)
    summary = loop.run()
    record = events(loop)[0]
    assert summary["accepted"] == [] and record["stage"] == "selection"
    assert record["comparison"]["gain"] == 0 and record["comparison"]["shown_gain"] == 3
    assert "did not see" in record["reason"] and "repairs what it saw" in record["reason"]
    assert len(calls) == 6                                                    # no replication for a rejected edit
    whole, _, _ = make_loop(tmp_path / "whole", [prepared_task(tmp_path)],
                            behave=lambda system, n: reply(verdict="neutral") if RULE in system else reply())
    assert whole.run()["accepted"] == ["g1"]                                 # whole-set selection keeps the same patch


def test_holdout_waits_for_evidence_when_only_one_fact_fails(tmp_path):
    loop, calls, improver = holdout_loop(tmp_path, lambda system, n, box: reply(insignificant="neutral"), generations=3)
    summary = loop.run()
    assert summary["stop_reason"] == "waiting_for_evidence" and summary["accepted"] == [] and not improver.calls
    assert events(loop, "split")[0]["held_cells"] == 0 and not events(loop) and len(calls) == 3


def test_holdout_stops_once_the_shown_failures_are_gone(tmp_path):
    def fixes_everything(system, n, box):
        return reply("neutral", "neutral") if RULE in system else reply()
    loop, _, improver = holdout_loop(tmp_path, fixes_everything, generations=3)
    summary = loop.run()
    assert summary["accepted"] == ["g1"] and summary["stop_reason"] == "waiting_for_evidence" and len(improver.calls) == 1
    assert "new labelled failures" in events(loop)[1]["reason"]


def test_holdout_rejects_harm_to_pairs_outside_the_failing_set(tmp_path):
    def fixes_and_breaks(system, n, box):
        return reply("neutral", "neutral", fell_c1="against") if RULE in system else reply()
    loop, _, _ = holdout_loop(tmp_path, fixes_and_breaks)
    summary = loop.run()
    record = events(loop)[0]
    assert summary["accepted"] == [] and record["stage"] == "constraints"
    assert "pairs that were right are now wrong" in record["reason"]
    assert "F2/C1: expected for, now against in 3 of 3 replays" in record["reason"]


@pytest.mark.parametrize("stage", ["constraints", "confirmation"])
def test_rejected_holdout_results_do_not_reveal_held_labels_in_later_proposals(tmp_path, stage):
    def fixes_failures_but_breaks_a_held_right_pair(system, n, box):
        if RULE not in system:
            return reply()
        result = reply("neutral", "neutral")
        if stage == "constraints" or n >= 10:
            held = box["loop"].split["held"]["demo"][0]
            item, claim = (0, "C1") if held == "F1" else (2, "C2")
            result["evidence"][item]["bears_on"][claim] = "for"
        return result

    loop, _, improver = holdout_loop(tmp_path, fixes_failures_but_breaks_a_held_right_pair, generations=2)
    summary = loop.run()
    held = loop.split["held"]["demo"][0]
    shown = loop.split["shown"]["demo"][0]
    record = events(loop)[0]
    assert summary["accepted"] == [] and record["stage"] == stage
    assert f"demo@fake:model {held}/" in record["reason"]  # reviewer retains the full rejection
    assert len(improver.calls) == 2
    next_view = improver.calls[1][1]
    assert f"demo@fake:model {held}/" not in next_view
    assert f"demo:{held}/" not in next_view              # prediction feedback is filtered too
    assert f"demo:{shown}/" in next_view
    assert "detailed held-pair results are withheld" in next_view


def test_one_pair_that_flips_every_time_is_named_even_when_the_mean_hides_it():
    pair = lambda key, outcome, actual=(): F.PairResult(key, "against", list(actual), outcome)
    def sample(i, flipped, noisy="correct"):
        pairs = [pair(f"G{k}/C1", "correct") for k in range(1, 10)] + [pair("G10/C1", flipped, ["neutral"] if flipped != "correct" else ["against"]),
                                                                    pair("G11/C1", noisy)]
        return F.SampleScore("t", "t@m", i, pairs, metrics={"cost_usd": 0.0})
    parent = [sample(1, "correct", "overcall"), sample(2, "correct"), sample(3, "correct")]
    candidate = [sample(i, "undercall") for i in (1, 2, 3)]
    assert F.constraint_failures(parent, candidate, F.Pricing(), F.Limits(), 3) == []      # the mean moved too little to fail
    assert F.new_recurring_failures(parent, candidate) == ["t@m G10/C1: expected against, now neutral in 3 of 3 replays"]
    assert F.new_recurring_failures(parent, parent) == []
    once = [sample(1, "undercall"), sample(2, "correct"), sample(3, "correct")]
    assert F.new_recurring_failures(parent, once) == []                                    # one replay in three is noise
    assert F.new_recurring_failures(parent, [sample(i, "correct", "overcall") for i in (1, 2, 3)]) == []   # G11 was not always right


def test_measure_tasks_report_progress_and_take_no_part_in_the_loop(tmp_path):
    fresh = prepared_task(tmp_path, "fresh", split="measure")
    fresh.inq.question = "Does the plan reduce the rate?"
    loop, calls, improver = holdout_loop(tmp_path, lambda system, n, box: over_attributes_until_told(system, n),
                                         tasks=[prepared_task(tmp_path), fresh])
    summary = loop.run()
    assert summary["accepted"] == ["g1"] and len(calls) == 12 + 6                       # measured once, before and after
    assert summary["measure"]["gain"] > 0 and summary["measure"]["final"] > summary["measure"]["baseline"]
    assert events(loop, "measure")[0]["p_value"] == pytest.approx(.05)
    assert "fresh" not in improver.calls[0][1] and "fresh" not in json.dumps(events(loop, "split"))
    idle, calls, _ = holdout_loop(tmp_path / "idle", lambda system, n, box: reply(),
                                  improver=FakeLLM({"improve": proposal("Read the passage twice before deciding.")}),
                                  tasks=[prepared_task(tmp_path, "demo"), fresh])
    assert idle.run()["measure"] is None and len(calls) == 6                              # nothing kept, nothing to measure


@pytest.mark.parametrize("split", ["validate", "measure"])
def test_non_tune_material_does_not_change_guards_or_the_improver_view(tmp_path, split):
    tune = prepared_task(tmp_path)
    withheld = prepared_task(tmp_path, "withheld", split=split)
    withheld.gold = deepcopy(withheld.gold)
    before, _, before_improver = make_loop(tmp_path / "before", [tune, withheld])
    vocabulary = before.vocabulary()
    candidate = before.original.replace(ANCHOR, f"{ANCHOR}\n   {RULE}")
    guard = check_candidate(before.original, before.original, candidate, vocabulary=vocabulary)
    assert before.run()["accepted"] == ["g1"]

    withheld.inq.question = "PRIVATE withheld question 87654"
    withheld.inq.graph.claims[0].text = "PRIVATE withheld claim 76543"
    withheld.inq.graph.sources[0].title = "PRIVATE withheld source 65432"
    withheld.gold["items"][0]["text"] = "PRIVATE withheld fact 54321"
    withheld.gold["policy"] = "PRIVATE withheld labelling policy"
    withheld.task.banned_terms.append("verdict")  # a word in the candidate's general rule
    withheld.task.gold.write_text(json.dumps(withheld.gold), encoding="utf-8")

    after, _, after_improver = make_loop(tmp_path / "after", [tune, withheld])
    assert after.vocabulary() == vocabulary
    assert check_candidate(after.original, after.original, candidate, vocabulary=after.vocabulary()) == guard
    assert after.run()["accepted"] == ["g1"]
    assert after_improver.calls[0][1] == before_improver.calls[0][1]
    assert "PRIVATE" not in after_improver.calls[0][1]


def test_loop_will_not_start_when_the_replays_cannot_reach_alpha(tmp_path):
    loop, calls, _ = make_loop(tmp_path, [prepared_task(tmp_path)], samples=2)
    assert not loop.feasibility()["feasible"]
    with pytest.raises(ValueError, match="smallest possible p is 0.167"):
        loop.run()
    assert not calls and not (tmp_path / "run").exists()


def test_loop_stops_when_nothing_is_left_to_fix_and_when_the_improver_has_no_edit(tmp_path):
    loop, _, improver = make_loop(tmp_path, [prepared_task(tmp_path)], behave=lambda s, n: reply("neutral", "neutral"), generations=3)
    summary = loop.run()
    assert summary["stop_reason"] == "no_failures" and not improver.calls and summary["baseline_objective"] == 1
    none = FakeLLM({"improve": {"diagnosis": "The failures are noise.", "principle": "", "edits": []}})
    loop, _, _ = make_loop(tmp_path / "b", [prepared_task(tmp_path)], improver=none, generations=2)
    summary = loop.run()
    assert summary["rejected_by_stage"] == {"propose": 2} and summary["accepted"] == []


def test_loop_stops_when_the_improver_call_fails(tmp_path):
    def down(_):
        raise ConnectionError("provider unreachable")
    loop, calls, improver = make_loop(tmp_path, [prepared_task(tmp_path)], improver=FakeLLM({"improve": down}), generations=3)
    summary = loop.run()
    assert summary["stop_reason"] == "improver_error" and len(improver.calls) == 1 and len(calls) == 3
    assert "ConnectionError" in events(loop)[0]["reason"] and summary["archive_ok"]


def test_loop_stops_on_a_broken_baseline(tmp_path):
    def broken(system, n):
        raise RuntimeError("model unavailable")
    loop, _, improver = make_loop(tmp_path, [prepared_task(tmp_path)], behave=broken)
    summary = loop.run()
    assert summary["stop_reason"] == "baseline_failed" and not improver.calls
    assert "RuntimeError" in events(loop, "baseline")[0]["errors"][0]


def test_diagnosis_puts_recurring_failures_first(tmp_path):
    prepared = prepared_task(tmp_path)
    pair = lambda key, outcome: F.PairResult(key, "neutral", [], outcome)
    scores = [F.SampleScore("demo", "demo@m", i, [pair("F1/C2", "overcall"), pair("F3/C3", "overcall" if i == 1 else "correct"),
                                                 pair("F3/C2", "correct")]) for i in (1, 2, 3)]
    records = diagnose(scores, {"demo": prepared}, F.Pricing())
    assert [r["pair"] for r in records] == ["demo:F1/C2", "demo:F3/C3"]
    assert records[0]["outcomes"] == {"overcall": 3} and records[0]["mean_loss"] == 3
    assert records[0]["claim"] == "The scheme raises the rate." and "recommends against" in records[0]["gold_fact"]


def test_archive_detects_tampering(tmp_path):
    archive = Archive(tmp_path / "archive.jsonl")
    archive.append("config", {"a": 1})
    archive.append("candidate", {"decision": "rejected"})
    assert archive.verify()
    text = archive.path.read_text(encoding="utf-8").replace('"rejected"', '"accepted"')
    archive.path.write_text(text, encoding="utf-8")
    assert not archive.verify()


def test_cli_check_and_verify(tmp_path, monkeypatch, capsys):
    final = Inquiry(id="demo-run", question="Does the scheme reduce the rate?")
    q = final.graph.add_issue(final.question)
    c = final.graph.add_claim("The scheme reduces the rate.", issue_id=q.id)
    for text in ("The scheme raises the rate.", "The scheme has no effect on the rate."):
        final.graph.add_claim(text, issue_id=q.id)
    s = final.graph.add_source(url="https://panel.example/report", title="Panel report")
    final.graph.add_evidence("Old extraction", source_id=s.id, bears_on={c.id: "for"})
    run = tmp_path / "saved" / "demo-run"
    (run / "sources").mkdir(parents=True)
    (run / "inquiry.json").write_text(final.model_dump_json(), encoding="utf-8")
    (run / "sources" / "S1.txt").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "gold.json").write_text(json.dumps(GOLD), encoding="utf-8")
    (tmp_path / "tasks").mkdir()
    spec = {"id": "demo", "move": "appraise", "run": "saved/demo-run", "gold": "gold.json", "source": "S1"}
    (tmp_path / "tasks" / "demo.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert improve_main(["check", "--tasks", "tasks", "--move", "appraise", "--provider", "openai:some-model"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["tasks"][0]["gold_pairs"] == 6 and report["feasibility"]["min_p"] == pytest.approx(.05)
    assert report["replays"] == {"baseline": 3, "per_candidate_at_most": 9, "improver_calls_per_generation_at_most": 2,
                                 "measure_at_end": 0}
    assert report["selection"] == "holdout" and not report["measured"]
    assert not report["validated"] and "no validate task" in captured.err
    assert improve_main(["check", "--tasks", "tasks", "--move", "appraise", "--samples", "2"]) == 1
    capsys.readouterr()

    # gold marked unreviewed is reported by `check` and refused by `run`
    (tmp_path / "draft.json").write_text(json.dumps({"reviewed": False, **GOLD}), encoding="utf-8")
    (tmp_path / "drafts").mkdir()
    (tmp_path / "drafts" / "demo.json").write_text(json.dumps({**spec, "gold": "draft.json"}), encoding="utf-8")
    assert improve_main(["check", "--tasks", "drafts", "--move", "appraise"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out[: captured.out.rfind("}") + 1])["tasks"][0]["gold_reviewed"] is False
    assert "marked unreviewed" in captured.err
    with pytest.raises(SystemExit) as refused:
        improve_main(["run", "--tasks", "drafts", "--move", "appraise", "--provider", "anthropic:some-model", "--out", "runs/x"])
    assert refused.value.code == 2 and "marked unreviewed" in capsys.readouterr().err and not Path("runs/x").exists()

    tasks = load_tasks(Path("tasks"), move="appraise")
    from inquiry.improve.tasks import prepare
    prepared = prepare(tasks[0])
    assert prepared.source_text == SOURCE and not prepared.inq.graph.evidence      # the source's old evidence is removed
    calls: list[str] = []
    loop = ImprovementLoop(LoopConfig(move="appraise", generations=1, selection="whole"), [prepared],
                           [Runner("fake:model", lambda: Appraiser(over_attributes_until_told, calls))],
                           Runner("fake:improver", lambda: FakeLLM({"improve": proposal()})), Path("runs/improve/demo"),
                           log=lambda _: None)
    assert loop.run()["accepted"] == ["g1"]
    capsys.readouterr()                                                     # the replay progress lines
    assert improve_main(["verify", "--run", "runs/improve/demo"]) == 0
    assert json.loads(capsys.readouterr().out) == {"events": 4, "candidates": 1, "chain_ok": True, "finished": True}
    archive = Path("runs/improve/demo/archive.jsonl")
    archive.write_text(archive.read_text(encoding="utf-8").replace('"accepted"', '"rejected"', 1), encoding="utf-8")
    assert improve_main(["verify", "--run", "runs/improve/demo"]) == 1


def test_task_specs_reject_held_out_and_unknown_fields(tmp_path):
    spec = {"id": "x", "move": "appraise", "run": "r", "gold": "g", "source": "S1", "split": "held_out"}
    (tmp_path / "t.json").write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValueError, match="held-out questions are not tasks"):
        load_tasks(tmp_path / "t.json")
    (tmp_path / "t.json").write_text(json.dumps({**spec, "split": "tune", "answer": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown task fields"):
        load_tasks(tmp_path / "t.json")
