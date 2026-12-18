# Bellhaven CRM cleanup

**Demo video:** https://www.youtube.com/watch?v=TjcUiW7aM1s

## What this does

This pipeline reads Bellhaven Senior Living's public website (each facility's name, address, phone
and care offerings) and matches every facility to the CRM. It then proposes fixes: move an account
under the Bellhaven parent, fix an outdated name, create a missing account, mark duplicates, or
flag an account for a person to check. A person approves or rejects each proposal in a local review app. Only approved
changes are written to the CRM, each is checked again just before it is written, and a final report
proves the CRM ended in the expected state. Matching follows fixed rules written in code; no AI
makes decisions.

## Setup

```
make install                 # Python 3.12 virtual env + dependencies
cp .env.example .env         # then fill in CRM_API_TOKEN
```

## Commands, in the order they were run

| Step | Command | What it does |
|---|---|---|
| 1 | `make fetch` | Downloads the website and the CRM into `data/runs/<time>/`. Reads only. |
| 2 | `make propose` | Classifies every facility and account, and saves the proposals. Writes nothing. |
| 3 | `make review TAG=REPARENT` | Opens the review app at http://127.0.0.1:8000 with one batch. Approve or Reject; a rejection needs a reason. Saves decisions to `data/decisions.jsonl` only. Batches run easiest first: `REPARENT`, `CREATE`, `MARK_DUPLICATE`, `CHOW_SPLIT`, then `REVIEW`, and later `RENAME`. |
| 4 | `make apply` | Plan only: shows what would be written, and whether each item is ready or blocked. |
|   | `make apply CONFIRM=yes` | Writes the approved items. `LIMIT=1` writes one item; that was used for the first write so it could be checked in the CRM. |
| 5 | `make decisions` | Summary of the decision log: approved, applied, rejected (with reasons), still waiting. |
| 6 | `make report BEFORE=data/runs/<first fetch>` | Compares the first fetch with a fresh one and checks every change against the approvals. Ends in PASS or FAIL. |
| — | `make daily` | `fetch` + `propose`, for the daily schedule (below). Never writes to the CRM. |
| — | `make check` | Type check, lint and tests (179 tests, using a fake CRM; no live calls). |
| — | `make eval` | Plain-English scorecard: golden cases, the CHOW rule, idempotency, safety. |

## Daily schedule

[deploy/crontab.txt](deploy/crontab.txt) runs `make daily` once a day: a fresh fetch and propose, so
new or changed facilities show up in the review app. `make apply` is deliberately **not**
scheduled: every CRM write needs a person's approval in the review app. Decided items are never
proposed again, so each day's review shows only what is new.

## Results

From [the final report](data/close_the_loop_report.txt) (result: **PASS**):

| | Before | After |
|---|---|---|
| Accounts | 121 | 127 |
| Under Bellhaven | 29 | 39 |
| Under Bellhaven and Active | 29 | 35 |
| Inactive | 9 | 16 |
| Needs Review | 0 | 3 |
| `duplicate_of_account` set | 0 | 7 |
| `chow_current_account` set | 0 | 3 |

**28 approved changes, all applied** (29 accounts, because each CHOW split touches two):

- **4 re-parented** under Bellhaven: Lima, Findlay, Kettering and Zanesville. Kettering and
  Zanesville were also renamed to their website names.
- **4 created**: Amberly Manor, Bellhaven of Batavia, Bellhaven of Carlisle and Bellhaven at Union
  Square.
- **7 marked duplicate**: set `duplicate_of_account` and status Inactive.
- **2 CHOW splits**: Tiffin and Marietta (see below).
- **7 renamed** to the website name (RENAME): accounts already under Bellhaven with an outdated
  name, e.g. Riverbend Manor Care Center → Bellhaven of Chagrin Falls, Sunny Acres Retirement
  Home → Bellhaven Willow Creek, Chesterton Senior Commons → Bellhaven of Chesterton. Only the
  name changes, plus a note with the old name.
- **4 review decisions**: Alliance and Coldwater are under Bellhaven but not on the website, so they
  are set to Needs Review. Sandusky has two decisions (see below).

**1 rejection.** The matcher proposed that "Union Square Senior Living" (240 Market St, under
Juniper Point) might be Bellhaven at Union Square (118 Union Square Dr), because the names are
similar and the city is the same. It was rejected: "Different street, can't confirm facility." That
account was left untouched. A rule was then added (see [DECISIONS.md](DECISIONS.md) §3): once a
weak match is rejected, the website facility counts as having no CRM account. It goes through the
normal CREATE rules, and that is how **Bellhaven at Union Square** was created.

A re-run after the writes finds **0 new proposals, 0 unresolved and 0 approvals waiting**.

## Key judgment calls

- **Change-of-ownership (CHOW) rule.** An account with revenue **and** money still owed (AR) is not
  moved to the new owner. Bellhaven gets a new account, and the old one keeps its parent and history
  and points to the new one through `chow_current_account`. This applied to **Tiffin** ($84,000
  revenue, $12,400 AR) and **Marietta** ($51,250 revenue, $3,800 AR). Lima has revenue but $0 AR,
  so it was moved directly.
- **Sandusky.** It is under Bellhaven but not on the website, and a Millstone account sits at the
  same address, so it looks sold. The sale isn't confirmed, so it was linked to the Millstone
  account and set to **Needs Review**, not moved or closed.
- **Kettering.** Three CRM accounts match the facility. None is under Bellhaven and all have $0
  revenue and $0 AR. The kept account won on closest name by only 0.02, so it was flagged
  **CLOSE CALL** for the reviewer. It was approved, and with no money involved the risk is low.
- **Owosso.** Two Bellhaven accounts, both with contacts. The tie was broken by phone: the account
  whose phone matches the website was kept, and the other was marked duplicate.

## Safety

- **Nothing is written without approval.** The write path sends only what a person approved,
  exactly as shown. Without `CONFIRM=yes` it only plans.
- **Re-check before every write.** The account is read again live. If its parent, address, status
  or last-updated time changed since approval, or the CHOW rule now gives a different answer, the
  item is blocked.
- **Read-back.** After each write, the account is read back from the CRM and compared field by
  field. A mismatch stops the run.
- **Idempotent.** Every decision is kept in `data/decisions.jsonl`, and decided items are never
  proposed or written again. A lost CRM reply does not create a second account.
- **Notes are added, never replaced.** Each note is dated.
- **No deletes.** Duplicates are marked and set Inactive, never removed.

## Known limits

- **Findlay** appears only on the website's homepage, not in the community directory, so its
  details come from the homepage listing.
- **Older log lines are checked to the second.** The check that allows a second approved suggestion
  right after our own write of the first relies on a timestamp. Log lines written before that fix
  have no exact read-back time, so the check falls back to whole seconds, and an outside edit made
  in the same second as our write would not be caught. New log lines store the exact time.
- **The matching rules were tuned to this data**: name similarity, street spelling, tie-breaks. A
  different dataset may need new rules. See [RISKS.md](RISKS.md).
- **Phone numbers are not updated.** When a CRM phone differs from the website, it is shown as
  evidence in the review app, but no write changes it.

## Where to look

- [DECISIONS.md](DECISIONS.md): every rule and what each outcome means.
- [RISKS.md](RISKS.md): how the rules could go wrong, and what guards each risk.
- [golden/cases.json](golden/cases.json): 22 real cases with expected answers and evidence.
- [data/close_the_loop_report.txt](data/close_the_loop_report.txt): the final report, with every
  change in the CRM.
- `data/decisions.jsonl`: every approval, rejection and write result.
