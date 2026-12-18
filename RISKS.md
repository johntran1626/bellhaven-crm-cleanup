# Risks: ways the rules could make a wrong write or let a case slip through

This list comes from a skeptical review of [DECISIONS.md](DECISIONS.md), taken after the first
dry run. **None of these is fixed yet.** Each risk is listed under the phase that will deal with
it.

Every entry gives:
- **Problem:** what goes wrong
- **Example:** marked *real* (in today's data) or *plausible*
- **Rule:** a one-sentence prevention rule

The IDs (A1, B3, …) match the original review.

---

## Phase O: golden cases

Each of these becomes a golden case, so the matcher's behaviour on it is pinned down.

**B1. Street-only matching can link a different facility.**
- **Problem:** a strong match on the street alone ignores the name. A different facility at the
  same address would be reparented to Bellhaven.
- **Example:** *plausible.* Bellhaven of Batavia is at "2000 Hospital Dr", a medical campus. A
  Juniper Point facility at the same street with an unrelated name would be reparented.
- **Rule:** a street match whose name isn't similar, and whose owner isn't Harborview or Cedar
  Trail (the companies Bellhaven bought), goes to REVIEW.

**B2. Duplicates may really be separate buildings.**
- **Problem:** every account at the same street is treated as one facility.
- **Example:** *real data, plausible risk.* Monroe has 3 accounts at 750 Stewart Rd. One campus
  can hold separate assisted-living and nursing licences. (Today every duplicate group has a
  single care type.)
- **Rule:** accounts at the same street with different care types are not duplicates; send them
  to REVIEW.

**B3. Retiring a duplicate can hide a CHOW.**
- **Problem:** a copy under another company that has revenue is really the old owner's account.
  It needs `chow_current_account`, not `duplicate_of_account`.
- **Example:** *plausible.* If the Harborview copy at Port Clinton had revenue but $0 AR, it would
  be set Inactive as a duplicate.
- **Rule:** a non-Bellhaven duplicate with revenue > 0 goes to REVIEW, not MARK_DUPLICATE.

**B4. A retired duplicate can strand its contacts.**
- **Problem:** contacts stay on the Inactive account and disappear from sales' view.
- **Example:** *plausible.* A Monroe copy holding the only administrator contact is retired. (Today
  no retired copy has contacts.)
- **Rule:** a duplicate to be retired that has active contacts goes to REVIEW.

**B5. The keeper is chosen by spelling, not history.**
- **Problem:** the closest-name tie-break can keep the account with no history.
- **Example:** *real.* At Kettering, 0.42 vs 0.40 decided it, and another copy could hold the
  billing history.
- **Rule:** break ties by revenue first, then contacts, then name; send a near-tie on name (within
  0.05) to REVIEW.

**B7. NO_CHANGE is given to accounts that aren't fine.**
- **Problem:** "already under Bellhaven" doesn't check status or existing links.
- **Example:** *plausible.* An Inactive Bellhaven account, or one already marked as a duplicate,
  matches a website community and is labelled OK.
- **Rule:** NO_CHANGE requires status Active and no duplicate or CHOW link; anything else goes to
  REVIEW.

**C1. A small address difference creates a duplicate account.**
- **Problem:** if the street doesn't match exactly and the CRM name isn't similar, the result is
  CREATE, so a second account is made for a facility that already exists.
- **Example:** *real near-miss.* Chagrin Falls (CRM name "Riverbend Manor Care Center") matches
  only because the street is spelled exactly the same. A typo ("150 Rivr St") or a different word
  order ("Barks Rd W" vs "W Barks Rd") would turn it into CREATE.
- **Rule:** before any CREATE, check for an account with the same house number and zip, or the
  same phone. If one exists, send it to REVIEW / WEAK_MATCH.

**C6. "Similar name" is loose for one-word names.**
- **Problem:** after the filler words are removed, many names are just a city, so the "one name
  inside the other" test matches too much.
- **Example:** *real-ish.* "Bellhaven of Carlisle" is inside "Bellhaven of New Carlisle".
  "Bellhaven of Marion" reduces to the single word "marion", so a "Marion Gardens" in Indiana
  would count as a lookalike, and Marion's website facility would be stuck as UNRESOLVED.
- **Rule:** when only one meaningful word is left, it must match a whole name; a city word alone
  isn't enough.

**C7. Phone as a strong clue.**
- **Problem:** "name + city + phone" counts as a strong match, but phone numbers can be shared.
- **Example:** *plausible.* A corporate or call-centre number links two different facilities.
- **Rule:** a phone number only counts as evidence if no other account in the CRM has it.

**O-1. Keeper tie-break.**
- **Problem:** the phone-then-administrator tie-break (section 6) has no tests yet.
- **Example:** *real (Owosso).* Two Bellhaven accounts both have contacts, and the phone picks
  `001EGU7BMJ942ZTRE6`.
- **Golden cases:**
  - phone decides
  - phone ties and the administrator decides
  - neither decides, so the case is UNRESOLVED

**O-2. Weak-match logic.**
- **Problem:** "weak = not strong and not a lookalike" (section 3) has no tests yet.
- **Example:** *real.* Union Square is a similar name in the same city on a different street, so
  it is WEAK_MATCH. Amberly Manor has only a lookalike, so it is CREATE.
- **Golden cases:**
  - similar name in the same city on a different street → WEAK_MATCH
  - same phone with a different name → WEAK_MATCH
  - only a lookalike exists → CREATE
  - nothing similar → CREATE

---

## Phase P: pipeline

These shape how the pipeline fetches, proposes and writes.

**A4. The dry run reads the saved snapshot, not the live CRM.**
- **Problem:** a second run would not see the first run's writes.
- **Example:** *real, in the current code.* [dryrun.py](src/bellhaven/dryrun.py) reads only
  `data/raw/`. Run 2 would re-propose everything, including both CREATEs (Batavia, Carlisle),
  which would make duplicate accounts.
- **Rule:** proposals are always built from a fresh pull of the CRM; the snapshot is only the
  "before" picture for comparison.

**A6. A create is retried after a lost response.**
- **Problem:** the create succeeds but we never hear back, so it is tried again.
- **Example:** *plausible.* The create for Batavia times out after succeeding, and the retry
  creates a second Batavia.
- **Rule:** just before any create, search the live CRM by street and zip, and skip the create
  if an account is already there.

**A7. A CHOW_SPLIT is only half applied.**
- **Problem:** the new account is created, but setting `chow_current_account` on the old one fails
  or is rejected.
- **Example:** *plausible.* Tiffin ends up with two Active accounts and no link between them.
- **Rule:** the two writes are approved together as one unit, and the run finishes or repairs any
  half-done split before doing anything else.

**A8. The CRM changes between proposal and write.**
- **Problem:** the CHOW check ran on old numbers.
- **Example:** *plausible.* Bellhaven Crossings of Lima ($47,000 revenue, $0 AR) is approved as
  REPARENT. New money owed arrives before the write, so moving it directly breaks the hard CHOW
  gate.
- **Rule:** right before each write, re-read the account and re-run the CHOW check; abort if the
  result or `updated_at` has changed.

**A9. An existing note gets overwritten.**
- **Problem:** every write sets `note`, which replaces whatever was there.
- **Example:** *plausible.* A second write, or a note a sales rep added, is lost.
- **Rule:** add to the existing note with a dated line; never replace it.

**B6. A duplicate may point at an account that is itself being split.**
- **Problem:** duplicates point at the kept account, even when that account gets a CHOW_SPLIT.
- **Example:** *plausible.* The keeper is a Cedar Trail account with revenue and AR, so its
  duplicates point at the old account instead of the current one.
- **Rule:** if the keeper splits, the duplicates point at the new account.

**B8. Contacts are counted even when inactive.**
- **Problem:** the keeper choice counts every contact, including people who have left.
- **Example:** *plausible.* The keeper is chosen because it holds a contact who left the company.
- **Rule:** only active contacts count.

**C2. Gaps in address cleaning.**
- **Problem:** some spelling differences aren't cleaned up, so real matches are missed.
- **Example:** *plausible.* "Suite 200", "Saint" vs "St", and zip+4 codes aren't handled.
- **Rule:** strip unit numbers and expand "Saint", and use the house number + zip check (C1) as a
  backstop.

**C3. A partial scrape makes real facilities disappear.**
- **Problem:** a missing website page makes a real facility look NOT_ON_WEBSITE, or a CREATE is
  skipped.
- **Example:** *real.* Bellhaven Meadows of Findlay appears only on the homepage. If that "new this
  year" mention is removed, Findlay disappears from the scrape.
- **Rule:**
  - Scrape the directory and the homepage links together.
  - Stop the run if any page fails, or if the count doesn't match the site's own total.
  - Never act on a smaller website list than the previous run without review.

**C4. Partial CRM paging.**
- **Problem:** a page of CRM accounts fails to load.
- **Example:** *plausible.* The missing accounts lead to wrong CREATEs.
- **Rule:** stop unless the number of accounts fetched equals the `total` the API reports.

**C5. One account can get two outcomes.**
- **Problem:** later steps don't skip accounts that earlier steps already gave an outcome.
- **Example:** *real code gap, no case today.*
  - A Bellhaven account that is a weak match or a lookalike isn't "claimed", so step 4 also tags
    it NOT_ON_WEBSITE.
  - An account strongly matched to two facilities is flagged UNRESOLVED but is still processed.
- **Rule:** an account keeps the first outcome it gets; later steps skip it, and a conflict stops
  the run instead of just printing a warning.

**C8. Parents are detected by having children.**
- **Problem:** a parent account with no child accounts is treated as a facility.
- **Example:** *plausible after writes.* A company that loses all its child accounts is matched as
  if it were a facility.
- **Rule:** an account is a parent if its name ends in "(Parent Account)" or it has no address;
  never match parents.

**C10. Two runs at once.**
- **Problem:** two write sessions run at the same time.
- **Example:** *plausible.* The same account is created twice.
- **Rule:** only one write session at a time.

---

## Phase E: idempotency tests (all of A)

Each of these becomes a test that runs the pipeline, applies the approved writes to a fake CRM,
runs it again, and checks the second run proposes nothing new and undoes nothing.

A1, A2, A3 and A5 have no Phase P entry. The "Already decided" rule (DECISIONS.md section 8)
handles them, and these tests check that rule.

**A1. A CHOW pair looks like a duplicate.**
- **Problem:** after a CHOW_SPLIT, the old account and the new one share the website street, so
  run 2 sees two strong matches.
- **Example:** *real (Tiffin, Marietta).* The new account has no contacts, so the group goes
  UNRESOLVED. If the old account's AR is later paid down to $0, it becomes MARK_DUPLICATE and is
  set Inactive, which breaks "old account stays Active".
- **Test:** after a CHOW_SPLIT, run 2 leaves the old account Active and untouched and proposes
  nothing for the facility.

**A2. Retired duplicates come back.**
- **Problem:** Inactive duplicates still sit at the same street, so run 2 rebuilds the duplicate
  groups.
- **Example:** *real (Monroe, Kettering, Port Clinton, Erie).* The same retirements are proposed
  again.
- **Test:** after MARK_DUPLICATE, run 2 does not propose the retired accounts.

**A3. Kettering becomes unresolved on run 2.**
- **Problem:** after REPARENT, the kept account is a Bellhaven account with no contacts. If the
  retired copies still count, the keeper rule ("Bellhaven account with contacts") finds none and
  fails.
- **Example:** *real.* Kettering Care Centre.
- **Test:** after run 1, Kettering is NO_CHANGE on run 2.

**A4. Run 2 reads live data.**
- **Test:** run 2 sees run 1's writes and re-proposes neither CREATE.

**A5. REVIEW decisions aren't remembered.**
- **Problem:** a rejected or approved REVIEW item comes back every run.
- **Example:** *real.* A rejected NOT_ON_WEBSITE (Alliance, Coldwater) returns. So does an approved
  Sandusky, because it stays under Bellhaven and still isn't on the website.
- **Test:** a recorded decision isn't re-proposed, and it is re-proposed when the account's data
  changes.

**A6. Retrying a create.**
- **Test:** re-running a create that already succeeded doesn't create a second account.

**A7. A half-done CHOW_SPLIT.**
- **Test:** if the create succeeds and the update fails, the next run finishes the link instead of
  creating again.

**A8. Live CHOW re-check.**
- **Test:** an account approved as REPARENT that now has AR > 0 is not written.

**A9. Notes are added, not replaced.**
- **Test:** a second write keeps the earlier note.

---

## Close the Loop

**C9. Unresolved and REVIEW items are left sitting.**
- **Problem:** items are listed but never decided. Per the grading note, an unapproved queue
  scores the same as doing nothing.
- **Example:** *real.* Today there are 3 UNRESOLVED items (Owosso, Union Square, Amberly Manor)
  and 3 REVIEW items (Sandusky, Alliance, Coldwater).
- **Rule:** the run isn't "closed" until every UNRESOLVED and REVIEW item has a recorded human
  decision.
