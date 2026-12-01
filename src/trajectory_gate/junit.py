"""The check as JUnit XML, which GitLab, Jenkins, Buildkite and CircleCI show as test results.

Each case is a testcase. A failed case is a <failure> (the reason, then the
explanation and the divergence), a case that could not be judged an <error>,
and an inconclusive or quarantined case is <skipped> with why, since JUnit
has no "undecided" and neither blocks the check by default. The verdict, the
model and alpha are properties of the suite.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from .gate import SuiteResult


def junit_xml(result: SuiteResult, *, suite: str = "cases", model: str | None = None) -> str:
    from .report import _explain

    counts = {"tests": len(result.verdicts), "failures": 0, "errors": 0, "skipped": 0}
    root = ET.Element("testsuites", name="trajectory-gate")
    ts = ET.SubElement(root, "testsuite", name=f"trajectory-gate: {suite}")
    props = ET.SubElement(ts, "properties")
    for name, value in (("verdict", result.verdict), ("model", model), ("alpha", str(result.alpha))):
        if value:
            ET.SubElement(props, "property", name=name, value=value)
    for v in result.verdicts:
        case = ET.SubElement(ts, "testcase", name=v.case, classname=f"trajectory-gate.{suite}", time="0")
        if v.quarantined:
            ET.SubElement(case, "skipped", message=f"quarantined: {v.quarantined}")
            counts["skipped"] += 1
        elif v.status == "fail":
            lines: list[Any] = [*v.violations, *_explain(v), *(b["text"] for b in v.budget if b["status"] == "fail")]
            el = ET.SubElement(case, "failure", message=v.reason or "drifted from the approved route", type="drift")
            el.text = "\n".join(str(x).replace("`", "") for x in lines) or v.reason
            counts["failures"] += 1
        elif v.status == "error":
            ET.SubElement(case, "error", message=v.reason or "could not be judged", type="error")
            counts["errors"] += 1
        elif v.status == "inconclusive":
            ET.SubElement(case, "skipped", message=f"inconclusive: {v.reason}")
            counts["skipped"] += 1
    for el in (root, ts):
        for k, n in counts.items():
            el.set(k, str(n))
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
