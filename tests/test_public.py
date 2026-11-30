"""tg serve in public mode: a stand-in check end to end, the visitor's key (never written anywhere, errors said
plainly, the cap kept), the limits, the hardening, and where a key may be sent.

The key path runs against a local fake of the Anthropic API (fake_anthropic.py): nothing here spends anything."""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fake_anthropic import FakeAnthropic
from fastapi.testclient import TestClient

from trajectory_gate import public, public_pages, visitor_key
from trajectory_gate.cli import main

ROOT = Path(__file__).resolve().parents[1]
FAST = replace(public.LIMITS, workers_key=2)


@pytest.fixture(autouse=True)
def at_root(monkeypatch):
    """Public mode runs from the folder with the bundled recordings, with no key of the server's own."""
    monkeypatch.chdir(ROOT)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "TG_MODEL", visitor_key.BASE_URL_VAR):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def fake(monkeypatch):
    with FakeAnthropic() as f:
        monkeypatch.setenv(visitor_key.BASE_URL_VAR, f.url)
        yield f


def app(limits: public.Limits = FAST) -> TestClient:
    return TestClient(public.create_app(limits), raise_server_exceptions=False)


def wait(c: TestClient, rid: str, timeout: float = 60) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        snap = c.get(f"/api/runs/{rid}").json()
        if snap["state"] not in ("running", "stopping"):
            return snap
        time.sleep(0.05)
    raise AssertionError("the check did not finish")


def events(c: TestClient, rid: str) -> list[tuple[str, dict]]:
    out = []
    for block in c.get(f"/api/runs/{rid}/events").text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def sent_key(request: dict) -> str:
    """The key a request to the fake API carried: Authorization: Bearer (as the SDK sends it) or x-api-key."""
    h = request["headers"]
    bearer = h.get("authorization", "")
    keys = {h.get("x-api-key"), bearer[7:] if bearer.startswith("Bearer ") else None} - {None}
    assert len(keys) == 1, h
    return keys.pop()


def start(c: TestClient, key: str | None = None, **choice) -> tuple[int, dict]:
    body = {"build": "unchanged", "set": "haiku-four", "model": "claude-haiku-5-5", "cases": [], "cap_usd": 0.5} | choice
    headers = {visitor_key.HEADER: key} if key is not None else {}
    r = c.post("/api/runs", json=body, headers=headers)
    return r.status_code, r.json()


# ---- the stand-in, end to end ---------------------------------------------------------

def test_a_stand_in_check_of_the_drifted_build_end_to_end(fake):
    c = app()
    home = c.get("/").text
    assert "Try the gate" in home and "The stand-in, no key" in home and "Your Anthropic API key" in home
    status, body = start(c, build="drifted", set="support-desk", model="stand-in")
    assert status == 202 and body["url"] == f"/runs/{body['id']}/"
    snap = wait(c, body["id"])
    assert snap["state"] == "failed" and snap["total"] == 30 and snap["report"] and snap["spend"] is None
    names = [e for e, _ in events(c, body["id"])]
    assert names[0] == "start" and names.count("case") == 30 and names[-1] == "done" and "spend" not in names
    page = c.get(body["url"]).text
    assert "Check failed: 24 of 30 cases drifted" in page and "<b>Your check</b>" in page and "live-band" in page
    assert "policy-bot" in page and "rule-based" in page and "replay-band" not in page
    assert "On the stand-in: no model was called and nothing was spent." in page
    case = c.get(f"{body['url']}cases/refund-over-limit").text
    assert "check_policy was skipped" in case and "id='diverge'" in case
    assert c.get(f"{body['url']}flaky").status_code == 200 and c.get(f"{body['url']}recordings").status_code == 200
    report = c.get(f"{body['url']}report.html")
    assert report.status_code == 200 and "24 of 30 cases drifted" in report.text and "sha256-" in report.headers["content-security-policy"]
    assert fake.requests == []  # the stand-in never calls a model


