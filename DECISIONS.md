# Decisions: Bellhaven CRM cleanup

**Goal:** make the CRM match Bellhaven's website. Every facility Bellhaven owns sits under
the Bellhaven parent account, duplicates are marked, and the Change-of-Ownership (CHOW) rule is
followed.

The code that enforces these decisions:
- `src/bellhaven/models.py` (the contract)
- `src/bellhaven/chow.py` (the CHOW rule)
- `src/bellhaven/dryrun.py` (matching and classification)

## 1. Tags and verdicts

Every account we look at gets exactly **one tag**, and each tag has exactly **one verdict**.

| Verdict | Tags | What happens |
|---|---|---|
| **OK** | NO_CHANGE, NAME_ONLY_LOOKALIKE | Nothing is written. |
| **FIX** | REPARENT, RENAME, CHOW_SPLIT, CREATE, MARK_DUPLICATE | The writes happen **only after a human approves them**. |
| **REVIEW** | WEAK_MATCH, POSSIBLY_SOLD, NOT_ON_WEBSITE, DUPLICATE_WITH_AR | Nothing is written unless a human approves a suggested write. A REVIEW item may have no suggestion. |

If a case fits no verdict, the code doesn't invent one. It lists the case as **UNRESOLVED** for
a human to decide.

## 2. What every result record contains

- **Tag** and **verdict**.
- **Reason:** one plain-English sentence.
- **Evidence:** which clues agreed and which differed (name, street, city, state, zip, phone),
  plus lifetime revenue and outstanding AR.
- **Writes** (for FIX) or **suggested writes** (for REVIEW). OK has neither.

## 3. Matching (deterministic code; no AI makes decisions)

- **Addresses are cleaned before comparing.** Examples: Road → rd, Boulevard → blvd,
  Northwest → nw, West → w, Pike/Pk → pike, state names → two-letter codes. Text is lowercased,
  and punctuation and extra spaces are removed.
- **PO Box.** A PO Box in `billing_street` counts as an *unknown* street. It is not a
  contradiction.
- **Strong match:** either
  - the street matches after cleaning, or
  - the name, city and phone match, and the street doesn't contradict.

  Example: Bellhaven of Ashtabula has a PO Box in the CRM, but its name, city and phone match,
  so it is a strong match.
- **Lookalike:** the name is similar, but the city or state is different.
- **Weak match:** some clue agrees (a similar name or the same phone), but it isn't strong and
  isn't a lookalike. Result: REVIEW / WEAK_MATCH. Example: Bellhaven at Union Square vs "Union
  Square Senior Living" (same city, different street).
- **No match:** no street match and no similar name. Result: CREATE. A name already classified as a
  lookalike doesn't count as a similar name here. Example: Amberly Manor (Hudson, OH) is CREATE,
  even though there's an "Amberly Manor" in Colorado Springs, CO.
- **Rejected weak match** (added in Close the Loop, 2026-12-18): when a human rejects a WEAK_MATCH,
  the website facility is treated as having no matching account and goes through the normal CREATE
  rules. The rejected account no longer counts as a similar name, and it stays untouched. The create
  guard still applies: block if any account is at the facility's street and zip.
  - Every weak match for the facility must be rejected; one approved or undecided still blocks CREATE.
  - The rejection counts only while it is in force: if the rejected account's parent, address or
    status changes, the decision reopens and it is a WEAK_MATCH again (no CREATE).
  - The rejection belongs to one website facility (by name); it does not count for another.
  - Example: Bellhaven at Union Square (118 Union Square Dr) is CREATE after "Union Square Senior
    Living" (240 Market St, under Juniper Point) was rejected as a different facility.

## 4. Order of checks

1. Match each website facility to CRM accounts: strong, weak, lookalike or none.
2. **Two or more strong matches = duplicates.** Keep one. Each of the others is MARK_DUPLICATE,
   except a retired copy with AR > 0, which is REVIEW / DUPLICATE_WITH_AR.
