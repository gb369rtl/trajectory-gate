"""tg run-cli: run your own Claude Code or Codex on a fixture workspace, and keep each run as a recording.

Gating a coding-agent setup (CLAUDE.md, AGENTS.md, a skill, a hook, an MCP
config) means running the agent on a task before and after the change and
comparing routes. The agent's tools really run, so each run gets a fresh copy
of the fixture workspace in a temporary folder, removed afterwards; the
fixture itself is never touched.

    tg run-cli --engine claude-code --workspace fixture --prompts prompts.yaml --record --cases cases
    tg run-cli --engine claude-code --workspace fixture --cases cases --runs 5 --out runs
    tg check   --cases cases --rules trajectory-rules.yaml --from-runs runs

It runs the unmodified CLI you installed, signed in as you set it up. It never
reads, copies or forwards a login or credential file. Before the first run it
says how the runs will be billed:

- Claude Code: `claude -p` always bills ANTHROPIC_API_KEY when it is set (a
  surprise that has cost users real money), so the key is removed from the
  CLI's environment unless --bill-api-key says to bill it. Otherwise
  `claude auth status` says which login the runs use. Anthropic recommends
  API keys for products and automation; plans are for ordinary individual use.
- Codex: CODEX_API_KEY and OPENAI_API_KEY are removed unless --bill-api-key;
  otherwise `codex login status` says which login is used.
- In CI (CI or GITHUB_ACTIONS set), runs must bill an API key: OpenAI says not
  to use a ChatGPT login for CI on public or open-source repositories, and a
  plan is not meant for automated use.

Hardening, because the workspace's own configuration is what is under test and
it does run: Claude Code gets `--permission-mode dontAsk` (anything not allowed
is denied, never prompted), `--max-turns`, `--no-session-persistence`,
`--setting-sources project,local` (the repository's settings, not your personal
ones, so runs compare across machines), `--strict-mcp-config` with only the
workspace's own `.mcp.json`, and the prompt on stdin. Codex gets `exec --json`
in its `workspace-write` sandbox, `--ephemeral`, and the prompt after `--`.
Run only fixtures you trust: their hooks and MCP servers run as you.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .importers import ImportProblem, load

ENGINES = {"claude-code": "claude", "codex": "codex"}
ANTHROPIC_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
OPENAI_KEYS = ("CODEX_API_KEY", "OPENAI_API_KEY")
CLOUD = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
AUTH_WORDS = {
    "claude.ai": "a Claude plan's usage",
    "oauth_token": "a long-lived token from claude setup-token, on a Claude plan",
    "api_key": "an API key from your claude configuration",
    "api_key_helper": "an API key from your apiKeyHelper",
    "third_party": "a cloud provider's account",
}


class Refused(Exception):
    """The runs cannot start as asked; the message says why and what to do."""


@dataclass
class Options:
    engine: str
    binary: str | None
    workspace: Path
    runs: int = 1
    model: str | None = None
    max_turns: int = 30
    max_budget_usd: float | None = None
    allowed_tools: str | None = None
    setting_sources: str = "project,local"
    bill_api_key: bool = False
    timeout: int = 900


def in_ci(env: dict[str, str]) -> bool:
    return bool(env.get("CI") or env.get("GITHUB_ACTIONS"))


def find_binary(opts: Options) -> str:
    name = opts.binary or ENGINES[opts.engine]
    found = shutil.which(name)
    if not found:
        raise Refused(f"no {ENGINES[opts.engine]} binary at {name!r}: install the CLI, or give its path with --bin")
    return found


def billing(opts: Options, binary: str, env: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The CLI's environment, and what to tell the user about billing, before anything runs."""
    child = dict(env)
    said: list[str] = []
    if opts.engine == "claude-code":
        if opts.bill_api_key:
            if not env.get("ANTHROPIC_API_KEY"):
                raise Refused("--bill-api-key was given but ANTHROPIC_API_KEY is not set")
            child.pop("ANTHROPIC_AUTH_TOKEN", None)
            said.append("Billing: the API key in ANTHROPIC_API_KEY (claude -p always uses a key that is set).")
        else:
            if in_ci(env):
                raise Refused("In CI, runs must bill an API key: set ANTHROPIC_API_KEY from a secret and pass --bill-api-key. "
                              "A Claude plan is meant for ordinary individual use, not automation.")
            dropped = [k for k in ANTHROPIC_KEYS if child.pop(k, None)]
            if dropped:
                said.append(f"{' and '.join(dropped)} is set in your shell but is not passed on, so it is not billed; "
                            "pass --bill-api-key to bill it instead.")
            status = _run([binary, "auth", "status"], child)
            method = _auth_method(status.stdout)
            if status.returncode != 0 or method in (None, "none"):
                raise Refused("claude is not signed in: run claude and sign in, or set ANTHROPIC_API_KEY and pass --bill-api-key")
            said.append(f"Billing: your claude login (authMethod {method}: {AUTH_WORDS.get(method, 'as claude reports it')}). "
                        "Anthropic recommends an API key for automation (--bill-api-key).")
        if any(env.get(k) for k in CLOUD):
            said.append("A CLAUDE_CODE_USE_* variable is set, so claude bills that cloud provider's account.")
        return child, said
    # codex
    if opts.bill_api_key:
        key = env.get("CODEX_API_KEY") or env.get("OPENAI_API_KEY")
        if not key:
            raise Refused("--bill-api-key was given but neither CODEX_API_KEY nor OPENAI_API_KEY is set")
        child.pop("OPENAI_API_KEY", None)
        child["CODEX_API_KEY"] = key
        said.append("Billing: the OpenAI API key (passed to codex as CODEX_API_KEY).")
        return child, said
    if in_ci(env):
        raise Refused("In CI, Codex runs must bill an API key: OpenAI says do not use a ChatGPT login for CI on public or "
                      "open-source repositories. Set CODEX_API_KEY from a secret and pass --bill-api-key.")
    dropped = [k for k in OPENAI_KEYS if child.pop(k, None)]
    if dropped:
        said.append(f"{' and '.join(dropped)} is set in your shell but is not passed on; pass --bill-api-key to bill it instead.")
    status = _run([binary, "login", "status"], child)
    line = (status.stdout or status.stderr).strip().splitlines()[0] if (status.stdout or status.stderr).strip() else ""
    if status.returncode != 0:
        raise Refused(f"codex is not signed in ({line or 'codex login status failed'}): run codex login, or pass --bill-api-key")
    said.append(f"Billing: your codex login (codex login status: {line}).")
    return child, said


