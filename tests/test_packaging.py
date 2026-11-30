"""What `docker compose up --build` shows, and the container files' safety properties."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

import trajectory_gate.sample.target as sample
from trajectory_gate.report import load_check
from trajectory_gate.server import Config, create_app

ROOT = Path(__file__).resolve().parents[1]


def test_the_bundled_report_is_a_real_failing_check_of_the_drifted_build(monkeypatch):
    record = load_check(ROOT / "examples" / "reports" / "drifted-build")
    assert record["agent"] == "trajectory_gate.sample.drifted" and record["model"]["stand_in"] is True
    assert record["counts"] == {"cases": 30, "failed": 24, "inconclusive": 0, "replays": 150}
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TG_MODEL", raising=False)
    monkeypatch.setattr(sample, "_stand_in", False)
    c = TestClient(create_app(Config(ROOT / "examples" / "cases-offline", ROOT / "examples" / "reports" / "drifted-build").prepare()))
    assert "Check failed: 24 of 30 cases drifted" in c.get("/").text
    page = c.get("/report.html")  # drawn from check.json; the folder holds no report.html
    assert page.status_code == 200 and "Trajectory check failed: 24 of 30 cases drifted" in page.text


def test_compose_binds_to_localhost_and_passes_keys_through():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    svc = compose["services"]["trajectory-gate"]
    assert svc["image"] == "trajectory-gate:dev" and svc["ports"] == ["127.0.0.1:8070:8070"]
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "TG_MODEL"):
        assert svc["environment"][key] == "${" + key + ":-}"
    assert "examples/reports/drifted-build" in svc["command"]
    names = {line.split("=")[0] for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")}
    assert set(svc["environment"]) <= names and all(line.endswith("=") for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#"))


def test_the_image_runs_as_a_user_with_a_health_check_and_tg_as_entrypoint():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.15-slim" in text and "ghcr.io/astral-sh/uv:0.13.10" in text
    assert "uv sync --frozen --no-dev" in text and "\nUSER tg\n" in text and "HEALTHCHECK" in text
    assert 'ENTRYPOINT ["tg"]' in text
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert ".env" in ignored and ".git" in ignored and ".venv" in ignored


def test_the_bundled_wobbly_report_is_three_real_checks_in_a_row(tmp_path, monkeypatch):
    """examples/reports/wobbly-build: what three checks of the wobbly build, one after another in one process, give."""
    import contextlib
    import io
    import itertools

    import trajectory_gate.sample.wobbly as wobbly
    from trajectory_gate.cli import main

    monkeypatch.setenv("TG_MODEL", "policy-bot")
    monkeypatch.setattr(sample, "_stand_in", False)
    monkeypatch.setattr(wobbly, "_builds", itertools.count(1))
    for _ in range(3):
        with contextlib.redirect_stdout(io.StringIO()):
            main(["check", "--agent", "trajectory_gate.sample.wobbly", "--cases", str(ROOT / "examples" / "cases-extra"), "--report-dir", str(tmp_path)])
    fresh, bundled = load_check(tmp_path), load_check(ROOT / "examples" / "reports" / "wobbly-build")
    key = lambda r: [(c["case"], c["status"], c["repeats"], c["deviations"]) for c in r["cases"]]  # noqa: E731
    assert key(fresh) == key(bundled)
    assert {c["status"] for c in bundled["cases"]} == {"fail", "inconclusive", "pass"}
    assert len(bundled["flaky"]["cases"]) == 4 and bundled["flaky"]["checks"] == 3


def test_the_image_carries_what_public_mode_serves_and_compose_runs_it_without_keys():
    from trajectory_gate import ci_page, public

    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    shipped = [line.split()[1] for line in text.splitlines() if line.startswith("COPY ") and "--from" not in line and "--chown" not in line]
    shipped += [line.split()[2] for line in text.splitlines() if line.startswith("COPY --chown")]
    needed = [s.cases for s in public.SETS.values()] + [r.report for r in public.REPORTS.values()] + [str(Path(ci_page.COST_RECORD).parent)]
    for path in needed:
        assert any(path == s or path.startswith(s.rstrip("/") + "/") for s in shipped), path
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert "replay" not in ignored and "results" not in ignored
    svc = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["public"]
    assert svc["profiles"] == ["public"] and svc["environment"] == {"PUBLIC_MODE": "1"} and svc["ports"] == ["127.0.0.1:8071:8070"]
    assert not any("KEY" in name for name in svc["environment"])


def test_ci_builds_the_image_on_arm64_and_pushes_nothing():
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    arm = jobs["docker-arm64"]
    assert arm["runs-on"] == "ubuntu-24.04-arm"
    build = next(s for s in arm["steps"] if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert build["with"]["platforms"] == "linux/arm64" and build["with"]["push"] is False
    for job in ("docker", "docker-arm64"):
        assert any("PUBLIC_MODE=1" in s.get("run", "") and "/healthz" in s.get("run", "") for s in jobs[job]["steps"]), job
    assert not any('"push": true' in json.dumps(job) for job in jobs.values())
