"""Post the check's comment on the pull request, updating one comment in place on every push."""

from __future__ import annotations

import os

import httpx

from .report import MARKER

API = "https://api.github.com"


def upsert_comment(repo: str, pr: int, token: str, body: str, transport: httpx.BaseTransport | None = None) -> str:
    """Create the comment, or edit the one this check left before. Returns its URL."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    with httpx.Client(base_url=API, headers=headers, timeout=30.0, transport=transport) as client:
        page, existing = 1, None
        while existing is None:
            resp = client.get(f"/repos/{repo}/issues/{pr}/comments", params={"per_page": 100, "page": page})
            resp.raise_for_status()
            batch = resp.json()
            existing = next((c for c in batch if MARKER in (c.get("body") or "")), None)
            if len(batch) < 100:
                break
            page += 1
        if existing:
            resp = client.patch(f"/repos/{repo}/issues/comments/{existing['id']}", json={"body": body})
        else:
            resp = client.post(f"/repos/{repo}/issues/{pr}/comments", json={"body": body})
        resp.raise_for_status()
        return resp.json().get("html_url", "")


def write_step_summary(markdown: str) -> bool:
    """Append to the Actions job summary when running in GitHub Actions."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return False
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(markdown + "\n")
    return True


def write_output(name: str, value: str) -> bool:
    """Set a step output when running in GitHub Actions (the Action reads `verdict`)."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return False
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")
    return True
