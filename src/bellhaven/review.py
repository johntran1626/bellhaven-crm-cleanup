"""Step 4, Review app: a local page to approve or reject proposals.

Approve / Reject only add a line to data/decisions.jsonl. This module never talks to the CRM:
it does not import the network code, and it only reads files from the run folder.

Run with: make review            (latest run in data/runs/, http://127.0.0.1:8000)
          make review RUN=data/runs/<folder> PORT=8001
          make review TAG=REPARENT   (show one batch only: a tag, or FIX / REVIEW / OK)
"""

import html
import json
import os
import sys
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, quote, urlparse

from bellhaven.decisions import DECISIONS, REASON_MAX, DecisionError, Memory, record_decision
from bellhaven.models import NEW_ACCOUNT_REF, CrmAccount, Proposal, Tag, Verdict, Write
from bellhaven.propose import latest_run
from bellhaven.snapshot import load_accounts

ORDER = (Verdict.FIX, Verdict.REVIEW, Verdict.OK)
LINK_FIELDS = ("parent_id", "duplicate_of_account", "chow_current_account")


@dataclass
class State:
    run: Path
    proposals: list[Proposal]
    accounts: dict[str, CrmAccount]
    memory: Memory
    log: Path


def load_state(run: Path, log: Path = DECISIONS) -> State:
    """Re-read everything from disk, so the page always shows what is saved."""
    path = run / "proposals.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run `make propose` first")
    data = json.loads(path.read_text())
    return State(
        run=run,
        proposals=[Proposal.model_validate(p) for p in data["proposals"]],
        accounts={a.account_id: a for a in load_accounts(run)},
        memory=Memory.load(log),
        log=log,
    )


# ---------- decision status ----------


@dataclass
class Status:
    rejected: bool
    reason: str
    approved: set[int | None]  # None = all writes (FIX); n = suggestion n (REVIEW)

    @property
    def decided(self) -> bool:
        return self.rejected or bool(self.approved)


def status_of(state: State, p: Proposal) -> Status:
    events = [e for e in state.memory.for_proposal(p.proposal_id)
              if e.event in ("approved", "rejected")]
    reasons = [e.reason for e in events if e.event == "rejected"]
    return Status(rejected=bool(reasons), reason=reasons[0] if reasons else "",
                  approved={e.suggestion for e in events if e.event == "approved"})


def counts(state: State) -> tuple[int, int]:
    """(decided, undecided) among proposals that need a human (FIX and REVIEW)."""
    actionable = [p for p in state.proposals if p.record.verdict is not Verdict.OK]
    decided = sum(status_of(state, p).decided for p in actionable)
    return decided, len(actionable) - decided


# ---------- deciding ----------


def decide(state: State, form: dict[str, str]) -> str:
    """Record one decision. Returns a message for the page. Writes only to the decisions file."""
    proposal = next((p for p in state.proposals if p.proposal_id == form.get("proposal_id")),
                    None)
    if proposal is None:
        return "Unknown proposal (was the page out of date?). Nothing saved."
    decision: Literal["approved", "rejected"]
    if form.get("decision") == "approved":
        decision = "approved"
    elif form.get("decision") == "rejected":
        decision = "rejected"
    else:
        return "Unknown decision. Nothing saved."
    suggestion = int(form["suggestion"]) if form.get("suggestion", "").isdigit() else None
    r = proposal.record
    account = state.accounts.get(r.account_id) if r.account_id else None
    try:
        record_decision(proposal, decision, account, suggestion=suggestion,
                        detail="review app", reason=form.get("reason", ""), path=state.log)
    except DecisionError as e:
        return f"Not saved: {e}"
    what = r.facility_name or r.account_name or r.account_id
    which = "" if suggestion is None else f" (suggestion {suggestion + 1})"
    return f"Saved: {decision} {r.tag.value} for {what}{which}."


# ---------- rendering ----------


def _e(text: object) -> str:
    return html.escape(str(text))


