"""Close the Loop report: built from two downloads, checked against the approvals."""

import json
import shutil
from pathlib import Path

from fake_crm import FakeCrm
from test_apply import LIMA, ZANESVILLE, approve, go
from test_cycle import approve_everything

from bellhaven.decisions import Memory, record_decision
from bellhaven.models import CrmAccount, Proposal
from bellhaven.propose import propose
from bellhaven.report import build
from bellhaven.snapshot import RAW, load_accounts


def run_folder(where: Path, accounts: list[CrmAccount]) -> Path:
    where.mkdir(parents=True)
    shutil.copytree(RAW / "website", where / "website")
    shutil.copy(RAW / "crm_contacts.json", where / "crm_contacts.json")
    (where / "crm_accounts.json").write_text(json.dumps([a.model_dump() for a in accounts]))
    return where


def before_run(tmp_path: Path) -> Path:
    folder = run_folder(tmp_path / "runs" / "before", load_accounts())
    propose(folder, Memory([]))  # the step-1 proposals.json
    return folder


def after_run(tmp_path: Path, crm: FakeCrm) -> Path:
    return run_folder(tmp_path / "runs" / "after", list(crm.accounts.values()))


def test_full_cycle_report_passes_with_counts_writes_and_zero_new_proposals(
        tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    before = before_run(tmp_path)
    crm = FakeCrm(accts)
    approve_everything(accts, log)
    go(crm, log)
    lines, problems = build(before, after_run(tmp_path, crm), Memory.load(log))
    text = "\n".join(lines)
    assert problems == [], problems
    assert "RESULT: PASS" in text
    assert "accounts                      121 -> 126" in text
    assert "under Bellhaven and Active     29 -> 34" in text
    assert "status Needs Review             0 -> 4" in text
    assert "29 account(s) changed or created" in text  # 24 updated (7 RENAME) + 5 created
    assert "parent_id: Harborview Care Group (Parent Account) (001FJZYHR7MLFMNPLL) -> " \
           "Bellhaven Senior Living (Parent Account) (0015QAPLGS3FVYEEEM)" in text
    assert "NO APPROVAL" not in text
    assert "new proposals needing a decision: 0" in text and "unresolved: 0" in text
    assert "REVIEW items: 4" in text and "decision: NONE YET" not in text
    assert "approved suggestion" in text and "status = Needs Review" in text


def test_a_change_nobody_approved_fails_the_report(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    before = before_run(tmp_path)
    approve(log, accts, LIMA)
    crm = FakeCrm(accts)
    go(crm, log)
    crm.accounts[ZANESVILLE] = crm.accounts[ZANESVILLE].model_copy(update={"status": "Inactive"})
    lines, problems = build(before, after_run(tmp_path, crm), Memory.load(log))
    assert any("change nobody approved: " in p and ZANESVILLE in p for p in problems)
    assert "RESULT: FAIL" in "\n".join(lines)


def test_an_approved_write_missing_from_the_crm_fails_the_report(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    before = before_run(tmp_path)
    approve(log, accts, ZANESVILLE)
    crm = FakeCrm(accts)
    go(crm, log)
    crm.accounts[ZANESVILLE] = crm.accounts[ZANESVILLE].model_copy(
        update={"name": "Someone renamed it back"})
    _, problems = build(before, after_run(tmp_path, crm), Memory.load(log))
    assert any("approved name = 'Bellhaven of Zanesville'" in p for p in problems)


def test_unfinished_work_fails_and_rejections_are_listed_with_reasons(tmp_path: Path) -> None:
    log, accts = tmp_path / "d.jsonl", load_accounts()
    before = before_run(tmp_path)
    approve(log, accts, LIMA)  # approved, never applied
    p_zan = next(p for p in json.loads((before / "proposals.json").read_text())["proposals"]
                 if p["record"]["account_id"] == ZANESVILLE)
    zan = next(a for a in accts if a.account_id == ZANESVILLE)
    record_decision(Proposal.model_validate(p_zan), "rejected", zan,
                    reason="checking with sales first", path=log)
    lines, problems = build(before, after_run(tmp_path, FakeCrm(accts)), Memory.load(log))
    text = "\n".join(lines)
    assert "REPARENT         Bellhaven of Zanesville: checking with sales first" in text
    assert any(p.startswith("approved but not applied: REPARENT") for p in problems)
    assert any(p.startswith("new proposal: ") for p in problems)  # 18 FIX/REVIEW undecided
    assert "decision: NONE YET" in text  # the REVIEW items
