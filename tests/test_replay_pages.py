"""The replay site: it builds from the records committed here, every link in it resolves under a subfolder,
and every page says it is a recording, with which model."""

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from trajectory_gate.cli import main
from trajectory_gate.replay_pages import QUICK_START, STUDY, build
from trajectory_gate.scaffold import ACTION_REF

ROOT = Path(__file__).resolve().parents[1]
BAND = re.compile(r"<div class='replay-band'.*?</div>", re.DOTALL)


class Refs(HTMLParser):
    """Every href and src in a page, and every id it defines."""

    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src") and value is not None:
                self.refs.append(value)
            elif name == "id" and value:
                self.ids.add(value)


def parse(page: Path) -> Refs:
    p = Refs()
    p.feed(page.read_text(encoding="utf-8"))
    return p


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("replay") / "_site"
    build(ROOT, out)
    return out


def pages(site: Path) -> list[Path]:
    return sorted(site.rglob("*.html"))


def test_the_site_builds_from_the_committed_records(site):
    for path in ("index.html", "study/index.html", "haiku/index.html", "haiku/flaky.html", "haiku/report.html",
                 "haiku/cases/fault-policy-down.html", "haiku-wobbly/cases/address-change-two-turns.html",
                 "stand-in/index.html", "stand-in/recordings.html", "stand-in/report.html",
                 "static/theme.css", "static/replay.css", "static/fonts/overpass.woff2", "static/fonts/OFL.txt"):
        assert (site / path).is_file(), path
    assert len(list((site / "stand-in" / "cases").glob("*.html"))) == 30
    assert sum(f.stat().st_size for f in site.rglob("*") if f.is_file()) < 5_000_000


def test_every_internal_link_and_asset_resolves(site):
    ids = {page: parse(page).ids for page in pages(site)}
    for page in pages(site):
        for ref in parse(page).refs:
            if ref.startswith(("https://", "http://", "data:")):
                continue
            path, _, fragment = ref.partition("#")
            target = (page.parent / path).resolve() if path else page
            where = f"{page.relative_to(site)} -> {ref}"
            assert target.is_relative_to(site.resolve()) and target.is_file(), where
            if fragment and target.suffix == ".html":
                assert fragment in ids[target] or fragment == "main" and "id='main'" in target.read_text(encoding="utf-8"), where
    for css in site.rglob("*.css"):
        for ref in re.findall(r"url\(([^)]+)\)", css.read_text(encoding="utf-8")):
            if not ref.startswith("data:"):
                assert (css.parent / ref.strip("'\"")).is_file(), f"{css.name}: {ref}"


def test_no_page_uses_an_absolute_path_or_a_local_one(site):
    for page in pages(site):
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"""(?:href|src)=["']/(?!/)""", text), page
        assert "url(/" not in text and "/home/" not in text and "/tmp/" not in text, page
        assert "fonts.googleapis" not in text and "fonts.gstatic" not in text, page


# The live pages (LIVE_BRIEF.md section 4): the front door and the CI page. Every other page is a replay.
LIVE = ("index.html", "ci/index.html")


def replay_pages(site: Path) -> list[Path]:
    return [p for p in pages(site) if p.relative_to(site).as_posix() not in LIVE]


def test_every_replay_page_carries_the_label_band(site):
    assert len(replay_pages(site)) == len(pages(site)) - 2
    for page in replay_pages(site):
        band = BAND.search(page.read_text(encoding="utf-8"))
        assert band and "replayed: not live." in band.group(0), page


def test_live_pages_are_labelled_live_and_never_carry_the_replay_band(site):
    ci = (site / "ci" / "index.html").read_text(encoding="utf-8")
    assert not BAND.search(ci) and "replayed: not live" not in ci
    assert "<div class='live-band' role='note'>" in ci and "<b>Live</b>: this page writes a workflow for the released Action" in ci
    front = (site / "index.html").read_text(encoding="utf-8")
    assert not BAND.search(front) and "live-band" not in front  # a mix of live and recorded: each section says which
    assert "<span class='live-tag'>live</span>The Action is released" in front


def test_every_page_has_a_content_security_policy_and_no_third_party_script(site):
    for page in pages(site):
        text = page.read_text(encoding="utf-8")
        assert '<meta http-equiv="Content-Security-Policy"' in text, page
        for src in re.findall(r"<script[^>]*src=['\"]([^'\"]+)", text):
            assert not src.startswith(("http:", "https:", "//")), (page, src)
        inline = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", text)
        if page.name == "report.html":  # its one inline script is allowed by its hash
            assert "'sha256-" in text and len(inline) == 1
        else:
            assert all("application/json" in attrs for attrs in inline), page


