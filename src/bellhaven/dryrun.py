"""Dry run: classify every Bellhaven-related account from the saved "before" snapshot.

Writes nothing. Run with: make dryrun
"""

from collections import Counter

from bellhaven.matcher import Classifier, DryRun, money
from bellhaven.models import Write
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities

# ---------- printing ----------


def _fmt_write(w: Write) -> list[str]:
    head = "create new account" if w.action == "create" else f"update {w.account_id}"
    return [f"      {head}:"] + [f"        {k} = {v}" for k, v in w.fields.items()]


def render(result: DryRun) -> str:
    lines: list[str] = []
    for r in result.records:
        title = r.facility_name or r.account_name or "?"
        if r.account_id:
            title += f"  [CRM: {r.account_name} / {r.account_id}]"
        lines += [title, f"  {r.tag} / {r.verdict}", f"  {r.reason}", "  Evidence:"]
        lines += [f"    + {x}" for x in r.evidence.agreed]
        lines += [f"    - {x}" for x in r.evidence.differed]
        if r.evidence.lifetime_revenue is not None:
            lines.append(f"    $ revenue ${r.evidence.lifetime_revenue:,}, "
                         f"AR ${r.evidence.outstanding_ar:,}")
        if r.writes:
            lines.append("  Writes (after approval):")
            for w in r.writes:
                lines += _fmt_write(w)
        elif r.suggested_writes:
            lines.append("  Suggested (only if you approve):")
            for w in r.suggested_writes:
                lines += _fmt_write(w)
        else:
            lines.append("  Writes: none")
        lines.append("")
    lines.append("=== UNRESOLVED (fits zero verdicts; needs your decision) ===")
    for u in result.unresolved:
        accts = "; ".join(f"{a.name} / {a.account_id} ({a.parent_name or 'no parent'}, "
                          f"{money(a)})" for a in u.accounts)
        lines += [f"{u.facility_name or '-'}", f"  {u.question}", f"  accounts: {accts}", ""]
    lines.append("=== SUMMARY ===")
    for tag, n in sorted(Counter(r.tag for r in result.records).items()):
        lines.append(f"  {tag:<20} {n}")
    for verdict, n in sorted(Counter(r.verdict for r in result.records).items()):
        lines.append(f"  verdict {verdict:<12} {n}")
    lines.append(f"  UNRESOLVED           {len(result.unresolved)}")
    seen = Counter(r.account_id for r in result.records if r.account_id)
    seen.update(a.account_id for u in result.unresolved for a in u.accounts)
    twice = [k for k, n in seen.items() if n > 1]
    lines.append(f"  accounts with 2+ outcomes: {twice or 'none'}")
    lines += [f"  notice: {n}" for n in result.notices]
    lines += [f"  history (linked, left out): {h}" for h in result.history]
    lines += [f"  already decided: {d}" for d in result.already_decided]
    return "\n".join(lines)


def main() -> None:
    result = Classifier(load_accounts(), load_contacts(), load_facilities()).run()
    print(render(result))


if __name__ == "__main__":
    main()