3. **The single or kept account:**
   - owner is Bellhaven → NO_CHANGE, or RENAME if the CRM name differs from the website name
     (section 7; the CHOW rule doesn't apply)
   - owner is someone else or empty → CHOW check (below)
4. **Bellhaven accounts in the CRM that aren't on the website:**
   - another company has an account at the same address → REVIEW / POSSIBLY_SOLD
   - otherwise → REVIEW / NOT_ON_WEBSITE
   - This includes a Bellhaven account that is **only a lookalike** (a similar name to a website
     community in another city or state, and no strong match). It goes to REVIEW like any other
     Bellhaven account not on the website, and its evidence names the community it resembles.
     Only non-Bellhaven lookalikes are NAME_ONLY_LOOKALIKE (OK).
5. Accounts unrelated to Bellhaven are never touched.

## 5. The CHOW rule

- `lifetime_revenue > 0` **and** `outstanding_ar > 0` → **CHOW_SPLIT**
- Otherwise → **REPARENT**

**CHOW_SPLIT** works like this:
- Create a new account under Bellhaven, using the website's name and street (and city, state
  and zip).
- The old account keeps its parent, revenue and AR, and stays Active.
- The old account gets `chow_current_account` set to the new account, plus a note.

## 6. Duplicates

- **Which account to keep:** the Bellhaven account that has contacts.
  - If **several** Bellhaven accounts have contacts, prefer the one whose phone matches the
    website, then the one whose contact is the administrator the website names. Example: Owosso
    keeps `001EGU7BMJ942ZTRE6` because its phone matches.
  - If no account in the group is under Bellhaven, keep the one with contacts; if that doesn't
    settle it, keep the one with the closest name. When the top two names score within 0.05,
    the evidence shows **CLOSE CALL**. Kettering (0.42 vs 0.40) is a close call, and it is
    accepted.
  - Then run the CHOW check on the kept account.
- **The others:** set `duplicate_of_account` to the kept account, set status to Inactive, and
  add a note.

## 7. Other write rules

- REPARENT also changes the account's name to the website's name.
- **RENAME** (FIX; added in Close the Loop, 2026-12-18): a strong match that is already under
  Bellhaven, but whose CRM name differs from the website name, gets its name changed to the website
  name, plus a dated note with the old name. Nothing else changes. Example: "Riverbend Manor Care
  Center" becomes "Bellhaven of Chagrin Falls". An account whose name already matches stays
  NO_CHANGE. The names are compared exactly, so spelling variants ("Rehab and" vs
  "Rehabilitation &") are renamed too.
- **New accounts** (CHOW_SPLIT and CREATE) use the website's name, street, city, state, zip,
  **phone** and **care type** (mapped as in section 10), status Active, and a note.
- **Every REVIEW item gets a suggested write:** status → Needs Review, plus a note. It is applied
  only if a human approves it.
- **REVIEW items with two suggestions.** Suggestions that fit together can be approved together
  (Sandusky: `chow_current_account` and Needs Review). Suggestions that conflict are **pick-one**
  in the review app (a DUPLICATE_WITH_AR: Inactive *or* Needs Review).
- **Union Square.** The suggested Needs Review write lands on a Juniper Point account
  (`001GNU41AVXZRLLJ9P`). That is allowed, but only with approval, like every suggestion.
- Every write includes a note explaining why. The contract rejects a write with no note.
- **Never overwrite billing addresses.** The contract rejects it. If an account we write to has
  a PO Box, the note says: "Billing street is a PO Box; website lists [street]."
- **Sandusky:** REVIEW / POSSIBLY_SOLD. The suggested write sets `chow_current_account` to
  Millstone Care of Sandusky and adds a note. It also gets the Needs Review suggestion. Neither is
  applied automatically.

## 8. "Already decided"

An account is **already decided** if any of these is true:
- it has `chow_current_account` set
- it has `duplicate_of_account` set
- it has a recorded human decision (approve or reject)

An already-decided account is **left out of matching** and is **never proposed again**, unless its
data has changed since that decision.

