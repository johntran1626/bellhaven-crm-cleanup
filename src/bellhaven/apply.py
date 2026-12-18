"""Step 5, Write path: apply APPROVED proposals to the CRM, one item at a time.

  make apply                        plan only: reads the live CRM, writes nothing
  make apply CONFIRM=yes            writes every approved item that passes its checks
  make apply CONFIRM=yes LIMIT=1    writes at most one item

Only writes that a human approved are ever sent: the writes come from the 'approved' lines in
data/decisions.jsonl, which hold the exact proposal that was shown and approved. Before each item:
  - the stored proposal must still match its approval id (nothing edited since);
  - the account is re-read live: parent, address and status must equal what was approved, and
    updated_at must not have moved (A8); REPARENT / CHOW_SPLIT re-run the CHOW rule live;
  - the one allowed exception: a second approved suggestion of the same proposal, right after
    our own write of the first. Then the account must look exactly as our write left it (same
    parent, address, status and updated_at as read back), and revenue and AR as approved;
  - a create first searches the live CRM for an account at the same street and zip (A6);
  - a half-done CHOW split is finished before anything else (A7);
  - notes are added with a date, never replaced (A9);
  - a lock file allows one write session at a time (C10).
After each item the affected accounts are read back from the CRM and shown before -> after.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from bellhaven.chow import ownership_action
from bellhaven.decisions import (
    DECISIONS,
    Event,
    Memory,
    account_fingerprint,
    append,
    create_fingerprint,
    display_name,
    pending_approvals,
    rejected_lines,
)
from bellhaven.fetch import FetchError, load_config
from bellhaven.models import NEW_ACCOUNT_REF, CrmAccount, Proposal, Tag, Write
from bellhaven.normalize import norm_street, norm_zip
from bellhaven.propose import proposal_id

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "data" / ".apply.lock"
TAG_ORDER = {Tag.CHOW_SPLIT: 0, Tag.CREATE: 1, Tag.REPARENT: 2, Tag.MARK_DUPLICATE: 3,
             Tag.RENAME: 4}


class CrmError(Exception):
    """A CRM call failed."""


class ReadbackError(CrmError):
    """The CRM accepted the write but reads back different values."""

    def __init__(self, message: str, lines: list[str]) -> None:
        super().__init__(message)
        self.lines = lines


class ApplyError(Exception):
    """The write session cannot run (e.g. another one holds the lock)."""


# ---------- the CRM, as the write path sees it ----------


class Crm(Protocol):
    def get(self, account_id: str) -> CrmAccount: ...
    def in_zip(self, zip_code: str) -> list[CrmAccount]: ...
    def create(self, fields: dict[str, str]) -> str: ...  # returns the new account_id
    def update(self, account_id: str, fields: dict[str, str]) -> None: ...


class HttpCrm:
    """The real CRM API. Responses are never trusted for content: we read accounts back."""

    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token

    def _call(self, method: str, path: str, body: dict[str, str] | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "User-Agent": "bellhaven-pipeline"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read().decode()
        except urllib.error.HTTPError as e:  # never includes the token
            detail = e.read().decode(errors="replace")[:300]
            raise CrmError(f"{method} {path}: HTTP {e.code} {detail}") from None
        except urllib.error.URLError as e:
            raise CrmError(f"{method} {path}: {e.reason}") from None
        return json.loads(text) if text else None

    def get(self, account_id: str) -> CrmAccount:
        return CrmAccount(**self._call("GET", f"/accounts/{account_id}"))

    def in_zip(self, zip_code: str) -> list[CrmAccount]:
        out: list[CrmAccount] = []
        for page in range(1, 100):
            body = self._call("GET", f"/accounts?zip={zip_code}&page={page}&page_size=50")
            out += [CrmAccount(**r) for r in body["data"]]
            if not body["data"] or len(out) >= body["total"]:
                return out
        raise CrmError("too many pages")

    def create(self, fields: dict[str, str]) -> str:
        body = self._call("POST", "/accounts", fields)
        row = body.get("data", body) if isinstance(body, dict) else None
        if not isinstance(row, dict) or not row.get("account_id"):
            raise CrmError(f"create returned no account_id: {str(body)[:200]}")
        return str(row["account_id"])

    def update(self, account_id: str, fields: dict[str, str]) -> None:
        self._call("PATCH", f"/accounts/{account_id}", fields)


# ---------- what is waiting to be applied ----------


@dataclass
class Unit:
    """One approved item: a whole FIX proposal, or one approved REVIEW suggestion."""

    approval: Event
    proposal: Proposal
    writes: tuple[Write, ...]
    label: str
    created_id: str | None = None  # set when a CHOW split's create already ran (partial)


def pending_units(memory: Memory) -> list[Unit]:
    units = []
    for e in pending_approvals(memory):
        if e.proposal is None or proposal_id(e.proposal.record) != e.proposal_id:
            raise ApplyError(f"approval {e.proposal_id} does not match its stored writes")
        r = e.proposal.record
        writes = r.writes if e.suggestion is None else (r.suggested_writes[e.suggestion],)
        partial = [x for x in memory.for_proposal(e.proposal_id) if x.event == "partial"]
        units.append(Unit(e, e.proposal, writes, f"{r.tag.value} {display_name(e)}",
                          partial[-1].created_account_id if partial else None))
    # Unfinished CHOW splits first (A7), then in a safe order by tag.
    return sorted(units, key=lambda u: (u.created_id is None,
                                        TAG_ORDER.get(u.proposal.record.tag, 9)))


def created_for(memory: Memory, account_id: str) -> str | None:
    """The new account a CHOW split of account_id created, if it has run."""
    for e in reversed(memory.events):
        if (e.account_id == account_id and e.tag is Tag.CHOW_SPLIT
                and e.event in ("applied", "partial") and e.created_account_id):
            return e.created_account_id
    return None


# ---------- checks before writing ----------


@dataclass
class Check:
    problems: list[str] = field(default_factory=list)
    already_done: bool = False
    before: dict[str, CrmAccount] = field(default_factory=dict)  # live accounts, by id
    reuse_created: str | None = None  # an earlier create of ours found at the address


def _resolve(value: str, memory: Memory, new_id: str | None) -> str | None:
    if value == NEW_ACCOUNT_REF:
        return new_id
    if value.startswith("{new_account_for:"):
        return created_for(memory, value[len("{new_account_for:"):-1])
    return value


def _same_values(acct: CrmAccount, fields: dict[str, str]) -> bool:
    return all(str(getattr(acct, k)) == v for k, v in fields.items() if k != "note")


def _resolved_updates(unit: Unit, memory: Memory) -> dict[str, str] | None:
    """The update fields with placeholders filled in, or None if one cannot be filled yet."""
    out: dict[str, str] = {}
    for w in unit.writes:
        if w.action != "update":
            continue
        for k, v in w.fields.items():
            if k == "note":
                continue
            resolved = _resolve(v, memory, unit.created_id)
            if resolved is None:
                return None
            out[k] = resolved
    return out


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace(" ", "T").replace("Z", "+00:00"))


def own_earlier_write(memory: Memory, unit: Unit) -> Event | None:
    """Our applied write of another suggestion of this same proposal, if it is the latest event
    about the account (so nothing was decided or written about it since)."""
    a = unit.approval
    last = memory.latest(a.account_id) if a.account_id else None
    if (last is not None and last.event == "applied" and last.proposal_id == a.proposal_id
            and last.suggestion != a.suggestion and a.suggestion is not None):
        return last
    return None


def _changed_since_approval(live: CrmAccount, unit: Unit, memory: Memory) -> list[str]:
    """A8: the account must be exactly as it was approved, or exactly as our own earlier write
    of another suggestion of this proposal left it. Anything else blocks."""
    a = unit.approval
    ours = own_earlier_write(memory, unit)
    if ours is None:
        problems = []
        if account_fingerprint(live) != a.fingerprint:
            problems.append("parent, address or status changed since approval: re-propose")
        if a.seen_updated_at and live.updated_at != a.seen_updated_at:
            problems.append(f"account changed since approval (updated_at "
                            f"{a.seen_updated_at} -> {live.updated_at}): re-propose")
        return problems
    problems = []
    if account_fingerprint(live) != ours.fingerprint:
        problems.append("parent, address or status changed after our write of suggestion "
                        f"{(ours.suggestion or 0) + 1}: re-propose")
    if ours.seen_updated_at is not None:
        if live.updated_at != ours.seen_updated_at:
            problems.append(f"account changed after our write of suggestion "
                            f"{(ours.suggestion or 0) + 1} (updated_at {ours.seen_updated_at} "
                            f"-> {live.updated_at}): re-propose")
    elif _parse_time(live.updated_at) > _parse_time(ours.at):
        # Older log lines did not keep the read-back updated_at: the account must not have
        # changed after we recorded our own write.
        problems.append(f"account changed after our write of suggestion "
                        f"{(ours.suggestion or 0) + 1} (updated_at {live.updated_at} is after "
                        f"{ours.at}): re-propose")
    ev = unit.proposal.record.evidence
    if (live.lifetime_revenue, live.outstanding_ar) != (ev.lifetime_revenue, ev.outstanding_ar):
        problems.append(f"revenue/AR changed since approval (now ${live.lifetime_revenue:,} / "
                        f"${live.outstanding_ar:,}): re-propose")
    return problems


def check_unit(crm: Crm, unit: Unit, memory: Memory) -> Check:
    c = Check()
    r = unit.proposal.record
    for w in unit.writes:
        if w.action == "update" and w.account_id != r.account_id:
            c.problems.append(f"write targets {w.account_id}, not this item's account")
    create_pending = unit.created_id is None and any(w.action == "create" for w in unit.writes)
    if r.account_id is not None:
        live = crm.get(r.account_id)
        c.before[live.account_id] = live
        targets = _resolved_updates(unit, memory)
        if not create_pending and targets and _same_values(live, targets):
            c.already_done = True  # e.g. the write went through but the reply was lost
            return c
        c.problems += _changed_since_approval(live, unit, memory)
        # Re-run the CHOW rule live, unless a split is already half done (it must be finished).
        if r.tag in (Tag.REPARENT, Tag.CHOW_SPLIT) and unit.created_id is None:
            bell = next(w.fields["parent_id"] for w in r.writes if "parent_id" in w.fields)
            now = ownership_action(live, bell)
            if now != r.tag.value:
                c.problems.append(f"CHOW rule now says {now} (revenue "
                                  f"${live.lifetime_revenue:,}, AR ${live.outstanding_ar:,}), "
                                  f"not {r.tag.value}: re-propose")
    for w in unit.writes:
        if w.action == "create" and create_pending:
            street, zip_ = w.fields["billing_street"], norm_zip(w.fields["billing_zip"])
            there = [a for a in crm.in_zip(zip_) if a.account_id != r.account_id
                     and norm_street(a.billing_street) == norm_street(street)]
            if r.tag is Tag.CHOW_SPLIT:
                # The old owner's records sit at this address by design (the account being
                # split and its duplicates, which have their own proposals). Only a second
                # account under the new parent would be a duplicate create.
                there = [a for a in there if a.parent_id == w.fields["parent_id"]]
            ours = [a for a in there if a.created_by_candidate and a.name == w.fields["name"]]
            if len(there) == 1 and ours:
                c.reuse_created = ours[0].account_id  # our earlier create; reply was lost (A6)
            elif there:
                names = ", ".join(f"{a.name} ({a.account_id})" for a in there)
                c.problems.append(f"an account already exists at {street}: {names}")
        for v in w.fields.values():
            if v.startswith("{new_account_for:") and _resolve(v, memory, None) is None:
                c.problems.append(f"waits for the CHOW split of {v[17:-1]} to be applied")
    return c


# ---------- writing ----------


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _with_note(fields: dict[str, str], old_note: str) -> dict[str, str]:
    """Add the note with a date; keep what was there (A9)."""
    out = dict(fields)
    if "note" in out:
        added = f"[{_today()}] {out['note']}"
        out["note"] = f"{old_note}\n{added}" if old_note else added
    return out


def _event(unit: Unit, kind: str, fingerprint: dict[str, str], detail: str = "",
           created: str | None = None, updated_at: str | None = None) -> Event:
    a = unit.approval
    return Event.model_validate({
        "at": datetime.now(UTC).isoformat(timespec="seconds"), "event": kind,
        "proposal_id": a.proposal_id, "account_id": a.account_id,
        "facility_name": a.facility_name, "account_name": a.account_name, "tag": a.tag,
        "suggestion": a.suggestion, "fingerprint": fingerprint, "detail": detail,
        "created_account_id": created, "seen_updated_at": updated_at})


def apply_unit(crm: Crm, unit: Unit, check: Check, memory: Memory, log: Path) -> list[str]:
    """Send the unit's writes. Returns read-back lines. Raises CrmError on a failed call."""
    r = unit.proposal.record
    new_id = unit.created_id or check.reuse_created
    sent: list[tuple[str, str, dict[str, str]]] = []  # (action, account_id, exact fields sent)
    for w in unit.writes:
        if w.action == "create":
            fields = _with_note(w.fields, "")
            if new_id is None:
                new_id = crm.create(fields)
                if r.tag is Tag.CHOW_SPLIT:  # first half done: remember the new account (A7)
                    append(_event(unit, "partial", unit.approval.fingerprint,
                                  "CHOW split: new account created", new_id), log)
            sent.append(("create", new_id, fields))
        else:
            assert w.account_id is not None
            live = crm.get(w.account_id)
            check.before.setdefault(w.account_id, live)
            fields = {}
            for k, v in w.fields.items():
                resolved = _resolve(v, memory, new_id)
                if resolved is None:
                    raise CrmError(f"cannot fill in {v}")
                fields[k] = resolved.replace(NEW_ACCOUNT_REF, new_id or NEW_ACCOUNT_REF)
            fields = _with_note(fields, live.note)
            crm.update(w.account_id, fields)
            sent.append(("update", w.account_id, fields))

    lines, ok = readback(crm, check, sent)
    if not ok:
        raise ReadbackError("read back did not match the approved writes", lines)
    updated_at = None
    if r.account_id is not None:
        after = crm.get(r.account_id)
        fp, updated_at = account_fingerprint(after), after.updated_at
    else:
        fp = create_fingerprint(unit.proposal)
    append(_event(unit, "applied", fp, "read back OK", new_id, updated_at), log)
    return lines


