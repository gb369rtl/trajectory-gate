"""`tg serve` in public mode (PUBLIC_MODE=1): the hosted try-it, for visitors.

    PUBLIC_MODE=1 tg serve --host 0.0.0.0 --port 8070

The same pages as `tg serve`, over the sample cases bundled with the app, plus a
form to run a check of a sample build (unchanged, drifted or wobbly) now:

- on the rule-based stand-in, with no key, over the cases recorded with it; or
- on Claude (Haiku 5.5 by default) with the visitor's own Anthropic key, over a
  few of the cases recorded with Claude Haiku 5.5, with the cost estimated before
  the check, the spend shown as it runs, and a cap that stops it.

Each check belongs to the visitor who started it: it lives in memory under an
unguessable id, its report is drawn from memory, and it is deleted 30 minutes
after it was last opened. Nothing a visitor gives is written to disk. The key is
handled by visitor_key.py: checked, used for that one check, never kept.

Geetam's own key is never used here: public mode removes every provider key from
its environment at start. The limits are in LIMITS below and shown on the page.
Behind the reverse proxy (Caddy, which ends TLS), the client address and scheme
come from X-Forwarded-For and X-Forwarded-Proto.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, ci_page, pages, public_pages, visitor_key
from .flaky import entry, flaky_report
from .gate import Stopped, run_suite
from .llm.anthropic_llm import AnthropicLLM
from .llm.factory import KEY_VARS
from .recording import now_iso
from .report import check_record, load_check
from .rules import Rules, RulesError, load_suite
from .sample import chatty, drifted, target, wobbly
from .server import RUNNING, STATIC, CaseFile, CheckRun, read_cases
from .viewer import FRAME_CSP, PAGE_CSP, render, report_csp

log = logging.getLogger("trajectory_gate.public")


@dataclass(frozen=True)
class Limits:
    """Every limit of public mode, in one place; the page shows them where they matter."""

    concurrent_checks: int = 2       # checks running at once on this server
    checks_per_hour: int = 10        # checks one address may start in an hour
    key_checks_per_hour: int = 20    # keys one address may have checked with Anthropic in an hour
    check_seconds: int = 600         # a check still running after this is stopped
    key_cases: int = 5               # cases in one check on the visitor's key
    idle_minutes: int = 30           # a check is deleted this long after it was last opened
    kept_checks: int = 100           # finished checks kept at most (about 0.6 MB each); the least recently opened goes first
    cap_usd: float = 0.50            # the default cap on one check's spend on the visitor's key
    cap_min_usd: float = 0.01
    cap_max_usd: float = 2.00
    body_bytes: int = 4096           # the largest request body accepted
    workers_key: int = 3             # replays at once in a check on the visitor's key
    workers_stand_in: int = 5        # and on the stand-in


LIMITS = Limits()
REPO = "https://github.com/gb369rtl/trajectory-gate"
STAND_IN = "stand-in"
STAND_IN_MODEL = {"provider": "scripted", "model": "policy-bot", "stand_in": True, "label": "policy-bot, a rule-based stand-in for a model"}
MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
DEFAULT_MODEL = "claude-haiku-5-5"


@dataclass(frozen=True)
class Build:
    name: str
    title: str
    noun: str
    description: str
    agent: str  # the module, as a check record names it
    stand_in: Callable[[], Any]
    on: Callable[[Any], Any]
    stand_in_only: bool = False  # its effect is shown on the stand-in; nothing here measures it on a real model


BUILDS = {
    "unchanged": Build("unchanged", "The unchanged agent", "the unchanged agent", target.DESCRIPTION, "trajectory_gate.sample.target",
                       target.stand_in_agent, target.agent_on),
    "drifted": Build("drifted", "Drifted: rule 2 deleted", "the drifted build", drifted.DESCRIPTION, "trajectory_gate.sample.drifted",
                     drifted.stand_in_agent, drifted.agent_on),
    "wobbly": Build("wobbly", "Wobbly: rule 1 softened", "the wobbly build", wobbly.DESCRIPTION, "trajectory_gate.sample.wobbly",
                    wobbly.stand_in_agent, wobbly.agent_on),
    "chatty": Build("chatty", "Chatty: a rule added", "the chatty build", chatty.DESCRIPTION, "trajectory_gate.sample.chatty",
                    chatty.stand_in_agent, chatty.agent_on, stand_in_only=True),
}

# The rules a visitor may ask for: bundled files, never their own. On the stand-in the budgets are deterministic, so a rise is a
# real change; on a visitor's key there is only the argument rule, because the Haiku recordings were calibrated before budgets.
RULES = {"stand-in": "examples/hosted-rules/stand-in.yaml", "key": "examples/hosted-rules/key.yaml"}
RULE_CHOICES = ("route", "sample")


@dataclass(frozen=True)
class CaseSet:
    """Approved recordings bundled with the app. The stand-in runs on those recorded with it, Claude on those recorded with Claude."""

    name: str
    title: str
    short: str
    about: str
    cases: str
    recorded_with: str  # STAND_IN or a model id

    @property
    def on_key(self) -> bool:
        return self.recorded_with != STAND_IN


SETS = {
    "support-desk": CaseSet("support-desk", "The support desk: 30 cases", "the support desk",
                            "Refunds, cancellations, address changes and order status, recorded on the stand-in.",
                            "examples/cases-offline", STAND_IN),
    "conversations-faults": CaseSet("conversations-faults", "Conversations and tool faults: 4 cases", "conversations and tool faults",
                                    "Two conversations of two user turns and two injected tool faults, recorded and calibrated on the stand-in.",
                                    "examples/cases-extra", STAND_IN),
    "haiku-four": CaseSet("haiku-four", "Conversations and tool faults, recorded with Claude Haiku 5.5: 4 cases",
                          "conversations and tool faults, recorded with Haiku 5.5",
                          "The same four situations, recorded and calibrated (30 runs each) with Claude Haiku 5.5 on 2026-11-27.",
                          "replay/data/haiku-cases/cases", DEFAULT_MODEL),
    "study": CaseSet("study", "The study's support desk, recorded with Claude Haiku 5.5: 30 cases",
                     "the study's support desk, recorded with Haiku 5.5",
                     "The 30 cases of the study, recorded and calibrated (30 runs each) with Claude Haiku 5.5 on 2026-11-27.",
                     "results/study-haiku-2026-11-27/cases", DEFAULT_MODEL),
}


@dataclass(frozen=True)
class Bundled:
    """A real check, recorded and shipped with the app."""

    name: str
    set: str
    report: str
    title: str


REPORTS = {
    "haiku-unchanged": Bundled("haiku-unchanged", "haiku-four", "replay/data/haiku-cases/check-unchanged", "The unchanged agent on Claude Haiku 5.5"),
    "haiku-wobbly": Bundled("haiku-wobbly", "haiku-four", "replay/data/haiku-cases/check-wobbly", "The wobbly build on Claude Haiku 5.5"),
    "drifted-build": Bundled("drifted-build", "support-desk", "examples/reports/drifted-build", "The drifted build on the stand-in"),
    "wobbly-build": Bundled("wobbly-build", "conversations-faults", "examples/reports/wobbly-build", "The wobbly build on the stand-in"),
}


class Refused(Exception):
    """A request that cannot be done; the message is for the visitor."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Choice:
    build: str
    set: str
    model: str  # STAND_IN or a model id
    cases: tuple[str, ...]  # empty: every case of the set
    cap_usd: float  # 0 on the stand-in
    rules: str = "route"  # route: the comparison alone; sample: also the bundled rules file

    @property
    def on_key(self) -> bool:
        return self.model != STAND_IN

    @property
    def rules_file(self) -> str | None:
        """The bundled rules file this check is judged with, or None for the route comparison alone."""
        return RULES["key" if self.on_key else "stand-in"] if self.rules == "sample" else None

    def model_record(self) -> dict[str, Any]:
        if not self.on_key:
            return dict(STAND_IN_MODEL)
        return {"provider": "anthropic", "model": self.model, "stand_in": False, "label": f"anthropic:{self.model}", "key": "the visitor's own"}


