"""Phase E: the full cycle on the fake CRM, and CHOW changes between approval and write."""

from pathlib import Path

from fake_crm import FakeCrm
from test_apply import BELL, LIMA, TIFFIN, ZANESVILLE, approve, go

from bellhaven.decisions import Memory, record_decision
from bellhaven.matcher import Classifier
from bellhaven.models import CrmAccount, Proposal, Verdict
from bellhaven.propose import to_proposals
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities


def needs_a_decision(accts: list[CrmAccount], log: Path) -> list[Proposal]:
    """Proposals a human would still have to approve or reject (FIX or REVIEW)."""
    result = Classifier(accts, load_contacts(), load_facilities(), Memory.load(log)).run()
    assert result.unresolved == [], [u.question for u in result.unresolved]
    return [p for p in to_proposals(result) if p.record.verdict is not Verdict.OK]


def approve_everything(accts: list[CrmAccount], log: Path) -> tuple[int, int]:
    """Approve every FIX whole; for every REVIEW approve its 'Needs Review' suggestion (the
    safe one), or its first suggestion if it has none. Returns (FIX, REVIEW) counts."""
    by_id = {a.account_id: a for a in accts}
    fix = review = 0
    for p in needs_a_decision(accts, log):
        acct = by_id.get(p.record.account_id or "")
        if p.record.verdict is Verdict.FIX:
            record_decision(p, "approved", acct, path=log)
            fix += 1
        else:
            sugg = p.record.suggested_writes
            pick = next((i for i, w in enumerate(sugg)
                         if w.fields.get("status") == "Needs Review"), 0)
            record_decision(p, "approved", acct, suggestion=pick, path=log)
            review += 1
    return fix, review


# ---------- idempotency: the full cycle ----------


def test_full_cycle_propose_approve_apply_propose_again(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    crm = FakeCrm(accts)

    review_facilities = {p.record.facility_name for p in needs_a_decision(accts, log)
                         if p.record.verdict is Verdict.REVIEW and p.record.facility_name}
    assert approve_everything(accts, log) == (23, 4)  # today's data: 23 FIX (7 RENAME), 4 REVIEW
    written, text = go(crm, log)
    assert written == 27, text
    assert "SKIPPED" not in text and "FAILED" not in text and "✗" not in text

    # Propose again on the corrected CRM: nothing is left to decide.
    after = list(crm.accounts.values())
    left = needs_a_decision(after, log)
    assert left == [], [f"{p.record.tag.value} {p.record.facility_name}" for p in left]

    # The end state, facility by facility (35 on the website):
    #  - NO_CHANGE: already correct (including the 3 created and the 2 new CHOW accounts);
    #  - applied REPARENT or RENAME that "would now be NO_CHANGE" (decided accounts are not
    #    re-proposed);
    #  - REVIEW items stay flagged Needs Review for a human (e.g. Union Square).
    result = Classifier(after, load_contacts(), load_facilities(), Memory.load(log)).run()
    no_change = {r.facility_name for r in result.records if r.tag.value == "NO_CHANGE"}
    decided = result.already_decided
    reparented = [d for d in decided if "applied REPARENT; would now be NO_CHANGE" in d]
    renamed = [d for d in decided if "applied RENAME; would now be NO_CHANGE" in d]
    still_review = [d for d in decided if d not in reparented + renamed]
    assert len(reparented) == 4 and len(renamed) == 7 and len(still_review) == 4
    assert all(d.split("applied ")[1].split(";")[0] == d.split("would now be ")[1]
               for d in still_review)  # the REVIEW items: same question, still for a human
    assert (len(no_change) + len(reparented) + len(renamed) + len(review_facilities)
            == len(load_facilities()))
    assert not no_change & review_facilities
    assert len(result.history) == 9  # 7 duplicates + 2 old CHOW accounts, left out
    assert {r.tag.value for r in result.records} == {"NO_CHANGE"}
    # Every account matched to the website now carries the website name (RENAME, REPARENT).
    by_id = {a.account_id: a for a in after}
    assert all(by_id[r.account_id or ""].name == r.facility_name for r in result.records)
    for d in reparented + renamed:
        acct = by_id[d.split("(")[-1].split(")")[0]]
        assert acct.name in {f.name for f in load_facilities()}, acct.name

    # A second apply finds nothing to do and writes nothing.
    calls = len(crm.writes())
    written, text = go(crm, log)
    assert written == 0 and len(crm.writes()) == calls
    assert "Nothing approved" in text


# ---------- CHOW: the account changes between approval and write ----------


def test_a_split_whose_ar_was_paid_before_the_write_is_not_split(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, TIFFIN)  # approved as CHOW_SPLIT (revenue and AR)
    crm = FakeCrm(accts)
    crm.accounts[TIFFIN] = crm.accounts[TIFFIN].model_copy(
        update={"outstanding_ar": 0, "updated_at": "2026-12-19 09:00:00Z"})
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == []
    assert "CHOW rule now says REPARENT" in text


def test_an_account_moved_under_bellhaven_before_the_write_is_not_written(
        tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, ZANESVILLE)  # approved as REPARENT + rename
    crm = FakeCrm(accts)
    crm.accounts[ZANESVILLE] = crm.accounts[ZANESVILLE].model_copy(
        update={"parent_id": BELL, "updated_at": "2026-12-19 09:00:00Z"})
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == []
    assert "changed since approval" in text and "CHOW rule now says NO_CHANGE" in text


def test_if_someone_already_made_the_approved_change_nothing_is_sent(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)  # Lima already has the website name; only the parent changes
    crm = FakeCrm(accts)
    crm.accounts[LIMA] = crm.accounts[LIMA].model_copy(
        update={"parent_id": BELL, "updated_at": "2026-12-19 09:00:00Z"})
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == [] and "already in the CRM" in text
