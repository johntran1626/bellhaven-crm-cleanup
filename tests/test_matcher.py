"""Step 2 (Matcher): the Phase P rules C2, C5, C8, B6, B8 and the proposal ids."""

import json
import shutil
from pathlib import Path

import pytest

from bellhaven.decisions import Memory, record_decision
from bellhaven.matcher import Classifier, DryRun, MatchError, is_parent_account
from bellhaven.models import CrmAccount, CrmContact, ScrapedFacility, Tag, new_account_ref
from bellhaven.normalize import norm_street, norm_zip
from bellhaven.propose import proposal_id, propose, to_proposals
from bellhaven.snapshot import RAW, load_accounts, load_contacts, load_facilities

MONROE_BELL = "001U1750VLVJAGG1S5"
KETTERING_KEEPER = "001WR41PYNWXCAE2X4"
KETTERING_DUPS = ["0016KTS1UAWBRXS09J", "001B7XZAA3AFALS9GP"]
LIMA = "001LGFPBJY4N9MB6KL"
COLDWATER = "0016PVXH4B25HWR7QE"


def classify(accounts: list[CrmAccount] | None = None, contacts: list[CrmContact] | None = None,
             facilities: list[ScrapedFacility] | None = None) -> DryRun:
    return Classifier(accounts if accounts is not None else load_accounts(),
                      contacts if contacts is not None else load_contacts(),
                      facilities if facilities is not None else load_facilities()).run()


def changed(account_id: str, **fields: object) -> list[CrmAccount]:
    return [a.model_copy(update=fields) if a.account_id == account_id else a
            for a in load_accounts()]


def records_for(result: DryRun, account_id: str) -> list[str]:
    return [r.tag.value for r in result.records if r.account_id == account_id]


# ---------- C2: address cleaning ----------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("100 Main St Suite 200", "100 Main Street"),
        ("100 Main St, Ste. 4B", "100 Main St"),
        ("100 Main St #12", "100 Main St"),
        ("100 Main St Bldg C", "100 Main St"),
        ("45 Saint Lawrence Drive", "45 St Lawrence Dr"),
    ],
)
def test_units_and_saint_are_cleaned(a: str, b: str) -> None:
    assert norm_street(a) == norm_street(b)


@pytest.mark.parametrize("street", ["1 Floor Rd", "9 Unit Dr", "12 Suite Rd"])
def test_street_names_that_look_like_units_are_kept(street: str) -> None:
    spelled_out = street.replace(" Rd", " Road").replace(" Dr", " Drive")
    assert norm_street(street) == norm_street(spelled_out)
    assert len(norm_street(street).split()) == 3


def test_zip_plus_four_compares_on_five_digits() -> None:
    assert norm_zip("44883-1234") == norm_zip("44883")


# ---------- C8: parents found by name or missing address, not by having children ----------


def test_parent_detection() -> None:
    accounts = {a.account_id: a for a in load_accounts()}
    parents = [a for a in accounts.values() if is_parent_account(a)]
    assert len(parents) == 6
    assert not is_parent_account(accounts[LIMA])


def test_a_parent_without_children_is_still_a_parent() -> None:
    millstone_child = "0017JP8Z1UQ763BVK3"
    accounts = [a for a in load_accounts() if a.account_id != millstone_child]
    result = classify(accounts=accounts)
    assert all("Millstone Health Partners" not in (r.account_name or "") for r in result.records)


# ---------- C5: one outcome per account ----------


def test_an_account_matching_two_facilities_stops_the_run() -> None:
    facilities = load_facilities()
    goshen = next(f for f in facilities if f.slug == "bellhaven-of-goshen")
    twin = goshen.model_copy(update={"slug": "bellhaven-goshen-twin", "name": "Goshen Twin"})
    with pytest.raises(MatchError, match="strongly matches two website facilities"):
        classify(facilities=[*facilities, twin])