@cache
def cases_of(set_name: str) -> list[CaseFile]:
    return read_cases(Path(SETS[set_name].cases))


@cache
def bundled_record(name: str) -> dict[str, Any]:
    record = load_check(Path(REPORTS[name].report))
    if record is None:
        raise FileNotFoundError(f"no check record in {REPORTS[name].report}")
    return record


def cost_basis() -> dict[str, Any]:
    """The measured cost of a replay on Claude Haiku 5.5, and list-price factors for the other models (shared with the CI page)."""
    measured = ci_page.measured(Path.cwd())
    return {"per_replay": measured["per_replay"], "date": measured["date"], "replays": measured["replays"],
            "factors": {m: measured["factors"][f"anthropic:{m}"] for m in MODELS}}


def estimate(cases: int, model: str) -> dict[str, float]:
    """Dollars a check of `cases` cases costs on the visitor's key: 5 replays a case, up to 30 for a case that deviates."""
    basis = cost_basis()
    each = basis["per_replay"] * basis["factors"][model]
    return {"low": cases * 5 * each, "high": cases * 30 * each, "per_replay": each}


def parse_choice(body: Any) -> Choice:
    if not isinstance(body, dict):
        raise Refused(400, "The request was not understood. Reload the page and try again.")
    build, set_name, model = body.get("build"), body.get("set"), body.get("model")
    if build not in BUILDS:
        raise Refused(400, "Choose one of the builds.")
    if model != STAND_IN and model not in MODELS:
        raise Refused(400, "Choose the stand-in, or one of the Claude models.")
    if BUILDS[build].stand_in_only and model != STAND_IN:
        raise Refused(400, f"{BUILDS[build].title.split(':')[0]} is shown on the stand-in only: nothing here measures it on a real model.")
    rules = body.get("rules", "route")
    if not isinstance(rules, str) or rules not in RULE_CHOICES:
        raise Refused(400, "Choose the route comparison or the sample rules; the rules are not yours to send.")
    if set_name not in SETS:
        raise Refused(400, "Choose one of the sets of cases.")
    chosen = SETS[set_name]
    if chosen.on_key != (model != STAND_IN):
        raise Refused(400, "The stand-in replays the cases recorded with the stand-in, and Claude the cases recorded with Claude: "
                           "choose a set that matches the model.")
    names = {c.name for c in cases_of(set_name)}
    raw = body.get("cases") or []
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        raise Refused(400, "The cases were not understood. Reload the page and try again.")
    cases = tuple(dict.fromkeys(raw))
    if any(c not in names for c in cases):
        raise Refused(400, "One of the cases is not in that set. Reload the page and try again.")
    cap = 0.0
    if chosen.on_key:
        if not cases:
            cases = tuple(sorted(names))[: LIMITS.key_cases] if len(names) <= LIMITS.key_cases else ()
        if not 1 <= len(cases) <= LIMITS.key_cases:
            raise Refused(400, f"Choose from 1 to {LIMITS.key_cases} cases for a check on your key.")
        try:
            cap = float(body.get("cap_usd", LIMITS.cap_usd))
        except (TypeError, ValueError):
            cap = math.nan
        if not LIMITS.cap_min_usd <= cap <= LIMITS.cap_max_usd:
            raise Refused(400, f"Set a cap from ${LIMITS.cap_min_usd:.2f} to ${LIMITS.cap_max_usd:.2f}.")
    return Choice(build, set_name, model, cases, round(cap, 2), rules)