def test_the_bundled_reports_and_recordings_are_browsable_and_say_they_are_recorded():
    c = app()
    for name, words in (("haiku-unchanged", "Claude Haiku 5.5"), ("drifted-build", "stand-in model")):
        page = c.get(f"/reports/{name}/").text
        assert "<b>Bundled report</b>" in page and words in page and "not run by you" in page and "live-band" not in page
        assert "href='/?set=" in page and "Run this check now" in page
    assert "fault-policy-down" in c.get("/reports/haiku-unchanged/cases/fault-policy-down").text
    rec = c.get("/sets/study/recordings").text
    assert "<b>Approved recordings</b>" in rec and "refund-over-limit" in rec and "Claude Haiku 5.5" in rec
    assert c.get("/reports/nope/").status_code == 404 and c.get("/sets/nope/").status_code == 404
    assert c.get("/reports/haiku-unchanged/nope").status_code == 404


# ---- the visitor's key ------------------------------------------------------------------

def _written_since(start: float, roots: list[Path]) -> list[Path]:
    skip = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
    out = []
    for root in roots:
        for path in root.rglob("*"):
            if path.is_file() and not skip & set(path.parts) and path.stat().st_mtime >= start:
                out.append(path)
    return out


def _holds(obj, key: str, seen: set[int] | None = None, depth: int = 0) -> bool:
    """Whether `obj` (a check's state) reaches the key through its attributes, dicts, lists or strings."""
    seen = seen if seen is not None else set()
    if id(obj) in seen or depth > 6:
        return False
    seen.add(id(obj))
    if isinstance(obj, str):
        return key in obj
    if isinstance(obj, dict):
        return any(_holds(k, key, seen, depth + 1) or _holds(v, key, seen, depth + 1) for k, v in obj.items())
    if isinstance(obj, (list, tuple, set, frozenset)):
        return any(_holds(x, key, seen, depth + 1) for x in obj)
    if hasattr(obj, "__dict__") and not isinstance(obj, type):
        return _holds(vars(obj), key, seen, depth + 1)
    return False


def test_the_key_is_never_written_returned_or_kept(fake, tmp_path, caplog, capfd):
    """LIVE_BRIEF.md section 2: a session with a fake key, then every place something could have been written."""
    key = "sk-ant-test-" + secrets.token_hex(16)
    began = time.time() - 1
    caplog.set_level(logging.DEBUG)
    c = app()
    seen = [c.get("/")]
    status, body = start(c, key, build="wobbly", cap_usd=0.5)
    assert status == 202, body
    snap = wait(c, body["id"])
    assert snap["state"] in ("passed", "failed", "inconclusive") and snap["report"]
    assert snap["spend"]["usd"] > 0 and snap["spend"]["calls"] > 0 and "spent on your key" in snap["spend"]["text"]
    rid, url = body["id"], body["url"]
    for path in ("", "recordings", "flaky", "report.html", "cases/address-change-two-turns", "cases/fault-policy-down"):
        seen.append(c.get(url + path))
    seen += [c.get(f"/api/runs/{rid}"), c.get(f"/api/runs/{rid}/events"), c.get("/healthz")]
    run = c.app.state.checks.get(rid)

    # sent only to the API, only in its auth header, never in a path or a body
    assert fake.requests and all(r["path"].startswith(("/v1/models", "/v1/messages")) for r in fake.requests)
    assert all(sent_key(r) == key and key not in r["path"] and key not in json.dumps(r["body"]) for r in fake.requests)
    assert all(key not in v for r in fake.requests for name, v in r["headers"].items() if name not in ("authorization", "x-api-key"))
    assert fake.requests[0]["method"] == "GET" and fake.requests[0]["path"].startswith("/v1/models")
    # in no response, log line, check record or file
    for r in seen:
        assert key not in r.text and all(key not in v for v in r.headers.values()), r.url
    out, err = capfd.readouterr()
    assert key not in caplog.text and key not in out and key not in err
    assert key not in json.dumps(run.record) and key not in json.dumps(run.snapshot())
    for path in _written_since(began, [ROOT, tmp_path]):
        assert key.encode() not in path.read_bytes(), path
    from trajectory_gate.replay_pages import build

    build(ROOT, tmp_path / "site")
    assert not any(key.encode() in p.read_bytes() for p in (tmp_path / "site").rglob("*") if p.is_file())
    # and dropped when the check ended
    assert not _holds(run, key) and key not in visitor_key._in_use
    assert visitor_key.redact(f"x {key} y") == "x [key] y"