def _show(state: State, field: str, value: str) -> str:
    if value == "":
        return "<i>(empty)</i>"
    if value == NEW_ACCOUNT_REF:
        return "<i>the new account created above (id assigned when written)</i>"
    if value.startswith("{new_account_for:"):
        return f"<i>the new account that replaces {_e(value[17:-1])}</i>"
    if field in LINK_FIELDS and value in state.accounts:
        return f"{_e(state.accounts[value].name)} <code>{_e(value)}</code>"
    return _e(value)


def _write_table(state: State, w: Write) -> str:
    if w.action == "create":
        head = "Create a new account"
        before: CrmAccount | None = None
    else:
        before = state.accounts.get(w.account_id or "")
        name = before.name if before else "?"
        head = f"Update {_e(name)} <code>{_e(w.account_id)}</code>"
    rows = []
    for field, after in w.fields.items():
        if field == "note":
            old = before.note if before else ""
            rows.append(f"<tr><td>note</td><td>{_show(state, field, old)}</td>"
                        f"<td><b>adds:</b> {_e(after)}</td></tr>")
            continue
        old = str(getattr(before, field)) if before else "—"
        changed = " class='chg'" if old != after else ""
        rows.append(f"<tr{changed}><td>{_e(field)}</td><td>{_show(state, field, old)}</td>"
                    f"<td>{_show(state, field, after)}</td></tr>")
    return (f"<div class='write'><div class='wh'>{head}</div><table>"
            "<tr><th>field</th><th>before</th><th>after</th></tr>"
            + "".join(rows) + "</table></div>")


def _button(p: Proposal, decision: str, label: str, suggestion: int | None = None) -> str:
    extra = "" if suggestion is None else f"<input type='hidden' name='suggestion' " \
                                          f"value='{suggestion}'>"
    cls = "approve" if decision == "approved" else "reject"
    if decision == "rejected":  # a rejection needs a short reason
        extra += (f"<input type='text' name='reason' required maxlength='{REASON_MAX}' "
                  "placeholder='Reason for rejecting (required)' class='reason-in'>")
    return (f"<form method='post' action='/decide' class='inline'>"
            f"<input type='hidden' name='proposal_id' value='{_e(p.proposal_id)}'>"
            f"<input type='hidden' name='decision' value='{decision}'>{extra}"
            f"<button class='{cls}'>{_e(label)}</button></form>")


def _conflicts(p: Proposal, a: int, b: int) -> bool:
    fa, fb = p.record.suggested_writes[a].fields, p.record.suggested_writes[b].fields
    return any(k != "note" and k in fb and fb[k] != v for k, v in fa.items())