# ---- checks ---------------------------------------------------------------------

class VisitorRun(CheckRun):
    """One visitor's check: its choice, progress events, spend and, when done, its report, all in memory."""

    def __init__(self, choice: Choice, ip: str) -> None:
        super().__init__()
        self.id = secrets.token_urlsafe(18)
        self.choice, self.ip = choice, ip
        self.seen = time.monotonic()
        self.record: dict[str, Any] | None = None
        self.spend: dict[str, Any] | None = None
        self.timed_out = False

    def touch(self) -> None:
        self.seen = time.monotonic()

    def time_up(self) -> None:
        self.timed_out = True
        self.request_stop()

    def snapshot(self) -> dict[str, Any]:
        snap = super().snapshot()
        c = self.choice
        return snap | {"id": self.id, "choice": {"build": c.build, "set": c.set, "model": c.model, "cases": list(c.cases), "cap_usd": c.cap_usd,
                                                 "rules": c.rules},
                       "spend": self.spend, "report": self.record is not None}

    def on_spend(self, spent: dict[str, Any]) -> None:
        self.spend = spent
        self.emit("spend", spent)


class Checks:
    """The checks in memory, the limits on starting them, and their deletion once idle."""

    def __init__(self, limits: Limits = LIMITS) -> None:
        self.limits = limits
        self.lock = threading.Lock()
        self.by_id: dict[str, VisitorRun] = {}
        self.starts: dict[tuple[str, str], deque[float]] = {}

    def sweep(self) -> None:
        now = time.monotonic()
        with self.lock:
            for rid, run in list(self.by_id.items()):
                if run.state not in RUNNING and now - run.seen > self.limits.idle_minutes * 60:
                    del self.by_id[rid]
            for bucket, times in list(self.starts.items()):
                while times and now - times[0] > 3600:
                    times.popleft()
                if not times:
                    del self.starts[bucket]

    def get(self, rid: str) -> VisitorRun | None:
        with self.lock:
            run = self.by_id.get(rid)
        if run is not None:
            run.touch()
        return run

    def running(self) -> int:
        with self.lock:
            return sum(r.state in RUNNING for r in self.by_id.values())

    def _take(self, kind: str, ip: str, most: int, what: str) -> None:
        """Count one start against the address's hourly allowance; Refused (429) when it is used up. Call with the lock held."""
        times = self.starts.setdefault((kind, ip), deque())
        now = time.monotonic()
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= most:
            wait = max(1, math.ceil((3600 - (now - times[0])) / 60))
            raise Refused(429, f"{most} {what} in the last hour from your address is the most allowed. "
                               f"The next is possible in {wait} minute{'s' if wait != 1 else ''}.")
        times.append(now)

    def take_key_check(self, ip: str) -> None:
        with self.lock:
            self._take("key", ip, self.limits.key_checks_per_hour, "key checks")

    def admit(self, choice: Choice, ip: str) -> VisitorRun:
        with self.lock:
            if sum(r.state in RUNNING for r in self.by_id.values()) >= self.limits.concurrent_checks:
                raise Refused(503, f"Busy: {self.limits.concurrent_checks} checks are running here, the most this small "
                                   "server runs at once. Try again in a minute.")
            self._take("check", ip, self.limits.checks_per_hour, "checks")
            finished = sorted((r for r in self.by_id.values() if r.state not in RUNNING), key=lambda r: r.seen)
            for old in finished[: max(0, len(self.by_id) + 1 - self.limits.kept_checks)]:
                del self.by_id[old.id]
            run = VisitorRun(choice, ip)
            run.begin()
            self.by_id[run.id] = run
            return run


