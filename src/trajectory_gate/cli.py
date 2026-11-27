"""tg: record, check, calibrate, pre-flight and import.

    tg record     --cases cases/           record every case (or --case NAME) with live tools
    tg check      --cases cases/           replay, judge, write the report; exit 1 if the gate fails
                  [--rules trajectory-rules.yaml]   rules for every case, under each case's own
    tg calibrate  --cases cases/ --runs 30 measure each case's natural deviation rate on this build
    tg preflight  --cases cases/           compare the tools now with the tools recorded
    tg import-otel trace.jsonl --case NAME --cases cases/   turn a trace into a case

--agent names the agent under test as module:object (default: the sample support desk).
Exit codes: 0 passed, 1 the gate failed, 2 the check could not run (the message says why).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .gate import DEFAULT_SEQUENCE, calibrate, case_paths, run_suite
from .github import upsert_comment, write_step_summary
from .harness import record_case
from .otel_import import NotReplayable, read_otlp, to_recording
from .preflight import affected_cases, diff, load_lock, write_lock
from .report import comment, summary
from .rules import RulesError, load_suite
from .targets import DEFAULT_AGENT, TargetError, build, load, missing_key
from .viewer import render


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
    for case, text in chosen:
        rec = record_case(target.agent(), case, text, target.live_tools())
        rec.save(cases_dir / f"{case}.yaml")
        print(f"{case:<32} {' -> '.join(rec.tool_sequence) or '(no tool calls)'}")
    write_lock(cases_dir, target.agent().tool_specs)
    print(f"{len(chosen)} case(s) recorded in {cases_dir}; review them, then commit them as approved")
    return 0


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
    out.mkdir(parents=True, exist_ok=True)
    result = run_suite(cases_dir, target.agent, alpha=args.alpha, workers=args.workers, only=args.case, suite=suite)
    run_url = None
    if os.environ.get("GITHUB_RUN_ID") and os.environ.get("GITHUB_REPOSITORY"):
        run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    body = comment(result, rerecord=f"uv run tg record --cases {cases_dir.as_posix()} --case <case>", details_url=run_url)
    (out / "comment.md").write_text(body, encoding="utf-8", newline="\n")
    (out / "summary.json").write_text(json.dumps(summary(result), indent=2), encoding="utf-8")
    (out / "report.html").write_text(render(result), encoding="utf-8", newline="\n")
    write_step_summary(body)
    if args.comment:
        repo, pr, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("TG_PR_NUMBER"), os.environ.get("GITHUB_TOKEN")
        if repo and pr and token:
            print("comment:", upsert_comment(repo, int(pr), token, body))
        else:
            print("not commenting: GITHUB_REPOSITORY, TG_PR_NUMBER and GITHUB_TOKEN are needed")
    print(body)
    return 0 if result.passed else 1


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

    result = run_study(Path(args.cases), agent_for, Path(args.out), aa_runs=args.aa_runs, workers=args.workers)
    print(json.dumps(result, indent=2))
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    try:
        rec = to_recording(read_otlp(Path(args.trace)), args.case, trace_id=args.trace_id)
    except NotReplayable as exc:
        print(f"cannot import: {exc}")
        return 2
    path = rec.save(Path(args.cases) / f"{args.case}.yaml")
    print(f"{path}: {' -> '.join(rec.tool_sequence)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tg", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, cases=True):
        p.add_argument("--agent", default=DEFAULT_AGENT, help="module or module:object exposing agent(), live_tools(), cases()")
        if cases:
            p.add_argument("--cases", default="cases", help="directory of approved recordings")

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
    st.add_argument("--workers", type=int, default=5)
    st.set_defaults(func=cmd_study)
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
        return 2


if __name__ == "__main__":
    sys.exit(main())
