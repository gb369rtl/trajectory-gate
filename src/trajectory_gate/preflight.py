"""Tool-schema pre-flight: before replaying anything, compare the tools now with the tools recorded.

`tg record` writes tools.lock.json next to the cases: each tool's description and
input schema. On a pull request, the current tools are diffed against it and
each change is classed:

- breaking: a tool removed or renamed, a parameter removed, a parameter newly
  required, a type changed, or an allowed value removed
- additive: a new tool, or a new optional parameter
- description: the wording changed; replay will show whether behaviour moved

Cases are grouped by the tools they use, so a breaking change gives one grouped
message instead of the same failure on every case.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .llm import ToolSpec
from .recording import Recording

LOCK = "tools.lock.json"


@dataclass(frozen=True)
class ToolChange:
    tool: str
    kind: str  # breaking | additive | description
    detail: str


def write_lock(cases_dir: Path, specs: list[ToolSpec]) -> Path:
    path = cases_dir / LOCK
    data = {t.name: {"description": t.description, "input_schema": t.input_schema} for t in sorted(specs, key=lambda t: t.name)}
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return path


def diff(locked: dict[str, Any], current: list[ToolSpec]) -> list[ToolChange]:
    now = {t.name: {"description": t.description, "input_schema": t.input_schema} for t in current}
    changes: list[ToolChange] = []
    for name in sorted(set(locked) - set(now)):
        changes.append(ToolChange(name, "breaking", "tool removed or renamed"))
    for name in sorted(set(now) - set(locked)):
        changes.append(ToolChange(name, "additive", "new tool"))
    for name in sorted(set(locked) & set(now)):
        old, new = locked[name], now[name]
        if old["description"] != new["description"]:
            changes.append(ToolChange(name, "description", "description reworded"))
        changes += _schema_changes(name, old["input_schema"], new["input_schema"])
    return changes


def _schema_changes(tool: str, old: dict[str, Any], new: dict[str, Any]) -> list[ToolChange]:
    out = []
    op, np = old.get("properties", {}), new.get("properties", {})
    oreq, nreq = set(old.get("required", [])), set(new.get("required", []))
    for p in sorted(set(op) - set(np)):
        out.append(ToolChange(tool, "breaking", f"parameter {p} removed"))
    for p in sorted(set(np) - set(op)):
        out.append(ToolChange(tool, "breaking" if p in nreq else "additive", f"parameter {p} added" + (" as required" if p in nreq else " as optional")))
    for p in sorted(set(op) & set(np)):
        if op[p].get("type") != np[p].get("type"):
            out.append(ToolChange(tool, "breaking", f"parameter {p} type {op[p].get('type')} -> {np[p].get('type')}"))
        removed = set(op[p].get("enum", [])) - set(np[p].get("enum", [])) if "enum" in op[p] else set()
        if removed:
            out.append(ToolChange(tool, "breaking", f"parameter {p} no longer accepts {sorted(removed)}"))
        if p in nreq and p not in oreq:
            out.append(ToolChange(tool, "breaking", f"parameter {p} is now required"))
    return out


def affected_cases(cases_dir: Path, changes: list[ToolChange]) -> dict[str, list[str]]:
    """Breaking-changed tool -> the cases whose approved recording calls it."""
    tools = {c.tool for c in changes if c.kind == "breaking"}
    out: dict[str, list[str]] = {t: [] for t in sorted(tools)}
    for path in sorted(p for p in cases_dir.glob("*.yaml") if not p.name.endswith(".rules.yaml")):
        rec = Recording.load(path)
        for t in tools & set(rec.tool_sequence):
            out[t].append(rec.case)
    return out


def load_lock(cases_dir: Path) -> dict[str, Any] | None:
    path = cases_dir / LOCK
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
