"""tg: record, check, calibrate, pre-flight and import.

    tg init                                put a rules file, an example case and a CI workflow here
    tg record     --cases cases/           record every case (or --case NAME) with live tools
    tg check      --cases cases/           replay, judge, write the report; exit 1 if the gate fails
                  [--rules trajectory-rules.yaml]   rules for every case, under each case's own
    tg calibrate  --cases cases/ --runs 30 measure each case's natural deviation rate on this build
    tg preflight  --cases cases/           compare the tools now with the tools recorded
    tg flaky      --report-dir tg-report   the cases that make the gate noisy, from the last checks
    tg packs      [NAME --param k=a,b]     the ready-made rule packs, or one written out as a rules file
    tg import     run.jsonl --case NAME --cases cases/  turn a Claude Code, Codex or OTel run into a case
    tg run-cli    --engine claude-code|codex --workspace DIR   run your own coding-agent CLI on each case, a fresh copy each run
    tg check      --from-runs runs/        judge runs made elsewhere (tg run-cli, tg import) instead of replaying
    tg migrate    --from M1 --to M2 --runs 10   every case on both models: which moved, and where they left the route
    tg approve    --case NAME | --failing  re-record cases (or promote runs made elsewhere), with a commit message of what changed
    tg mcp-proxy  --record F -- <server> | --replay F   record an MCP session into a case, or answer from one
    tg mcp-tools  --against F -- <server>  the server's tool definitions against the approved recording's
    tg import-otel trace.jsonl --case NAME --cases cases/   turn a trace into a case
    tg serve      --cases cases/           browse recordings and the last check, run it, on http://127.0.0.1:8070/
                  [--public]               the hosted try-it for visitors (PUBLIC_MODE=1): the stand-in or their own key
    tg replay-pages --out _site            the static site of recorded runs (GitHub Pages), from this repository

--agent names the agent under test as module:object (default: the sample support desk).
Exit codes: 0 passed, 1 the gate failed, 2 the check could not run (the message says why),
3 inconclusive: no case failed, but at least one could not be told apart from its baseline
with the runs allowed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

from .gate import DEFAULT_SEQUENCE, calibrate, case_paths, run_suite
from .github import upsert_comment, write_output, write_step_summary
from .harness import record_case
from .otel_import import NotReplayable, read_otlp, to_recording
from .preflight import affected_cases, diff, load_lock, write_lock
from .recording import Recording, now_iso
from .report import write_report
from .rules import Rules, RulesError, load_suite
from .scaffold import ACTION_REF, init
from .targets import DEFAULT_AGENT, TargetError, build, check_meta, load, missing_key


EXIT = {"passed": 0, "failed": 1, "inconclusive": 3}


class Unready(Exception):
    """The command cannot run as asked; the message is for the user."""


def _target(spec: str):
    try:
        return load(spec)
    except TargetError as exc:
        raise Unready(str(exc)) from None


def _ready_agent(target) -> None:
    """Stop before any replay when the agent cannot be built or has no key for its model."""
    try:
        agent = build(target)
    except TargetError as exc:
        raise Unready(str(exc)) from None
    if (why := missing_key(agent)) is not None:
        raise Unready(why)


def _suite(args: argparse.Namespace) -> dict | None:
    if not getattr(args, "rules", None):
        return None
    try:
        return load_suite(Path(args.rules))
    except RulesError as exc:
        raise Unready(str(exc)) from None


def _recordings(cases_dir: Path) -> list[Path]:
    if not cases_dir.is_dir():
        raise Unready(f"no cases folder at {cases_dir}: record cases with tg record --cases {cases_dir.as_posix()}, or run tg init")
    paths = case_paths(cases_dir)
    if not paths:
        raise Unready(f"no recordings in {cases_dir}: record cases with tg record --cases {cases_dir.as_posix()}, or run tg init")
    return paths


def cmd_record(args: argparse.Namespace) -> int:
    target = _target(args.agent)
    _ready_agent(target)
    cases_dir = Path(args.cases)
    cases_dir.mkdir(parents=True, exist_ok=True)
    chosen = [(c, i) for c, i in target.cases() if not args.case or c in args.case]
    broken: list[tuple[str, list[str]]] = []
    for case, text in chosen:
        try:  # faults the case's own rules file declares are injected while recording too
            rules = Rules.for_recording(cases_dir / f"{case}.yaml")
        except RulesError as exc:
            raise Unready(f"{case}: {exc}") from None
        rec = record_case(target.agent(), case, text, target.live_tools(), faults=rules.faults)
        rec.save(cases_dir / f"{case}.yaml")
        print(f"{case:<32} {route_line(rec) or '(no tool calls)'}")
        # A recording that breaks its own case's rules is not a route to approve: every check would fail on it.
        if found := rules.violations(rec):
            broken.append((case, found))
    write_lock(cases_dir, target.agent().tool_specs)
    print(f"{len(chosen)} case(s) recorded in {cases_dir}; review them, then commit them as approved")
    if broken:
        print(f"\n{len(broken)} recording(s) break their own rules, so they are not routes to approve. Fix the agent "
              "(or the rules, if they are wrong) and record again:")
        for case, found in broken:
            print(f"  {case}: " + "; ".join(found))
        return 1
    return 0


def route_line(rec) -> str:
    """lookup_order -> check_policy | update_address, with | where the user spoke again in a conversation."""
    out = []
    for i, call in enumerate(rec.calls):
        if i and call.user_turn != rec.calls[i - 1].user_turn:
            out.append("|")
        out.append(("↳" if call.agent else "") + call.tool)
    return " -> ".join(out).replace(" -> | -> ", " | ")


def cmd_preflight(args: argparse.Namespace) -> int:
    cases_dir = Path(args.cases)
    locked = load_lock(cases_dir)
    if locked is None:
        print("no tools.lock.json: run tg record first")
        return 2
    try:
        agent = build(_target(args.agent))
    except TargetError as exc:
        raise Unready(str(exc)) from None
    changes = diff(locked, agent.tool_specs)
    for c in changes:
        print(f"{c.kind:<12} {c.tool}: {c.detail}")
    breaking = affected_cases(cases_dir, changes)
    for tool, cases in breaking.items():
        print(f"breaking change to {tool} affects {len(cases)} case(s): {', '.join(cases) or 'none'}")
    if not changes:
        print("tools unchanged")
    else:
        lines = ["**Tool changes since the recordings**", ""] + [f"- {c.kind}: `{c.tool}` {c.detail}" for c in changes]
        lines += [f"- `{tool}` is used by {len(cases)} case(s): {', '.join(cases) or 'none'}" for tool, cases in breaking.items()]
        write_step_summary("\n".join(lines) + "\n")
    return 1 if breaking and args.strict else 0


def _from_runs(args: argparse.Namespace) -> Path | None:
    if not getattr(args, "from_runs", None):
        return None
    folder = Path(args.from_runs)
    if not folder.is_dir():
        raise Unready(f"no runs folder at {folder}: make the runs with tg run-cli --out {folder.as_posix()}")
    return folder


def runs_meta(folder: Path, result, cases_dir: Path, rules_file: str | None, started: str) -> dict:
    """What a check of runs made elsewhere says it checked: the folder, and the model the runs report."""
    first = next((r for v in result.verdicts for r in v.replays), None)
    model = (first.model if first else {}) or {}
    harness = (first.environment or {}).get("harness") if first else None
    provider, name = model.get("provider", "unknown"), model.get("request_model", "unknown")
    return {"agent": f"runs in {folder.as_posix()}", "agent_description": f"{harness or 'agent'} runs from {folder.as_posix()}",
            "model": {"provider": provider, "model": name, "stand_in": False, "label": f"{provider}:{name}"},
            "cases_dir": str(cases_dir), "rules_file": rules_file, "build": os.environ.get("GITHUB_SHA") or None, "started_at": started}


def cmd_check(args: argparse.Namespace) -> int:
    from_runs = _from_runs(args)
    target = None if from_runs else _target(args.agent)
    cases_dir, out = Path(args.cases), Path(args.report_dir)
    paths = _recordings(cases_dir)
    unknown = set(args.case or []) - {p.stem for p in paths}
    if unknown:
        raise Unready(f"no recording for {', '.join(sorted(unknown))} in {cases_dir}")
    suite = _suite(args)
    if from_runs and args.tier == "cassette":
        raise Unready("--tier cassette replays the agent with the model's recorded answers; it cannot be used with --from-runs")
    if target is not None:
        if args.tier == "cassette":  # no model is called, so no key is needed: only that the agent can be built
            try:
                build(target)
            except TargetError as exc:
                raise Unready(str(exc)) from None
        else:
            _ready_agent(target)
    started = now_iso()
    result = run_suite(cases_dir, target.agent if target else None, alpha=args.alpha, workers=args.workers, only=args.case, suite=suite,
                       from_runs=from_runs, tier=args.tier)
    run_url = None
    if os.environ.get("GITHUB_RUN_ID") and os.environ.get("GITHUB_REPOSITORY"):
        run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    meta = runs_meta(from_runs, result, cases_dir, args.rules, started) if from_runs else check_meta(args.agent, target, cases_dir, args.rules, started)
    rerecord = (f"tg import {from_runs.as_posix()}/<case>/run-1.jsonl --case <case> --cases {cases_dir.as_posix()}" if from_runs
                else f"uv run tg record --cases {cases_dir.as_posix()} --case <case>")
    body = write_report(result, out, rerecord=rerecord, details_url=run_url, **meta)
    if args.junit:
        from .junit import junit_xml

        Path(args.junit).parent.mkdir(parents=True, exist_ok=True)
        Path(args.junit).write_text(junit_xml(result, suite=cases_dir.as_posix(), model=(meta.get("model") or {}).get("label")), encoding="utf-8")
    write_step_summary(body)
    write_output("verdict", result.verdict)
    if args.comment:
        repo, pr, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("TG_PR_NUMBER"), os.environ.get("GITHUB_TOKEN")
        if repo and pr and token:
            try:
                print("comment:", upsert_comment(repo, int(pr), token, body))
            except httpx.HTTPError as exc:  # the verdict stands; only the comment is missing
                print(f"could not post the pull request comment ({exc}); the verdict is in the job summary")
        else:
            print("not commenting: GITHUB_REPOSITORY, TG_PR_NUMBER and GITHUB_TOKEN are needed")
    print(body)
    return EXIT[result.verdict]


def cmd_calibrate(args: argparse.Namespace) -> int:
    from_runs = _from_runs(args)
    target = None if from_runs else _target(args.agent)
    _recordings(Path(args.cases))
    suite = _suite(args)
    if target is not None:
        _ready_agent(target)
    out = calibrate(Path(args.cases), target.agent if target else None, runs=args.runs, workers=args.workers, build=args.build, suite=suite,
                    from_runs=from_runs)
    for case, b in out.items():
        print(f"{case:<32} {b['deviations']} of {b['runs']} runs deviated")
    return 0


def cmd_study(args: argparse.Namespace) -> int:
    from .harness import ToolAgent
    from .llm import default_spec, make_llm
    from .study.run import run_study

    study_model = args.model or os.environ.get("TG_MODEL") or default_spec()

    def agent_for(v) -> ToolAgent:
        return ToolAgent(name="support-desk", system_prompt=v.prompt, tool_specs=list(v.tool_specs),
                         llm=make_llm(v.model or study_model), effort=v.effort or args.effort)

    from .study.mutations import first

    mutations = first(args.harmful, args.harmless)
    result = run_study(Path(args.cases), agent_for, Path(args.out), mutations=mutations, aa_runs=args.aa_runs, workers=args.workers)
    print(json.dumps(result, indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.dir)
    done = init(root, cases=args.cases, rules=args.rules, workflow=args.workflow, agent=args.agent, model=args.model, action=args.action)
    for item in done:
        where = item.path.relative_to(root) if item.path.is_relative_to(root) else item.path
        print(f"{item.action:<8} {where.as_posix()}" + (f"  ({item.note})" if item.note else ""))
    print(f"""
