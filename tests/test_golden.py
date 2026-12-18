"""Golden set: each case must fit the contract, and the current rules must produce it."""

import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from bellhaven.decisions import Event, Memory, account_fingerprint
from bellhaven.matcher import Classifier, DryRun
from bellhaven.models import VERDICT_OF, CrmAccount, ResultRecord, Tag, Verdict
from bellhaven.snapshot import load_accounts, load_contacts, load_facilities

GOLDEN = json.loads((Path(__file__).resolve().parents[1] / "golden" / "cases.json").read_text())
CASES: list[dict[str, Any]] = GOLDEN["cases"]
IDS = [c["id"] for c in CASES]

# Cases whose rule is not built yet run as strict expected-to-fail: when the rule is built and the
# case passes, the test fails until the case's "expected_to_fail" field is removed.
RULE_CASES = [
    pytest.param(c, id=c["id"], marks=pytest.mark.xfail(strict=True, reason=c["expected_to_fail"]))
    if c.get("expected_to_fail") else pytest.param(c, id=c["id"])
    for c in CASES
]

CLUES = {"name", "street", "city", "state", "zip", "phone"}
ACCOUNT_FIELDS = set(CrmAccount.model_fields)
BILLING = {"billing_street", "billing_city", "billing_state", "billing_zip"}


@cache
def _snapshot() -> tuple[dict[str, CrmAccount], dict[str, str]]:
    accounts = {a.account_id: a for a in load_accounts()}
    facilities = {f.slug: f.name for f in load_facilities()}
    return accounts, facilities


def _accounts_with(overrides: dict[str, dict[str, str]]) -> list[CrmAccount]:
    accounts, _ = _snapshot()
    return [a.model_copy(update=overrides.get(a.account_id, {})) for a in accounts.values()]


def _memory(decisions: list[dict[str, str]], accounts: list[CrmAccount]) -> Memory:
    """Earlier human decisions, recorded against the accounts as they stand in the case."""
    by_id = {a.account_id: a for a in accounts}
    _, facilities = _snapshot()
    return Memory([Event(
        at="2026-12-18T00:00:00+00:00", event=d["event"], proposal_id="golden",  # type: ignore[arg-type]
        account_id=d["account_id"], facility_name=facilities[d["facility"]],
        account_name=by_id[d["account_id"]].name, tag=Tag(d["tag"]),
        fingerprint=account_fingerprint(by_id[d["account_id"]]), reason=d.get("reason", ""),
    ) for d in decisions])


@cache
def _run(overrides_json: str, decisions_json: str = "[]") -> DryRun:
    accounts = _accounts_with(json.loads(overrides_json))
    memory = _memory(json.loads(decisions_json), accounts)
    return Classifier(accounts, load_contacts(), load_facilities(), memory).run()


# ---------- 1. every case fits the contract ----------


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_case_fits_contract(case: dict[str, Any]) -> None:
    accounts, facilities = _snapshot()
    current = {a.account_id: a for a in _accounts_with(case["overrides"])}
    for acct_id, fields in case["overrides"].items():
        assert acct_id in accounts, f"override on unknown account {acct_id}"
        assert set(fields) <= ACCOUNT_FIELDS, f"override uses unknown fields {fields}"
    for acct_id in case["no_record"]:
        assert acct_id in accounts, f"no_record names unknown account {acct_id}"
    assert case["expected"] or case["no_record"], "a case must expect something"
    for d in case.get("decisions", []):
        assert d["account_id"] in accounts, f"decision on unknown account {d['account_id']}"
        assert d["facility"] in facilities, f"decision on unknown facility {d['facility']}"
        assert d["event"] in {"approved", "rejected"}, "a case decision is approved or rejected"
        Tag(d["tag"])
        if d["event"] == "rejected":
            assert d.get("reason", "").strip(), "a rejection needs a reason"

    for exp in case["expected"]:
        tag = Tag(exp["tag"])
        verdict = Verdict(exp["verdict"])
        assert VERDICT_OF[tag] is verdict, f"{tag} must have verdict {VERDICT_OF[tag]}"
        assert exp["reason"].strip() and exp["reason_must_mention"], "reason and key facts needed"
        if exp["facility"] is not None:
            assert exp["facility"] in facilities, f"unknown website facility {exp['facility']}"
        if tag is Tag.CREATE:
            assert exp["account_id"] is None and exp["facility"], "CREATE: facility, no account"
            assert exp["evidence"]["lifetime_revenue"] is None
        else:
            acct = current[exp["account_id"]]  # KeyError = not a real account
            assert exp["evidence"]["lifetime_revenue"] == acct.lifetime_revenue
            assert exp["evidence"]["outstanding_ar"] == acct.outstanding_ar
        ev = exp["evidence"]
        assert set(ev["agreed"]) <= CLUES and set(ev["differed"]) <= CLUES
        assert not set(ev["agreed"]) & set(ev["differed"]), "a clue cannot agree and differ"

        if verdict is Verdict.OK:
            assert not exp["writes"] and not exp["suggested_writes"], "OK writes nothing"
        if verdict is Verdict.FIX:
            assert exp["writes"] and not exp["suggested_writes"], "FIX has writes only"
        if verdict is Verdict.REVIEW:
            assert not exp["writes"], "REVIEW only suggests"
        for w in exp["writes"] + exp["suggested_writes"]:
            assert w["action"] in {"create", "update"}
            assert (w["action"] == "create") == (w["account_id"] is None)
            assert set(w["fields"]) <= ACCOUNT_FIELDS, f"unknown fields {set(w['fields'])}"
            if w["action"] == "update":
                assert not set(w["fields"]) & BILLING, "never overwrite billing addresses"


