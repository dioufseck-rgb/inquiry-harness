"""Task identifiers cannot redirect run outputs or collide with key delimiters."""

import json

import pytest

from inquiry.improve.tasks import Task, load_tasks


@pytest.mark.parametrize("task_id", [
    "", None, 42, [], {},
    ".", "..", "../outside", "task/../../outside", "/tmp/outside",
    r"..\outside", r"C:\outside", r"\\server\share",
    "task:pair", "task@runner", " task", "two tasks",
])
def test_invalid_task_ids_are_rejected_by_api_and_loader(tmp_path, task_id):
    with pytest.raises(ValueError, match="task id must"):
        Task(id=task_id, move="appraise", run=tmp_path, gold=tmp_path / "gold.json")

    spec = tmp_path / "task.json"
    spec.write_text(json.dumps({
        "id": task_id, "move": "appraise", "run": "run", "gold": "gold.json", "source": "S1",
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="task id must"):
        load_tasks(spec)


@pytest.mark.parametrize("task_id", ["appraise-e5-uspstf", "task.v2_1", "2", "task..v2"])
def test_valid_task_ids_are_preserved(tmp_path, task_id):
    spec = tmp_path / "task.json"
    spec.write_text(json.dumps({
        "id": task_id, "move": "appraise", "run": "run", "gold": "gold.json", "source": "S1",
    }), encoding="utf-8")
    task, = load_tasks(spec)
    assert task.id == task_id