def test_every_account_has_at_most_one_outcome() -> None:
    result = classify()
    ids = [r.account_id for r in result.records if r.account_id]
    ids += [a.account_id for u in result.unresolved for a in u.accounts]
    assert len(ids) == len(set(ids))


def test_a_bellhaven_lookalike_still_goes_to_not_on_website() -> None:
    # Coldwater (MI, Bellhaven) renamed to look like Batavia (OH, no CRM match): it is only a
    # lookalike, so it goes to REVIEW / NOT_ON_WEBSITE (DECISIONS.md s.4 step 4), once.
    result = classify(accounts=changed(COLDWATER, name="Bellhaven of Batavia"))
    assert records_for(result, COLDWATER) == ["NOT_ON_WEBSITE"]
    rec = next(r for r in result.records if r.account_id == COLDWATER)
    assert any("Bellhaven of Batavia" in x and "lookalike" in x for x in rec.evidence.differed)
    batavia = [r for r in result.records if r.facility_name == "Bellhaven of Batavia"
               and r.account_id is None]
    assert [r.tag.value for r in batavia] == ["CREATE"]


def test_a_non_bellhaven_lookalike_stays_ok() -> None:
    assert records_for(classify(), "0015D74ZLRY810RGY5") == ["NAME_ONLY_LOOKALIKE"]


# ---------- B8: only active contacts count ----------


def test_inactive_contacts_do_not_make_a_keeper() -> None:
    contacts = [c.model_copy(update={"is_active": False}) if c.account_id == MONROE_BELL else c
                for c in load_contacts()]
    result = classify(contacts=contacts)
    stuck = [u for u in result.unresolved if any(a.account_id == MONROE_BELL for a in u.accounts)]
    assert stuck and "none has contacts" in stuck[0].question


# ---------- B6: duplicates follow a split keeper to its new account ----------


def test_duplicates_point_at_the_new_account_when_the_keeper_splits() -> None:
    result = classify(accounts=changed(KETTERING_KEEPER, lifetime_revenue=50_000,
                                       outstanding_ar=2_000))
    assert records_for(result, KETTERING_KEEPER) == ["CHOW_SPLIT"]
    for dup in KETTERING_DUPS:
        rec = next(r for r in result.records if r.account_id == dup)
        assert rec.writes[0].fields["duplicate_of_account"] == new_account_ref(KETTERING_KEEPER)


def test_duplicates_point_at_the_keeper_when_it_does_not_split() -> None:
    result = classify()
    for dup in KETTERING_DUPS:
        rec = next(r for r in result.records if r.account_id == dup)
        assert rec.writes[0].fields["duplicate_of_account"] == KETTERING_KEEPER


# ---------- proposals ----------


def test_proposal_ids_are_stable_and_unique() -> None:
    first = [p.proposal_id for p in to_proposals(classify())]
    again = [p.proposal_id for p in to_proposals(classify())]
    assert first == again and len(set(first)) == len(first)


def test_changed_writes_change_the_id_but_reason_text_does_not() -> None:
    before = next(r for r in classify().records if r.account_id == LIMA)
    assert proposal_id(before) == proposal_id(before.model_copy(update={"reason": "Reworded."}))
    after = next(r for r in classify(accounts=changed(LIMA, lifetime_revenue=48_000)).records
                 if r.account_id == LIMA)
    assert proposal_id(after) != proposal_id(before)  # the note's numbers changed


def test_propose_writes_proposals_json_into_the_run_folder(tmp_path: Path) -> None:
    run = tmp_path / "2026-12-18T120000Z"
    shutil.copytree(RAW / "website", run / "website")
    for name in ("crm_accounts.json", "crm_contacts.json"):
        shutil.copy(RAW / name, run / name)
    out = propose(run, Memory([]))  # no decisions: not the real data/decisions.jsonl
    saved = json.loads((run / "proposals.json").read_text())
    assert saved == json.loads(json.dumps(out))
    assert len(saved["proposals"]) == 46 and saved["unresolved"] == []
    assert saved["summary"]["NO_CHANGE"] == 25 and saved["summary"]["verdict FIX"] == 16