def execute(run: VisitorRun, key: str | None, limits: Limits = LIMITS) -> None:
    """Run one visitor's check to its end, in this thread. The key lives in this call's client only."""
    choice, build, chosen = run.choice, BUILDS[run.choice.build], SETS[run.choice.set]
    started, meter, client = now_iso(), None, None
    timer = threading.Timer(limits.check_seconds, run.time_up)
    timer.daemon = True
    holding = visitor_key.Holding(key) if key else None
    try:
        if holding:
            holding.__enter__()
            client = visitor_key.client(key)
            meter = visitor_key.Meter(choice.cap_usd, run.stop_flag, guess_usd=estimate(1, choice.model)["per_replay"], on_spend=run.on_spend)
            llm = visitor_key.MeteredLLM(AnthropicLLM(choice.model, client=client), meter)
            run.spend = meter.summary()
            factory, workers = (lambda: build.on(llm)), limits.workers_key
        else:
            factory, workers = build.stand_in, limits.workers_stand_in
        key = None
        timer.start()
        log.info("check %s… started: %s build, %s, %s, %s cases", run.id[:6], choice.build, choice.set, choice.model,
                 len(choice.cases) or "all")
        suite = load_suite(Path(choice.rules_file)) if choice.rules_file else None
        result = run_suite(Path(chosen.cases), factory, workers=workers, only=list(choice.cases) or None,
                           progress=run.emit, stop=run.stop_flag, suite=suite)
    except Stopped:
        snap = run.snapshot()
        decided = f"{snap['decided']} of {snap['total']} cases were decided; a check stopped early has no report."
        if meter is not None and meter.reason:
            failed = not meter.reason.startswith("Stopped")
            run.finish("error" if failed else "stopped", "failed" if failed else "stopped", {"message": f"{meter.reason} {decided}"})
        elif run.timed_out:
            run.finish("stopped", "stopped", {"message": f"Stopped at the time limit of {limits.check_seconds // 60} minutes. {decided}"})
        else:
            run.finish("stopped", "stopped", {"message": f"Stopped, as you asked. {decided}"})
    except Exception as exc:  # noqa: BLE001  said in a sentence; the details go to the server's log, without any key
        log.error("check %s… failed: %s", run.id[:6], visitor_key.redact(f"{type(exc).__name__}: {exc}"))
        run.finish("error", "failed", {"message": "The check stopped with an error on the server. Nothing more was spent; try again."})
    else:
        meta = {"agent": build.agent, "agent_description": build.description, "model": choice.model_record(),
                "cases_dir": chosen.cases, "rules_file": choice.rules_file, "build": None, "started_at": started, "finished_at": now_iso()}
        record = check_record(result, **meta)
        record["flaky"] = flaky_report(record, [entry(record)])
        if meter is not None:
            record["spend"] = meter.summary()
        run.record = record
        done = {"passed": result.passed, "failed": len(result.failed), "cases": len(result.verdicts), "verdict": result.verdict,
                "inconclusive": len(result.inconclusive)}
        run.finish(result.verdict, "done", done)
    finally:
        timer.cancel()
        if meter is not None:
            run.spend = meter.summary()
        if client is not None:
            client.close()
        if holding:
            holding.__exit__(None, None, None)
        log.info("check %s… ended: %s%s", run.id[:6], run.state, f", {run.spend['text']}" if run.spend else "")


