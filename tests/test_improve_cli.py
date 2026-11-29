"""CLI outcomes remain usable by shell scripts that run improvement experiments."""

import json
import sys
from types import SimpleNamespace

import pytest

from inquiry.improve import __main__ as cli
from inquiry.improve.loop import Runner


@pytest.mark.parametrize("stop_reason, expected", [
    ("generations", 0),
    ("no_failures", 0),
    ("waiting_for_evidence", 0),
    ("budget", 0),
    ("baseline_failed", 1),
    ("improver_error", 1),
    ("too_few_replays", 1),
])
def test_run_exit_code_reports_experiment_failures(tmp_path, monkeypatch, capsys, stop_reason, expected):
    summary = {"stop_reason": stop_reason, "frozen_ok": True, "archive_ok": True}
    monkeypatch.setitem(sys.modules, "dotenv", SimpleNamespace(load_dotenv=lambda _: None))
    monkeypatch.setattr(cli, "_runner", lambda spec, *args: Runner(spec, lambda: None))
    monkeypatch.setattr(cli.ImprovementLoop, "run", lambda self: summary)
    pricing = tmp_path / "pricing.json"
    pricing.write_text("{}", encoding="utf-8")

    result = cli.main([
        "run", "--tasks", "experiments/improve/smoke/task.json", "--move", "appraise",
        "--provider", "openai:test", "--allow-unreviewed", "--pricing", str(pricing),
        "--out", str(tmp_path / "run"),
    ])

    assert result == expected
    assert json.loads(capsys.readouterr().out) == summary
    assert not (tmp_path / "run").exists()  # no provider or replay was invoked