def readback(crm: Crm, check: Check,
             sent: list[tuple[str, str, dict[str, str]]]) -> tuple[list[str], bool]:
    """Re-read every affected account from the CRM and compare with exactly what was sent."""
    lines, ok = [], True
    for action, acct_id, fields in sent:
        after = crm.get(acct_id)
        before = check.before.get(acct_id) if action == "update" else None
        lines.append(f"    {action}d {after.name} ({acct_id}), read back from the CRM:")
        for k, v in fields.items():
            got = str(getattr(after, k))
            old = str(getattr(before, k)) if before else "—"
            good = got == v
            ok = ok and good
            if k == "note":
                old, got = (old[-50:] or "(empty)"), "…" + got[-70:]
            lines.append(f"      {'✓' if good else '✗'} {k}: {old or '(empty)'} -> {got}")
    return lines, ok


# ---------- the session ----------


@contextmanager
def lock(path: Path) -> Iterator[None]:
    """One write session at a time (C10)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ApplyError(f"another apply is running (lock {path}); if it is not, delete the "
                         "lock file") from None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _plan_lines(unit: Unit, check: Check, memory: Memory) -> list[str]:
    lines = []
    for w in unit.writes:
        if w.action == "create":
            lines.append("    create a new account:")
            before = None
        else:
            before = check.before.get(w.account_id or "")
            lines.append(f"    update {before.name if before else '?'} ({w.account_id}):")
        for k, v in w.fields.items():
            old = str(getattr(before, k)) if before else "—"
            new = _resolve(v, memory, unit.created_id) or v
            if k == "note":
                lines.append(f"      note: adds '[{_today()}] {v[:70]}…'")
            else:
                lines.append(f"      {k}: {old or '(empty)'} -> {new}")
    return lines


def run(crm: Crm, log: Path, confirm: bool, limit: int | None, out: list[str],
        lock_path: Path = LOCK) -> int:
    """Returns the number of items written. Appends report lines to `out`, ending with every
    rejected item and its reason."""
    try:
        return _run(crm, log, confirm, limit, out, lock_path)
    finally:
        out += ["", "Rejected by a human (never written):",
                *rejected_lines(Memory.load(log))]


def _run(crm: Crm, log: Path, confirm: bool, limit: int | None, out: list[str],
         lock_path: Path) -> int:
    memory = Memory.load(log)
    units = pending_units(memory)
    if not units:
        out.append("Nothing approved and waiting. Approve items in `make review` first.")
        return 0
    chosen = units[:limit] if limit else units
    mode = "WRITING" if confirm else "PLAN ONLY (nothing is written; add CONFIRM=yes to write)"
    out.append(f"{mode}: {len(chosen)} of {len(units)} approved item(s)")
    if not confirm:
        for u in chosen:
            c = check_unit(crm, u, memory)
            state = ("BLOCKED: " + "; ".join(c.problems) if c.problems else
                     "already done in the CRM" if c.already_done else "ready")
            out += [f"  {u.label}: {state}", *_plan_lines(u, c, memory)]
        return 0
    written = 0
    with lock(lock_path):
        for u in chosen:
            memory = Memory.load(log)  # earlier items may have created accounts we refer to
            c = check_unit(crm, u, memory)
            if c.problems:
                out.append(f"  SKIPPED {u.label}: " + "; ".join(c.problems))
                continue
            if c.already_done:
                live = next(iter(c.before.values()))
                append(_event(u, "applied", account_fingerprint(live),
                              "already in the CRM; nothing sent", updated_at=live.updated_at), log)
                out.append(f"  {u.label}: already in the CRM, recorded as applied")
                continue
            try:
                lines = apply_unit(crm, u, c, memory, log)
            except CrmError as e:
                append(_event(u, "failed", u.approval.fingerprint, str(e)), log)
                out.append(f"  FAILED {u.label}: {e}. Stopped; nothing else was written.")
                if isinstance(e, ReadbackError):
                    out += e.lines
                return written
            written += 1
            out += [f"  APPLIED {u.label}", *lines]
    return written


def main() -> int:
    confirm = os.environ.get("CONFIRM", "").lower() == "yes"
    limit_text = os.environ.get("LIMIT", "")
    if limit_text and not limit_text.isdigit():
        print("LIMIT must be a whole number, e.g. LIMIT=1", file=sys.stderr)
        return 1
    try:
        cfg = load_config()
        crm = HttpCrm(cfg["CRM_API_BASE"], cfg["CRM_API_TOKEN"])
        out: list[str] = []
        run(crm, DECISIONS, confirm, int(limit_text) if limit_text else None, out)
    except (ApplyError, CrmError, FetchError) as e:
        print(f"APPLY STOPPED: {e}", file=sys.stderr)
        return 1
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
