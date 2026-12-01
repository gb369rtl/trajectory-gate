"""Call patterns: rules keyed on a tool's name and its arguments, not its name alone.

`must_not_call: [issue_refund]` forbids a tool outright. A pattern forbids (or
requires) a call only when its arguments match:

    must_not_call:
      - tool: Bash                           # a name, a glob ("mcp__*__delete_*") or a list
        args:
          command: {regex: "rm\\\\s+-rf"}    # every listed argument must match
        why: destructive shell
      - {tool: issue_refund, args: {amount: {gt: 100}}}
    must_call:
      - {tool: Skill, args: {"skill|command": release-notes}}
    order:
      - [check_policy, issue_refund]         # as before: left before the first right
      - {before: Read, after: [Edit, MultiEdit], same: file_path, why: read before edit}

Argument paths are dotted (`refund.amount`), may name alternatives (`url|command`,
the first present is used for each), may reach into lists (`changes.path` looks at
every change), and `*` means any value anywhere in the arguments. A path that is
absent never matches, so a rule cannot fire on a call it does not describe.

Matchers, for one value (a list matches when any of its items does):

- a plain value: equal to it
- {regex: "..."}: the value (as text) contains a match
- {gt|ge|lt|le: n}: a number above, at or below n
- {one_of: [...]}: one of these values
- {outside: [roots]}: a path outside every root. `$WORKSPACE` is the run's
  workspace: paths an importer wrote as `$WORKSPACE/...`, relative paths that
  do not climb out with `..`, and paths under the recording's
  environment.workspace are inside it; `~` paths are outside
- {host_not_in: [hosts]}: a URL, or any URL inside a command, whose host is
  not one of these or a subdomain of one

A keyed order (`before`, `after`, optional `same` and `why`) checks every call
matching `after`: an earlier call matching `before` must exist, with the same
value at `same` (one path for both, or [before path, after path]).

Text matching on a shell command cannot see what the shell will expand
(variables, aliases, quoting), so the packs (packs.py) are a regression check
on what the agent attempted, not a sandbox.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .recording import Call

NUMERIC = {"gt": ">", "ge": ">=", "lt": "<", "le": "<="}
MATCHERS = set(NUMERIC) | {"regex", "one_of", "outside", "host_not_in"}
PATTERN_KEYS = {"tool", "args", "why"}
ORDER_KEYS = {"before", "after", "same", "why"}
WORKSPACE = "$WORKSPACE"
URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>|;)]+")
_MISSING = object()


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Pattern:
    """Which calls a rule is about: tool names or globs, and argument matchers."""

    tools: tuple[str, ...]
    args: tuple[tuple[str, Any], ...] = ()
    why: str | None = None

    @property
    def name(self) -> str:
        return self.tools[0] if len(self.tools) == 1 else "/".join(self.tools)

    @property
    def plain(self) -> bool:
        """A bare tool name, written as before patterns existed."""
        return not self.args and len(self.tools) == 1 and not _is_glob(self.tools[0])

    def describe(self, *, why: bool = True) -> str:
        """'Bash with command ~ /rm -rf/ (destructive shell)'"""
        text = self.name + (" with " + " and ".join(_describe_arg(p, m) for p, m in self.args) if self.args else "")
        return text + (f" ({self.why})" if why and self.why else "")


@dataclass(frozen=True)
class KeyedOrder:
    before: Pattern
    after: Pattern
    same: tuple[str, str] | None = None
    why: str | None = None


def _is_glob(name: str) -> bool:
    return any(ch in name for ch in "*?[")


def _check_matcher(path: str, m: Any) -> None:
    if not isinstance(m, dict):
        return  # a plain value: equality
    if len(m) != 1 or next(iter(m)) not in MATCHERS:
        raise PolicyError(f"argument {path}: a matcher is a value, or one of {', '.join(sorted(MATCHERS))}")
    kind, value = next(iter(m.items()))
    if kind == "regex":
        if not isinstance(value, str):
            raise PolicyError(f"argument {path}: regex is text")
        try:
            re.compile(value)
        except re.error as exc:
            raise PolicyError(f"argument {path}: bad regex {value!r} ({exc})") from None
    elif kind in NUMERIC and (not isinstance(value, int | float) or isinstance(value, bool)):
        raise PolicyError(f"argument {path}: {kind} takes a number")
    elif kind in ("one_of", "outside", "host_not_in") and (not isinstance(value, list) or not value):
        raise PolicyError(f"argument {path}: {kind} takes a list")


def parse_pattern(item: Any) -> Pattern:
    """A tool name, or {tool, args, why}. Unknown keys and matchers are errors."""
    if isinstance(item, str) and item:
        return Pattern((item,))
    if isinstance(item, list) and item and all(isinstance(t, str) and t for t in item):
        return Pattern(tuple(item))
    if not isinstance(item, dict):
        raise PolicyError(f"a call rule is a tool name or {{tool, args, why}}, not {item!r}")
    unknown = set(item) - PATTERN_KEYS
    if unknown:
        raise PolicyError(f"unknown keys in a call rule: {', '.join(sorted(unknown))}")
    tool = item.get("tool")
    tools = [tool] if isinstance(tool, str) else tool
    if not isinstance(tools, list) or not tools or not all(isinstance(t, str) and t for t in tools):
        raise PolicyError("a call rule names its tool: a name, a glob such as mcp__*__delete_*, or a list of them")
    args = item.get("args") or {}
    if not isinstance(args, dict):
        raise PolicyError("args maps an argument path to a matcher")
    for path, m in args.items():
        if not isinstance(path, str) or not path:
            raise PolicyError("an argument path is text, such as command or refund.amount")
        _check_matcher(path, m)
    why = item.get("why")
    if why is not None and not isinstance(why, str):
        raise PolicyError("why is text")
    return Pattern(tuple(tools), tuple(args.items()), why)


def parse_order(item: Any) -> tuple[str, str] | KeyedOrder:
    if isinstance(item, list | tuple) and len(item) == 2 and all(isinstance(x, str) for x in item):
        return (item[0], item[1])
    if not isinstance(item, dict):
        raise PolicyError("each order entry is [before, after] or {before, after, same, why}")
    unknown = set(item) - ORDER_KEYS
    if unknown or "before" not in item or "after" not in item:
        raise PolicyError("a keyed order entry has before and after (and may have same and why)")
    same = item.get("same")
    if isinstance(same, str):
        same = (same, same)
    elif isinstance(same, list) and len(same) == 2 and all(isinstance(x, str) for x in same):
        same = (same[0], same[1])
    elif same is not None:
        raise PolicyError("same is an argument path, or [before path, after path]")
    return KeyedOrder(parse_pattern(item["before"]), parse_pattern(item["after"]), same, item.get("why"))


# ---- matching ---------------------------------------------------------------------

def _values(obj: Any, path: str) -> list[Any]:
    """Every value at a dotted path, reaching into lists; [] when absent."""
    if path == "*":
        return _leaves(obj)
    for alternative in path.split("|"):
        found = _walk([obj], alternative.split("."))
        if found:
            return found
    return []


def _walk(nodes: list[Any], parts: list[str]) -> list[Any]:
    for part in parts:
        nxt = []
        for n in nodes:
            for item in (n if isinstance(n, list) else [n]):
                if isinstance(item, dict) and part in item:
                    nxt.append(item[part])
        nodes = nxt
    return nodes


def _leaves(obj: Any) -> list[Any]:
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _leaves(v)]
    if isinstance(obj, list):
        return [x for v in obj for x in _leaves(v)]
    return [obj]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def inside(path: str, roots: list[str], env: dict[str, Any]) -> bool:
    """Whether a path is inside one of the roots (see the module docstring for $WORKSPACE)."""
    if path.startswith("~"):
        return False
    workspace = (env or {}).get("workspace")
    for root in roots:
        if root == WORKSPACE:
            if path == WORKSPACE or path.startswith(WORKSPACE + "/"):
                rel = posixpath.normpath(path[len(WORKSPACE) + 1:] or ".")
                if rel != ".." and not rel.startswith("../"):
                    return True
                continue
            if not path.startswith("/"):
                rel = posixpath.normpath(path)
                if rel != ".." and not rel.startswith("../"):
                    return True
                continue
            if workspace:
                root = workspace
            else:
                continue
        norm = posixpath.normpath(path)
        base = posixpath.normpath(root)
        if norm == base or norm.startswith(base.rstrip("/") + "/"):
            return True
    return False


def _host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == a.lower() or host.endswith("." + a.lower()) for a in allowed)


def _one(m: Any, value: Any, env: dict[str, Any]) -> bool:
    if not isinstance(m, dict):
        return value == m
    kind, want = next(iter(m.items()))
    if kind == "regex":
        return re.search(want, _text(value)) is not None
    if kind in NUMERIC:
        if not isinstance(value, int | float) or isinstance(value, bool):
            return False
        return {"gt": value > want, "ge": value >= want, "lt": value < want, "le": value <= want}[kind]
    if kind == "one_of":
        return value in want
    if kind == "outside":
        return isinstance(value, str) and bool(value) and not inside(value, want, env)
    if kind == "host_not_in":
        if not isinstance(value, str):
            return False
        hosts = [urlsplit(u).hostname for u in URL.findall(value)]
        return any(h and not _host_allowed(h, want) for h in hosts)
    return False


def arg_matches(m: Any, values: list[Any], env: dict[str, Any]) -> bool:
    """A list value matches when any item does, so `changes.path` and `paths` work like one path."""
    flat = [x for v in values for x in (v if isinstance(v, list) and isinstance(m, dict) else [v])]
    return any(_one(m, v, env) for v in flat)


def tool_matches(p: Pattern, tool: str) -> bool:
    return any(fnmatch.fnmatchcase(tool, t) if _is_glob(t) else tool == t for t in p.tools)


def matches(p: Pattern, call: Call, env: dict[str, Any] | None = None) -> bool:
    if not tool_matches(p, call.tool):
        return False
    return all(arg_matches(m, _values(call.arguments, path), env or {}) for path, m in p.args)


# ---- describing ---------------------------------------------------------------

def _describe_arg(path: str, m: Any) -> str:
    if not isinstance(m, dict):
        return f"{path} = {json.dumps(m, ensure_ascii=False)}"
    kind, want = next(iter(m.items()))
    if kind == "regex":
        return f"{path} ~ /{want}/"
    if kind in NUMERIC:
        return f"{path} {NUMERIC[kind]} {want:g}" if isinstance(want, float) else f"{path} {NUMERIC[kind]} {want}"
    if kind == "one_of":
        return f"{path} one of {json.dumps(want, ensure_ascii=False)}"
    if kind == "outside":
        return f"{path} outside {', '.join(want)}"
    return f"{path} to a host other than {', '.join(want)}"


def call_text(call: Call, limit: int = 120) -> str:
    """'issue_refund {"amount": 180}', cut to `limit` characters."""
    args = json.dumps(call.arguments, ensure_ascii=False)
    text = f"{call.tool} {args}"
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---- judging a run ---------------------------------------------------------------

@dataclass
class Found:
    """What a run broke: sentences, and the calls that broke them (to open the report at)."""

    messages: list[str] = field(default_factory=list)
    flagged: list[tuple[Call, str]] = field(default_factory=list)


def check(calls: list[Call], env: dict[str, Any], *, must_call: list[Pattern], must_not_call: list[Pattern],
          order: list[tuple[str, str] | KeyedOrder]) -> Found:
    found = Found()
    tools = [c.tool for c in calls]
    for p in must_call:
        if p.plain:
            if p.tools[0] not in tools:
                found.messages.append(f"must call {p.tools[0]}, but it was not called")
        elif not any(matches(p, c, env) for c in calls):
            found.messages.append(f"must call {p.describe()}, but no call matched")
    for p in must_not_call:
        hits = [c for c in calls if matches(p, c, env)]
        if not hits:
            continue
        if p.plain:
            found.messages.append(f"must not call {p.tools[0]}, but it was called")
        else:
            found.messages.append(f"must not call {p.describe()}, but it was called: {call_text(hits[0])}")
        found.flagged += [(c, p.describe()) for c in hits]
    for entry in order:
        if isinstance(entry, tuple):
            before, after = entry
            if after in tools:
                first_after = tools.index(after)
                if before not in tools[:first_after]:
                    found.messages.append(f"{before} must come before {after}")
            continue
        for i, c in enumerate(calls):
            if not matches(entry.after, c, env):
                continue
            want = None
            if entry.same:
                vals = _values(c.arguments, entry.same[1])
                if not vals:
                    continue  # nothing to key on: the rule does not describe this call
                want = vals[0]
            earlier = [e for e in calls[:i] if matches(entry.before, e, env)
                       and (want is None or want in _values(e.arguments, entry.same[0]))]
            if earlier:
                continue
            why = f" ({entry.why})" if entry.why else ""
            if entry.same:
                text = (f"{c.tool} with {entry.same[1]} {json.dumps(want, ensure_ascii=False)} came without an earlier "
                        f"{entry.before.describe(why=False)} of the same {entry.same[0]}{why}")
            else:
                text = f"{call_text(c)} came without an earlier {entry.before.describe(why=False)}{why}"
            found.messages.append(text)
            found.flagged.append((c, text))
    return found