# ---- the app --------------------------------------------------------------------

class Hardening:
    """Security headers on every response, and an access log line with no headers, no query string and no check id."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.access = logging.getLogger("trajectory_gate.access")

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, t0, status = scope.get("path", ""), time.perf_counter(), [0]
        policy = (report_csp() if path.endswith("/report.html") else PAGE_CSP) + "; " + FRAME_CSP

        async def wrapped(message: dict) -> None:
            if message["type"] == "http.response.start":
                status[0] = message["status"]
                headers = list(message.get("headers", []))
                extra = {b"content-security-policy": policy.encode(), b"x-content-type-options": b"nosniff",
                         b"referrer-policy": b"no-referrer", b"x-frame-options": b"DENY",
                         b"permissions-policy": b"camera=(), microphone=(), geolocation=()"}
                if scope.get("scheme") == "https":
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                if not path.startswith("/static/"):
                    extra[b"cache-control"] = b"no-store"
                names = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in extra.items() if k not in names]
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            self.access.info("%s %s %s %.0fms", scope.get("method", ""), _mask(path), status[0], (time.perf_counter() - t0) * 1000)


def _mask(path: str) -> str:
    """The path with a check's id taken out (/runs/:id/...), so the log cannot open anyone's check."""
    parts = path.split("/")
    i = 2 if parts[1:2] == ["runs"] else 3 if parts[1:3] == ["api", "runs"] else 0
    if i and len(parts) > i and parts[i]:
        parts[i] = ":id"
    return "/".join(parts)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def create_app(limits: Limits = LIMITS) -> FastAPI:
    """The public app. Run it from the folder that holds examples/, replay/data/ and results/ (the image's /app)."""
    app = FastAPI(title="Trajectory Gate", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    checks = Checks(limits)
    app.state.checks, app.state.limits = checks, limits

    def sweeper() -> None:
        while True:
            time.sleep(60)
            checks.sweep()

    threading.Thread(target=sweeper, daemon=True, name="tg-sweep").start()

    def html(text: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(text, status_code=status)

    # ---- pages -------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home() -> HTMLResponse:
        checks.sweep()
        reports = {name: bundled_record(name) for name in REPORTS}
        return html(public_pages.home(limits=limits, reports=reports, cases={n: cases_of(n) for n in SETS}, basis=cost_basis()))

    def board(kind: str, name: str, page: str, case: str | None = None) -> HTMLResponse:
        if kind == "reports":
            if name not in REPORTS:
                return html(public_pages.missing("There is no bundled report by that name."), 404)
            b = REPORTS[name]
            view = public_pages.bundled_view(b, SETS[b.set], cases_of(b.set), bundled_record(name))
        elif kind == "sets":
            if name not in SETS:
                return html(public_pages.missing("There is no set of recordings by that name."), 404)
            view = public_pages.set_view(SETS[name], cases_of(name))
        else:
            run = checks.get(name)
            if run is None:
                return html(public_pages.lost(limits), 404)
            chosen = SETS[run.choice.set]
            view = public_pages.run_view(run, chosen, cases_of(chosen.name), limits)
            if page == "" and run.record is None:
                return html(public_pages.run_page(view, run, limits))
        if page == "":
            return html(pages.overview(view))
        if page == "recordings":
            return html(pages.recordings(view))
        if page == "flaky":
            return html(pages.flaky(view))
        if page == "report.html":
            if view.record is None:
                return html(public_pages.missing("There is no report here yet: no check of these recordings has run."), 404)
            return html(render(view.record))
        found = next((c for c in view.cases if c.name == case), None)
        result = view.result(case or "")
        if found is None and result is None:
            return html(pages.not_found(view, case or ""), 404)
        rules, rules_error = None, None
        if found is not None:
            try:
                rules = Rules.for_recording(found.path)
            except RulesError as exc:
                rules_error = str(exc)
        return html(pages.case_page(view, case or "", found, result, rules, rules_error))

    for kind in ("reports", "sets", "runs"):
        def make(kind: str = kind) -> None:
            @app.get(f"/{kind}/{{name}}/", response_class=HTMLResponse, name=f"{kind}-overview")
            def overview(name: str) -> HTMLResponse:
                return board(kind, name, "")

            @app.get(f"/{kind}/{{name}}/{{page}}", response_class=HTMLResponse, name=f"{kind}-page")
            def other(name: str, page: str) -> HTMLResponse:
                if page not in ("recordings", "flaky", "report.html"):
                    return html(public_pages.missing("There is no page by that name."), 404)
                return board(kind, name, page)

            @app.get(f"/{kind}/{{name}}/cases/{{case}}", response_class=HTMLResponse, name=f"{kind}-case")
            def one_case(name: str, case: str) -> HTMLResponse:
                return board(kind, name, "cases", case)

        make()

    # ---- JSON ----------------------------------------------------------------
    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "mode": "public", "version": __version__, "ready": True,
                "checks": {"running": checks.running(), "most": limits.concurrent_checks}}

    @app.post("/api/runs", status_code=202)
    async def start(request: Request) -> JSONResponse:
        checks.sweep()
        try:
            if "application/json" not in request.headers.get("content-type", ""):
                raise Refused(415, "The request was not understood. Reload the page and try again.")
            if int(request.headers.get("content-length") or 0) > limits.body_bytes:
                raise Refused(413, "The request was too large.")
            raw = await request.body()
            if len(raw) > limits.body_bytes:
                raise Refused(413, "The request was too large.")
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                raise Refused(400, "The request was not understood. Reload the page and try again.") from None
            choice = parse_choice(body)
            key = None
            if choice.on_key:
                try:
                    key = visitor_key.clean(request.headers.get(visitor_key.HEADER))
                    checks.take_key_check(client_ip(request))
                    await run_in_threadpool(visitor_key.check, key)
                except visitor_key.KeyProblem as exc:
                    raise Refused(400, str(exc)) from None
            run = checks.admit(choice, client_ip(request))
        except Refused as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        threading.Thread(target=execute, args=(run, key, limits), daemon=True, name="tg-visitor-check").start()
        key = None
        return JSONResponse({"id": run.id, "url": f"/runs/{run.id}/", "state": "running"}, status_code=202)

    def lost_json() -> JSONResponse:
        return JSONResponse({"error": public_pages.LOST, "lost": True}, status_code=404)

    @app.get("/api/runs/{rid}")
    def run_state(rid: str) -> JSONResponse:
        run = checks.get(rid)
        return lost_json() if run is None else JSONResponse(run.snapshot())

    @app.get("/api/runs/{rid}/events")
    def run_events(rid: str) -> Any:
        run = checks.get(rid)
        if run is None:
            return lost_json()
        return StreamingResponse(run.stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.post("/api/runs/{rid}/stop", status_code=202)
    def run_stop(rid: str) -> JSONResponse:
        run = checks.get(rid)
        if run is None:
            return lost_json()
        if not run.request_stop():
            return JSONResponse({"error": "This check is not running."}, status_code=409)
        return JSONResponse({"state": "stopping"}, status_code=202)

    @app.exception_handler(Exception)
    def failed(request: Request, exc: Exception) -> JSONResponse:
        log.error("%s %s failed: %s", request.method, _mask(request.url.path), visitor_key.redact(f"{type(exc).__name__}: {exc}"))
        return JSONResponse({"error": "Something went wrong on the server. Try again in a moment."}, status_code=500)

    app.add_middleware(Hardening)
    return app


# ---- serving -----------------------------------------------------------------------

def scrub_environment() -> list[str]:
    """Remove every provider key (and the SDKs' own address overrides) from this process: visitors bring their own."""
    names = [v for vs in KEY_VARS.values() for v in vs] + ["ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "LOCAL_LLM_BASE_URL", "COMPAT_LLM_BASE_URL"]
    return [n for n in names if os.environ.pop(n, None) is not None]


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact": {"()": visitor_key.RedactFilter}},
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "plain", "filters": ["redact"], "stream": "ext://sys.stderr"}},
    "root": {"handlers": ["stderr"], "level": "INFO"},
    "loggers": {
        "uvicorn": {"handlers": [], "level": "INFO", "propagate": True},
        "uvicorn.error": {"handlers": [], "level": "INFO", "propagate": True},
        "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
        # The SDK's clients log every request's URL; the access log already says what a visitor asked for.
        **{name: {"level": "WARNING"} for name in ("anthropic", "httpx", "httpcore", "httpx2", "httpcore2")},
    },
}


def serve(host: str, port: int, root: Path) -> None:
    import uvicorn

    os.chdir(root)
    removed = scrub_environment()
    visitor_key.base_url()  # an address that is not this machine stops the server here, before any key arrives
    missing = [p for p in (*(s.cases for s in SETS.values()), *(r.report for r in REPORTS.values()), *RULES.values(), ci_page.COST_RECORD)
               if not Path(p).exists()]
    if missing:
        raise SystemExit(f"public mode needs the bundled recordings, missing here ({root}): {', '.join(missing)}")
    print(f"Trajectory Gate, public mode, on http://{host}:{port}/ (bundled recordings under {root})", flush=True)
    if removed:
        print(f"Public mode ignores the server's own provider keys; removed from this process: {', '.join(removed)}", flush=True)
    uvicorn.run(create_app(), host=host, port=port, log_config=LOGGING, access_log=False, proxy_headers=True,
                forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"), timeout_graceful_shutdown=3,
                server_header=False)
