"""tg: record, check, calibrate, pre-flight and import.

    tg init                                put a rules file, an example case and a CI workflow here
    tg record     --cases cases/           record every case (or --case NAME) with live tools
    tg check      --cases cases/           replay, judge, write the report; exit 1 if the gate fails
                  [--rules trajectory-rules.yaml]   rules for every case, under each case's own
    tg calibrate  --cases cases/ --runs 30 measure each case's natural deviation rate on this build
    tg preflight  --cases cases/           compare the tools now with the tools recorded
    tg flaky      --report-dir tg-report   the cases that make the gate noisy, from the last checks
    tg packs      [NAME --param k=a,b]     the ready-made rule packs, or one written out as a rules file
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
from .recording import now_iso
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
        out.append(call.tool)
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


def cmd_check(args: argparse.Namespace) -> int:
    target = _target(args.agent)
    cases_dir, out = Path(args.cases), Path(args.report_dir)
    paths = _recordings(cases_dir)
    unknown = set(args.case or []) - {p.stem for p in paths}
    if unknown:
        raise Unready(f"no recording for {', '.join(sorted(unknown))} in {cases_dir}")
    suite = _suite(args)
    _ready_agent(target)
    started = now_iso()
    result = run_suite(cases_dir, target.agent, alpha=args.alpha, workers=args.workers, only=args.case, suite=suite)
    run_url = None
    if os.environ.get("GITHUB_RUN_ID") and os.environ.get("GITHUB_REPOSITORY"):
        run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    body = write_report(result, out, rerecord=f"uv run tg record --cases {cases_dir.as_posix()} --case <case>", details_url=run_url,
                        **check_meta(args.agent, target, cases_dir, args.rules, started))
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
    target = _target(args.agent)
    _recordings(Path(args.cases))
    suite = _suite(args)
    _ready_agent(target)
    out = calibrate(Path(args.cases), target.agent, runs=args.runs, workers=args.workers, build=args.build, suite=suite)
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
    chk.set_defaults(func=cmd_check)
    cal = sub.add_parser("calibrate", help="measure each case's baseline deviation rate")
    common(cal)
    cal.add_argument("--rules", help="a rules file for every case, as for tg check")
    cal.add_argument("--runs", type=int, default=30)
    cal.add_argument("--workers", type=int, default=5)
    cal.add_argument("--build", default=os.environ.get("GITHUB_SHA", ""))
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