def test_a_stand_in_run_is_never_presented_as_a_real_model(site):
    for page in (site / "stand-in").rglob("*.html"):
        band = BAND.search(page.read_text(encoding="utf-8")).group(0)
        assert "stand-in model" in band and "not a real model" in band and "Haiku" not in band, page
    for folder in ("haiku", "haiku-wobbly", "study"):
        for page in (site / folder).rglob("*.html"):
            band = BAND.search(page.read_text(encoding="utf-8")).group(0)
            assert "Claude Haiku 5.5" in band and "anthropic:claude-haiku-5-5" in band and "stand-in" not in band, page


def test_the_front_door_puts_try_it_live_first_in_both_states(tmp_path):
    """LIVE_BRIEF.md section 4: while replay/live.json has no url the hosted button says it is being deployed and points
    to Run it yourself; once it has one, the button is Try it live. The Action is live in both states."""
    assert json.loads((ROOT / "replay" / "live.json").read_text(encoding="utf-8")) == {"url": ""}
    for url, words, href in (("", "Live version: being deployed", "#run-it-yourself"),
                             ("https://trajectory-gate.example.org/", "Try it live", "https://trajectory-gate.example.org/")):
        out = tmp_path / ("live" if url else "waiting")
        build(ROOT, out, url=url)
        text = (out / "index.html").read_text(encoding="utf-8")
        assert f"href='{href}'>{words}</a>" in text
        assert "<a class='btn' href='ci/index.html'>Add it to your CI</a>" in text
        order = [text.index(x) for x in ("id='try-h'>Try it live", "class='btn' href='ci/index.html'>Add it to your CI</a>", words + "</a>",
                                         "id='recorded-h'>See a recorded run", "id='own-h'>Run it yourself")]
        assert order == sorted(order)
        assert "id='run-it-yourself'" in text
        ci = (out / "ci" / "index.html").read_text(encoding="utf-8")
        assert (f"<a href='{url}'>the hosted try-it</a>" in ci) if url else ("the hosted try-it (being deployed)" in ci)


def test_live_json_must_hold_an_https_address(tmp_path):
    from trajectory_gate.replay_pages import NoRecords, live_url

    (tmp_path / "replay").mkdir()
    assert live_url(tmp_path) == ""
    (tmp_path / "replay" / "live.json").write_text('{"url": "http://example.org/"}', encoding="utf-8")
    with pytest.raises(NoRecords):
        live_url(tmp_path)
    (tmp_path / "replay" / "live.json").write_text('{"url": " https://x.example.org/ "}', encoding="utf-8")
    assert live_url(tmp_path) == "https://x.example.org/"


def test_the_landing_page_lists_real_model_runs_first_and_the_released_action(site):
    text = (site / "index.html").read_text(encoding="utf-8")
    order = [text.index(href) for href in ("study/index.html'>The study", "haiku/cases/fault-policy-down.html",
                                           "haiku-wobbly/cases/address-change-two-turns.html", "haiku/flaky.html", "stand-in/index.html")]
    assert order == sorted(order)
    assert f"- uses: {ACTION_REF}" in text and "docker compose up --build" in text and "git clone https://github.com/gb369rtl/trajectory-gate" in text
    assert "https://github.com/gb369rtl/trajectory-gate#the-problem" in text and "RESULTS.md" in text


def test_nothing_on_the_replay_can_run(site):
    for path in ("haiku/index.html", "haiku-wobbly/index.html", "stand-in/index.html"):
        text = (site / path).read_text(encoding="utf-8")
        assert '<button type="button" class="btn" disabled>Run check</button>' in text
        assert "data-run" not in text and "/api/" not in text and "healthz" not in text
        assert "In the replay this is not live" in text and QUICK_START in text


