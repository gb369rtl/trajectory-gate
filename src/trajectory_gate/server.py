"""`tg serve`: browse a folder's recordings and the last check, and run the check from the browser.

    tg serve --cases cases --report-dir tg-report [--rules trajectory-rules.yaml] [--host 127.0.0.1] [--port 8070]

Pages: the last check (/), every recording (/recordings), one case
(/cases/<case>), where a failing case opens at the step its runs left the
approved route, and the flaky cases (/flaky). A check started from the page streams its progress (server-sent
events), can be stopped, and writes the same report folder `tg check` writes.

With no key for the agent's model, the sample agents switch to their rule-based
stand-in and every page says so. There is no login: bind to localhost and use
an SSH tunnel to reach it from elsewhere.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, pages
from .gate import Stopped, case_paths, run_suite
from .llm.factory import KEY_VARS
from .recording import Recording, now_iso
from .report import load_check, write_report
from .rules import Rules, RulesError, load_suite
from .targets import DEFAULT_AGENT, ENDPOINT_PROVIDERS, TargetError, build, check_meta, load, missing_key, model_info, short_reason
from .viewer import render

STATIC = Path(__file__).with_name("static")
RUNNING = ("running", "stopping")


class CheckRun:
    """One check at a time, started from the browser: its state and its progress events."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.state = "idle"  # idle | running | stopping | passed | failed | inconclusive | stopped | error
        self.stop_flag = threading.Event()
        self.total = 0
        self.decided: list[dict[str, Any]] = []
        self.message = ""
        self.started_at: str | None = None

    def begin(self) -> bool:
        with self.cond:
            if self.state in RUNNING:
                return False
            self.events, self.decided, self.total, self.message = [], [], 0, ""
            self.stop_flag.clear()
            self.state, self.started_at = "running", now_iso()
            return True

    def emit(self, event: str, data: dict[str, Any]) -> None:
        with self.cond:
            if event == "start":
                self.total = len(data["cases"])
            elif event == "case":
                self.decided.append(data)
            self.events.append((event, data))
            self.cond.notify_all()

    def finish(self, state: str, event: str, data: dict[str, Any]) -> None:
        with self.cond:
            self.state, self.message = state, data.get("message", "")
            self.events.append((event, data))
            self.cond.notify_all()

    def request_stop(self) -> bool:
        with self.cond:
            if self.state != "running":
                return False
            self.state = "stopping"
            self.stop_flag.set()
            self.cond.notify_all()
            return True

    def snapshot(self) -> dict[str, Any]:
        with self.cond:
            return {"state": self.state, "total": self.total, "decided": len(self.decided), "started_at": self.started_at,
                    "message": self.message, "cases": list(self.decided)}

    def stream(self) -> Iterator[str]:
        """Server-sent events: everything so far, then each new event until the run ends."""
        sent = 0
        while True:
            with self.cond:
                if sent >= len(self.events) and self.state in RUNNING:
                    self.cond.wait(timeout=15)
                batch = self.events[sent:]
                ended = self.state not in RUNNING
            sent += len(batch)
            if not batch and not ended:
                yield ": still running\n\n"  # keeps proxies from closing a quiet connection
            for event, data in batch:
                yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
            if ended and sent >= len(self.events):
                return


@dataclass
class Config:
    cases_dir: Path
    report_dir: Path
    rules_file: Path | None = None
    agent: str = DEFAULT_AGENT
    workers: int = 5
    target: Any = None
    agent_error: str | None = None
    model: dict[str, Any] = field(default_factory=dict)
    stand_in_reason: str | None = None

    def prepare(self) -> Config:
        """Load the agent once; with no key, switch a sample agent to its stand-in and say why."""
        try:
            self.target = load(self.agent)
        except TargetError as exc:
            self.agent_error = str(exc)
            return self
        reason, short = None, None
        try:
            agent = build(self.target)
            if (reason := missing_key(agent)) is not None:
                provider = model_info(agent)["provider"]
                short = short_reason(reason) if provider in ENDPOINT_PROVIDERS else f"no key for {provider} is set ({' or '.join(KEY_VARS[provider])})"
        except TargetError as exc:
            reason = short = str(exc)
        if reason and callable(getattr(self.target, "use_stand_in", None)):
            self.target.use_stand_in()
            self.stand_in_reason = short
            reason = None
        try:
            self.model = model_info(build(self.target))
        except TargetError as exc:
            reason = reason or str(exc)
        self.agent_error = reason
        return self


