# CLAUDE.md: Bellhaven CRM cleanup

Instructions for working on this repository. Start with [README.md](README.md); the rules are in
[DECISIONS.md](DECISIONS.md) and the risks in [RISKS.md](RISKS.md).

## The problem

Long-term care facilities change ownership often. Wrong parent links in the CRM break the sales
process and contract routing. This project makes the CRM match Bellhaven Senior Living's website:

1. Scrape Bellhaven's locations (name, address, city, state, zip, phone, care offerings).
2. Classify every location and related CRM account into a clear outcome (see DECISIONS.md).
3. Show proposed changes with evidence in a local review app, for a person to approve or reject.
4. Write only approved changes to the CRM.
5. Stay idempotent: already-decided items are never proposed again.
6. The deliverable is a corrected CRM, not a queue of proposals.

## Hard business rule: change of ownership (CHOW)

- If an account has `lifetime_revenue` **and** `outstanding_ar > 0`: do **not** re-parent it.
  Create a new account under the correct parent and set `chow_current_account` on the old account.
- Otherwise: re-parent the existing account directly.

This is a hard constraint, not a confidence signal or review preference. It is re-checked live
before every write.

## CRM write conventions

- `status`: Active | Inactive | Needs Review
- `note`: free-text explanation; always appended with a date, never replaced
- Duplicates: set `duplicate_of_account` on the losing record and mark it Inactive
- There is no merge or delete endpoint

## Who decides what

**Human-owned** (a person decides; Claude may propose options, not final answers):
- Schema fields and allowed values, and the meaning of each outcome
- Which real-world situations belong in the golden set (`golden/cases.json`)
- Interpretation of the change-of-ownership rule, and any new matching rule
- Approval or rejection of every CRM write

**AI-assisted** (Claude may draft freely): code structure, scraping, matching logic, the review
UI, example data for approved categories, refactoring, edge cases, idempotency, trade-off notes.

## Design principles

- Deterministic matching first. AI only for messy normalization or human-readable summaries.
- Default to Needs Review when confidence is unclear. Never auto-write borderline matches.
- Every proposal carries evidence: why this match or change is believed correct.
- Any code that can write to the CRM goes through an explicit approval step first.
- Small, testable steps; simple, inspectable code over clever code.

## Commands

```
make check      # mypy (strict), ruff, pytest — must pass before any commit
make eval       # plain-English scorecard: golden set, CHOW rule, idempotency, safety
make fetch      # download website + CRM into data/runs/<time>/ (reads only)
make propose    # classify the latest run (writes nothing)
make review     # local review app; TAG=<tag or verdict> shows one batch
make apply      # plan only; CONFIRM=yes writes approved items; LIMIT=n caps the count
make decisions  # summary of data/decisions.jsonl
make report BEFORE=data/runs/<folder>   # before -> after check against approvals
```

## Rules for changes

- Never run `make apply CONFIRM=yes` against the real CRM without the person's explicit go-ahead.
- `.env` holds `CRM_API_TOKEN`: never print or commit it.
- `data/decisions.jsonl` is append-only; never edit or remove lines.
- Do not change golden cases to make a test pass. A new rule gets a new golden case.
- Tests use the fake CRM (`tests/fake_crm.py`); no test may call the live CRM.
