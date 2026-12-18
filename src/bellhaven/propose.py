"""Step 2, Matcher: classify a run folder and save proposals.json in it. No CRM writes.

Run with: make propose            (latest run in data/runs/)
          make propose RUN=data/runs/<folder>
"""

import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

from bellhaven.decisions import DECISIONS, Memory
from bellhaven.matcher import Classifier, DryRun, MatchError, money
from bellhaven.models import Proposal, ResultRecord
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities
from bellhaven.website import WebsiteError

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "data" / "runs"


def proposal_id(r: ResultRecord) -> str:
    """Fingerprint of who, what, and the exact writes (reason and evidence text excluded)."""
    basis = {
        "account_id": r.account_id,
        "facility_name": r.facility_name,
        "tag": r.tag.value,
        "writes": [w.model_dump() for w in r.writes],
        "suggested_writes": [w.model_dump() for w in r.suggested_writes],
    }
    digest = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
    return digest[:16]


def to_proposals(result: DryRun) -> list[Proposal]:
    proposals = [Proposal(proposal_id=proposal_id(r), record=r) for r in result.records]
    ids = [p.proposal_id for p in proposals]
    if len(set(ids)) != len(ids):
        raise MatchError("two proposals have the same id")
    return proposals


def summary(result: DryRun) -> dict[str, int]:
    counts = Counter(r.tag.value for r in result.records)
    counts.update(f"verdict {r.verdict.value}" for r in result.records)
    counts["UNRESOLVED"] = len(result.unresolved)
    return dict(sorted(counts.items()))


def propose(run: Path, memory: Memory | None = None) -> dict[str, object]:
    memory = memory if memory is not None else Memory.load(DECISIONS)
    result = Classifier(load_accounts(run), load_contacts(run), load_facilities(run),
                        memory).run()
    out: dict[str, object] = {
        "run": run.name,
        "summary": summary(result),
        "proposals": [p.model_dump(mode="json") for p in to_proposals(result)],
        "unresolved": [
            {"facility_name": u.facility_name, "question": u.question,
             "accounts": [{"account_id": a.account_id, "name": a.name,
                           "parent_name": a.parent_name, "money": money(a)}
                          for a in u.accounts]}
            for u in result.unresolved
        ],
        "notices": result.notices,
        "history": result.history,
        "already_decided": result.already_decided,
    }
    (run / "proposals.json").write_text(json.dumps(out, indent=1))
    return out


def latest_run(runs: Path = RUNS) -> Path:
    done = sorted(p for p in runs.glob("*") if (p / "manifest.json").exists())
    if not done:
        raise MatchError("no run folder yet: run `make fetch` first")
    return done[-1]


def main() -> int:
    try:
        run = Path(os.environ["RUN"]) if os.environ.get("RUN") else latest_run()
        out = propose(run)
    except (MatchError, WebsiteError, FileNotFoundError, ValueError) as e:
        print(f"PROPOSE STOPPED: {e}", file=sys.stderr)
        return 1
    print(f"Proposals saved: {run / 'proposals.json'}")
    for key, n in out["summary"].items():  # type: ignore[attr-defined]
        print(f"  {key:<22} {n}")
    for notice in out["notices"]:  # type: ignore[attr-defined]
        print(f"  notice: {notice}")
    print(f"  linked accounts left out (history): {len(out['history'])}")  # type: ignore[arg-type]
    print(f"  already decided, not proposed again: "
          f"{len(out['already_decided'])}")  # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    sys.exit(main())