def test_the_study_page_shows_every_row_and_the_summary(site):
    text = (site / "study" / "index.html").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in (ROOT / STUDY / "rows.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert text.count("<th scope='row' class='change'>") == len(rows) == 25
    assert "7 of 10" in text and "3 of 10" in text and "0 of 5" in text and "40–89%" in text
    assert text.count("class='example'") == 3
    for kind in ("Caught", "Missed", "False alarm"):
        assert f">{kind}</span>" in text


def test_the_case_pages_say_what_the_real_model_did(site):
    outage = (site / "haiku" / "cases" / "fault-policy-down.html").read_text(encoding="utf-8")
    assert "retried the policy check and cancelled the order" in outage and "must not call cancel_order" in outage
    talk = (site / "haiku-wobbly" / "cases" / "address-change-two-turns.html").read_text(encoding="utf-8")
    assert "user 2" in talk and "lookup_order was skipped" in talk
    flaky = (site / "haiku" / "flaky.html").read_text(encoding="utf-8")
    assert "fault-lookup-timeout" in flaky and "19 of 30" in flaky


def test_the_command_builds_the_site_and_never_replaces_another_folder(tmp_path, capsys):
    assert main(["replay-pages", "--out", str(tmp_path / "site"), "--root", str(ROOT)]) == 0
    assert main(["replay-pages", "--out", str(tmp_path / "site"), "--root", str(ROOT)]) == 0  # an earlier site is replaced
    keep = tmp_path / "work" / "notes.txt"
    keep.parent.mkdir()
    keep.write_text("mine", encoding="utf-8")
    assert main(["replay-pages", "--out", str(keep.parent), "--root", str(ROOT)]) == 2
    assert keep.read_text(encoding="utf-8") == "mine"
    assert main(["replay-pages", "--out", str(tmp_path / "x"), "--root", str(tmp_path)]) == 2
    assert "repository's root" in capsys.readouterr().err


def test_the_recorded_data_holds_no_keys_or_local_paths():
    for path in (ROOT / "replay" / "data").rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"sk-ant-|sk-[A-Za-z0-9]{20}|AIza[0-9A-Za-z_-]{20}|gh[pousr]_[A-Za-z0-9]{20}", text), path
            assert "/home/" not in text, path


def test_the_pages_workflow_deploys_with_the_pinned_actions_and_least_privilege():
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8"))
    triggers = wf[True] if True in wf else wf["on"]
    assert triggers["push"] == {"branches": ["main"]} and "workflow_dispatch" in triggers
    assert wf["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert wf["concurrency"]["group"] == "pages"
    uses = [s["uses"] for job in wf["jobs"].values() for s in job["steps"] if "uses" in s]
    assert {"actions/configure-pages@v6", "actions/upload-pages-artifact@v5", "actions/deploy-pages@v5"} <= set(uses)
    build_step = next(s for s in wf["jobs"]["build"]["steps"] if "replay-pages" in s.get("run", ""))
    assert "--out _site" in build_step["run"]


def test_the_landing_page_says_how_few_catches_were_on_a_broken_case(site):
    """A catch counts when the gate fails the build on any case. The study's rows show only one of the seven caught harmful
    changes failed a case the change had broken, so a headline "7 of 10" alone overstates what the gate saw."""
    from trajectory_gate.replay_pages import _caught_on_broken
    rows = [json.loads(line) for line in (ROOT / "results" / "study-haiku-2026-11-27" / "rows.jsonl").read_text().splitlines() if line]
    caught, on_broken = _caught_on_broken(rows)
    assert (caught, on_broken) == (7, 1)
    landing = (site / "index.html").read_text(encoding="utf-8")
    assert landing.count("only 1 of the 7 on a case the change broke") == 2  # the study's line and the Measured tile


def test_the_front_door_says_how_to_use_it_with_your_own_ai_tool(site):
    text = (site / "index.html").read_text(encoding="utf-8")
    start = text.index("id='yours-h'>Use it with your own AI tool")
    assert start > text.index("id='own-h'>Run it yourself")
    section = text[start:text.index("</section>", start)]
    for words in ("tg run-cli --engine claude-code", "--from-runs runs", "--bill-api-key", "never reads a login or credential file",
                  "tg mcp-proxy --record", "--replay", "tg mcp-tools --against", "[mcp_servers.orders]", "&quot;mcpServers&quot;",
                  "Antigravity", "main branch", "Cursor", "Replay on a model of your own", "TG_MODEL=local:qwen3:8b", "no API money",
                  "local model, no API cost", "at least 64k", "#run-it-on-a-local-model"):
        assert words in section, words
    assert "trajectory-gate@main" not in section  # the released Action is still the one the page offers
    import html as _html
    import re as _re
    snippet = _html.unescape(_re.search(r"<pre class='code'>(\{.*?)</pre>", section, _re.S).group(1))
    assert json.loads(snippet)["mcpServers"]["orders"]["args"][-4:] == ["tg", "mcp-proxy", "--replay", "cases/refund.yaml"]