def _item(state: State, p: Proposal) -> str:
    r = p.record
    st = status_of(state, p)
    if r.verdict is Verdict.OK:
        badge = ""
    elif st.rejected:
        badge = f"<span class='badge rej'>Rejected: {_e(st.reason)}</span>"
    elif None in st.approved:
        badge = "<span class='badge ok'>Approved</span>"
    elif st.approved:
        nums = ", ".join(str(n + 1) for n in sorted(x for x in st.approved if x is not None))
        badge = f"<span class='badge ok'>Approved suggestion {nums}</span>"
    else:
        badge = "<span class='badge und'>Undecided</span>"
    title = r.facility_name or r.account_name or ""
    acct = (f" — CRM: {_e(r.account_name)} <code>{_e(r.account_id)}</code>"
            if r.account_id else " — <i>no CRM account</i>")
    ev = r.evidence
    money = ("" if ev.lifetime_revenue is None else
             f"<li class='money'>revenue ${ev.lifetime_revenue:,} · "
             f"AR ${ev.outstanding_ar or 0:,}</li>")
    evidence = ("<ul class='ev'>" + "".join(f"<li class='agree'>✓ {_e(x)}</li>"
                                             for x in ev.agreed)
                + "".join(f"<li class='differ'>✗ {_e(x)}</li>" for x in ev.differed)
                + money + "</ul>")
    parts = [f"<div class='item {r.verdict.value.lower()}' id='{_e(p.proposal_id)}'>",
             f"<div class='head'><span class='tag'>{_e(r.tag.value)} / {_e(r.verdict.value)}"
             f"</span> <b>{_e(title)}</b>{acct} {badge}</div>",
             f"<p class='reason'>{_e(r.reason)}</p>", "<div class='label'>Evidence</div>",
             evidence]
    if r.writes:
        parts.append("<div class='label'>Writes (applied only after approval)</div>")
        parts += [_write_table(state, w) for w in r.writes]
        if not st.decided:
            parts.append("<div class='actions'>"
                         + _button(p, "approved", "Approve all writes")
                         + _button(p, "rejected", "Reject") + "</div>")
    elif r.suggested_writes:
        parts.append("<div class='label'>Suggested writes (each needs its own approval)</div>")
        for i, w in enumerate(r.suggested_writes):
            parts.append(f"<div class='sugg'><div class='sn'>Suggestion {i + 1}</div>"
                         + _write_table(state, w))
            if st.rejected or i in st.approved:
                pass
            elif any(o is not None and _conflicts(p, o, i) for o in st.approved):
                parts.append("<div class='note'>Conflicts with the approved suggestion: "
                             "pick one.</div>")
            else:
                parts.append("<div class='actions'>"
                             + _button(p, "approved", f"Approve suggestion {i + 1}", i)
                             + "</div>")
            parts.append("</div>")
        if not st.decided:
            parts.append("<div class='actions'>" + _button(p, "rejected", "Reject all") + "</div>")
    else:
        parts.append("<div class='label'>Writes: none</div>")
    parts.append("</div>")
    return "".join(parts)


CSS = """
body{font:14px/1.45 -apple-system,Segoe UI,sans-serif;margin:24px auto;max-width:1100px;
color:#222;padding:0 16px}
h1{font-size:20px;margin:0 0 4px} h2{font-size:16px;margin:28px 0 8px}
.counter{font-size:15px;margin:8px 0 16px;padding:8px 12px;background:#f3f4f6;border-radius:6px}
.counter.batch{background:#dbeafe}
.msg{padding:8px 12px;border-radius:6px;background:#fff7d6;margin-bottom:12px}
.item{border:1px solid #ddd;border-left:5px solid #999;border-radius:6px;padding:10px 14px;
margin:10px 0;background:#fff}
.item.fix{border-left-color:#2563eb}.item.review{border-left-color:#d97706}
.item.ok{border-left-color:#16a34a}
.tag{font-weight:600;font-family:ui-monospace,monospace}
.reason{margin:6px 0}.label{font-weight:600;margin-top:8px}
.ev{margin:4px 0;padding-left:18px}.agree{color:#166534}.differ{color:#9a3412}
.money{color:#333;font-weight:600;list-style:none;margin-left:-18px}
.write{margin:6px 0 6px 0}.wh{font-weight:600;margin-bottom:2px}
table{border-collapse:collapse;width:100%}
td,th{border:1px solid #e5e7eb;padding:3px 6px;text-align:left;vertical-align:top}
th{background:#f9fafb}tr.chg td:last-child{background:#ecfdf5}
.sugg{border:1px dashed #d1d5db;border-radius:6px;padding:6px 10px;margin:6px 0}
.sn{font-weight:600}.note{color:#9a3412;margin:4px 0}
.actions{margin-top:8px}.inline{display:inline}
.reason-in{width:280px;padding:4px 6px;margin-right:6px;font-size:13px}
button{padding:5px 12px;margin-right:6px;border-radius:5px;border:1px solid #999;
cursor:pointer;font-size:13px}
button.approve{background:#16a34a;color:#fff;border-color:#15803d}
button.reject{background:#fff;color:#b91c1c;border-color:#b91c1c}
.badge{font-size:12px;padding:2px 8px;border-radius:10px;margin-left:6px}
.badge.und{background:#fef3c7}.badge.ok{background:#dcfce7}.badge.rej{background:#fee2e2}
code{font-size:12px;color:#555} summary{cursor:pointer;font-size:16px;font-weight:600}
"""


