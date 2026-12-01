"""tg approve and the /tg approve workflow: re-record cases from a pull request, reviewed like any commit."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from test_gate import setup_cases

from trajectory_gate.cli import main
from trajectory_gate.recording import Recording

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "github" / "trajectory-gate-approve.yml"
DRIFTED = "trajectory_gate.sample.drifted"


@pytest.fixture
def cases(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_MODEL", "policy-bot")
    return setup_cases(tmp_path / "cases", ["refund-over-limit", "status-shipped"])


def test_named_cases_are_re_recorded_and_the_commit_message_says_how_each_route_changed(cases, tmp_path, capsys):
    msg = tmp_path / "msg.txt"
    assert main(["approve", "--agent", DRIFTED, "--cases", str(cases), "--case", "refund-over-limit", "--message-file", str(msg)]) == 0
    rec = Recording.load(cases / "refund-over-limit.yaml")
    assert "check_policy" not in rec.tool_sequence
    text = msg.read_text(encoding="utf-8")
    subject, _, body = text.partition("\n\n")
    assert subject == "chore(cases): approve the new route of refund-over-limit"
    assert "refund-over-limit\n  was: lookup_order -> check_policy -> request_approval\n  now: lookup_order -> issue_refund" in body
    assert "co-authored" not in text.lower()
    assert "approved: refund-over-limit" in capsys.readouterr().out


def test_failing_runs_a_check_and_approves_only_the_cases_that_failed(cases, tmp_path):
    before = (cases / "status-shipped.yaml").read_text(encoding="utf-8")
    msg = tmp_path / "msg.txt"
    assert main(["approve", "--agent", DRIFTED, "--cases", str(cases), "--failing", "--message-file", str(msg)]) == 0
    assert (cases / "status-shipped.yaml").read_text(encoding="utf-8") == before
    assert "check_policy" not in Recording.load(cases / "refund-over-limit.yaml").tool_sequence
    assert msg.read_text(encoding="utf-8").startswith("chore(cases): approve the new route of refund-over-limit\n")
    # Approved: the drifted build now passes its own check.
    assert main(["check", "--agent", DRIFTED, "--cases", str(cases), "--report-dir", str(tmp_path / "r")]) == 0


def test_nothing_failing_means_nothing_to_approve(cases, tmp_path, capsys):
    assert main(["approve", "--cases", str(cases), "--failing", "--message-file", str(tmp_path / "m")]) == 0
    assert "nothing to approve" in capsys.readouterr().out and not (tmp_path / "m").exists()


def test_runs_made_elsewhere_promote_their_most_common_route(tmp_path):
    from trajectory_gate import importers

    stream = ROOT / "tests" / "fixtures" / "claude-code" / "stream-release-notes.jsonl"
    cases = tmp_path / "cases"
    importers.load(stream, "release-notes", prompt="Add release notes").save(cases / "release-notes.yaml")
    for i in range(1, 4):
        rec = importers.load(stream, "release-notes", prompt="Add release notes")
        if i != 2:
            rec.turns = [t for t in rec.turns if t.calls[0].tool != "Skill"]
        rec.save(tmp_path / "runs" / "release-notes" / f"run-{i}.yaml")
    assert main(["approve", "--cases", str(cases), "--from-runs", str(tmp_path / "runs"), "--failing",
                 "--message-file", str(tmp_path / "m")]) == 0
    assert Recording.load(cases / "release-notes.yaml").tool_sequence[0] == "Read"  # runs 1 and 3 dropped the Skill call


def test_an_unknown_case_is_refused(cases, capsys):
    assert main(["approve", "--cases", str(cases), "--case", "no-such-case"]) == 2
    assert "no recording for no-such-case" in capsys.readouterr().err


# ---- the workflow --------------------------------------------------------------

def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_workflow_runs_on_a_comment_or_a_label_and_never_on_pull_request_target():
    wf = _workflow()
    assert set(wf[True]) == {"issue_comment", "pull_request"} and wf[True]["issue_comment"] == {"types": ["created"]}
    assert wf[True]["pull_request"] == {"types": ["labeled"]} and "pull_request_target" not in WORKFLOW.read_text(encoding="utf-8")
    assert wf["permissions"] == {"contents": "write", "pull-requests": "write"}
    job = wf["jobs"]["approve"]
    assert "startsWith(github.event.comment.body, '/tg approve')" in job["if"] and "github.event.label.name == 'tg-approve'" in job["if"]
    names = [s["name"] for s in job["steps"]]
    assert names.index("Only someone with write access may approve") < names.index("Re-record the cases")
    assert names.index("Only branches of this repository") < names.index("Re-record the cases")
    for step in job["steps"]:
        assert "${{" not in step.get("run", ""), step["name"]  # untrusted text reaches the shell only through env
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ steps.pr.outputs.sha }}"  # the commit the approver saw, not whatever the branch holds later
    push = next(s for s in job["steps"] if s["name"] == "Commit and push the new recordings")
    assert 'git push origin "HEAD:refs/heads/$TG_REF"' in push["run"] and "--force" not in push["run"]


def _parse(body: str, tmp_path: Path) -> tuple[int, str]:
    step = next(s for s in _workflow()["jobs"]["approve"]["steps"] if s["name"] == "Which cases")
    out = tmp_path / "out.txt"
    out.write_text("", encoding="utf-8")
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "BODY": body, "GITHUB_OUTPUT": str(out)}, cwd=tmp_path)
    return done.returncode, out.read_text(encoding="utf-8")


def test_the_comment_is_read_as_case_names_only(tmp_path):
    assert _parse("/tg approve refund-over-limit status-shipped", tmp_path) == (0, "args= --case refund-over-limit --case status-shipped\n")
    assert _parse("/tg approve", tmp_path) == (0, "args= --failing\n")
    assert _parse("/tg approve failing\nthanks!", tmp_path) == (0, "args= --failing\n")
    for hostile in ("/tg approve a;id", "/tg approve $(id)", "/tg approve `id`", "/tg approve ../../etc/passwd", "/tg approve *",
                    "/tg approve --agent=evil", "/tg approve a|b"):
        code, out = _parse(hostile, tmp_path)
        assert code != 0 and out == "", hostile
