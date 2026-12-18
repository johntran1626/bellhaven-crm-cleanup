"""Phase E scorecard: `make eval`.

Runs the existing tests that prove each promise, and prints the result in plain English,
grouped into four sections. Every test named here must exist and pass; a missing or failing
test is a failure. Uses the fake CRM and the committed snapshot only: it never touches the
live CRM or website.
"""

import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = {c["id"]: c["category"]
         for c in json.loads((ROOT / "golden" / "cases.json").read_text())["cases"]}

GOLDEN = "tests/test_golden.py::test_current_rules_produce_case"
GOLDEN_CONTRACT = "tests/test_golden.py::test_case_fits_contract"
CHOW_RULE = "tests/test_chow.py::test_ownership_action"
NAMES = {"001U6RW32TY0WSXZZB": "Tiffin", "001A34WFSUYHCRBLFT": "Marietta"}  # readable params

# (plain-English promise, test). Each test is an existing one; none is duplicated.
SECTIONS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("1. Golden set",
     "each real case gets the right tag and verdict AND the right evidence (which clues "
     "agree and differ, key facts in the reason and evidence, revenue/AR, exact writes)",
     []),
    ("2. CHOW rule", "revenue AND AR > 0 under another owner -> split; otherwise re-parent", [
        ("AR appears between approval and write -> re-parent is not written",
         "tests/test_apply.py::test_new_ar_blocks_a_reparent"),
        ("AR paid off between approval and write -> split is not written",
         "tests/test_cycle.py::test_a_split_whose_ar_was_paid_before_the_write_is_not_split"),
        ("moved under Bellhaven between approval and write -> not written",
         "tests/test_cycle.py::test_an_account_moved_under_bellhaven_before_the_write_is_not_"
         "written"),
        ("a split creates the new Bellhaven account and links the old one; old keeps "
         "parent, revenue and AR", "tests/test_apply.py::test_chow_split_creates_and_links"),
        ("the real splits (Tiffin, Marietta) pass the duplicate-create guard",
         "tests/test_apply.py::test_real_chow_splits_pass_the_create_guard"),
        ("a split that failed halfway is finished, not repeated",
         "tests/test_apply.py::test_a_half_done_split_is_finished_not_repeated"),
        ("duplicates point at the new account when their keeper splits",
         "tests/test_apply.py::test_duplicates_point_at_the_new_account_of_a_split_keeper"),
        ("after a split the old account stays out, even when its AR is later paid",
         "tests/test_decisions.py::test_after_a_chow_split_the_old_account_stays_out_even_"
         "when_ar_is_paid"),
    ]),
    ("3. Idempotency", "what is decided or done is never proposed or written again", [
        ("full cycle on the fake CRM: propose -> approve all -> apply -> propose again "
         "gives 0 new proposals, and a second apply writes nothing",
         "tests/test_cycle.py::test_full_cycle_propose_approve_apply_propose_again"),
        ("a rejected proposal is not proposed again",
         "tests/test_decisions.py::test_a_rejected_proposal_is_not_proposed_again"),
        ("a money change alone does not reopen a decision",
         "tests/test_decisions.py::test_a_money_change_does_not_reopen"),
        ("a parent, address or status change does reopen it",
         "tests/test_decisions.py::test_parent_address_or_status_change_reopens"),
        ("a decided CREATE is not proposed again unless the website address changes",
         "tests/test_decisions.py::test_a_decided_create_is_not_proposed_again_until_the_"
         "website_address_changes"),
        ("lost CRM reply on a create: the retry does not create a second account",
         "tests/test_apply.py::test_a_lost_create_reply_does_not_create_twice"),
        ("lost CRM reply on a split's create: still only one new account",
         "tests/test_apply.py::test_a_lost_split_create_reply_does_not_create_twice"),
        ("if the CRM already holds the approved values, nothing is sent",
         "tests/test_cycle.py::test_if_someone_already_made_the_approved_change_nothing_is_"
         "sent"),
    ]),
    ("4. Safety", "only what a human approved is ever written", [
        ("unapproved items are never written (only the approved one is)",
         "tests/test_apply.py::test_only_approved_items_are_written"),
        ("rejected items are never written, and are listed with their reason",
         "tests/test_apply.py::test_the_apply_report_lists_rejections_with_reasons"),
        ("a rejection needs a reason",
         "tests/test_decisions.py::test_a_rejection_needs_a_short_reason"),
        ("without CONFIRM=yes nothing is written (plan only)",
         "tests/test_apply.py::test_without_confirm_it_plans_and_writes_nothing"),
        ("an approval edited by hand is refused",
         "tests/test_apply.py::test_an_edited_approval_is_refused"),
        ("an account changed since approval is not written",
         "tests/test_apply.py::test_a_changed_parent_blocks_the_write"),
        ("two approved suggestions on one item: our own first write does not block the second",
         "tests/test_apply.py::test_both_suggestions_of_one_review_item_are_applied"),
        ("...but an outside edit after our first write still blocks",
         "tests/test_apply.py::test_an_outside_edit_after_our_first_suggestion_still_blocks"),
        ("...also with older log lines that lack the read-back time",
         "tests/test_apply.py::test_an_older_log_still_blocks_an_outside_edit_after_our_write"),
        ("LIMIT=1 writes exactly one item",
         "tests/test_apply.py::test_limit_applies_one_item_at_a_time"),
        ("a read-back that does not match stops the run",
         "tests/test_apply.py::test_a_read_back_mismatch_is_recorded_and_stops"),
        ("only one write session at a time",
         "tests/test_apply.py::test_one_write_session_at_a_time"),
        ("the review app cannot reach the CRM",
         "tests/test_review.py::test_the_review_app_cannot_reach_the_crm"),
    ]),
]


