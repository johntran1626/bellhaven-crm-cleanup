"""Step 5 (Write path), against the fake CRM only."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from fake_crm import FakeCrm

from bellhaven.apply import LOCK, ApplyError, run
from bellhaven.decisions import Memory, pending_approvals, record_decision
from bellhaven.matcher import Classifier
from bellhaven.models import CrmAccount, Proposal
from bellhaven.normalize import norm_street
from bellhaven.propose import to_proposals
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities

BELL = "0015QAPLGS3FVYEEEM"
LIMA = "001LGFPBJY4N9MB6KL"
ZANESVILLE = "001H1JMVZWP46D5VUF"
TIFFIN = "001U6RW32TY0WSXZZB"
MARIETTA = "001A34WFSUYHCRBLFT"
SANDUSKY = "001SXSF4ELF0Z2LGDM"
KETTERING = "001WR41PYNWXCAE2X4"
KETTERING_DUP = "0016KTS1UAWBRXS09J"


def accounts(**changes: Mapping[str, object]) -> list[CrmAccount]:
    return [a.model_copy(update=dict(changes[a.account_id])) if a.account_id in changes else a
            for a in load_accounts()]


def proposals(accts: list[CrmAccount], memory: Memory | None = None) -> list[Proposal]:
    return to_proposals(Classifier(accts, load_contacts(), load_facilities(), memory).run())


def approve(log: Path, accts: list[CrmAccount], key: str, suggestion: int | None = None) -> None:
    """Approve the proposal for an account id, or for a CREATE by website name."""
    p = next(p for p in proposals(accts)
             if p.record.account_id == key or (p.record.account_id is None
                                               and p.record.facility_name == key))
    acct = next((a for a in accts if a.account_id == p.record.account_id), None)
    record_decision(p, "approved", acct, suggestion=suggestion, path=log)


def go(crm: FakeCrm, log: Path, confirm: bool = True, limit: int | None = None,
       lock: Path | None = None) -> tuple[int, str]:
    out: list[str] = []
    n = run(crm, log, confirm, limit, out, lock or log.with_suffix(".lock"))
    return n, "\n".join(out)


def events(log: Path) -> list[str]:
    return [json.loads(line)["event"] for line in log.read_text().splitlines()]


# ---------- plan only / approval gate ----------


def test_without_confirm_it_plans_and_writes_nothing(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    n, text = go(crm, log, confirm=False)
    assert n == 0 and crm.writes() == []
    assert events(log) == ["approved"]
    assert "PLAN ONLY" in text and "ready" in text
    assert f"parent_id: 001FJZYHR7MLFMNPLL -> {BELL}" in text


def test_nothing_approved_means_nothing_happens(tmp_path: Path) -> None:
    crm = FakeCrm(load_accounts())
    n, text = go(crm, tmp_path / "d.jsonl")
    assert n == 0 and crm.calls == [] and "Nothing approved" in text


def test_only_approved_items_are_written(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    n, text = go(crm, log)
    assert n == 1 and crm.writes() == [("update", LIMA)]
    lima = crm.accounts[LIMA]
    assert lima.parent_id == BELL and lima.name == "Bellhaven Crossings of Lima"
    assert lima.note.startswith("[20") and "Re-parented to Bellhaven" in lima.note
    assert events(log) == ["approved", "applied"]
    assert "read back from the CRM" in text and "✓ parent_id" in text and "✗" not in text
    assert pending_approvals(Memory.load(log)) == []


def test_an_edited_approval_is_refused(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    row = json.loads(log.read_text())
    row["proposal"]["record"]["writes"][0]["fields"]["parent_id"] = "SOMEONE_ELSE"
    log.write_text(json.dumps(row) + "\n")
    crm = FakeCrm(accts)
    with pytest.raises(ApplyError, match="does not match its stored writes"):
        go(crm, log)
    assert crm.writes() == []


def test_limit_applies_one_item_at_a_time(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    approve(log, accts, ZANESVILLE)
    crm = FakeCrm(accts)
    assert go(crm, log, limit=1)[0] == 1 and len(crm.writes()) == 1
    assert len(pending_approvals(Memory.load(log))) == 1
    assert go(crm, log, limit=1)[0] == 1
    assert crm.accounts[ZANESVILLE].name == "Bellhaven of Zanesville"
    assert pending_approvals(Memory.load(log)) == []


# ---------- A8: re-read and re-check before writing ----------


def test_new_ar_blocks_a_reparent(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    crm.accounts[LIMA] = crm.accounts[LIMA].model_copy(
        update={"outstanding_ar": 500, "updated_at": "2026-12-19 09:00:00Z"})
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == []
    assert "SKIPPED" in text and "CHOW rule now says CHOW_SPLIT" in text


def test_a_changed_parent_blocks_the_write(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, ZANESVILLE)
    crm = FakeCrm(accts)
    crm.accounts[ZANESVILLE] = crm.accounts[ZANESVILLE].model_copy(
        update={"parent_id": "00139TNDS8HNLUZ5A6"})
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == [] and "changed since approval" in text


# ---------- A6: creates never duplicate ----------


def test_a_create_is_blocked_if_someone_is_already_at_the_address(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, "Bellhaven of Batavia")
    other = accts[0].model_copy(update={"account_id": "001SOMEONE0000000X",
                                        "billing_street": "2000 Hospital Drive",
                                        "billing_zip": "45103"})
    crm = FakeCrm([*accts, other])
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == [] and "already exists at 2000 Hospital Dr" in text


def test_a_lost_create_reply_does_not_create_twice(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, "Bellhaven of Batavia")
    crm = FakeCrm(accts)
    crm.lose_reply.add("create")
    n, text = go(crm, log)
    assert n == 0 and "FAILED" in text
    n, text = go(crm, log)  # retry
    assert n == 1
    at_address = [a for a in crm.accounts.values() if a.billing_street == "2000 Hospital Dr"]
    assert len(at_address) == 1 and at_address[0].parent_id == BELL
    assert at_address[0].care_type == "Skilled Nursing"
    assert at_address[0].phone == "(231) 698-3092"


# ---------- A7: CHOW split, finished even after a failure ----------


def test_chow_split_creates_and_links(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, TIFFIN)
    crm = FakeCrm(accts)
    assert go(crm, log)[0] == 1
    old = crm.accounts[TIFFIN]
    new = crm.accounts[old.chow_current_account]
    assert old.parent_id == "001FWSQ30SFW6S7604" and old.status == "Active"  # keeps parent
    assert (old.lifetime_revenue, old.outstanding_ar) == (84000, 12400)
    assert new.parent_id == BELL and new.name == "Bellhaven of Tiffin"
    assert new.account_id in old.note and "{new_account_id}" not in old.note


def test_a_split_is_blocked_if_a_bellhaven_account_is_already_at_the_address(
        tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, TIFFIN)
    tiffin = next(a for a in accts if a.account_id == TIFFIN)
    other = tiffin.model_copy(update={"account_id": "001SOMEONE0000000X", "parent_id": BELL,
                                      "name": "Bellhaven Tiffin (added by hand)"})
    crm = FakeCrm([*accts, other])
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == [] and "already exists" in text


def test_a_lost_split_create_reply_does_not_create_twice(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, TIFFIN)
    crm = FakeCrm(accts)
    crm.lose_reply.add("create")
    assert go(crm, log)[0] == 0
    assert go(crm, log)[0] == 1
    bell_tiffin = [a for a in crm.accounts.values()
                   if a.name == "Bellhaven of Tiffin" and a.parent_id == BELL]
    assert len(bell_tiffin) == 1
    assert crm.accounts[TIFFIN].chow_current_account == bell_tiffin[0].account_id


def test_a_half_done_split_is_finished_not_repeated(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, TIFFIN)
    crm = FakeCrm(accts)
    crm.fail.add("update")
    n, text = go(crm, log)
    assert n == 0 and "FAILED" in text and events(log) == ["approved", "partial", "failed"]
    n, _ = go(crm, log)
    assert n == 1 and [c for c in crm.writes() if c[0] == "create"] == [("create", "")]
    assert crm.accounts[TIFFIN].chow_current_account.startswith("001FAKE")


# ---------- B6: duplicates follow a split keeper ----------


def test_duplicates_point_at_the_new_account_of_a_split_keeper(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    accts = accounts(**{KETTERING: {"lifetime_revenue": 50_000, "outstanding_ar": 2_000}})
    approve(log, accts, KETTERING_DUP)  # approved first, but must wait for the split
    approve(log, accts, KETTERING)
    crm = FakeCrm(accts)
    assert go(crm, log)[0] == 2
    new_id = crm.accounts[KETTERING].chow_current_account
    assert crm.accounts[KETTERING_DUP].duplicate_of_account == new_id
    assert crm.accounts[KETTERING_DUP].status == "Inactive"


def test_a_duplicate_waits_if_its_split_is_not_approved(tmp_path: Path) -> None:
    log = tmp_path / "d.jsonl"
    accts = accounts(**{KETTERING: {"lifetime_revenue": 50_000, "outstanding_ar": 2_000}})
    approve(log, accts, KETTERING_DUP)
    crm = FakeCrm(accts)
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == [] and "waits for the CHOW split" in text


# ---------- A9, C10, read-back, REVIEW suggestions ----------


def test_notes_are_added_not_replaced(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", accounts(**{LIMA: {"note": "Called 12/1."}})
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    go(crm, log)
    first, added = crm.accounts[LIMA].note.split("\n")
    assert first == "Called 12/1." and added.startswith("[20")


def test_one_write_session_at_a_time(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    lock = tmp_path / "apply.lock"
    lock.write_text("123")
    crm = FakeCrm(accts)
    with pytest.raises(ApplyError, match="another apply is running"):
        go(crm, log, lock=lock)
    assert crm.writes() == []
    lock.unlink()
    go(crm, log, lock=lock)
    assert not lock.exists() and LOCK.name == ".apply.lock"


def test_a_read_back_mismatch_is_recorded_and_stops(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, ZANESVILLE)
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    crm.ignore_field = "name"  # the CRM silently drops the rename
    n, text = go(crm, log)
    assert n == 0 and "FAILED" in text and "✗ name" in text and "✓ parent_id" in text
    assert events(log) == ["approved", "approved", "failed"]
    assert len(crm.writes()) == 1  # stopped before Lima


def test_a_review_suggestion_is_applied_alone(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, SANDUSKY, suggestion=1)  # Needs Review only
    crm = FakeCrm(accts)
    assert go(crm, log)[0] == 1
    sandusky = crm.accounts[SANDUSKY]
    assert sandusky.status == "Needs Review" and sandusky.chow_current_account == ""


def test_both_suggestions_of_one_review_item_are_applied(tmp_path: Path) -> None:
    """Sandusky: our own write of suggestion 1 must not block suggestion 2."""
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, SANDUSKY, suggestion=0)  # chow_current_account
    approve(log, accts, SANDUSKY, suggestion=1)  # Needs Review
    crm = FakeCrm(accts)
    n, text = go(crm, log)
    assert n == 2, text
    sandusky = crm.accounts[SANDUSKY]
    assert sandusky.status == "Needs Review" and sandusky.chow_current_account
    assert events(log) == ["approved", "approved", "applied", "applied"]
    assert pending_approvals(Memory.load(log)) == []


def _first_suggestion_only(tmp_path: Path) -> tuple[Path, FakeCrm]:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, SANDUSKY, suggestion=0)
    approve(log, accts, SANDUSKY, suggestion=1)
    crm = FakeCrm(accts)
    assert go(crm, log, limit=1)[0] == 1  # suggestion 1 only
    return log, crm


def _outside_edit(crm: FakeCrm, **fields: object) -> None:
    """Someone else edits the account in the CRM: the CRM moves updated_at."""
    crm.accounts[SANDUSKY] = crm.accounts[SANDUSKY].model_copy(
        update={**fields, "updated_at": "2026-12-20 00:00:59Z"})


@pytest.mark.parametrize("edit", [
    {"status": "Inactive"},  # parent/address/status check catches it
    {"phone": "(555) 010-0000"},  # only updated_at shows this one
    {"outstanding_ar": 5000},  # money
], ids=["status", "phone", "ar"])
def test_an_outside_edit_after_our_first_suggestion_still_blocks(
        tmp_path: Path, edit: dict[str, object]) -> None:
    log, crm = _first_suggestion_only(tmp_path)
    _outside_edit(crm, **edit)
    before = len(crm.writes())
    n, text = go(crm, log)
    assert n == 0 and len(crm.writes()) == before, text
    assert "SKIPPED" in text and "after our write of suggestion 1" in text
    assert len(pending_approvals(Memory.load(log))) == 1  # the approval still waits


def _as_older_log(log: Path, crm: FakeCrm) -> None:
    """Rewrite the applied line as the older write path kept it: no read-back updated_at,
    recorded in the same second as the CRM's own timestamp."""
    lines = log.read_text().splitlines()
    e = json.loads(lines[-1])
    assert e["event"] == "applied"
    e["seen_updated_at"] = None
    e["at"] = crm.accounts[SANDUSKY].updated_at.replace(" ", "T").replace("Z", "+00:00")
    log.write_text("\n".join([*lines[:-1], json.dumps(e)]) + "\n")


