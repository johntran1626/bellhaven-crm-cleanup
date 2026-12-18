"""Step 3 (Decision memory): what is remembered, what reopens, and what decisions are refused."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from bellhaven.decisions import (
    DecisionError,
    Event,
    Memory,
    account_fingerprint,
    append,
    pending_approvals,
    record_decision,
)
from bellhaven.matcher import Classifier, DryRun
from bellhaven.models import CrmAccount, Proposal, ScrapedFacility
from bellhaven.propose import to_proposals
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities

LIMA = "001LGFPBJY4N9MB6KL"
TIFFIN = "001U6RW32TY0WSXZZB"
SANDUSKY = "001SXSF4ELF0Z2LGDM"
MONROE_DUP = "0011AB44D05WLA9HTX"
KETTERING = "001WR41PYNWXCAE2X4"
KETTERING_DUPS = ["0016KTS1UAWBRXS09J", "001B7XZAA3AFALS9GP"]
BELL = "0015QAPLGS3FVYEEEM"


def accounts(**changes: Mapping[str, object]) -> list[CrmAccount]:
    return [a.model_copy(update=dict(changes[a.account_id])) if a.account_id in changes else a
            for a in load_accounts()]


def classify(accts: list[CrmAccount] | None = None, memory: Memory | None = None,
             facilities: list[ScrapedFacility] | None = None) -> DryRun:
    return Classifier(accts if accts is not None else load_accounts(), load_contacts(),
                      facilities if facilities is not None else load_facilities(),
                      memory).run()


def proposal_for(account_id: str | None, accts: list[CrmAccount] | None = None,
                 facility: str | None = None) -> Proposal:
    for p in to_proposals(classify(accts)):
        r = p.record
        if r.account_id == account_id and (facility is None or r.facility_name == facility):
            return p
    raise AssertionError(f"no proposal for {account_id or facility}")


def account(account_id: str, accts: list[CrmAccount] | None = None) -> CrmAccount:
    return next(a for a in (accts or load_accounts()) if a.account_id == account_id)


def tags_for(result: DryRun, account_id: str) -> list[str]:
    return [r.tag.value for r in result.records if r.account_id == account_id]


def creates(result: DryRun) -> list[str]:
    return [r.facility_name or "" for r in result.records if r.account_id is None]


# ---------- a decided account is not proposed again ----------


def test_a_rejected_proposal_is_not_proposed_again(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="test", path=log)
    result = classify(memory=Memory.load(log))
    assert tags_for(result, LIMA) == []
    assert any(LIMA in d for d in result.already_decided)
    # It still counts for matching: Lima's website community is not proposed as a CREATE.
    assert "Bellhaven Crossings of Lima" not in creates(result)


@pytest.mark.parametrize(
    "change",
    [{"parent_id": "00139TNDS8HNLUZ5A6"}, {"billing_street": "3117 N Cole St"},
     {"status": "Inactive"}],
    ids=["parent", "address", "status"],
)
def test_parent_address_or_status_change_reopens(tmp_path: Path,
                                                 change: dict[str, object]) -> None:
    log = tmp_path / "decisions.jsonl"
    record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="test", path=log)
    result = classify(accounts(**{LIMA: change}), Memory.load(log))
    assert result.already_decided == []
    assert tags_for(result, LIMA) or any(  # it is back: proposed or unresolved again
        a.account_id == LIMA for u in result.unresolved for a in u.accounts) or (
        "Bellhaven Crossings of Lima" in creates(result))


def test_a_money_change_does_not_reopen(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="test", path=log)
    result = classify(accounts(**{LIMA: {"outstanding_ar": 9_999}}), Memory.load(log))
    assert tags_for(result, LIMA) == []


def test_a_decided_create_is_not_proposed_again_until_the_website_address_changes(
        tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    record_decision(proposal_for(None, facility="Bellhaven of Batavia"), "rejected", None,
                    reason="test", path=log)
    assert "Bellhaven of Batavia" not in creates(classify(memory=Memory.load(log)))
    moved = [f.model_copy(update={"street": "2010 Hospital Dr"})
             if f.slug == "bellhaven-of-batavia" else f for f in load_facilities()]
    assert "Bellhaven of Batavia" in creates(classify(memory=Memory.load(log),
                                                     facilities=moved))


# ---------- linked accounts are history (left out of matching) ----------


def test_after_a_chow_split_the_old_account_stays_out_even_when_ar_is_paid(
        tmp_path: Path) -> None:
    old = account(TIFFIN)
    new = old.model_copy(update={
        "account_id": "001NEWTIFFIN00000A", "name": "Bellhaven of Tiffin", "parent_id": BELL,
        "parent_name": "Bellhaven Senior Living (Parent Account)", "lifetime_revenue": 0,
        "outstanding_ar": 0, "phone": "(260) 589-2589"})
    linked = old.model_copy(update={"chow_current_account": new.account_id})
    paid = linked.model_copy(update={"outstanding_ar": 0})
    for old_state in (linked, paid):
        accts = [a for a in load_accounts() if a.account_id != TIFFIN] + [old_state, new]
        result = classify(accts)
        assert tags_for(result, TIFFIN) == [] and any(TIFFIN in h for h in result.history)
        assert tags_for(result, new.account_id) == ["NO_CHANGE"]
        assert "Bellhaven of Tiffin" not in creates(result)


def test_a_linked_account_reopens_if_its_status_changes_after_our_write(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    linked = account(MONROE_DUP).model_copy(update={
        "duplicate_of_account": "001U1750VLVJAGG1S5", "status": "Inactive"})
    p = proposal_for(MONROE_DUP)
    append(Event(at="2026-12-18T00:00:00+00:00", event="applied", proposal_id=p.proposal_id,
                 account_id=MONROE_DUP, facility_name=p.record.facility_name,
                 tag=p.record.tag, fingerprint=account_fingerprint(linked)), log)
    memory = Memory.load(log)
    assert memory.is_history(linked)
    assert not memory.is_history(linked.model_copy(update={"status": "Active"}))


def test_kettering_after_run_one_is_correct_without_a_create() -> None:
    accts = accounts(**{
        KETTERING: {"parent_id": BELL, "name": "Bellhaven of Kettering"},
        **{d: {"duplicate_of_account": KETTERING, "status": "Inactive"} for d in KETTERING_DUPS},
    })
    result = classify(accts)
    assert tags_for(result, KETTERING) == ["NO_CHANGE"]
    assert all(tags_for(result, d) == [] for d in KETTERING_DUPS)
    assert "Bellhaven of Kettering" not in creates(result)


def test_a_half_done_chow_split_proposes_no_writes(tmp_path: Path) -> None:
    # The new account was created but the old one was never linked (A7). Nothing may be
    # written until the write path finishes the link.
    log = tmp_path / "decisions.jsonl"
    record_decision(proposal_for(TIFFIN), "approved", account(TIFFIN), path=log)
    old = account(TIFFIN)
    new = old.model_copy(update={"account_id": "001NEWTIFFIN00000A", "parent_id": BELL,
                                 "lifetime_revenue": 0, "outstanding_ar": 0})
    accts = [a for a in load_accounts() if a.account_id != TIFFIN] + [old, new]
    result = classify(accts, Memory.load(log))
    touched = [r for r in result.records if r.account_id in (TIFFIN, new.account_id)]
    assert all(not r.writes and not r.suggested_writes for r in touched)
    assert "Bellhaven of Tiffin" not in creates(result)


# ---------- recording rules ----------


def test_ok_proposals_cannot_be_decided(tmp_path: Path) -> None:
    goshen = "001JQER1RMYKNRLNME"
    with pytest.raises(DecisionError, match="OK"):
        record_decision(proposal_for(goshen), "approved", account(goshen),
                        path=tmp_path / "d.jsonl")


def test_fix_is_approved_as_a_whole_and_review_by_suggestion(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    with pytest.raises(DecisionError, match="as a whole"):
        record_decision(proposal_for(LIMA), "approved", account(LIMA), suggestion=0, path=log)
    with pytest.raises(DecisionError, match="one suggested write"):
        record_decision(proposal_for(SANDUSKY), "approved", account(SANDUSKY), path=log)
    with pytest.raises(DecisionError, match="whole proposal"):
        record_decision(proposal_for(SANDUSKY), "rejected", account(SANDUSKY), suggestion=0,
                        path=log)


def test_compatible_suggestions_can_both_be_approved(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    p = proposal_for(SANDUSKY)  # chow_current_account + Needs Review
    record_decision(p, "approved", account(SANDUSKY), suggestion=0, path=log)
    record_decision(p, "approved", account(SANDUSKY), suggestion=1, path=log)
    assert len(Memory.load(log).for_proposal(p.proposal_id)) == 2


def test_conflicting_suggestions_are_pick_one(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    accts = accounts(**{MONROE_DUP: {"outstanding_ar": 500}})  # -> DUPLICATE_WITH_AR
    p = proposal_for(MONROE_DUP, accts)
    assert p.record.tag.value == "DUPLICATE_WITH_AR"  # suggestions: Inactive / Needs Review
    record_decision(p, "approved", account(MONROE_DUP, accts), suggestion=0, path=log)
    with pytest.raises(DecisionError, match="pick one"):
        record_decision(p, "approved", account(MONROE_DUP, accts), suggestion=1, path=log)


def test_decisions_are_final(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    record_decision(proposal_for(LIMA), "approved", account(LIMA), path=log)
    with pytest.raises(DecisionError, match="already approved"):
        record_decision(proposal_for(LIMA), "approved", account(LIMA), path=log)
    with pytest.raises(DecisionError, match="cannot be rejected"):
        record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="test", path=log)
    zanesville = "001H1JMVZWP46D5VUF"
    record_decision(proposal_for(zanesville), "rejected", account(zanesville), reason="test",
                    path=log)
    with pytest.raises(DecisionError, match="already rejected"):
        record_decision(proposal_for(zanesville), "approved", account(zanesville), path=log)


def test_the_file_is_append_only_and_keeps_the_approved_writes(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    record_decision(proposal_for(LIMA), "approved", account(LIMA), path=log)
    first = log.read_text()
    record_decision(proposal_for(SANDUSKY), "approved", account(SANDUSKY), suggestion=1,
                    path=log)
    assert log.read_text().startswith(first)
    memory = Memory.load(log)
    approved = memory.events[0]
    assert approved.proposal == proposal_for(LIMA)  # exact writes kept for the write path
    assert [e.account_id for e in pending_approvals(memory)] == [LIMA, SANDUSKY]


def test_a_rejection_needs_a_short_reason(tmp_path: Path) -> None:
    log = tmp_path / "decisions.jsonl"
    for blank in ("", "   ", "\n"):
        with pytest.raises(DecisionError, match="needs a short reason"):
            record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason=blank,
                            path=log)
    with pytest.raises(DecisionError, match="keep the reason short"):
        record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="x" * 201,
                        path=log)
    assert not log.exists() or log.read_text() == ""
    e = record_decision(proposal_for(LIMA), "rejected", account(LIMA),
                        reason="  Lima was  sold\nlast week ", path=log)
    assert e.reason == "Lima was sold last week"
    assert Memory.load(log).events[0].reason == "Lima was sold last week"  # saved in the file


def test_make_decisions_lists_every_rejection_with_its_reason(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import bellhaven.decisions as d
    log = tmp_path / "decisions.jsonl"
    monkeypatch.setattr(d, "DECISIONS", log)
    monkeypatch.setattr(d, "ROOT", tmp_path)
    record_decision(proposal_for(LIMA), "rejected", account(LIMA), reason="owner unclear",
                    path=log)
    record_decision(proposal_for(SANDUSKY), "rejected", account(SANDUSKY),
                    reason="call the administrator first", path=log)
    d.main()
    text = capsys.readouterr().out
    assert "rejected: 2" in text
    assert "Bellhaven Crossings of Lima: owner unclear" in text
    assert ": call the administrator first" in text and SANDUSKY not in text
