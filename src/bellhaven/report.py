"""Close the Loop: the final report. Reads files only; never talks to the CRM.

  make report BEFORE=data/runs/<folder>      after = the latest run (make fetch first)
  make report BEFORE=... AFTER=data/runs/<folder>

BEFORE is the run fetched before any write; AFTER is a fresh fetch after the writes. Every
change is found by comparing the two CRM downloads (not from our own log), and then checked
against the approved writes in data/decisions.jsonl. A change nobody approved, an approved
write that is not in the CRM, or anything still waiting for a decision makes the report FAIL.
Saved to data/close_the_loop_report.txt.
"""

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from bellhaven.apply import created_for
from bellhaven.decisions import DECISIONS, ROOT, Event, Memory, display_name, pending_approvals
from bellhaven.matcher import BELLHAVEN_PARENT_NAME, Classifier, MatchError
from bellhaven.models import NEW_ACCOUNT_REF, CrmAccount, Proposal, Verdict, Write
from bellhaven.propose import latest_run, summary, to_proposals
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities

OUT = ROOT / "data" / "close_the_loop_report.txt"
IGNORED = {"updated_at", "parent_name"}  # set by the CRM itself (parent_name follows parent_id)
LINKS = ("parent_id", "duplicate_of_account", "chow_current_account")


class ReportError(Exception):
    pass


# ---------- counts ----------


def bell_id(accounts: list[CrmAccount]) -> str:
    bell = [a.account_id for a in accounts if a.name == BELLHAVEN_PARENT_NAME]
    if len(bell) != 1:
        raise ReportError(f"expected one Bellhaven parent account, found {len(bell)}")
    return bell[0]


def counts(accounts: list[CrmAccount], bell: str) -> dict[str, int]:
    return {
        "accounts": len(accounts),
        "under Bellhaven": sum(a.parent_id == bell for a in accounts),
        "under Bellhaven and Active": sum(a.parent_id == bell and a.status == "Active"
                                          for a in accounts),
        "status Inactive": sum(a.status == "Inactive" for a in accounts),
        "status Needs Review": sum(a.status == "Needs Review" for a in accounts),
        "duplicate_of_account set": sum(bool(a.duplicate_of_account) for a in accounts),
        "chow_current_account set": sum(bool(a.chow_current_account) for a in accounts),
    }


# ---------- what was approved and applied ----------


@dataclass
class Expected:
    """The approved values for one account, from every applied item that wrote to it."""

    fields: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    items: list[str] = field(default_factory=list)  # "REPARENT Bellhaven of X"
    created: bool = False
    already: bool = False  # the CRM already held the values: nothing was sent, no note added


def _writes(approval: Event) -> tuple[Write, ...]:
    assert approval.proposal is not None
    r = approval.proposal.record
    return r.writes if approval.suggestion is None else (r.suggested_writes[approval.suggestion],)


def _fill(value: str, memory: Memory, new_id: str | None) -> str:
    if new_id:
        value = value.replace(NEW_ACCOUNT_REF, new_id)
    if value.startswith("{new_account_for:"):
        return created_for(memory, value[len("{new_account_for:"):-1]) or value
    return value


def expected_changes(memory: Memory) -> dict[str, Expected]:
    applied = {(e.proposal_id, e.suggestion): e for e in memory.events if e.event == "applied"}
    out: dict[str, Expected] = {}
    for a in memory.events:
        done = applied.get((a.proposal_id, a.suggestion))
        if a.event != "approved" or done is None:
            continue
        label = f"{a.tag.value} {display_name(a)}"
        for w in _writes(a):
            target = done.created_account_id if w.action == "create" else w.account_id
            if target is None:
                raise ReportError(f"{label}: applied create has no new account id")
            exp = out.setdefault(target, Expected())
            exp.created = exp.created or w.action == "create"
            exp.already = exp.already or done.detail.startswith("already in the CRM")
            exp.items.append(label)
            for k, v in w.fields.items():
                filled = _fill(v, memory, done.created_account_id)
                if k == "note":
                    if not done.detail.startswith("already in the CRM"):
                        exp.notes.append(filled)
                else:
                    exp.fields[k] = filled
    return out