def check_tag(tag: str) -> str:
    """A batch filter: one tag (e.g. REPARENT) or one verdict (FIX, REVIEW, OK)."""
    allowed = [t.value for t in Tag] + [v.value for v in Verdict]
    if tag not in allowed:
        raise ValueError(f"unknown TAG {tag!r}; use one of: {', '.join(allowed)}")
    return tag


def in_batch(p: Proposal, tag: str | None) -> bool:
    return tag is None or tag in (p.record.tag.value, p.record.verdict.value)


def render_page(state: State, msg: str = "", tag: str | None = None) -> str:
    """The whole page, or only one batch when `tag` is given. The filter changes only what is
    shown; the counter always covers every FIX and REVIEW item."""
    decided, undecided = counts(state)
    shown = [p for p in state.proposals if in_batch(p, tag)]
    groups = {v: [p for p in shown if p.record.verdict is v] for v in ORDER}
    body = [f"<h1>Bellhaven CRM review</h1><div>Run <code>{_e(state.run.name)}</code> · "
            f"decisions saved to <code>{_e(state.log.name)}</code> only, never to the CRM</div>",
            f"<div class='counter'><b>Decided: {decided}</b> · "
            f"<b>Undecided: {undecided}</b> (of {decided + undecided} FIX and REVIEW items)"
            "</div>"]
    if tag is not None:
        todo = [p for p in shown if p.record.verdict is not Verdict.OK
                and not status_of(state, p).decided]
        body.append(f"<div class='counter batch'><b>Batch: {_e(tag)} only</b> · "
                    f"{len(shown)} item(s), {len(todo)} undecided in this batch · "
                    "other items are hidden (run make review without TAG to see all)</div>")
    if msg:
        body.append(f"<div class='msg'>{_e(msg)}</div>")
    for v in (Verdict.FIX, Verdict.REVIEW):
        if tag is not None and not groups[v]:
            continue
        body.append(f"<h2>{v.value} ({len(groups[v])})</h2>")
        body += [_item(state, p) for p in sorted(groups[v], key=lambda p: p.record.tag.value)]
    ok = sorted(groups[Verdict.OK], key=lambda p: p.record.tag.value)
    if tag is None or ok:
        body.append(f"<h2><details><summary>OK ({len(ok)}): nothing to write, click to show"
                    "</summary>" + "".join(_item(state, p) for p in ok) + "</details></h2>")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>Bellhaven review</title>"
            f"<style>{CSS}</style></head><body>" + "".join(body) + "</body></html>")


# ---------- web server ----------


def make_handler(run: Path, log: Path,
                 tag: str | None = None) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, text: str, ctype: str = "text/html; charset=utf-8") -> None:
            data = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            url = urlparse(self.path)
            if url.path != "/":
                self._send(404, "not found", "text/plain")
                return
            msg = parse_qs(url.query).get("msg", [""])[0]
            self._send(200, render_page(load_state(run, log), msg, tag))

        def do_POST(self) -> None:  # noqa: N802
            if urlparse(self.path).path != "/decide":
                self._send(404, "not found", "text/plain")
                return
            length = int(self.headers.get("Content-Length", "0"))
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
            msg = decide(load_state(run, log), form)
            anchor = form.get("proposal_id", "")
            self.send_response(303)  # back to the page, at the same item
            self.send_header("Location", f"/?msg={quote(msg)}#{quote(anchor)}")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # quiet
            return

    return Handler


def main() -> int:
    run = Path(os.environ["RUN"]) if os.environ.get("RUN") else latest_run()
    port = int(os.environ.get("PORT") or 8000)
    try:
        tag = check_tag(os.environ["TAG"]) if os.environ.get("TAG") else None
        load_state(run)
    except (FileNotFoundError, ValueError) as e:
        print(f"REVIEW STOPPED: {e}", file=sys.stderr)
        return 1
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(run, DECISIONS, tag))
    batch = f", batch {tag} only" if tag else ""
    print(f"Review app for run {run.name}{batch}: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
