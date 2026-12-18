"""Step 3, Decision memory: one append-only file of human decisions and write results.

data/decisions.jsonl has one JSON event per line. Lines are only ever added, never changed.

  approved  a human approved a proposal's writes (FIX) or one suggested write (REVIEW).
            The full proposal is stored, so the write path applies exactly what was approved.
  rejected  a human rejected a proposal.
  applied   the write path made the approved writes (fingerprint = the account AFTER the write).
  partial   the write path finished the first half of a CHOW split (the new account exists).
  failed    the write path tried and failed (the approval still stands).

"Already decided" (DECISIONS.md s.8). Only parent, address and status count as "changed";
money never does.
  - An account with chow_current_account or duplicate_of_account set is history: it is left out
    of matching, unless its latest event's fingerprint no longer matches.
  - An account with a human decision (or a write result) whose fingerprint still matches is
    never proposed again. It still counts for matching, so its website facility stays claimed.
  - A CREATE that was decided is not proposed again unless the website address changes.
  - A rejected WEAK_MATCH (still in force) means that account is not the website facility: it no
    longer counts as a similar name, so the facility can get CREATE (DECISIONS.md s.3).

Run with: make decisions   (prints a summary of the file)
"""

import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from bellhaven.models import CrmAccount, Proposal, ScrapedFacility, Tag, Verdict

ROOT = Path(__file__).resolve().parents[2]
DECISIONS = ROOT / "data" / "decisions.jsonl"
REASON_MAX = 200  # a rejection reason is one short line

EventKind = Literal["approved", "rejected", "applied", "partial", "failed"]
FINGERPRINT_FIELDS = ("parent_id", "billing_street", "billing_city", "billing_state",
                      "billing_zip", "status")


class DecisionError(Exception):
    """A decision that the rules do not allow (e.g. approving conflicting suggestions)."""


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    at: str
    event: EventKind
    proposal_id: str
    account_id: str | None  # None for CREATE
    facility_name: str | None
    account_name: str | None = None
    tag: Tag
    suggestion: int | None = None  # REVIEW: which suggested write; None = the proposal's writes
    fingerprint: dict[str, str]  # account: parent/address/status; CREATE: website address
    proposal: Proposal | None = None  # stored on 'approved'
    detail: str = ""
    created_account_id: str | None = None  # set on 'applied'/'partial' when a create ran
    # approved: the account's updated_at when it was approved; applied: as read back after the write
    seen_updated_at: str | None = None
    reason: str = ""  # required on 'rejected': the human's short reason


def account_fingerprint(a: CrmAccount) -> dict[str, str]:
    return {f: str(getattr(a, f)) for f in FINGERPRINT_FIELDS}


def facility_fingerprint(f: ScrapedFacility) -> dict[str, str]:
    return {"street": f.street, "city": f.city, "state": f.state, "zip": f.zip}


def create_fingerprint(p: Proposal) -> dict[str, str]:
    fields = p.record.writes[0].fields
    return {"street": fields["billing_street"], "city": fields["billing_city"],
            "state": fields["billing_state"], "zip": fields["billing_zip"]}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------- reading ----------


class Memory:
    """What has been decided, read from the events."""

    def __init__(self, events: list[Event]) -> None:
        self.events = events
        self._by_account: dict[str, Event] = {}
        self._by_facility: dict[str, Event] = {}
        for e in events:  # later lines win
            if e.event in ("failed", "partial"):
                continue  # an unfinished write does not change what was decided
            if e.account_id is not None:
                self._by_account[e.account_id] = e
            elif e.tag is Tag.CREATE and e.facility_name:
                self._by_facility[e.facility_name] = e

    @classmethod
    def load(cls, path: Path = DECISIONS) -> "Memory":
        if not path.exists():
            return cls([])
        lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
        return cls([Event.model_validate_json(ln) for ln in lines])

    def latest(self, account_id: str) -> Event | None:
        return self._by_account.get(account_id)

    def is_history(self, a: CrmAccount) -> bool:
        """Linked (CHOW or duplicate) and unchanged since our last event about it, if any."""
        if not (a.chow_current_account or a.duplicate_of_account):
            return False
        last = self.latest(a.account_id)
        return last is None or last.fingerprint == account_fingerprint(a)

    def is_decided(self, a: CrmAccount) -> bool:
        last = self.latest(a.account_id)
        return last is not None and last.fingerprint == account_fingerprint(a)

    def rejected_weak_match(self, a: CrmAccount, f: ScrapedFacility) -> Event | None:
        """A human's rejection of account a as a WEAK_MATCH for website facility f, if it is
        still in force (the account's latest event, and its parent/address/status unchanged)."""
        last = self.latest(a.account_id)
        if (last is not None and last.event == "rejected" and last.tag is Tag.WEAK_MATCH
                and last.facility_name == f.name and self.is_decided(a)):
            return last
        return None

    def create_decided(self, f: ScrapedFacility) -> bool:
        last = self._by_facility.get(f.name)
        return last is not None and last.fingerprint == facility_fingerprint(f)

    def for_proposal(self, proposal_id: str) -> list[Event]:
        return [e for e in self.events if e.proposal_id == proposal_id]