@pytest.mark.parametrize(("key", "said"), [
    ("sk-ant-test-bad-0001", "Anthropic did not accept this key (401"),
    ("sk-ant-test-ratelimit-1", "Anthropic is rate limiting this key (429"),
    ("", "Paste your Anthropic API key"),
    ("not a key", "does not look like an Anthropic API key"),
])
def test_a_key_anthropic_refuses_is_said_plainly_before_the_check(fake, key, said):
    status, body = start(app(), key)
    assert status == 400 and said in body["error"]
    assert key == "" or key == "not a key" or "invalid x-api-key" in body["error"] or "rate limit" in body["error"]


@pytest.mark.parametrize(("key", "said"), [
    ("sk-ant-test-nocredit-1", "Your Anthropic account has no credit left (400"),
    ("sk-ant-test-overload-1", "Anthropic is overloaded right now (529"),
])
def test_anthropic_errors_during_a_check_end_it_with_a_sentence(fake, key, said):
    c = app()
    status, body = start(c, key)
    assert status == 202
    snap = wait(c, body["id"])
    assert snap["state"] == "error" and said in snap["message"] and "has no report" in snap["message"]
    assert "Traceback" not in snap["message"] and key not in snap["message"]
    page = c.get(body["url"]).text
    assert said in page and "The check could not finish" in page


def test_the_cap_stops_a_check_before_a_call_could_pass_it(fake):
    c = app()
    status, body = start(c, "sk-ant-test-pricey-1", cap_usd=0.5)
    assert status == 202
    snap = wait(c, body["id"])
    assert snap["state"] == "stopped" and "could pass your cap of $0.50" in snap["message"]
    assert 0 < snap["spend"]["usd"] <= 0.5 and snap["spend"]["cap_usd"] == 0.5
    assert [e for e, _ in events(c, body["id"])].count("spend") == snap["spend"]["calls"]


def test_the_estimate_comes_from_the_measured_haiku_check():
    basis = public.cost_basis()
    assert basis["factors"] == {"claude-haiku-5-5": 1, "claude-sonnet-5-5": 20, "claude-opus-5-5": 40}
    est = public.estimate(4, "claude-haiku-5-5")
    assert est["low"] == pytest.approx(20 * basis["per_replay"]) and est["high"] == pytest.approx(120 * basis["per_replay"])
    assert public.estimate(4, "claude-opus-5-5")["low"] == pytest.approx(40 * est["low"])
    home = app().get("/").text
    assert visitor_key.CONSOLE in home and public_pages.KEY_LINE in home and "type='password'" in home
    assert '"per_replay"' in home and "Limits here: 2 checks at once" in home


def test_the_page_keeps_the_key_in_the_tab_and_sends_it_in_a_header_only():
    js = (ROOT / "src/trajectory_gate/static/try.js").read_text(encoding="utf-8")
    assert "sessionStorage" in js and "localStorage" not in js and "document.cookie" not in js
    assert 'headers["X-Anthropic-Key"] = k' in js and "?key" not in js and "key=" not in js.replace("tg-anthropic-key", "")