# ---------- the report ----------


def _name(accounts: dict[str, CrmAccount], acct_id: str) -> str:
    return f"{accounts[acct_id].name} ({acct_id})" if acct_id in accounts else acct_id or "(empty)"


def _value(accounts: dict[str, CrmAccount], k: str, v: str) -> str:
    return _name(accounts, v) if k in LINKS and v else (v if v != "" else "(empty)")


def build(before_run: Path, after_run: Path, memory: Memory) -> tuple[list[str], list[str]]:
    """Returns (report lines, problems). No problems = PASS."""
    before_list, after_list = load_accounts(before_run), load_accounts(after_run)
    before = {a.account_id: a for a in before_list}
    after = {a.account_id: a for a in after_list}
    names = {**before, **after}
    bell = bell_id(after_list)
    expected = expected_changes(memory)
    problems: list[str] = []
    out = ["CLOSE THE LOOP: FINAL REPORT",
           f"before: CRM fetched in run {before_run.name}",
           f"after:  CRM fetched in run {after_run.name}",
           f"decisions: {len(memory.events)} events in {DECISIONS.name}", ""]

    # 1. counts
    cb, ca = counts(before_list, bell), counts(after_list, bell)
    out.append("1. BEFORE -> AFTER")
    out += [f"   {k:<28} {cb[k]:>4} -> {ca[k]:<4} ({ca[k] - cb[k]:+d})" for k in cb]
    out.append("")

    # 2. every write, from the two downloads, checked against the approvals
    out.append("2. EVERY CHANGE IN THE CRM (before vs after download), checked against approvals")
    gone = sorted(set(before) - set(after))
    for acct_id in gone:
        problems.append(f"account disappeared from the CRM: {_name(before, acct_id)}")
    changed = 0
    for acct_id in sorted(after, key=lambda i: after[i].name):
        a, b, exp = after[acct_id], before.get(acct_id), expected.get(acct_id)
        diffs = {k: (str(getattr(b, k)) if b else "", str(getattr(a, k)))
                 for k in CrmAccount.model_fields if k not in IGNORED | {"account_id"}}
        diffs = {k: v for k, v in diffs.items() if b is None or v[0] != v[1]}
        if b is not None and not diffs and exp is None:
            continue
        changed += 1
        head = "CREATED" if b is None else "UPDATED"
        why = "; ".join(exp.items) if exp else "NO APPROVAL"
        out.append(f"   {head} {a.name} ({acct_id})  [{why}]")
        if exp is not None and exp.already and not diffs:
            out.append("      (the CRM already held the approved values; nothing was sent)")
        if exp is None:
            problems.append(f"change nobody approved: {a.name} ({acct_id}): {sorted(diffs)}")
        elif b is None and not exp.created:
            problems.append(f"new account not created by an approved item: {a.name}")
        for k, (old, new) in diffs.items():
            if k == "note":
                if b is not None and not new.startswith(old):
                    problems.append(f"{a.name}: the old note was replaced, not added to")
                added = new[len(old):].strip() if b is not None else new
                out.append(f"      note: + {added!r}")
                continue
            if b is None and new in ("", "0", "False"):
                continue  # empty fields on a new account
            out.append(f"      {k}: {_value(names, k, old) + ' -> ' if b else ''}"
                       f"{_value(names, k, new)}")
            if exp is not None and k not in exp.fields and not (
                    b is None and k == "created_by_candidate"):
                problems.append(f"{a.name}: {k} changed but no approved write sets it")
        if exp is not None:
            for k, v in exp.fields.items():
                if str(getattr(a, k)) != v:
                    problems.append(f"{a.name}: approved {k} = {v!r}, CRM has "
                                    f"{getattr(a, k)!r}")
            for note in exp.notes:
                if note not in a.note:
                    problems.append(f"{a.name}: approved note is not in the CRM note")
    for acct_id in sorted(set(expected) - set(after)):
        problems.append(f"approved and applied, but not in the CRM: {acct_id}")
    out += [f"   {changed} account(s) changed or created", ""]

    # 3. rejected and REVIEW items
    out.append("3. REJECTED AND REVIEW ITEMS")
    rejected = [e for e in memory.events if e.event == "rejected"]
    out.append(f"   rejected: {len(rejected)} (never written)")
    out += [f"     {e.tag.value:<16} {display_name(e)}: {e.reason or '(no reason recorded)'}"
            for e in rejected]
    review = [p for p in _proposals(before_run) if p.record.verdict is Verdict.REVIEW]
    out.append(f"   REVIEW items: {len(review)}")
    for p in review:
        r = p.record
        events = [e for e in memory.for_proposal(p.proposal_id)
                  if e.event in ("approved", "rejected")]
        out.append(f"     {r.tag.value} {r.facility_name or r.account_name} ({r.account_id})")
        out.append(f"       why it needed a person: {r.reason}")
        if not events:
            out.append("       decision: NONE YET")
        for e in events:
            if e.event == "rejected":
                out.append(f"       decision: rejected: {e.reason}")
            else:
                assert e.suggestion is not None
                w = r.suggested_writes[e.suggestion]
                sets = ", ".join(f"{k} = {_value(names, k, v)}" for k, v in w.fields.items()
                                 if k != "note")
                out.append(f"       decision: approved suggestion {e.suggestion + 1} ({sets})")
    out.append("")

    # 4. nothing left half done, nothing left to decide
    out.append("4. RE-RUN ON THE AFTER DATA (with every decision so far)")
    waiting = pending_approvals(memory)
    for e in waiting:
        problems.append(f"approved but not applied: {e.tag.value} {display_name(e)}")
    try:
        result = Classifier(after_list, load_contacts(after_run), load_facilities(after_run),
                            memory).run()
    except MatchError as e:
        raise ReportError(f"re-run stopped: {e}") from e
    fresh = [p for p in to_proposals(result) if p.record.verdict is not Verdict.OK]
    for n in fresh:
        problems.append(f"new proposal: {n.record.tag.value} "
                        f"{n.record.facility_name or n.record.account_name}")
    for u in result.unresolved:
        problems.append(f"unresolved: {u.question}")
    out += [f"   new proposals needing a decision: {len(fresh)}",
            f"   unresolved: {len(result.unresolved)}",
            f"   approved but not yet applied: {len(waiting)}",
            f"   already decided, not proposed again: {len(result.already_decided)}",
            f"   linked accounts left out (history): {len(result.history)}",
            "   outcomes: " + ", ".join(f"{k} {n}" for k, n in summary(result).items()
                                        if not k.startswith("verdict")), ""]

    out.append("RESULT: " + ("PASS" if not problems else f"FAIL ({len(problems)} problem(s))"))
    out += [f"   - {x}" for x in problems]
    return out, problems


def _proposals(run: Path) -> list[Proposal]:
    """The proposals made on the BEFORE run (step 1), to list every REVIEW item."""
    path = run / "proposals.json"
    if not path.exists():
        raise ReportError(f"{path} not found: run `make propose RUN={run}` first")
    return [Proposal.model_validate(p) for p in json.loads(path.read_text())["proposals"]]


def main() -> int:
    if not os.environ.get("BEFORE"):
        print("give the run fetched before any write: make report BEFORE=data/runs/<folder>",
              file=sys.stderr)
        return 1
    try:
        before = Path(os.environ["BEFORE"])
        after = Path(os.environ["AFTER"]) if os.environ.get("AFTER") else latest_run()
        if before.resolve() == after.resolve():
            raise ReportError("BEFORE and AFTER are the same run: `make fetch` after writing")
        lines, problems = build(before, after, Memory.load(DECISIONS))
    except (ReportError, MatchError, FileNotFoundError) as e:
        print(f"REPORT STOPPED: {e}", file=sys.stderr)
        return 1
    text = "\n".join(lines) + "\n"
    OUT.write_text(text)
    print(text + f"\nSaved: {OUT.relative_to(ROOT)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