@dataclass
class CaseFile:
    name: str
    path: Path
    recording: Recording | None = None
    error: str | None = None


def read_cases(cases_dir: Path) -> list[CaseFile]:
    if not cases_dir.is_dir():
        return []
    out = []
    for path in case_paths(cases_dir):
        try:
            out.append(CaseFile(path.stem, path, Recording.load(path)))
        except Exception as exc:  # a broken file is listed with the reason, not fatal to the page
            out.append(CaseFile(path.stem, path, error=_first_line(exc)))
    return out


def _first_line(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {text[0] if text else ''}"


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="Trajectory Gate", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    run = CheckRun()
    app.state.cfg, app.state.run = cfg, run

    def report() -> tuple[dict[str, Any] | None, str | None]:
        try:
            return load_check(cfg.report_dir), None
        except (ValueError, OSError) as exc:
            return None, f"The report in {cfg.report_dir} could not be read ({_first_line(exc)}). Run the check again to replace it."

    def suite() -> dict[str, Any] | None:
        return load_suite(cfg.rules_file) if cfg.rules_file else None

    def view(**extra: Any) -> pages.View:
        record, record_error = report()
        return pages.View(cfg=cfg, cases=read_cases(cfg.cases_dir), record=record, record_error=record_error,
                          run=run.snapshot(), **extra)

    def why_not_ready(cases: list[CaseFile]) -> str | None:
        if cfg.agent_error:
            return cfg.agent_error
        if not cfg.cases_dir.is_dir():
            return f"There is no cases folder at {cfg.cases_dir}."
        if not cases:
            return f"There are no recordings in {cfg.cases_dir} to replay."
        try:
            suite()
        except RulesError as exc:
            return f"The rules file cannot be used: {exc}."
        return None

    # ---- pages ---------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def overview() -> str:
        return pages.overview(view())

    @app.get("/recordings", response_class=HTMLResponse)
    def recordings() -> str:
        return pages.recordings(view())

    @app.get("/cases/{case}", response_class=HTMLResponse)
    def case_page(case: str) -> HTMLResponse:
        v = view()
        found = next((c for c in v.cases if c.name == case), None)
        result = next((c for c in (v.record or {}).get("cases", []) if c["case"] == case), None)
        if found is None and result is None:
            return HTMLResponse(pages.not_found(v, case), status_code=404)
        rules, rules_error = None, None
        if found is not None:
            try:
                rules = Rules.for_recording(found.path, suite())
            except RulesError as exc:
                rules_error = str(exc)
        return HTMLResponse(pages.case_page(v, case, found, result, rules, rules_error))

    @app.get("/flaky", response_class=HTMLResponse)
    def flaky_page() -> str:
        return pages.flaky(view())

    @app.get("/report.html", response_class=HTMLResponse)
    def static_report() -> str:
        """The one-file report, drawn from check.json, so it matches the pages even if report.html is absent."""
        record, error = report()
        if record is None:
            raise HTTPException(404, error or "No check has run on these recordings yet.")
        return render(record)

    # ---- JSON ----------------------------------------------------------
    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        cases = read_cases(cfg.cases_dir)
        return {"status": "ok", "version": __version__, "cases_dir": str(cfg.cases_dir), "cases": len(cases),
                "report": (cfg.report_dir / "check.json").exists(), "check": run.snapshot()["state"],
                "agent": cfg.agent, "model": {k: cfg.model.get(k) for k in ("provider", "model", "stand_in")},
                "ready": why_not_ready(cases) is None}

    @app.get("/api/state")
    def api_state() -> dict[str, Any]:
        cases = read_cases(cfg.cases_dir)
        record, record_error = report()
        return {"cases_dir": str(cfg.cases_dir), "report_dir": str(cfg.report_dir),
                "rules_file": str(cfg.rules_file) if cfg.rules_file else None, "agent": cfg.agent, "model": cfg.model,
                "stand_in_reason": cfg.stand_in_reason, "not_ready": why_not_ready(cases),
                "recordings": [{"case": c.name, "steps": len(c.recording.calls) if c.recording else None, "error": c.error} for c in cases],
                "report": None if record is None else {k: record.get(k) for k in ("passed", "counts", "finished_at", "agent", "model")},
                "report_error": record_error, "check": run.snapshot()}

    @app.get("/api/report")
    def api_report() -> dict[str, Any]:
        record, error = report()
        if record is None:
            raise HTTPException(404, error or "No check has run on these recordings yet.")
        return record

    @app.get("/api/flaky")
    def api_flaky() -> dict[str, Any]:
        record, error = report()
        if record is None:
            raise HTTPException(404, error or "No check has run on these recordings yet.")
        if "flaky" not in record:
            raise HTTPException(404, "The last report was written before flaky cases were tracked. Run the check again.")
        return record["flaky"]

    @app.get("/api/cases/{case}")
    def api_case(case: str) -> dict[str, Any]:
        found = next((c for c in read_cases(cfg.cases_dir) if c.name == case), None)
        if found is None:
            raise HTTPException(404, f"There is no recording called {case} in {cfg.cases_dir}.")
        if found.recording is None:
            raise HTTPException(422, f"{found.path.name} cannot be read: {found.error}")
        record, _ = report()
        result = next((c for c in (record or {}).get("cases", []) if c["case"] == case), None)
        return {"recording": found.recording.to_dict(), "result": result}

    @app.post("/api/check", status_code=202)
    def start_check() -> JSONResponse:
        cases = read_cases(cfg.cases_dir)
        if (why := why_not_ready(cases)) is not None:
            return JSONResponse({"error": why}, status_code=400)
        if not run.begin():
            return JSONResponse({"error": "A check is already running. Stop it or wait for it to finish."}, status_code=409)
        threading.Thread(target=_run_check, args=(cfg, run, suite()), daemon=True, name="tg-check").start()
        return JSONResponse({"state": "running", "events": "/api/check/events"}, status_code=202)

    @app.post("/api/check/stop", status_code=202)
    def stop_check() -> JSONResponse:
        if not run.request_stop():
            return JSONResponse({"error": "No check is running."}, status_code=409)
        return JSONResponse({"state": "stopping"}, status_code=202)

    @app.get("/api/check/events")
    def check_events() -> StreamingResponse:
        return StreamingResponse(run.stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app


def _run_check(cfg: Config, run: CheckRun, suite: dict[str, Any] | None) -> None:
    started = now_iso()
    try:
        result = run_suite(cfg.cases_dir, cfg.target.agent, workers=cfg.workers, suite=suite, progress=run.emit, stop=run.stop_flag)
    except Stopped:
        snap = run.snapshot()
        run.finish("stopped", "stopped", {"decided": snap["decided"], "total": snap["total"],
                                          "message": f"Stopped after {snap['decided']} of {snap['total']} cases. The last complete report is unchanged."})
        return
    except Exception as exc:  # shown to the user as a sentence; the server keeps running
        run.finish("error", "failed", {"message": f"The check stopped with an error: {_first_line(exc)}"})
        return
    try:
        write_report(result, cfg.report_dir, rerecord=f"tg record --cases {cfg.cases_dir.as_posix()} --case <case>",
                     **check_meta(cfg.agent, cfg.target, cfg.cases_dir, str(cfg.rules_file) if cfg.rules_file else None, started))
    except OSError as exc:
        run.finish("error", "failed", {"message": f"The check finished but its report could not be written to {cfg.report_dir}: {exc.strerror or exc}."})
        return
    done = {"passed": result.passed, "failed": len(result.failed), "cases": len(result.verdicts)}
    if result.inconclusive:
        done |= {"verdict": result.verdict, "inconclusive": len(result.inconclusive)}
    run.finish(result.verdict, "done", done)


def serve(cfg: Config, host: str, port: int) -> None:
    import uvicorn

    app = create_app(cfg.prepare())
    where = f"http://{host}:{port}/"
    print(f"Trajectory Gate on {where}  (cases: {cfg.cases_dir}, report: {cfg.report_dir}, model: {cfg.model.get('label', 'not available')})", flush=True)
    if cfg.stand_in_reason:
        print(f"Using the rule-based stand-in: {cfg.stand_in_reason}", flush=True)
    if cfg.agent_error:
        print(f"The check cannot run from the page: {cfg.agent_error}", flush=True)
    if host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("TG_IN_CONTAINER"):
        print("Warning: there is no login. Keep this on localhost and reach it through an SSH tunnel.", flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning")
