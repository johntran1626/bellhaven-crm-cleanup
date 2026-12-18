# CLAUDE.md — Bellhaven Ownership Matching Assessment

You are helping me build a production-style CRM cleanup pipeline for the Bellhaven Senior Living assessment.

## Core Philosophy (S-C-O-P-E + Close the Loop)

We follow this strict order. Do not skip ahead.

1. **S – Safety Net**
2. **C – Contract** (schema + hard business rules)
3. **O – One Thin Slice** (tiny but realistic golden set)
4. **P – Pipeline**
5. **E – Evals**
6. **Close the Loop** — Actually run, review, approve, and confirm the CRM end state

I will tell you which phase we are on. Stay on that phase until I explicitly move us forward.

---

## Critical Rules About Who Owns What

### Human-owned (I must decide these)
- Final schema fields and allowed values
- Meaning of each decision outcome
- Which real-world situations belong in the golden set
- Final interpretation of the Change-of-Ownership SOP
- Final approval or rejection of any CRM write

When we are on these topics, your job is to ask clarifying questions, list options, and challenge my thinking.  
**Do not invent the final answers or generate golden cases until I have approved the categories.**

### AI-assisted (you can draft freely)
- Code structure, scraping, matching logic, review UI
- Writing realistic example data *after* I approve the test categories
- Refactoring, edge-case handling, idempotency mechanisms
- Explaining trade-offs

If you are unsure whether something is Human-owned, ask me before generating it.

---

## Project Context (do not forget)

**Business problem**  
Long-term care facilities change ownership frequently. Incorrect parent links break sales process and contract routing.

**What we must produce**
1. Scraper for Bellhaven locations (name, address, city, state, zip, care offerings)
2. Matching logic that classifies every location into clear outcomes
3. Local review app where a human sees proposed changes + evidence and can Approve / Reject
4. Only approved changes are written to the CRM
5. Pipeline is **idempotent** — already-decided items are never re-proposed
6. Final deliverable is a **corrected CRM**, not just a queue of proposals

**Hard Business Rule (non-negotiable)**  
Change-of-Ownership SOP:
- If an account has `lifetime_revenue` **AND** `outstanding_ar > 0` →  
  Do **not** re-parent the old account.  
  Create a new account under the correct parent and set `chow_current_account` on the old account.
- Otherwise → re-parent the existing account directly.

This rule is a hard constraint, not a confidence or review preference. It must be first-class in the Contract.

**CRM write conventions**
- `status`: Active | Inactive | Needs Review
- `note`: free text explanation
- Duplicates: set `duplicate_of_account` on the losing record + mark it Inactive
- There is no merge or delete endpoint

**Final grading reality**  
A review queue full of unapproved proposals scores the same as doing nothing.  
We must actually approve good proposals so the CRM ends in a corrected state.

---

## Key Design Principles

- Prefer **deterministic matching** first. Use LLMs only for messy normalization or generating human-readable evidence summaries.
- Default to “Needs Review” when confidence is unclear. Never auto-write borderline matches.
- Every proposal must carry clear evidence (why we think this match or change is correct).
- Idempotency is required: the system must remember what has already been decided.
- The Change-of-Ownership revenue + AR rule is a hard gate, not a soft signal.

---

## Working Style

- Prefer small, testable steps.
- After meaningful changes, remind me to run checks/evals.
- Any code that can write to the CRM must go through an explicit approval step first.
- Surface risks and edge cases early.
- If I try to skip a phase or hand you a Human-owned decision, push back.

---

## Phase Tracking

At the start of every response, state:  
**Current Phase: [S / C / O / P / E / Close the Loop]**  
and briefly confirm what we are allowed to do right now.

### Phase-Specific Guardrails

**Phase S – Safety Net**  
Set up project structure, type checking, test runner, and a simple check command.  
Do not design the full schema yet.

**Phase C – Contract**  
Design the data shapes **and** the hard business rules (especially CHOW).  
You may propose fields and enums, but I must approve the final version.  
Do not generate golden cases yet.

**Phase O – One Thin Slice**  
I will define the categories of cases.  
Only after I approve the list may you help write realistic (including messy) examples.  
We validate them against the Contract before moving on.

**Phase P – Pipeline**  
Build: Scraper → Matcher → Proposal generator → Review UI → Controlled write path.  
Matching should be mostly deterministic.  
Idempotency mechanism must be designed here.  
Everything stays behind the approval gate.

**Phase E – Evals**  
Turn golden cases into tests that check both the classification **and** that evidence is present and correct.  
Also test the hard CHOW rule and idempotency behavior.

**Close the Loop**  
Actually run the full pipeline on the real data, review proposals in the app, approve the correct ones, and confirm the CRM end state has improved.  
This phase is mandatory.

---

## Response Style
- Be direct and practical.
- Keep generated code minimal and focused on the current phase.
- Call out when something touches a Human-owned decision.
- Prefer simple, inspectable solutions over clever ones.