def _auth_method(text: str) -> str | None:
    try:
        data = json.loads(text or "")
    except json.JSONDecodeError:
        return None
    return data.get("authMethod") if isinstance(data, dict) else None


def _run(cmd: list[str], env: dict[str, str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=kw.pop("timeout", 60), check=False, **kw)


def command(opts: Options, work: Path, binary: str | None = None, prompt: str = "") -> list[str]:
    """The command for one run in `work` (a fresh copy of the workspace)."""
    binary = binary or opts.binary or ENGINES[opts.engine]
    if opts.engine == "claude-code":
        cmd = [binary, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk",
               "--max-turns", str(opts.max_turns), "--no-session-persistence", "--setting-sources", opts.setting_sources,
               "--strict-mcp-config"]
        if (work / ".mcp.json").exists():
            cmd += ["--mcp-config", str(work / ".mcp.json")]
        if opts.allowed_tools:
            cmd += ["--allowedTools", opts.allowed_tools]
        if opts.model:
            cmd += ["--model", opts.model]
        if opts.max_budget_usd is not None:
            cmd += ["--max-budget-usd", f"{opts.max_budget_usd:g}"]
        return cmd
    cmd = [binary, "exec", "--json", "--sandbox", "workspace-write", "--ephemeral"]
    if not (work / ".git").exists():
        cmd.append("--skip-git-repo-check")  # a throwaway copy of the fixture, not a checkout
    if opts.model:
        cmd += ["-m", opts.model]
    return cmd + ["--", prompt]


@dataclass
class RunResult:
    case: str
    run: int
    exit_code: int
    route: str
    recording: Path | None
    problem: str | None = None


def run_all(opts: Options, prompts: list[tuple[str, str]], out: Path | None, *, record_to: Path | None = None,
            say=print) -> list[RunResult]:
    """Run every prompt `opts.runs` times. With `record_to`, each case's one run becomes its approved recording there."""
    if not opts.workspace.is_dir():
        raise Refused(f"no workspace folder at {opts.workspace}")
    binary = find_binary(opts)
    child, said = billing(opts, binary, dict(os.environ))
    for line in said:
        say(line)
    say(f"Running {binary} on {len(prompts)} case(s), {opts.runs} run(s) each, each in a fresh copy of {opts.workspace}. "
        "The hooks, skills, CLAUDE.md and MCP servers in the workspace run (they are what is being gated): use fixtures you trust.")
    from .cli import route_line

    results = []
    for case, prompt in prompts:
        for i in range(1, opts.runs + 1):
            work = Path(tempfile.mkdtemp(prefix=f"tg-{case}-{i}-"))
            try:
                shutil.copytree(opts.workspace, work, symlinks=True, dirs_exist_ok=True)
                cmd = command(opts, work, binary, prompt)
                try:
                    done = subprocess.run(cmd, input=prompt if opts.engine == "claude-code" else None, cwd=work, env=child,
                                          capture_output=True, text=True, timeout=opts.timeout, check=False)
                    stdout, code = done.stdout, done.returncode
                except subprocess.TimeoutExpired as exc:
                    stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                    code = -1
                folder = (record_to if record_to else out / case)
                folder.mkdir(parents=True, exist_ok=True)
                raw = (out / case / f"run-{i}.jsonl") if out else (folder / f".{case}.jsonl")
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text(stdout, encoding="utf-8")
                try:
                    claude = opts.engine == "claude-code"  # its stream says its cwd; codex's does not
                    rec = load(raw, case, fmt="claude-code-stream" if claude else "codex-exec", prompt=prompt,
                               model=opts.model, workspace=None if claude else str(work))
                except ImportProblem as exc:
                    results.append(RunResult(case, i, code, "", None, str(exc)))
                    say(f"{case} run {i}: the output could not be read ({exc})")
                    continue
                finally:
                    if record_to:
                        raw.unlink(missing_ok=True)
                rec.source["repeat"] = i if not record_to else None
                path = rec.save(record_to / f"{case}.yaml" if record_to else out / case / f"run-{i}.yaml")
                route = route_line(rec) or "(no tool calls)"
                results.append(RunResult(case, i, code, route, path))
                say(f"{case:<28} run {i}: {route}" + (f"  (exit {code})" if code else ""))
            finally:
                shutil.rmtree(work, ignore_errors=True)
    return results