Next:
  1. Try the check here, with no key:
       TG_MODEL=policy-bot tg check --cases {args.cases} --rules {args.rules}
  2. Gate your own agent: write a module with agent(), live_tools() and cases(), then
       tg record --agent your_module --cases {args.cases}
     and review the recordings like code before you commit them.
  3. Set agent and model in {args.workflow},
     add the provider key as a repository secret (ANTHROPIC_API_KEY for
     anthropic:...), and open a pull request.""")
    return 0


def cmd_flaky(args: argparse.Namespace) -> int:
    from .flaky import flaky_report, read_history, statuses_text
    from .report import load_check

    out = Path(args.report_dir)
    try:
        record = load_check(out)
    except ValueError as exc:
        raise Unready(str(exc)) from None
    if record is None:
        raise Unready(f"no check report in {out}: run tg check --report-dir {out.as_posix()} first")
    flaky = flaky_report(record, read_history(out), window=args.window)
    if args.json:
        print(json.dumps(flaky, indent=2))
        return 0
    print(f"Over the last {flaky['checks']} check(s) of {record.get('agent')} on {(record.get('model') or {}).get('label', 'an unknown model')}:")
    for f in flaky["cases"]:
        b = f["baseline"]
        base = f"baseline {b['deviations']} of {b['runs']}" if b else "no baseline"
        r = f["recent"]
        print(f"  {f['case']:<32} {statuses_text(r['statuses']):<12} {base:<20} deviated {r['deviations']} of {r['runs']} recent runs"
              + ("  [quarantined]" if f.get("quarantined") else ""))
        for why in f["why"]:
            print(f"  {'':<32} {why}")
    if not flaky["cases"]:
        print("  no flaky cases")
    for q in flaky["quarantined"]:
        print(f"quarantined: {q['case']} ({q['reason']})")
    if flaky["no_baseline"]:
        print(f"{len(flaky['no_baseline'])} case(s) have no baseline, so any deviation fails them: {', '.join(flaky['no_baseline'])}")
        print(f"  measure them on main with tg calibrate --cases {record.get('cases_dir') or 'cases'} --runs 30")
    return 0


def cmd_packs(args: argparse.Namespace) -> int:
    import yaml

    from .packs import PACKS, PackError, as_rules

    if not args.name:
        print("Rule packs, used as packs: [name] or packs: [{name: {parameter: [values]}}] in a rules file:\n")
        for name, (_, params, about) in PACKS.items():
            takes = f" (parameters: {', '.join(sorted(params))})" if params else ""
            print(f"  {name:<14} {about}{takes}")
        print("\ntg packs <name> prints one as a rules file of its own.")
        return 0
    params: dict[str, list[str]] = {}
    for item in args.param or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise Unready(f"--param takes name=value[,value...], not {item!r}")
        params[key] = [v for v in value.split(",") if v]
    try:
        rules = as_rules(args.name, params)
        Rules.from_dict(rules)
    except (PackError, RulesError) as exc:
        raise Unready(str(exc)) from None
    print(f"# The {args.name} pack, written out: use it as packs: [{args.name}] or copy and edit these rules.")
    print(yaml.safe_dump(rules, sort_keys=False, allow_unicode=True, width=110, default_flow_style=None), end="")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    if args.public or os.environ.get("PUBLIC_MODE") == "1":
        from . import public

        try:
            public.serve(args.host, args.port, Path(args.root))
        except ValueError as exc:  # an address for the visitors' keys that is not this machine
            raise Unready(str(exc)) from None
        return 0
    from .server import Config, serve

    serve(Config(Path(args.cases), Path(args.report_dir), Path(args.rules) if args.rules else None, args.agent, args.workers),
          args.host, args.port)
    return 0


def cmd_replay_pages(args: argparse.Namespace) -> int:
    from .replay_pages import NoRecords, build

    try:
        written = build(Path(args.root), Path(args.out))
    except NoRecords as exc:
        raise Unready(str(exc)) from None
    print(f"{len(written)} pages in {args.out}, from the recorded runs under {args.root}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    try:
        rec = to_recording(read_otlp(Path(args.trace)), args.case, trace_id=args.trace_id)
    except NotReplayable as exc:
        print(f"cannot import: {exc}")
        return 2
    path = rec.save(Path(args.cases) / f"{args.case}.yaml")
    print(f"{path}: {route_line(rec)}")
    return 0


def cmd_import_any(args: argparse.Namespace) -> int:
    from .importers import ImportProblem, load

    try:
        rec = load(Path(args.file), args.case, fmt=args.format, prompt=args.prompt, model=args.model, workspace=args.workspace)
    except ImportProblem as exc:
        raise Unready(str(exc)) from None
    path = rec.save(Path(args.cases) / f"{args.case}.yaml")
    print(f"{path}: {route_line(rec) or '(no tool calls)'}")
    if not rec.input_text:
        print("the run's prompt is not in this file: give it with --prompt, or the case cannot be run again")
    return 0


def cmd_run_cli(args: argparse.Namespace) -> int:
    import yaml

    from .engines import Options, Refused, run_all

    if args.record and not args.cases:
        raise Unready("--record writes approved recordings: give the folder with --cases")
    if args.prompts:
        try:
            data = yaml.safe_load(Path(args.prompts).read_text(encoding="utf-8"))
        except OSError as exc:
            raise Unready(f"cannot read {args.prompts} ({exc.strerror})") from None
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
            raise Unready(f"{args.prompts} maps each case's name to its prompt, e.g. release-notes: Add release notes for 1.2")
        prompts = list(data.items())
    elif args.cases and not args.record:
        prompts = [(p.stem, Recording.load(p).input_text) for p in _recordings(Path(args.cases))]
    else:
        raise Unready("say what to run: --prompts prompts.yaml, or --cases with recorded cases")
    if args.case:
        prompts = [(c, t) for c, t in prompts if c in args.case]
    if not args.record and not args.out:
        raise Unready("give a folder for the runs with --out (or --record to write approved recordings)")
    opts = Options(engine=args.engine, binary=args.bin, workspace=Path(args.workspace), runs=1 if args.record else args.runs, model=args.model,
                   max_turns=args.max_turns, max_budget_usd=args.max_budget_usd, allowed_tools=args.allowed_tools,
                   setting_sources=args.setting_sources, bill_api_key=args.bill_api_key, timeout=args.timeout)
    try:
        results = run_all(opts, prompts, Path(args.out) if args.out else None, record_to=Path(args.cases) if args.record else None)
    except Refused as exc:
        raise Unready(str(exc)) from None
    unread = [r for r in results if r.recording is None]
    if args.record:
        print(f"{len(results) - len(unread)} case(s) recorded in {args.cases}; review them, then commit them as approved")
    else:
        print(f"{len(results) - len(unread)} run(s) in {args.out}; judge them with tg check --cases <cases> --from-runs {args.out}")
    return 1 if unread else 0


def _server(args: argparse.Namespace) -> list[str]:
    return [x for x in (args.server or []) if x != "--"] if args.server else []


def cmd_mcp_proxy(args: argparse.Namespace) -> int:
    from .mcp_proxy import ProxyError, record, replay

    try:
        if args.record and not args.replay:
            return record(_server(args), Path(args.record), case=args.case, prompt=args.prompt or "",
                          prefix=f"mcp__{args.server_name}__" if args.server_name else "", against=Path(args.against) if args.against else None)
        if args.replay and not args.record:
            return replay(Path(args.replay), trace=Path(args.trace) if args.trace else None, rules=Path(args.rules) if args.rules else None)
    except ProxyError as exc:
        raise Unready(str(exc)) from None
    raise Unready("use --record FILE -- <server command>, or --replay FILE")


def cmd_mcp_tools(args: argparse.Namespace) -> int:
    from .mcp_proxy import ProxyError, affected, approved_tools, diff_tools, list_tools

    try:
        approved = approved_tools(Path(args.against))
        if not _server(args):
            raise ProxyError("give the server's command after --, e.g. tg mcp-tools --against cases -- python server.py")
        init, tools = list_tools(_server(args))
    except ProxyError as exc:
        raise Unready(str(exc)) from None
    changes = diff_tools(approved, tools)
    name = (init.get("serverInfo") or {}).get("name") or "the server"
    print(f"{name}: {len(tools)} tool(s) now, {len(approved)} in the approved recording(s)")
    for c in changes:
        print(f"{c.kind:<12} {c.tool}: {c.detail}")
    for tool, cases in affected(Path(args.against), changes).items():
        print(f"{tool} is used by {len(cases)} case(s): {', '.join(cases) or 'none'}")
    if not changes:
        print("tool definitions unchanged")
    else:
        write_step_summary("\n".join(["**MCP tool changes since the approved recording**", ""]
                                      + [f"- {c.kind}: `{c.tool}` {c.detail}" for c in changes]) + "\n")
    kinds = {c.kind for c in changes}
    return 1 if "breaking" in kinds or (args.strict and "description" in kinds) else 0


def cmd_migrate(args: argparse.Namespace) -> int:
    from . import migrate
    from .gate import calibrate
    from .rules import Rules

    cases_dir = Path(args.cases)
    _recordings(cases_dir)
    suite = _suite(args)
    runs_mode = bool(args.from_runs or args.to_runs)
    if runs_mode:
        if not (args.from_runs and args.to_runs):
            raise Unready("--from-runs and --to-runs name the two folders of runs to compare; give both")
        for folder in (args.from_runs, args.to_runs):
            if not Path(folder).is_dir():
                raise Unready(f"no runs folder at {folder}")
        target = None
    else:
        if not (args.from_model and args.to_model):
            raise Unready("--from and --to name the two models, as provider:model (or compare runs made elsewhere with --from-runs and --to-runs)")
        target = _target(args.agent)
        before = os.environ.get("TG_MODEL")
        try:
            for spec in (args.from_model, args.to_model):
                os.environ["TG_MODEL"] = spec
                _ready_agent(target)
        finally:
            if before is None:
                os.environ.pop("TG_MODEL", None)
            else:
                os.environ["TG_MODEL"] = before
    report, new_sides = migrate.run(cases_dir, alpha=args.alpha, suite=suite, workers=args.workers, a=args.from_model, b=args.to_model,
                                    factory=target.agent if target else None, runs=args.runs,
                                    from_runs=Path(args.from_runs) if runs_mode else None, to_runs=Path(args.to_runs) if runs_mode else None)
    out = Path(args.out)
    migrate.write(report, out)
    print(migrate.markdown(report))
    print(f"report: {out / 'migration.md'}, {out / 'migration.html'}, {out / 'migration.json'}")
    approve = set(args.approve or [])
    unknown = approve - {r["case"] for r in report["cases"]}
    if unknown:
        raise Unready(f"no case called {', '.join(sorted(unknown))} in {cases_dir}")
    if args.approve_moved:
        approve |= {r["case"] for r in report["cases"] if r["moved"] != "same"}
    for case in sorted(approve):
        approved, side = new_sides[case]
        path = cases_dir / f"{case}.yaml"
        if runs_mode:
            rec = migrate.representative(side)
            if rec is None:
                print(f"{case}: no runs on the new side to promote")
                continue
            rec.case = case
            rec.source = {**rec.source, "repeat": None}
        else:
            rules = Rules.for_recording(path, suite)
            before = os.environ.get("TG_MODEL")
            os.environ["TG_MODEL"] = args.to_model
            try:
                rec = record_case(target.agent(), case, approved.inputs if approved.is_conversation else approved.input_text,
                                  target.live_tools(), faults=rules.faults)
            finally:
                if before is None:
                    os.environ.pop("TG_MODEL", None)
                else:
                    os.environ["TG_MODEL"] = before
        rec.save(path)
        print(f"approved on {report['to']['label']}: {case:<28} {route_line(rec) or '(no tool calls)'}")
    if args.calibrate_new:
        before = os.environ.get("TG_MODEL")
        if not runs_mode:
            os.environ["TG_MODEL"] = args.to_model
        try:
            done = calibrate(cases_dir, target.agent if target else None, runs=args.calibrate_runs, workers=args.workers,
                             build=os.environ.get("GITHUB_SHA", ""), suite=suite, from_runs=Path(args.to_runs) if runs_mode else None)
        finally:
            if not runs_mode:
                if before is None:
                    os.environ.pop("TG_MODEL", None)
                else:
                    os.environ["TG_MODEL"] = before
        print(f"recalibrated {len(done)} case(s) on {report['to']['label']}")
    if approve:
        print("Review the re-recorded cases and the new baselines like code before you commit them.")
    left = [r["case"] for r in report["cases"] if r["moved"] == "regressed" and r["case"] not in approve]
    return 1 if left else 0


def cmd_approve(args: argparse.Namespace) -> int:
    from . import migrate
    from .gate import load_runs
    from .rules import Rules, judge

    cases_dir = Path(args.cases)
    paths = {p.stem: p for p in _recordings(cases_dir)}
    unknown = set(args.case or []) - set(paths)
    if unknown:
        raise Unready(f"no recording for {', '.join(sorted(unknown))} in {cases_dir}")
    if not args.case and not args.failing:
        raise Unready("name the cases with --case, or approve every failing case with --failing")
    suite = _suite(args)
    from_runs = _from_runs(args)
    target = None if from_runs else _target(args.agent)
    if target is not None:
        _ready_agent(target)
    chosen = list(args.case or [])
    if args.failing:
        result = run_suite(cases_dir, target.agent if target else None, workers=args.workers, suite=suite, from_runs=from_runs)
        chosen += [v.case for v in result.failed if v.case not in chosen]
    if not chosen:
        print("nothing to approve: every case follows its approved route")
        return 0
    changes = []
    for case in chosen:
        path = paths[case]
        old = Recording.load(path)
        rules = Rules.for_recording(path, suite)
        if from_runs:
            runs = load_runs(from_runs, case, old)
            new = migrate.representative(migrate.Side("", [(r, judge(old, r, rules)) for r in runs]))
            if new is None:
                print(f"{case}: no runs in {from_runs} to promote")
                continue
            new.case, new.source = case, {**new.source, "repeat": None}
        else:
            new = record_case(target.agent(), case, old.inputs if old.is_conversation else old.input_text, target.live_tools(), faults=rules.faults)
        new.save(path)
        changes.append((case, route_line(old) or "(no tool calls)", route_line(new) or "(no tool calls)"))
        print(f"approved: {case:<28} {route_line(new) or '(no tool calls)'}")
    if not changes:
        return 1
    subject = (f"chore(cases): approve the new route of {changes[0][0]}" if len(changes) == 1
               else f"chore(cases): approve new routes for {len(changes)} cases")
    how = f"from the runs in {from_runs.as_posix()}" if from_runs else f"by re-recording with {args.agent}"
    body = [f"The approved recordings below were replaced {how}.", ""]
    for case, was, now in changes:
        body += [case, f"  was: {was}", f"  now: {now}", ""]
    message = subject + "\n\n" + "\n".join(body).rstrip() + "\n"
    if args.message_file:
        Path(args.message_file).write_text(message, encoding="utf-8")
    else:
        print("\n" + message)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tg", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, cases=True):
        p.add_argument("--agent", default=DEFAULT_AGENT, help="module or module:object exposing agent(), live_tools(), cases()")
        if cases:
            p.add_argument("--cases", default="cases", help="directory of approved recordings")

    ini = sub.add_parser("init", help="put a rules file, an example case and a CI workflow into a repository")
    ini.add_argument("--dir", default=".", help="the repository root (default: here)")
    ini.add_argument("--cases", default="cases", help="folder for the recordings, relative to --dir")
    ini.add_argument("--rules", default="trajectory-rules.yaml", help="the rules file for every case, relative to --dir")
    ini.add_argument("--workflow", default=".github/workflows/trajectory-gate.yml", help="where the CI workflow goes")
    ini.add_argument("--agent", default=DEFAULT_AGENT, help="the agent the workflow checks (default: the sample, so the first run passes)")
    ini.add_argument("--model", help="provider:model the workflow uses (default: the stand-in for the sample agent)")
    ini.add_argument("--action", default=ACTION_REF, help="the GitHub Action the workflow uses, as owner/repo@ref")
    ini.set_defaults(func=cmd_init)
    rec = sub.add_parser("record", help="record cases with live tools")
    common(rec)
    rec.add_argument("--case", action="append", help="only this case (repeatable)")
    rec.set_defaults(func=cmd_record)
    chk = sub.add_parser("check", help="replay every case and decide")
    common(chk)
    chk.add_argument("--case", action="append", help="only this case (repeatable)")
    chk.add_argument("--rules", help="a rules file for every case; each case's own <case>.rules.yaml adds to it")
    chk.add_argument("--alpha", type=float, default=DEFAULT_SEQUENCE["alpha"])
    chk.add_argument("--workers", type=int, default=5)
    chk.add_argument("--report-dir", default="tg-report")
    chk.add_argument("--comment", action="store_true", help="post or update the PR comment (in GitHub Actions)")
    chk.add_argument("--tier", choices=["live", "cassette"], default="live",
                     help="cassette: the model's answers come from the recording too, at no cost and with no key; a case whose prompt, "
                          "tools or model changed is inconclusive (needs a live run)")
    chk.add_argument("--junit", help="also write the verdicts as JUnit XML to this file (GitLab, Jenkins, Buildkite, CircleCI show it)")
    chk.add_argument("--from-runs", help="judge the runs in this folder (<case>/run-N.yaml or .jsonl, from tg run-cli or tg import) instead of replaying")
    chk.set_defaults(func=cmd_check)
    cal = sub.add_parser("calibrate", help="measure each case's baseline deviation rate")
    common(cal)
    cal.add_argument("--rules", help="a rules file for every case, as for tg check")
    cal.add_argument("--runs", type=int, default=30)
    cal.add_argument("--workers", type=int, default=5)
    cal.add_argument("--build", default=os.environ.get("GITHUB_SHA", ""))
    cal.add_argument("--from-runs", help="measure the baseline from the runs in this folder (tg run-cli on main) instead of replaying")
    cal.set_defaults(func=cmd_calibrate)
    pre = sub.add_parser("preflight", help="compare the tools now with the tools recorded")
    common(pre)
    pre.add_argument("--strict", action="store_true", help="exit 1 on a breaking change")
    pre.set_defaults(func=cmd_preflight)
    st = sub.add_parser("study", help="the seeded-regression study on the sample agent (needs a model key)")
    st.add_argument("--cases", default="cases")
    st.add_argument("--out", default="study")
    st.add_argument("--model", help="provider:model for the sample agent (default TG_MODEL, then LLM_MODEL)")
    st.add_argument("--effort", default="low")
    st.add_argument("--aa-runs", type=int, default=20)
    st.add_argument("--harmful", type=int, help="only the first N harmful changes, in the list's fixed order (default all 20)")
    st.add_argument("--harmless", type=int, help="only the first N harmless changes, in the list's fixed order (default all 20)")
    st.add_argument("--workers", type=int, default=5)
    st.set_defaults(func=cmd_study)
    srv = sub.add_parser("serve", help="browse the recordings and the last check, and run the check, in a browser")
    common(srv)
    srv.add_argument("--report-dir", default="tg-report", help="where tg check writes its report (read and written here)")
    srv.add_argument("--rules", help="a rules file for every case, as for tg check")
    srv.add_argument("--host", default=os.environ.get("TG_HOST") or "127.0.0.1", help="address to listen on (default 127.0.0.1; there is no login)")
    srv.add_argument("--port", type=int, default=int(os.environ.get("TG_PORT") or "8070"), help="port (default 8070)")
    srv.add_argument("--workers", type=int, default=5, help="replays run at once")
    srv.add_argument("--public", action="store_true",
                     help="the hosted try-it for visitors (also PUBLIC_MODE=1): the bundled sample cases, the stand-in or the "
                          "visitor's own key, with limits; ignores --cases, --report-dir, --rules and --agent")
    srv.add_argument("--root", default=".", help="in public mode, the folder holding examples/, replay/data/ and results/ (default: here)")
    srv.set_defaults(func=cmd_serve)
    fl = sub.add_parser("flaky", help="list the cases that make the gate noisy, from the last checks in a report folder")
    fl.add_argument("--report-dir", default="tg-report")
    fl.add_argument("--window", type=int, default=5, help="how many recent checks of the same agent and model to look back over")
    fl.add_argument("--json", action="store_true")
    fl.set_defaults(func=cmd_flaky)
    pk = sub.add_parser("packs", help="list the ready-made rule packs, or print one as a rules file")
    pk.add_argument("name", nargs="?", help="the pack to print")
    pk.add_argument("--param", action="append", help="a pack parameter as name=value[,value...], e.g. skills=release-notes")
    pk.set_defaults(func=cmd_packs)
    rp = sub.add_parser("replay-pages", help="build the static site of recorded runs (for GitHub Pages) from the records in this repository")
    rp.add_argument("--out", default="_site", help="folder for the site (replaced if it holds an earlier one)")
    rp.add_argument("--root", default=".", help="the repository's root, which holds results/, examples/ and replay/data/")
    rp.set_defaults(func=cmd_replay_pages)
    ia = sub.add_parser("import", help="turn a run into a case: Claude Code (stream-json, transcript, Agent SDK), codex exec --json, ATIF, "
                                       "OpenInference, OpenAI Agents SDK traces, LangChain/LangGraph messages or OTel")
    ia.add_argument("file")
    ia.add_argument("--case", required=True)
    ia.add_argument("--cases", default="cases")
    ia.add_argument("--format", choices=["claude-code-stream", "claude-code-transcript", "codex-exec", "atif", "openinference", "openai-agents",
                                         "langchain", "otel"], help="default: detected")
    ia.add_argument("--prompt", help="the prompt the run was given, when the file does not hold it (claude -p and codex exec streams)")
    ia.add_argument("--model", help="provider model id, when the file does not say (codex exec)")
    ia.add_argument("--workspace", help="the run's working folder, written as $WORKSPACE (default: the cwd the run reports)")
    ia.set_defaults(func=cmd_import_any)
    ap = sub.add_parser("approve", help="re-record cases whose new route is right (or promote runs made elsewhere), and write the commit message")
    common(ap)
    ap.add_argument("--case", action="append", help="approve this case (repeatable)")
    ap.add_argument("--failing", action="store_true", help="run the check and approve every case that fails it")
    ap.add_argument("--rules", help="a rules file for every case, as for tg check")
    ap.add_argument("--from-runs", help="promote the most common route among the runs in this folder instead of re-recording")
    ap.add_argument("--message-file", help="write the commit message here (default: print it)")
    ap.add_argument("--workers", type=int, default=5)
    ap.set_defaults(func=cmd_approve)
    mg = sub.add_parser("migrate", help="run every case on the old and the new model and report, case by case, which moved and where")
    common(mg)
    mg.add_argument("--from", dest="from_model", help="the model you use now, as provider:model (sets TG_MODEL for its runs)")
    mg.add_argument("--to", dest="to_model", help="the model to move to, as provider:model")
    mg.add_argument("--runs", type=int, default=10, help="runs per case per model (default 10)")
    mg.add_argument("--from-runs", help="instead of replaying: a folder of runs made on the old model (tg run-cli --model)")
    mg.add_argument("--to-runs", help="instead of replaying: a folder of runs made on the new model")
    mg.add_argument("--rules", help="a rules file for every case, as for tg check")
    mg.add_argument("--alpha", type=float, default=0.05, help="for 'reliably regressed', Holm-corrected across the cases (default 0.05)")
    mg.add_argument("--workers", type=int, default=5)
    mg.add_argument("--out", default="tg-migration", help="folder for migration.md, migration.json and migration.html")
    mg.add_argument("--approve", action="append", help="re-record this case on the new model (repeatable)")
    mg.add_argument("--approve-moved", action="store_true", help="re-record every case that moved on the new model")
    mg.add_argument("--calibrate-new", action="store_true", help="afterwards, measure every case's baseline on the new model")
    mg.add_argument("--calibrate-runs", type=int, default=30, help="runs per case for --calibrate-new (default 30)")
    mg.set_defaults(func=cmd_migrate)
    mp = sub.add_parser("mcp-proxy", help="between an MCP client and a stdio server: record the session into a case, or replay one with no server")
    mp.add_argument("--record", help="write the session to this recording when the client disconnects")
    mp.add_argument("--replay", help="answer the client from this recording; no server is started")
    mp.add_argument("--trace", help="replay: write what the client did to this run file, for tg check --from-runs")
    mp.add_argument("--rules", help="replay: a rules file whose ignored argument fields are left out of the lookup")
    mp.add_argument("--case", help="record: the case's name (default: the file's name)")
    mp.add_argument("--prompt", help="record: the task the agent was given, kept as the case's input")
    mp.add_argument("--server-name", help="record: name tools mcp__<name>__<tool>, as Claude Code does")
    mp.add_argument("--against", help="record: note tool-definition changes since this approved recording")
    mp.add_argument("server", nargs=argparse.REMAINDER, help="-- the server's command and arguments (record)")
    mp.set_defaults(func=cmd_mcp_proxy)
    mt = sub.add_parser("mcp-tools", help="ask a stdio MCP server for its tools and compare them with the approved recordings")
    mt.add_argument("--against", required=True, help="an approved recording, or a cases folder")
    mt.add_argument("--strict", action="store_true", help="exit 1 on a reworded description too, not only on a breaking change")
    mt.add_argument("server", nargs=argparse.REMAINDER, help="-- the server's command and arguments")
    mt.set_defaults(func=cmd_mcp_tools)
    rc = sub.add_parser("run-cli", help="run your own Claude Code or Codex on each case, in a fresh copy of a fixture workspace each run")
    rc.add_argument("--engine", required=True, choices=["claude-code", "codex"])
    rc.add_argument("--workspace", required=True, help="the fixture folder each run gets a fresh copy of (CLAUDE.md, .claude/, .mcp.json, code)")
    rc.add_argument("--prompts", help="YAML mapping each case's name to its prompt (to record new cases)")
    rc.add_argument("--cases", help="the cases folder: their prompts are run again, or --record writes them here")
    rc.add_argument("--case", action="append", help="only this case (repeatable)")
    rc.add_argument("--record", action="store_true", help="run each prompt once and write it as the approved recording in --cases")
    rc.add_argument("--runs", type=int, default=5, help="runs per case (default 5)")
    rc.add_argument("--out", help="folder for the runs: <case>/run-N.yaml, with the raw run-N.jsonl beside it")
    rc.add_argument("--bin", help="the CLI to run (default: claude or codex on PATH)")
    rc.add_argument("--model", help="the model the CLI should use (--model / -m)")
    rc.add_argument("--max-turns", type=int, default=30, help="Claude Code: --max-turns (default 30)")
    rc.add_argument("--max-budget-usd", type=float, help="Claude Code: --max-budget-usd, per run")
    rc.add_argument("--allowed-tools", help="Claude Code: --allowedTools, e.g. \"Read,Edit,Bash(git diff *)\"; anything else is denied")
    rc.add_argument("--setting-sources", default="project,local", help="Claude Code: --setting-sources (default project,local)")
    rc.add_argument("--bill-api-key", action="store_true", help="bill ANTHROPIC_API_KEY (Claude Code) or CODEX_API_KEY/OPENAI_API_KEY (Codex); "
                    "without it those are not passed on, and the CLI's own login is used. Required in CI")
    rc.add_argument("--timeout", type=int, default=900, help="seconds per run (default 900)")
    rc.set_defaults(func=cmd_run_cli)
    imp = sub.add_parser("import-otel", help="turn an OTLP JSON trace into a case")
    imp.add_argument("trace")
    imp.add_argument("--case", required=True)
    imp.add_argument("--cases", default="cases")
    imp.add_argument("--trace-id")
    imp.set_defaults(func=cmd_import)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Unready as exc:
        print(f"tg {args.command}: {exc}", file=sys.stderr)
        if args.command == "check":  # in GitHub Actions, say it where the verdict would have been
            write_step_summary(f"> [!WARNING]\n> Trajectory check could not run: {exc}\n")
            write_output("verdict", "not-run")
        return 2


if __name__ == "__main__":
    sys.exit(main())