def test_an_older_log_without_read_back_time_still_allows_our_own_next_suggestion(
        tmp_path: Path) -> None:
    log, crm = _first_suggestion_only(tmp_path)
    _as_older_log(log, crm)
    n, text = go(crm, log)
    assert n == 1, text
    assert crm.accounts[SANDUSKY].status == "Needs Review"


def test_an_older_log_still_blocks_an_outside_edit_after_our_write(tmp_path: Path) -> None:
    log, crm = _first_suggestion_only(tmp_path)
    _as_older_log(log, crm)
    _outside_edit(crm, phone="(555) 010-0000")
    n, text = go(crm, log)
    assert n == 0 and "SKIPPED" in text and "is after" in text, text


def test_after_applying_the_next_proposal_run_does_not_repeat_it(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, LIMA)
    approve(log, accts, SANDUSKY, suggestion=1)
    crm = FakeCrm(accts)
    go(crm, log)
    again = proposals(list(crm.accounts.values()), Memory.load(log))
    touched = [p for p in again if p.record.account_id in (LIMA, SANDUSKY)]
    assert all(not p.record.writes and not p.record.suggested_writes for p in touched)


def test_the_apply_report_lists_rejections_with_reasons(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    p = next(p for p in proposals(accts) if p.record.account_id == ZANESVILLE)
    acct = next(a for a in accts if a.account_id == ZANESVILLE)
    record_decision(p, "rejected", acct, reason="checking with sales first", path=log)
    crm = FakeCrm(accts)
    n, text = go(crm, log)
    assert n == 0 and crm.writes() == []
    assert "Nothing approved" in text and "rejected: 1" in text
    assert "REPARENT         Bellhaven of Zanesville: checking with sales first" in text


@pytest.mark.parametrize("account_id", [TIFFIN, MARIETTA])
def test_real_chow_splits_pass_the_create_guard(tmp_path: Path, account_id: str) -> None:
    """The two real CHOW splits in today's data: the old account sits at the address, under
    its old owner, and must not block the create. One new Bellhaven account each."""
    log, accts = tmp_path / "d.jsonl", load_accounts()
    approve(log, accts, account_id)
    crm = FakeCrm(accts)
    _, plan = go(crm, log, confirm=False)
    assert "CHOW_SPLIT" in plan and ": ready" in plan and "BLOCKED" not in plan
    assert go(crm, log)[0] == 1
    old = crm.accounts[account_id]
    new = crm.accounts[old.chow_current_account]
    assert new.parent_id == BELL and new.created_by_candidate
    assert old.parent_id != BELL and old.status == "Active"
    assert (norm_street(new.billing_street), new.billing_zip[:5]) == (
        norm_street(old.billing_street), old.billing_zip[:5])  # same address, by design