# ---------- writing ----------


def append(event: Event, path: Path = DECISIONS) -> Event:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(event.model_dump_json() + "\n")
    return event


def _conflicts(p: Proposal, a: int, b: int) -> bool:
    """Two suggestions conflict if they set the same field (other than the note) differently."""
    fa, fb = p.record.suggested_writes[a].fields, p.record.suggested_writes[b].fields
    return any(k != "note" and k in fb and fb[k] != v for k, v in fa.items())


def record_decision(proposal: Proposal, decision: Literal["approved", "rejected"],
                    account: CrmAccount | None, *, suggestion: int | None = None,
                    detail: str = "", reason: str = "", path: Path = DECISIONS) -> Event:
    """Record one human decision, after checking it is allowed. Writes nothing to the CRM."""
    r = proposal.record
    if r.verdict is Verdict.OK:
        raise DecisionError("OK proposals write nothing; there is nothing to approve or reject")
    if (account is None) != (r.account_id is None):
        raise DecisionError("pass the account for every proposal except CREATE")
    if account is not None and account.account_id != r.account_id:
        raise DecisionError("account does not belong to this proposal")
    if decision == "rejected" and suggestion is not None:
        raise DecisionError("reject the whole proposal, not one suggestion")
    reason = " ".join(reason.split())  # one line, no stray spaces
    if decision == "rejected" and not reason:
        raise DecisionError("a rejection needs a short reason")
    if len(reason) > REASON_MAX:
        raise DecisionError(f"keep the reason short (at most {REASON_MAX} characters)")
    if decision == "approved":
        if r.verdict is Verdict.FIX and suggestion is not None:
            raise DecisionError("FIX proposals are approved as a whole (all their writes)")
        if r.verdict is Verdict.REVIEW and (
                suggestion is None or not 0 <= suggestion < len(r.suggested_writes)):
            raise DecisionError("REVIEW approval must name one suggested write by its number")

    earlier = [e for e in Memory.load(path).for_proposal(proposal.proposal_id)
               if e.event in ("approved", "rejected")]
    if any(e.event == "rejected" for e in earlier):
        raise DecisionError("this proposal was already rejected")
    if decision == "rejected" and earlier:
        raise DecisionError("this proposal already has an approval; it cannot be rejected now")
    if decision == "approved":
        approved = [e.suggestion for e in earlier]
        if suggestion in approved:
            raise DecisionError("already approved")
        for other in approved:
            if other is not None and suggestion is not None and _conflicts(proposal, other,
                                                                         suggestion):
                raise DecisionError(f"suggestion {suggestion} conflicts with approved "
                                    f"suggestion {other}: pick one")

    fingerprint = account_fingerprint(account) if account else create_fingerprint(proposal)
    return append(Event(
        at=_now(), event=decision, proposal_id=proposal.proposal_id, account_id=r.account_id,
        facility_name=r.facility_name, account_name=r.account_name, tag=r.tag,
        suggestion=suggestion, fingerprint=fingerprint,
        proposal=proposal if decision == "approved" else None, detail=detail,
        seen_updated_at=account.updated_at if account else None, reason=reason,
    ), path)


# ---------- summary ----------


def display_name(e: Event) -> str:
    """A human name for an event: website name, else CRM account name, else the id."""
    name = e.facility_name or e.account_name
    if name is None and e.proposal is not None:
        name = e.proposal.record.account_name
    which = "" if e.suggestion is None else f" (suggestion {e.suggestion + 1})"
    return f"{name or e.account_id}{which}"


def rejected_lines(memory: Memory) -> list[str]:
    """Every rejected item with its reason, for make decisions and the apply report."""
    rejected = [e for e in memory.events if e.event == "rejected"]
    lines = [f"  rejected: {len(rejected)}"]
    for e in rejected:
        lines.append(f"    {e.tag.value:<16} {display_name(e)}: "
                     f"{e.reason or '(no reason recorded)'}")
    return lines


def pending_approvals(memory: Memory) -> list[Event]:
    """Approvals with no 'applied' event yet for the same proposal and suggestion."""
    done = {(e.proposal_id, e.suggestion) for e in memory.events if e.event == "applied"}
    return [e for e in memory.events
            if e.event == "approved" and (e.proposal_id, e.suggestion) not in done]


def main() -> int:
    memory = Memory.load(DECISIONS)
    print(f"Decision file: {DECISIONS.relative_to(ROOT)} ({len(memory.events)} events)")
    for kind, n in sorted(Counter(e.event for e in memory.events).items()):
        print(f"  {kind:<10} {n}")
    pending = pending_approvals(memory)
    print(f"  approved, not yet applied: {len(pending)}")
    for e in pending:
        print(f"    {e.tag.value:<16} {display_name(e)}  (proposal {e.proposal_id})")
    print("\n".join(rejected_lines(memory)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
