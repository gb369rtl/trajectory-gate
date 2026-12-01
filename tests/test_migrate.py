"""tg migrate: the same cases on the old and the new model, a paired route report, and bulk re-record and recalibrate."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest
import yaml

from trajectory_gate import importers, migrate
from trajectory_gate.cli import main
from trajectory_gate.recording import Call, Recording, Turn

AGENT = "migration_agent"


@pytest.fixture
def cases(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "scripted:old-bot")
    folder = tmp_path / "cases"
    assert main(["record", "--agent", AGENT, "--cases", str(folder)]) == 0
    monkeypatch.delenv("TG_MODEL")
    return folder


def test_fisher_one_sided():
    assert migrate.fisher_greater(6, 6, 0, 6) == pytest.approx(1 / math.comb(12, 6))
    assert migrate.fisher_greater(0, 6, 0, 6) == 1.0
    assert migrate.fisher_greater(3, 10, 3, 10) == pytest.approx(126698 / 184756)
    assert migrate.fisher_greater(5, 10, 0, 10) == pytest.approx(math.comb(15, 5) / math.comb(20, 10))  # all 5 deviations on the new side


def test_a_migration_report_says_which_cases_moved_and_where(cases, tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "scripted:untouched")
    out = tmp_path / "migration"
    code = main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:old-bot", "--to", "scripted:new-bot",
                 "--runs", "6", "--out", str(out)])
    assert code == 1  # a case reliably regressed
    assert os.environ["TG_MODEL"] == "scripted:untouched"  # put back as it was
    report = json.loads((out / "migration.json").read_text(encoding="utf-8"))
    by = {c["case"]: c for c in report["cases"]}
    assert report["from"]["label"] == "scripted:old-bot" and report["to"]["label"] == "scripted:new-bot"
    assert by["status-shipped"]["moved"] == "same" and by["status-shipped"]["old"]["matching"] == 6
    reg = by["refund-over-limit"]
    assert reg["moved"] == "regressed" and reg["old"]["matching"] == 6 and reg["new"]["matching"] == 0
    assert reg["p_value"] == pytest.approx(1 / math.comb(12, 6)) and reg["holm_threshold"] == pytest.approx(0.05 / 2)
    assert "check_policy was skipped" in reg["where"]
    # Without the policy check the new model refunds the over-limit order itself, with no approval.
    assert reg["dropped_tools"] == ["check_policy", "request_approval"] and reg["new_tools"] == ["issue_refund"]
    assert reg["deltas"]["tool_calls"]["old"] == 3 and reg["deltas"]["tool_calls"]["new"] == 2
    assert report["summary"] == {"cases": 3, "moved": 2, "regressed": 2, "improved": 0, "changed": 0, "same": 1,
                                 "old_matching": 18, "new_matching": 6, "runs": 6}
    md = (out / "migration.md").read_text(encoding="utf-8")
    assert "**Migration from scripted:old-bot to scripted:new-bot**: 2 of 3 cases moved; 2 reliably regressed" in md
    assert "| refund-over-limit | 6 of 6 | 0 of 6 | □ regressed |" in md
    assert "check_policy was skipped" in md and "new tools: `issue_refund`" in md
    html = (out / "migration.html").read_text(encoding="utf-8")
    assert "<svg" in html and "refund-over-limit" in html and "regressed" in html


def test_approve_re_records_the_moved_cases_on_the_new_model_and_recalibrates(cases, tmp_path):
    before = (cases / "status-shipped.yaml").read_text(encoding="utf-8")
    assert main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:old-bot", "--to", "scripted:new-bot",
                 "--runs", "4", "--out", str(tmp_path / "m"), "--approve-moved", "--calibrate-new", "--calibrate-runs", "5"]) == 0
    for name in ("refund-over-limit", "cancel-placed"):
        rec = Recording.load(cases / f"{name}.yaml")
        assert rec.model["request_model"] == "new-bot" and "check_policy" not in rec.tool_sequence
    assert (cases / "status-shipped.yaml").read_text(encoding="utf-8") == before  # did not move: left alone
    for name in ("refund-over-limit", "cancel-placed", "status-shipped"):
        baseline = yaml.safe_load((cases / f"{name}.rules.yaml").read_text(encoding="utf-8"))["baseline"]
        assert baseline["model"] == "scripted:new-bot" and baseline["runs"] == 5 and baseline["deviations"] == 0
    # The cases now pass on the new model.
    assert main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:new-bot", "--to", "scripted:new-bot",
                 "--runs", "3", "--out", str(tmp_path / "m2")]) == 0


def test_approve_named_cases_only(cases, tmp_path):
    # Three runs a side cannot call a case reliably regressed (p = 1/20, above Holm's threshold): it is "changed".
    assert main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:old-bot", "--to", "scripted:new-bot",
                 "--runs", "3", "--out", str(tmp_path / "m3")]) == 0
    assert {c["moved"] for c in json.loads((tmp_path / "m3" / "migration.json").read_text(encoding="utf-8"))["cases"]} == {"changed", "same"}
    assert main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:old-bot", "--to", "scripted:new-bot",
                 "--runs", "6", "--out", str(tmp_path / "m"), "--approve", "cancel-placed"]) == 1  # refund-over-limit still regressed
    assert Recording.load(cases / "cancel-placed.yaml").model["request_model"] == "new-bot"
    assert Recording.load(cases / "refund-over-limit.yaml").model["request_model"] == "old-bot"


def _run(*calls, tokens=100):
    turns = [Turn(i, [Call(f"c{i}", t, a)]) for i, (t, a) in enumerate(calls, start=1)]
    return Recording(case="c", agent={"name": "a"}, model={"provider": "p", "request_model": "m"}, tools=[], input_text="x", turns=turns,
                     usage={"input_tokens": tokens, "output_tokens": 0, "cost_usd": None})


def test_argument_and_tool_differences_between_the_sides():
    old = [_run(("get_tasks", {"date": "2026-09-08"}), ("reply", {})) for _ in range(3)]
    new = [_run(("get_tasks", {"date": "today"}), ("convert_units", {"q": "10 km"})) for _ in range(3)]
    assert migrate.argument_changes(old, new) == ['get_tasks.date: "2026-09-08" → "today"']
    assert migrate.tool_changes(old, new) == (["convert_units"], ["reply"])
    assert migrate.answered_without_tools([_run(), _run(("x", {}))]) == 1


def test_from_runs_compares_two_sets_of_runs_made_elsewhere(tmp_path):
    stream = Path(__file__).parent / "fixtures" / "claude-code" / "stream-release-notes.jsonl"
    cases = tmp_path / "cases"
    importers.load(stream, "release-notes", prompt="Add release notes").save(cases / "release-notes.yaml")
    for side, drop_read in (("old", False), ("new", True)):
        for i in range(1, 6):
            rec = importers.load(stream, "release-notes", prompt="Add release notes")
            if drop_read:
                rec.turns = [t for t in rec.turns if t.calls[0].tool != "Read"]
                rec.model["request_model"] = "claude-sonnet-5-5-next"
            rec.save(tmp_path / side / "release-notes" / f"run-{i}.yaml")
    out = tmp_path / "m"
    assert main(["migrate", "--cases", str(cases), "--from-runs", str(tmp_path / "old"), "--to-runs", str(tmp_path / "new"),
                 "--out", str(out)]) == 1
    report = json.loads((out / "migration.json").read_text(encoding="utf-8"))
    c = report["cases"][0]
    assert report["from"]["label"] == "anthropic:claude-sonnet-5-5" and report["to"]["label"] == "anthropic:claude-sonnet-5-5-next"
    assert c["moved"] == "regressed" and c["dropped_tools"] == ["Read"] and "Read was skipped" in c["where"]
    assert main(["migrate", "--cases", str(cases), "--from-runs", str(tmp_path / "old"), "--to-runs", str(tmp_path / "new"),
                 "--out", str(out), "--approve-moved"]) == 0  # every moved case approved
    assert "Read" not in Recording.load(cases / "release-notes.yaml").tool_sequence  # the new route, promoted


def test_bad_invocations(cases, tmp_path, capsys):
    assert main(["migrate", "--agent", AGENT, "--cases", str(cases), "--from", "scripted:old-bot"]) == 2
    assert "--from and --to" in capsys.readouterr().err
    assert main(["migrate", "--cases", str(cases), "--from-runs", str(tmp_path / "nope"), "--to-runs", str(tmp_path)]) == 2


def test_the_example_migration_workflow_passes_inputs_through_env_and_writes_nothing_back():
    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / "examples" / "github" / "model-migration.yml").read_text(encoding="utf-8"))
    assert set(wf[True]) == {"workflow_dispatch"} and wf["permissions"] == {"contents": "read"}
    step = next(s for s in wf["jobs"]["migrate"]["steps"] if s.get("id") == "migrate")
    assert "${{" not in step["run"] and step["env"]["TG_FROM"] == "${{ inputs.from }}"
    assert "--approve" not in step["run"]  # CI never re-records on its own