# ---------- rejected WEAK_MATCH -> CREATE (Close the Loop rule, DECISIONS.md s.3) ----------

UNION_SQ = "001GNU41AVXZRLLJ9P"
UNION_SQ_SITE = "Bellhaven at Union Square"
CLEARBROOK = "001BP1CWFQELP1V08N"  # unrelated account, used to make a second weak match


def _decide(log: Path, accts: list[CrmAccount], account_id: str, kind: str) -> Memory:
    """Record a human decision on the account's WEAK_MATCH for Union Square."""
    p = next(p for p in to_proposals(classify(accts))
             if p.record.account_id == account_id and p.record.tag is Tag.WEAK_MATCH)
    acct = next(a for a in accts if a.account_id == account_id)
    if kind == "rejected":
        record_decision(p, "rejected", acct, reason="different facility", path=log)
    else:
        record_decision(p, "approved", acct, suggestion=0, path=log)
    return Memory.load(log)


def _union_square(result: DryRun) -> list[str]:
    return [r.tag.value for r in result.records if r.facility_name == UNION_SQ_SITE]


def _run(accts: list[CrmAccount], memory: Memory) -> DryRun:
    return Classifier(accts, load_contacts(), load_facilities(), memory).run()


def test_a_rejected_weak_match_lets_the_facility_be_created(tmp_path: Path) -> None:
    accts = load_accounts()
    result = _run(accts, _decide(tmp_path / "d.jsonl", accts, UNION_SQ, "rejected"))
    assert _union_square(result) == ["CREATE"]
    assert records_for(result, UNION_SQ) == []  # the rejected account is left alone
    assert any(x.startswith(f"Union Square Senior Living ({UNION_SQ}): rejected WEAK_MATCH")
               for x in result.already_decided)


def test_an_approved_weak_match_still_blocks_create(tmp_path: Path) -> None:
    accts = load_accounts()
    result = _run(accts, _decide(tmp_path / "d.jsonl", accts, UNION_SQ, "approved"))
    assert _union_square(result) == []  # no CREATE, and the WEAK_MATCH is already decided


def test_a_reopened_rejection_goes_back_to_weak_match(tmp_path: Path) -> None:
    accts = load_accounts()
    memory = _decide(tmp_path / "d.jsonl", accts, UNION_SQ, "rejected")
    moved = changed(UNION_SQ, billing_street="250 Market St")  # address changed: reopens
    assert _union_square(_run(moved, memory)) == ["WEAK_MATCH"]


def test_create_needs_every_weak_match_rejected(tmp_path: Path) -> None:
    # Give an unrelated account the website phone: now two weak matches for Union Square.
    accts = changed(CLEARBROOK, phone="(330) 519-9639")
    log = tmp_path / "d.jsonl"
    one = _decide(log, accts, UNION_SQ, "rejected")
    assert sorted(_union_square(_run(accts, one))) == ["WEAK_MATCH"]  # Clearbrook still open
    both = _decide(log, accts, CLEARBROOK, "rejected")
    assert _union_square(_run(accts, both)) == ["CREATE"]


def test_a_rejection_for_another_facility_does_not_count(tmp_path: Path) -> None:
    accts = load_accounts()
    memory = _decide(tmp_path / "d.jsonl", accts, UNION_SQ, "rejected")
    # Still a similar name to Union Square Senior Living, but not the facility that was rejected.
    renamed = [f.model_copy(update={"name": "Bellhaven Union Square"})
               if f.name == UNION_SQ_SITE else f for f in load_facilities()]
    result = Classifier(accts, load_contacts(), renamed, memory).run()
    assert [r.tag.value for r in result.records
            if r.facility_name == "Bellhaven Union Square"] == []  # no CREATE
