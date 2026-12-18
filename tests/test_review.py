"""Step 4 (Review app): page layout, counter, before -> after, and decisions to the file only."""

import hashlib
import shutil
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import bellhaven.review as review
from bellhaven.decisions import Memory
from bellhaven.propose import propose
from bellhaven.review import (
    State,
    check_tag,
    counts,
    decide,
    load_state,
    make_handler,
    render_page,
)
from bellhaven.snapshot import RAW

LIMA = "001LGFPBJY4N9MB6KL"
SANDUSKY = "001SXSF4ELF0Z2LGDM"


@pytest.fixture
def run(tmp_path: Path) -> Path:
    folder = tmp_path / "runs" / "2026-12-18T120000Z"
    shutil.copytree(RAW / "website", folder / "website")
    for name in ("crm_accounts.json", "crm_contacts.json"):
        shutil.copy(RAW / name, folder / name)
    propose(folder, Memory([]))
    return folder


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "decisions.jsonl"


def pid(state: State, account_id: str) -> str:
    return next(p.proposal_id for p in state.proposals if p.record.account_id == account_id)


def item_html(page: str, proposal_id: str) -> str:
    start = page.index(f"id='{proposal_id}'")
    return page[start: page.index("<div class='item", start + 1)]


def folder_hash(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def test_sections_are_fix_then_review_then_collapsed_ok(run: Path, log: Path) -> None:
    page = render_page(load_state(run, log))
    fix, rev, ok = page.index("<h2>FIX (23)"), page.index("<h2>REVIEW (4)"), page.index("OK (19)")
    assert fix < rev < ok
    assert "<details><summary>OK (19)" in page  # collapsed: no 'open' attribute


def test_counter_starts_at_zero_of_twenty(run: Path, log: Path) -> None:
    assert counts(load_state(run, log)) == (0, 27)
    assert "Decided: 0</b> · <b>Undecided: 27" in render_page(load_state(run, log))


def test_writes_show_before_and_after(run: Path, log: Path) -> None:
    state = load_state(run, log)
    lima = item_html(render_page(state), pid(state, LIMA))
    assert "REPARENT / FIX" in lima and "<th>before</th><th>after</th>" in lima
    parent_row = lima[lima.index("<td>parent_id</td>"):]
    before, after = parent_row.index("Harborview Care Group"), parent_row.index("Bellhaven Senior")
    assert before < after
    assert "revenue $47,000 · AR $0" in lima and "✓ street:" in lima and "✗ phone:" in lima


def test_a_create_has_no_before_values(run: Path, log: Path) -> None:
    page = render_page(load_state(run, log))
    batavia = page[page.index("<b>Bellhaven of Batavia</b>"):]
    assert "Create a new account" in batavia
    assert "<td>billing_street</td><td>—</td><td>2000 Hospital Dr</td>" in batavia


def test_approve_writes_one_line_and_updates_the_counter(run: Path, log: Path) -> None:
    before = folder_hash(run)
    msg = decide(load_state(run, log), {"proposal_id": pid(load_state(run, log), LIMA),
                                        "decision": "approved"})
    assert msg.startswith("Saved: approved REPARENT")
    assert len(log.read_text().splitlines()) == 1
    state = load_state(run, log)
    assert counts(state) == (1, 26)
    lima = item_html(render_page(state), pid(state, LIMA))
    assert "badge ok'>Approved" in lima and "Approve all writes" not in lima
    assert folder_hash(run) == before  # the run folder (CRM copy) is untouched


def test_reject_and_review_suggestions(run: Path, log: Path) -> None:
    state = load_state(run, log)
    sandusky = pid(state, SANDUSKY)
    assert decide(state, {"proposal_id": sandusky, "decision": "approved",
                          "suggestion": "1"}).startswith("Saved")
    page = item_html(render_page(load_state(run, log)), sandusky)
    assert "Approved suggestion 2" in page and "Approve suggestion 1" in page  # compatible
    state = load_state(run, log)
    zanesville = pid(state, "001H1JMVZWP46D5VUF")
    assert decide(state, {"proposal_id": zanesville, "decision": "rejected"}).startswith(
        "Not saved: a rejection needs a short reason")
    assert decide(state, {"proposal_id": zanesville, "decision": "rejected",
                          "reason": "name is <wrong>"}).startswith("Saved")
    page = item_html(render_page(load_state(run, log)), zanesville)
    assert "badge rej'>Rejected: name is &lt;wrong&gt;" in page
    assert counts(load_state(run, log)) == (2, 25)


def test_refused_decisions_save_nothing(run: Path, log: Path) -> None:
    state = load_state(run, log)
    assert decide(state, {"proposal_id": "nope", "decision": "approved"}).startswith("Unknown")
    assert decide(state, {"proposal_id": pid(state, LIMA), "decision": "maybe"}).startswith(
        "Unknown")
    msg = decide(state, {"proposal_id": pid(state, LIMA), "decision": "approved",
                         "suggestion": "0"})
    assert msg.startswith("Not saved")
    assert not log.exists() or log.read_text() == ""


def test_clicking_through_the_real_server(run: Path, log: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(run, log))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as resp:
            assert "Undecided: 27" in resp.read().decode()
        form = urllib.parse.urlencode({"proposal_id": pid(load_state(run, log), LIMA),
                                       "decision": "approved"}).encode()
        with urllib.request.urlopen(base + "/decide", data=form) as resp:  # follows the 303
            page = resp.read().decode()
        assert "Saved: approved REPARENT" in page and "Undecided: 26" in page
    finally:
        server.shutdown()
    assert len(log.read_text().splitlines()) == 1


def test_the_review_app_cannot_reach_the_crm() -> None:
    source = Path(review.__file__).read_text()
    assert "urllib.request" not in source and "http_getter" not in source
    assert "bellhaven.fetch" not in source and "CRM_API" not in source


def test_a_batch_shows_only_its_tag_and_deciding_still_works(run: Path, log: Path) -> None:
    state = load_state(run, log)
    page = render_page(state, tag="REPARENT")
    assert "Batch: REPARENT only" in page and "4 item(s), 4 undecided in this batch" in page
    shown = [p for p in state.proposals if f"id='{p.proposal_id}'" in page]
    assert len(shown) == 4 and {p.record.tag.value for p in shown} == {"REPARENT"}
    assert "<h2>REVIEW" not in page and "OK (" not in page
    assert "Decided: 0" in page and "of 27 FIX and REVIEW items" in page  # counter: all items
    assert decide(state, {"proposal_id": pid(state, LIMA), "decision": "approved"}).startswith(
        "Saved")
    assert "4 item(s), 3 undecided in this batch" in render_page(load_state(run, log),
                                                                 tag="REPARENT")


def test_a_batch_can_be_a_verdict_and_a_wrong_tag_is_refused(run: Path, log: Path) -> None:
    page = render_page(load_state(run, log), tag="REVIEW")
    assert "4 item(s)" in page and "<h2>FIX" not in page
    assert check_tag("CHOW_SPLIT") == "CHOW_SPLIT"
    with pytest.raises(ValueError, match="unknown TAG"):
        check_tag("REPARNT")