# ---------- 2. the current rules produce each case ----------


def _key(r: ResultRecord, slug_of: dict[str, str]) -> tuple[str | None, str | None]:
    return (r.account_id, slug_of.get(r.facility_name or "") if r.account_id is None else None)


def _labels(items: tuple[str, ...]) -> set[str]:
    return {x.split(":", 1)[0] for x in items if x.split(":", 1)[0] in CLUES}


@pytest.mark.parametrize("case", RULE_CASES)
def test_current_rules_produce_case(case: dict[str, Any]) -> None:
    result = _run(json.dumps(case["overrides"], sort_keys=True),
                  json.dumps(case.get("decisions", []), sort_keys=True))
    _, facilities = _snapshot()
    slug_of = {name: slug for slug, name in facilities.items()}
    problems: list[str] = []

    for acct_id in case["no_record"]:
        got = [r.tag.value for r in result.records if r.account_id == acct_id]
        if got:
            problems.append(f"{acct_id}: expected no record, got {got}")

    for exp in case["expected"]:
        key = (exp["account_id"], exp["facility"] if exp["account_id"] is None else None)
        label = exp["account_id"] or f"CREATE {exp['facility']}"
        matches = [r for r in result.records if _key(r, slug_of) == key]
        stuck = [u.question for u in result.unresolved
                 if any(a.account_id == exp["account_id"] for a in u.accounts)]
        if stuck:
            problems.append(f"{label}: UNRESOLVED instead of {exp['tag']}: {stuck}")
            continue
        if len(matches) != 1:
            problems.append(f"{label}: expected 1 record, got {len(matches)}")
            continue
        r = matches[0]
        if (r.tag.value, r.verdict.value) != (exp["tag"], exp["verdict"]):
            problems.append(f"{label}: expected {exp['tag']}/{exp['verdict']}, "
                            f"got {r.tag.value}/{r.verdict.value}")
            continue
        for phrase in exp["reason_must_mention"]:
            if phrase.lower() not in r.reason.lower():
                problems.append(f"{label}: reason does not mention {phrase!r}: {r.reason!r}")
        ev = exp["evidence"]
        if _labels(r.evidence.agreed) != set(ev["agreed"]):
            problems.append(f"{label}: agreed {sorted(_labels(r.evidence.agreed))}, "
                            f"expected {sorted(ev['agreed'])}")
        if _labels(r.evidence.differed) != set(ev["differed"]):
            problems.append(f"{label}: differed {sorted(_labels(r.evidence.differed))}, "
                            f"expected {sorted(ev['differed'])}")
        text = " | ".join(r.evidence.agreed + r.evidence.differed)
        for phrase in ev["must_mention"]:
            if phrase not in text:
                problems.append(f"{label}: evidence does not mention {phrase!r}")
        if (r.evidence.lifetime_revenue, r.evidence.outstanding_ar) != (
                ev["lifetime_revenue"], ev["outstanding_ar"]):
            problems.append(f"{label}: revenue/AR {r.evidence.lifetime_revenue}/"
                            f"{r.evidence.outstanding_ar}, expected "
                            f"{ev['lifetime_revenue']}/{ev['outstanding_ar']}")
        for kind in ("writes", "suggested_writes"):
            actual = list(getattr(r, kind))
            if len(actual) != len(exp[kind]):
                problems.append(f"{label}: {len(actual)} {kind}, expected {len(exp[kind])}")
                continue
            for i, (w, e) in enumerate(zip(actual, exp[kind], strict=True)):
                if (w.action, w.account_id) != (e["action"], e["account_id"]):
                    problems.append(f"{label}: {kind}[{i}] is {w.action} {w.account_id}, "
                                    f"expected {e['action']} {e['account_id']}")
                for f, v in e["fields"].items():
                    if w.fields.get(f) != v:
                        problems.append(f"{label}: {kind}[{i}].{f} = {w.fields.get(f)!r}, "
                                        f"expected {v!r}")
                for f in e["absent"]:
                    if f in w.fields:
                        problems.append(f"{label}: {kind}[{i}] must not write {f}")
                if not w.fields.get("note"):
                    problems.append(f"{label}: {kind}[{i}] has no note")

    assert not problems, "\n".join(problems)