**What counts as "changed":** only its **parent**, **address** (street, city, state, zip) or
**status**. Changes in revenue or AR never reopen an account, so a finished CHOW split stays
finished (for example, when the old Tiffin account's AR is paid down).

**How it is built (Phase P, step 3; please confirm).** "Left out of matching" applies to the two
kinds of decided account differently:
- **Linked accounts** (`chow_current_account` or `duplicate_of_account` set) are history. They are
  removed before matching, so they can never be proposed, kept or retired again.
- **Accounts with a recorded human decision** still take part in matching, so they keep their
  website community claimed, but they get **no new proposal**. If they were removed instead, a
  website community whose account was approved or rejected would look unmatched and be proposed
  as a CREATE. Example: the re-parented Kettering account after run 1.
- A **CREATE** that was approved or rejected is not proposed again unless the website address
  changes.
- The memory is the append-only file `data/decisions.jsonl` (approved, rejected, applied, failed).
  After a write, the "applied" line records the account as it is *after* the write, so our own
  write (e.g. status → Inactive) does not count as a change.

This is what keeps a second run from undoing or repeating the first. For example, the old Tiffin
account (after a CHOW_SPLIT) and the retired Monroe copies (after MARK_DUPLICATE) stay out of
later runs. Not yet built: it is designed in Phase P and tested in Phase E (see RISKS.md).

## 9. How the code reads these rules

These are details the rules above didn't spell out. **All 11 are approved.**

1. A street match also needs the same state, and either the same city or the same zip.
2. "Similar name": ignore *Bellhaven, the, of, at, and*; similar if one name's remaining words are all inside the other's, or the spelling is at least 85% the same.
3. An account already strongly matched to one facility doesn't count as a similar name for another (Carlisle).
4. A weak match is a similar name or the same phone that is neither strong nor a lookalike.
5. "Closest name" is a letter-by-letter similarity score of the full names.
6. "> 0" is strict: a negative AR (a credit) counts as no AR.
7. New accounts get the website's name, street, city, state, zip, phone and mapped care type, status Active, and a note.
8. A CHOW_SPLIT creates the new account first, then sets `chow_current_account` on the old one.
9. Every REVIEW item suggests status → Needs Review plus a note.
10. Sandusky's suggestion pattern (point `chow_current_account` at the other company's account) is used for any future POSSIBLY_SOLD case.
11. The six parent (company) accounts get no record.

## 10. Care-type mapping (approved)

The website and the CRM name care types differently. Approved mapping, coded in
`src/bellhaven/care.py`:

| Website care offering | CRM `care_type` | Website communities | What the CRM already says for matched accounts |
|---|---|---|---|
| Short-Term Rehabilitation & Nursing | Skilled Nursing | 19 | Skilled Nursing (all of them) |
| Assisted Living | Assisted Living | 11 | Assisted Living (all of them) |
| Memory Support | Memory Care | 3 | Memory Care (all of them) |
| Assisted Living + Memory Support | Assisted Living, and the note says "Also offers Memory Support." | 2 (Findlay, Erie) | Assisted Living (both) |

- The CRM also has "Independent Living", but no website community offers it.
- This only affects **new** accounts. Existing accounts' care types are never changed.
- The 5 new accounts today: Batavia, Carlisle, Tiffin and Marietta (all Skilled Nursing) and
  Amberly Manor (Assisted Living).
- Any other offering or combination isn't covered: the run stops instead of guessing.

## 11. Still open

Nothing. Every Phase C decision is made.

## 12. Known risks, handled later

These are listed, not solved. Details are in [RISKS.md](RISKS.md).

- **A second run after writes** (idempotency): designed in Phase P.
- **A missed address match causing a wrong CREATE** (a typo or word order hides an existing
  account).
- **Two facilities at one address** (a campus with separate licences treated as duplicates).
- **Inactive accounts at a Bellhaven address** (treated as OK or matched when they shouldn't be).
- **The scraper finding fewer than 35 facilities** (a missing page makes a real facility look
  gone).