class Collector:
    def __init__(self) -> None:
        self.outcome: dict[str, str] = {}
        self.error: dict[str, str] = {}
        self.params: dict[str, dict[str, Any]] = {}

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        for item in items:
            spec = getattr(item, "callspec", None)
            self.params[item.nodeid] = dict(spec.params) if spec else {}

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" or report.outcome != "passed":
            if self.outcome.get(report.nodeid) in ("failed", "error"):
                return
            self.outcome[report.nodeid] = report.outcome
            if report.outcome != "passed":
                lines = [x for x in str(report.longrepr).splitlines() if x.startswith("E ")]
                self.error[report.nodeid] = (lines[0][1:].strip() if lines
                                             else str(report.longrepr).splitlines()[-1])


def chow_label(p: dict[str, Any]) -> str:
    owner = "under Bellhaven" if p["parent"] == "BELL_PARENT" else (
        "no owner" if p["parent"] == "" else "other owner")
    return f"{owner}, revenue ${p['revenue']:,}, AR ${p['ar']:,} -> {p['expected']}"


def main() -> int:
    named = [t for _, _, checks in SECTIONS for _, t in checks]
    c = Collector()
    with contextlib.redirect_stdout(io.StringIO()):
        # Run whole files (not single names): one misspelled name must not stop the others.
        files = sorted({t.split("::")[0] for t in [GOLDEN, CHOW_RULE, *named]})
        pytest.main(["-q", "-p", "no:cacheprovider", *files], plugins=[c])

    def matching(prefix: str) -> list[str]:
        return [n for n in c.outcome if n == prefix or n.startswith(prefix + "[")]

    failures: list[str] = []

    def line(ok: bool, text: str, node: str | None = None) -> None:
        print(f"   {'PASS' if ok else 'FAIL'}  {text}")
        if not ok:
            why = c.error.get(node or "", "test not found")
            print(f"         -> {why}")
            failures.append(text)

    def check(text: str, prefix: str) -> None:
        nodes = matching(prefix)
        if not nodes:
            line(False, f"{text} (test missing: {prefix})")
        for n in nodes:
            param = n[len(prefix) + 1:-1]
            label = text if len(nodes) == 1 else f"{text}: {NAMES.get(param, param)}"
            line(c.outcome[n] == "passed", label, n)

    print("Bellhaven pipeline scorecard (fake CRM and committed snapshot; no live calls)\n")
    for title, promise, checks in SECTIONS:
        if title.startswith("1."):
            nodes = matching(GOLDEN)
            passed = sum(c.outcome[n] == "passed" for n in nodes)
            print(f"{title}: {passed}/{len(nodes)} cases right")
            print(f"   ({promise})")
            for n in nodes:
                case = n[len(GOLDEN) + 1:-1]
                line(c.outcome[n] == "passed", f"{case}: {CASES.get(case, '?')}", n)
            if len(nodes) != len(CASES):
                line(False, f"expected {len(CASES)} golden cases, ran {len(nodes)}")
            fits = matching(GOLDEN_CONTRACT)
            bad = [n for n in fits if c.outcome[n] != "passed"]
            line(len(fits) == len(CASES) and not bad,
                 f"every case fits the contract ({len(fits) - len(bad)}/{len(CASES)})",
                 bad[0] if bad else None)
        else:
            extra = matching(CHOW_RULE) if title.startswith("2.") else []
            total = len(extra) + sum(max(1, len(matching(t))) for _, t in checks)
            passed = sum(c.outcome[n] == "passed" for n in extra) + sum(
                c.outcome[n] == "passed" for _, t in checks for n in matching(t))
            print(f"{title}: {passed}/{total} checks pass")
            print(f"   ({promise})")
            for n in extra:
                line(c.outcome[n] == "passed", "branch: " + chow_label(c.params[n]), n)
        for text, t in checks:
            check(text, t)
        print()

    if failures:
        print(f"RESULT: {len(failures)} FAILED. Stop and look at the lines marked FAIL.")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