def test_public_mode_never_uses_the_servers_own_key(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-server-own-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "server-token")
    removed = public.scrub_environment()
    assert {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"} <= set(removed) and "ANTHROPIC_API_KEY" not in os.environ
    c = app()
    status, body = start(c, None)
    assert status == 400 and "Paste your Anthropic API key" in body["error"]
    status, body = start(c, "sk-ant-test-visitor-1")
    wait(c, body["id"])
    assert fake.requests and {sent_key(r) for r in fake.requests} == {"sk-ant-test-visitor-1"}
    assert not any("sk-ant-test-server-own-key" in json.dumps(r) or "server-token" in json.dumps(r) for r in fake.requests)


# ---- limits ---------------------------------------------------------------------------------

def test_choices_outside_the_limits_are_refused(fake):
    c = app()
    six = ["refund-typo", "refund-polite", "cancel-placed", "address-placed", "status-shipped", "status-unknown"]
    cases = [
        ({"set": "study", "cases": six}, "Choose from 1 to 5 cases"),
        ({"set": "study", "cases": []}, "Choose from 1 to 5 cases"),
        ({"cap_usd": 2.5}, "Set a cap from $0.01 to $2.00"),
        ({"cap_usd": "lots"}, "Set a cap"),
        ({"model": "claude-fable-5-2"}, "Choose the stand-in, or one of the Claude models"),
        ({"build": "rm -rf /"}, "Choose one of the three builds"),
        ({"set": "http://169.254.169.254/latest/meta-data/"}, "Choose one of the sets"),
        ({"set": "study", "cases": ["../../etc/passwd"]}, "not in that set"),
        ({"model": "stand-in"}, "choose a set that matches the model"),
    ]
    for choice, said in cases:
        status, body = start(c, "sk-ant-test-good-1", **choice)
        assert status == 400 and said in body["error"], (choice, body)
    assert c.post("/api/runs", content=b"build=unchanged", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415
    big = c.post("/api/runs", content=b"{" + b" " * 5000 + b"}", headers={"content-type": "application/json"})
    assert big.status_code == 413
    assert fake.requests == []  # nothing refused reached Anthropic


def test_one_address_may_start_ten_checks_an_hour():
    c = app(replace(FAST, checks_per_hour=3))
    for _ in range(3):
        status, body = start(c, build="unchanged", set="conversations-faults", model="stand-in")
        assert status == 202
        wait(c, body["id"])
    status, body = start(c, build="unchanged", set="conversations-faults", model="stand-in")
    assert status == 429 and "3 checks in the last hour from your address is the most allowed" in body["error"]
    assert public.LIMITS.checks_per_hour == 10 and public.LIMITS.concurrent_checks == 2


def test_two_checks_at_once_then_busy():
    checks = public.Checks(public.LIMITS)
    choice = public.parse_choice({"build": "unchanged", "set": "support-desk", "model": "stand-in"})
    checks.admit(choice, "a")
    checks.admit(choice, "b")
    with pytest.raises(public.Refused) as busy:
        checks.admit(choice, "c")
    assert busy.value.status == 503 and "Busy" in str(busy.value) and "Try again in a minute" in str(busy.value)


def test_a_check_past_its_time_is_stopped(monkeypatch):
    slow = public.BUILDS["unchanged"]

    def sleepy():
        time.sleep(0.02)
        return slow.stand_in()

    monkeypatch.setitem(public.BUILDS, "unchanged", replace(slow, stand_in=sleepy))
    c = app(replace(FAST, check_seconds=0, workers_stand_in=1))
    _, body = start(c, build="unchanged", set="support-desk", model="stand-in")
    snap = wait(c, body["id"])
    assert snap["state"] == "stopped" and "Stopped at the time limit of 0 minutes" in snap["message"]


def test_a_check_is_deleted_after_30_idle_minutes_and_the_visitor_is_told(monkeypatch):
    c = app()
    _, body = start(c, build="unchanged", set="conversations-faults", model="stand-in")
    wait(c, body["id"])
    run = c.app.state.checks.get(body["id"])
    run.seen -= public.LIMITS.idle_minutes * 60 + 1
    c.app.state.checks.sweep()
    page = c.get(body["url"])
    assert page.status_code == 404 and "This check is no longer here" in page.text and "Nothing you gave was kept" in page.text
    api = c.get(f"/api/runs/{body['id']}")
    assert api.status_code == 404 and api.json()["lost"] is True
    assert c.get(f"/api/runs/{body['id']}/events").status_code == 404


def test_only_the_most_recently_opened_checks_are_kept():
    checks = public.Checks(replace(public.LIMITS, kept_checks=3, checks_per_hour=100, concurrent_checks=100))
    choice = public.parse_choice({"build": "unchanged", "set": "support-desk", "model": "stand-in"})
    runs = []
    for _ in range(3):
        run = checks.admit(choice, "a")
        run.finish("passed", "done", {})
        runs.append(run)
    runs[0].seen += 1000  # opened again just now: the oldest-opened is now runs[1]
    checks.admit(choice, "a")
    assert checks.get(runs[1].id) is None and checks.get(runs[0].id) is runs[0] and checks.get(runs[2].id) is runs[2]
    assert public.LIMITS.kept_checks == 100


def test_stop_a_check():
    c = app(replace(FAST, workers_stand_in=1))
    _, body = start(c, build="unchanged", set="support-desk", model="stand-in")
    stopped = c.post(f"/api/runs/{body['id']}/stop")
    snap = wait(c, body["id"])
    if stopped.status_code == 202:
        assert snap["state"] == "stopped" and "Stopped, as you asked" in snap["message"]
    else:  # it had already finished
        assert stopped.status_code == 409 and snap["report"]


# ---- hardening ----------------------------------------------------------------------------------

def test_headers_logs_and_errors(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    c = app()
    r = c.get("/?build=wobbly&key=sk-ant-test-in-a-url")
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer" and h["cache-control"] == "no-store"
    access = [rec.getMessage() for rec in caplog.records if rec.name == "trajectory_gate.access"]
    assert "GET / 200" in access[-1] and "key" not in access[-1] and "?" not in access[-1]
    _, body = start(c, build="unchanged", set="conversations-faults", model="stand-in")
    c.get(body["url"])
    access = [rec.getMessage() for rec in caplog.records if rec.name == "trajectory_gate.access"]
    assert any(line.startswith("GET /runs/:id/ 200") for line in access) and not any(body["id"] in line for line in access)

    def broken(**kw):
        raise RuntimeError("boom with sk-ant-test-in-an-error")

    monkeypatch.setattr(public_pages, "home", broken)
    r = c.get("/")
    assert r.status_code == 500 and r.json() == {"error": "Something went wrong on the server. Try again in a moment."}
    assert "sk-ant-test-in-an-error" not in caplog.text and "[key]" in caplog.text


def test_the_log_filter_takes_keys_out_of_messages_and_tracebacks():
    key = "budget-gate-not-shaped-like-a-key"
    stream = __import__("io").StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(visitor_key.RedactFilter())
    log = logging.getLogger("tg-test-redact")
    log.addHandler(handler)
    log.propagate = False
    with visitor_key.Holding(key):
        log.warning("using %s and sk-ant-api03-abcdef", key)
        try:
            raise ValueError(f"bad {key}")
        except ValueError:
            log.exception("failed")
    assert key not in visitor_key._in_use
    text = stream.getvalue()
    assert key not in text and "sk-ant-api03" not in text and text.count("[key]") == 3 and "Traceback" in text


def test_the_key_goes_only_to_anthropic_or_this_machine(monkeypatch, capsys):
    """No visitor gives an address: the only one is Anthropic's, or a loopback one the operator sets (tests, a local gate).
    Private, link-local (the cloud metadata service) and public addresses are refused."""
    assert visitor_key.base_url() == "https://api.anthropic.com"
    for ok in ("http://127.0.0.1:8099/p/x", "http://localhost:1", "http://[::1]:80", "https://127.5.0.1"):
        assert visitor_key.loopback_only(ok) == ok.rstrip("/")
    for bad in ("http://169.254.169.254/latest/meta-data/", "http://[fe80::1]/", "http://10.0.0.5", "http://192.168.1.1",
                "http://172.17.0.1:8099", "http://[fd00::1]", "https://evil.example.com", "http://user:pw@127.0.0.1",
                "file:///etc/passwd", "gopher://127.0.0.1", "http://0.0.0.0", "http://2130706433"):
        with pytest.raises(ValueError):
            visitor_key.loopback_only(bad)
    monkeypatch.setenv(visitor_key.BASE_URL_VAR, "http://169.254.169.254/")
    assert main(["serve", "--public", "--port", "8079"]) == 2
    assert "may only name this machine" in capsys.readouterr().err


def test_the_model_clients_do_not_log_each_request():
    for name in ("anthropic", "httpx", "httpcore", "httpx2", "httpcore2"):
        assert public.LOGGING["loggers"][name]["level"] == "WARNING", name
    assert public.LOGGING["handlers"]["stderr"]["filters"] == ["redact"]


def test_healthz_says_public_mode():
    body = app().get("/healthz").json()
    assert body["status"] == "ok" and body["mode"] == "public" and body["ready"] is True and body["checks"] == {"running": 0, "most": 2}
