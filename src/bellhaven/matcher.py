"""Step 2, Matcher: classify every Bellhaven-related account into one result record.

Pure logic on already-downloaded data: no network, no CRM writes.
Each account gets at most one outcome; a real conflict stops the run (MatchError).
"""

from collections import Counter
from dataclasses import dataclass, field

from bellhaven.care import care_type_for
from bellhaven.chow import ownership_action
from bellhaven.decisions import Memory
from bellhaven.models import (
    NEW_ACCOUNT_REF,
    PARENT_SUFFIX,
    VERDICT_OF,
    CrmAccount,
    CrmContact,
    Evidence,
    ResultRecord,
    ScrapedFacility,
    Tag,
    Write,
    new_account_ref,
)
from bellhaven.normalize import (
    is_po_box,
    name_closeness,
    names_similar,
    norm_city,
    norm_phone,
    norm_state,
    norm_street,
    norm_zip,
    street_known,
)

BELLHAVEN_PARENT_NAME = "Bellhaven Senior Living" + PARENT_SUFFIX


class MatchError(Exception):
    """The rules gave one account two outcomes, or the data breaks an assumption: stop."""


def is_parent_account(a: CrmAccount) -> bool:
    """A company account: named '... (Parent Account)' or has no address at all."""
    no_address = not any((a.billing_street.strip(), a.billing_city.strip(),
                          a.billing_state.strip(), a.billing_zip.strip()))
    return a.name.endswith(PARENT_SUFFIX) or no_address


@dataclass(frozen=True)
class Unresolved:
    facility_name: str | None
    accounts: tuple[CrmAccount, ...]
    question: str


@dataclass
class DryRun:
    records: list[ResultRecord] = field(default_factory=list)
    unresolved: list[Unresolved] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    history: list[str] = field(default_factory=list)  # linked accounts left out of matching
    already_decided: list[str] = field(default_factory=list)  # matched, but not proposed again


# ---------- comparing one website facility with one CRM account ----------


def _same_place(f: ScrapedFacility, a: CrmAccount) -> tuple[bool, bool, bool]:
    city = norm_city(f.city) == norm_city(a.billing_city)
    state = norm_state(f.state) == norm_state(a.billing_state)
    zip_ = norm_zip(f.zip) == norm_zip(a.billing_zip)
    return city, state, zip_


def street_match(f: ScrapedFacility, a: CrmAccount) -> bool:
    city, state, zip_ = _same_place(f, a)
    return (
        street_known(a.billing_street)
        and norm_street(f.street) == norm_street(a.billing_street)
        and state
        and (city or zip_)
    )


def strong_match(f: ScrapedFacility, a: CrmAccount) -> bool:
    if street_match(f, a):
        return True
    city, state, _ = _same_place(f, a)
    phone = bool(f.phone) and norm_phone(f.phone) == norm_phone(a.phone)
    street_ok = not street_known(a.billing_street)
    return names_similar(f.name, a.name) and city and state and phone and street_ok


def evidence(f: ScrapedFacility | None, a: CrmAccount | None, *,
             also_agreed: tuple[str, ...] = (), also_differed: tuple[str, ...] = ()
             ) -> Evidence:
    agreed: list[str] = list(also_agreed)
    differed: list[str] = list(also_differed)
    if f is not None and a is not None:
        city, state, zip_ = _same_place(f, a)
        checks = [
            ("name", names_similar(f.name, a.name), f.name, a.name),
            ("city", city, f.city, a.billing_city),
            ("state", state, f.state, a.billing_state),
            ("zip", zip_, f.zip, a.billing_zip),
            ("phone", norm_phone(f.phone) == norm_phone(a.phone), f.phone, a.phone),
        ]
        if street_known(a.billing_street):
            checks.insert(1, ("street", norm_street(f.street) == norm_street(a.billing_street),
                              f.street, a.billing_street))
        else:
            differed.append(f"street: CRM has '{a.billing_street}' (unknown street, "
                            f"not a contradiction); website '{f.street}'")
        for label, ok, web, crm in checks:
            if ok:
                agreed.append(f"{label}: '{web}' ~ '{crm}'")
            else:
                differed.append(f"{label}: website '{web}' vs CRM '{crm}'")
    if f is not None and not f.listed_in_directory:
        differed.append("website: listed only on the homepage, not in the directory")
    return Evidence(
        agreed=tuple(agreed),
        differed=tuple(differed),
        lifetime_revenue=a.lifetime_revenue if a else None,
        outstanding_ar=a.outstanding_ar if a else None,
    )


def money(a: CrmAccount) -> str:
    return f"revenue ${a.lifetime_revenue:,}, AR ${a.outstanding_ar:,}"


def _po_box_note(a: CrmAccount, f: ScrapedFacility) -> str:
    if is_po_box(a.billing_street):
        return f" Billing street is a PO Box; website lists {f.street}."
    return ""


def _needs_review(a: CrmAccount, reason: str) -> Write:
    return Write(action="update", account_id=a.account_id, fields={
        "status": "Needs Review",
        "note": f"Needs Review: {reason}",
    })


def _new_account(f: ScrapedFacility, bell_id: str, note: str) -> Write:
    care_type, care_note = care_type_for(f.care_offerings)
    return Write(action="create", account_id=None, fields={
        "name": f.name,
        "parent_id": bell_id,
        "billing_street": f.street,
        "billing_city": f.city,
        "billing_state": norm_state(f.state),
        "billing_zip": f.zip,
        "phone": f.phone,
        "care_type": care_type,
        "status": "Active",
        "note": note + care_note,
    })


CLOSE_CALL = 0.05  # closest-name scores this near each other are flagged


def _record(tag: Tag, f: ScrapedFacility | None, a: CrmAccount | None, reason: str,
            ev: Evidence, writes: tuple[Write, ...] = (),
            suggested: tuple[Write, ...] = ()) -> ResultRecord:
    return ResultRecord(
        facility_name=f.name if f else None,
        account_id=a.account_id if a else None,
        account_name=a.name if a else None,
        tag=tag,
        verdict=VERDICT_OF[tag],
        reason=reason,
        evidence=ev,
        writes=writes,
        suggested_writes=suggested,
    )


# ---------- the classifier ----------


class Classifier:
    def __init__(self, accounts: list[CrmAccount], contacts: list[CrmContact],
                 facilities: list[ScrapedFacility], memory: Memory | None = None) -> None:
        self.facilities = facilities
        self.memory = memory if memory is not None else Memory([])
        self.out = DryRun()
        self.parents = {a.account_id: a for a in accounts if is_parent_account(a)}
        # Linked accounts (CHOW or duplicate) are history: left out of matching (s.8).
        self.locations = []
        for a in accounts:
            if a.account_id in self.parents:
                continue
            if self.memory.is_history(a):
                self.out.history.append(f"{a.name} ({a.account_id})")
            else:
                self.locations.append(a)
        self._by_id = {a.account_id: a for a in self.locations}
        bell = [a for a in self.parents.values() if a.name == BELLHAVEN_PARENT_NAME]
        if len(bell) != 1:
            raise MatchError(f"expected one Bellhaven parent account, found {len(bell)}")
        self.bell_id = bell[0].account_id
        active = [c for c in contacts if c.is_active]  # people who left don't count
        self.contacts: Counter[str] = Counter(c.account_id for c in active)
        self.contact_names: dict[str, set[str]] = {}
        for c in active:
            self.contact_names.setdefault(c.account_id, set()).add(c.name.strip().lower())
        self.claimed: dict[str, str] = {}  # account_id -> facility it strongly matched
        self.outcome: dict[str, str] = {}  # account_id -> the one outcome it got
        self.lookalike_of: dict[str, str] = {}  # Bellhaven account -> website name it resembles
        self._parent_of = {a.account_id: a.parent_id for a in self.locations}

    def _is_bellhaven(self, account_id: str) -> bool:
        return self._parent_of.get(account_id) == self.bell_id

    def run(self) -> DryRun:
        strong = {f.slug: [a for a in self.locations if strong_match(f, a)]
                  for f in self.facilities}
        for f in self.facilities:
            for a in strong[f.slug]:
                if a.account_id in self.claimed:
                    raise MatchError(f"{a.name} ({a.account_id}) strongly matches two website "
                                     f"facilities: '{self.claimed[a.account_id]}' and "
                                     f"'{f.name}'")
                self.claimed[a.account_id] = f.name
        lookalikes: dict[str, ResultRecord] = {}
        for f in self.facilities:
            if strong[f.slug]:
                self._strong_group(f, strong[f.slug])
            else:
                self._no_strong(f, lookalikes)
        for rec in lookalikes.values():
            acct = rec.account_id or ""
            if self._is_bellhaven(acct):
                # A Bellhaven account that is only a lookalike still goes to review in step 4.
                self.lookalike_of[acct] = rec.facility_name or ""
                continue
            self._add(rec, first_wins=True)
        self._bellhaven_not_on_website()
        self._other_acquired_accounts()
        return self.out

    def _add(self, rec: ResultRecord, *, first_wins: bool = False) -> None:
        """Every account gets one outcome. Advisory outcomes (weak, lookalike, not on website)
        yield to an earlier outcome; anything else colliding is a conflict and stops the run."""
        if rec.account_id is not None:
            account = self._by_id[rec.account_id]
            if rec.account_id not in self.outcome and self.memory.is_decided(account):
                # Already decided by a human: keep its outcome slot, but do not propose again.
                self.outcome[rec.account_id] = "ALREADY_DECIDED"
                last = self.memory.latest(rec.account_id)
                self.out.already_decided.append(
                    f"{rec.account_name} ({rec.account_id}): {last.event if last else '?'} "
                    f"{last.tag.value if last else ''}; would now be {rec.tag.value}")
                return
            earlier = self.outcome.get(rec.account_id)
            if earlier is not None:
                if first_wins:
                    self.out.notices.append(f"{rec.account_name} ({rec.account_id}): keeps "
                                            f"{earlier}; skipped {rec.tag.value}")
                    return
                raise MatchError(f"{rec.account_name} ({rec.account_id}) would get both "
                                 f"{earlier} and {rec.tag.value}")
            self.outcome[rec.account_id] = rec.tag.value
        self.out.records.append(rec)

    def _unresolved(self, f: ScrapedFacility | None, accts: tuple[CrmAccount, ...],
                    q: str) -> None:
        for a in accts:
            if a.account_id in self.outcome:
                raise MatchError(f"{a.name} ({a.account_id}) is UNRESOLVED but already has "
                                 f"{self.outcome[a.account_id]}")
            self.outcome[a.account_id] = "UNRESOLVED"
        self.out.unresolved.append(Unresolved(f.name if f else None, accts, q))

    # Steps 2 and 3
    def _strong_group(self, f: ScrapedFacility, group: list[CrmAccount]) -> None:
        if len(group) == 1:
            self._ownership(f, group[0], "single strong match")
            return
        keeper, why, warn = self._pick_keeper(f, group)
        if keeper is None:
            self._unresolved(f, tuple(group), why)
            return
        self._ownership(f, keeper, f"kept of {len(group)} duplicates: {why}", warn)
        # If the kept account is split (CHOW), duplicates point at the new account instead.
        if ownership_action(keeper, self.bell_id) == "CHOW_SPLIT":
            target = new_account_ref(keeper.account_id)
            target_desc = f"the new Bellhaven account replacing {keeper.account_id}"
        else:
            target, target_desc = keeper.account_id, f"{keeper.account_id} ('{keeper.name}')"
        for dup in group:
            if dup is keeper:
                continue
            write = Write(action="update", account_id=dup.account_id, fields={
                "duplicate_of_account": target,
                "status": "Inactive",
                "note": f"Duplicate of {target_desc}: same facility "
                        f"as website community '{f.name}' ({f.street}, {f.city}).",
            })
            ev = evidence(f, dup, also_agreed=(f"kept account: {keeper.account_id} ({why})",),
                          also_differed=(warn,) if warn else ())
            if dup.outstanding_ar > 0:
                reason = (f"Duplicate of the kept account, but it still has AR "
                          f"${dup.outstanding_ar:,}, so retiring it needs a human.")
                self._add(_record(
                    Tag.DUPLICATE_WITH_AR, f, dup, reason, ev,
                    suggested=(write, _needs_review(dup, reason))))
            else:
                self._add(_record(
                    Tag.MARK_DUPLICATE, f, dup,
                    "Another account for the same facility; it is retired in favour "
                    "of the kept account.", ev, writes=(write,)))

    def _tie_break(self, f: ScrapedFacility, pool: list[CrmAccount]
                   ) -> tuple[CrmAccount | None, str]:
        """Prefer the website's phone, then the website's named administrator as a contact."""
        phone = [a for a in pool if norm_phone(a.phone) == norm_phone(f.phone)]
        if len(phone) == 1:
            return phone[0], f"tie-break: its phone {f.phone} matches the website"
        pool = phone or pool
        admin = f.administrator.strip().lower()
        named = [a for a in pool if admin in self.contact_names.get(a.account_id, set())]
        if len(named) == 1:
            return named[0], (f"tie-break: its contact {f.administrator} is the website's "
                              "administrator")
        return None, "tie-break (phone, then administrator) did not pick one account"

    def _pick_keeper(self, f: ScrapedFacility, group: list[CrmAccount]
                     ) -> tuple[CrmAccount | None, str, str | None]:
        bell = [a for a in group if a.parent_id == self.bell_id]
        if bell:
            with_contacts = [a for a in bell if self.contacts[a.account_id]]
            if len(with_contacts) == 1:
                return with_contacts[0], "the only Bellhaven account with contacts", None
            if not with_contacts:
                return None, ("Bellhaven accounts in the group but none has contacts: "
                              "rule only covers 'Bellhaven with contacts' or 'none under "
                              "Bellhaven'"), None
            keeper, why = self._tie_break(f, with_contacts)
            return keeper, f"{len(with_contacts)} Bellhaven accounts have contacts; {why}", None
        with_contacts = [a for a in group if self.contacts[a.account_id]]
        if len(with_contacts) == 1:
            return with_contacts[0], "no Bellhaven account; the only one with contacts", None
        pool = with_contacts or group
        scored = sorted(((name_closeness(f.name, a.name), a) for a in pool),
                        key=lambda s: -s[0])
        scores = ", ".join(f"'{a.name}' {s:.2f}" for s, a in scored)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None, f"closest-name tie ({scores})", None
        warn = None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < CLOSE_CALL:
            warn = (f"CLOSE CALL: kept account won on closest name by "
                    f"{scored[0][0] - scored[1][0]:.2f}")
        return scored[0][1], (f"no Bellhaven account, no single contact holder; "
                              f"closest name ({scores})"), warn

    def _ownership(self, f: ScrapedFacility, a: CrmAccount, how: str,
                   warn: str | None = None) -> None:
        action = ownership_action(a, self.bell_id)
        ev = evidence(f, a, also_agreed=(f"match: {how}",),
                      also_differed=(warn,) if warn else ())
        old_parent = a.parent_name or "no parent"
        owner = f"the CRM parent is {a.parent_name}" if a.parent_name else "the CRM has no parent"
        if action == "NO_CHANGE" and a.name != f.name:
            # Outdated name: already under Bellhaven, so only the name changes (DECISIONS.md s.7).
            self._add(_record(
                Tag.RENAME, f, a,
                f"Already under Bellhaven and on the website, but the CRM name '{a.name}' "
                f"differs from the website name '{f.name}', so only the name changes.",
                ev, writes=(Write(action="update", account_id=a.account_id, fields={
                    "name": f.name,
                    "note": f"Renamed to the Bellhaven website name '{f.name}' "
                            f"({f.street}, {f.city}, {f.state}). Previous name: '{a.name}'.",
                }),)))
        elif action == "NO_CHANGE":
            self._add(_record(
                Tag.NO_CHANGE, f, a,
                "Already under Bellhaven and on the website; nothing to change.", ev))
        elif action == "REPARENT":
            fields = {"parent_id": self.bell_id}
            if a.name != f.name:
                fields["name"] = f.name
            fields["note"] = (
                f"Re-parented to Bellhaven Senior Living: matches website community "
                f"'{f.name}' ({f.street}, {f.city}, {f.state}). Previous parent: {old_parent}; "
                f"previous name: '{a.name}'. CHOW check: {money(a)}, so no split."
                + _po_box_note(a, f))
            self._add(_record(
                Tag.REPARENT, f, a,
                f"Website lists it as Bellhaven but {owner}, and it "
                f"does not have both revenue and AR, so the account moves directly.",
                ev, writes=(Write(action="update", account_id=a.account_id, fields=fields),)))
        else:
            create = _new_account(
                f, self.bell_id,
                f"Created after change of ownership to Bellhaven Senior Living "
                f"(website: '{f.name}'). Prior account {a.account_id} ('{a.name}', "
                f"{old_parent}) keeps its history: {money(a)}.")
            update = Write(action="update", account_id=a.account_id, fields={
                "chow_current_account": NEW_ACCOUNT_REF,
                "note": f"Change of ownership: facility now owned by Bellhaven Senior Living "
                        f"(website: '{f.name}'). Not re-parented because it has {money(a)}; "
                        f"current account is {NEW_ACCOUNT_REF}." + _po_box_note(a, f),
            })
            self._add(_record(
                Tag.CHOW_SPLIT, f, a,
                f"Website lists it as Bellhaven but {owner} and it has "
                f"both revenue and AR, so the old account stays and a new one is created.",
                ev, writes=(create, update)))

    # Step 1 fallbacks: weak, lookalike, create
    def _no_strong(self, f: ScrapedFacility, lookalikes: dict[str, ResultRecord]) -> None:
        free = [a for a in self.locations if a.account_id not in self.claimed]
        weak: list[CrmAccount] = []
        looks: list[CrmAccount] = []
        for a in free:
            city, state, _ = _same_place(f, a)
            similar = names_similar(f.name, a.name)
            phone = norm_phone(f.phone) == norm_phone(a.phone)
            if similar and (not city or not state):
                looks.append(a)  # lookalike: similar name, different city or state
            elif similar or phone:
                weak.append(a)  # weak: some clue agrees, not strong, not a lookalike
        for a in looks:
            lookalikes.setdefault(a.account_id, _record(
                Tag.NAME_ONLY_LOOKALIKE, f, a,
                f"Name resembles website community '{f.name}' but it is in a different "
                f"city or state, so it is a different facility.", evidence(f, a)))
        for a in weak:
            reason = (f"Some clues agree with website community '{f.name}' but it is not a "
                      "strong match, so a human should check it.")
            self._add(_record(
                Tag.WEAK_MATCH, f, a, reason, evidence(f, a),
                suggested=(_needs_review(a, reason),)), first_wins=True)
        # A weak match a human rejected (still in force) is not this facility, so it does not
        # block CREATE. Every weak match must be rejected; an approved one still blocks.
        rejected = [(a, e) for a in weak if (e := self.memory.rejected_weak_match(a, f))]
        if len(rejected) < len(weak):
            return
        if self.memory.create_decided(f):
            self.out.already_decided.append(f"CREATE {f.name}: already decided")
            return
        ignored = tuple(
            f"similar name '{a.name}' ignored: already matched to website community "
            f"'{self.claimed[a.account_id]}'"
            for a in self.locations
            if a.account_id in self.claimed and names_similar(f.name, a.name)
        ) + tuple(
            f"similar name '{a.name}' ignored: a lookalike in {a.billing_city}, "
            f"{a.billing_state}" for a in looks) + tuple(
            f"similar name '{a.name}' ({a.billing_street}) ignored: a human rejected it as "
            f"this facility ({e.reason})" for a, e in rejected)
        if rejected:
            why = ("On the website but no CRM account has this street, and the only similar "
                   "name was rejected by a human as a different facility.")
            none_at = f"no CRM account at {f.street}, {f.city}, {f.state} {f.zip}"
        else:
            why = "On the website but no CRM account has this street or a similar name."
            none_at = (f"no CRM account at {f.street}, {f.city}, {f.state} {f.zip} "
                       "and no similar name")
        self._add(_record(
            Tag.CREATE, f, None, why,
            evidence(f, None, also_differed=(none_at,) + ignored),
            writes=(_new_account(
                f, self.bell_id,
                f"Created: Bellhaven website lists '{f.name}' ({f.street}, {f.city}, "
                f"{f.state}) and no CRM account existed."),)))

    # Step 4
    def _bellhaven_not_on_website(self) -> None:
        for a in self.locations:
            if (a.parent_id != self.bell_id or a.account_id in self.claimed
                    or a.account_id in self.outcome):
                continue
            same_addr = [
                o for o in self.locations
                if o.parent_id != self.bell_id and street_known(a.billing_street)
                and norm_street(o.billing_street) == norm_street(a.billing_street)
                and norm_city(o.billing_city) == norm_city(a.billing_city)
                and norm_state(o.billing_state) == norm_state(a.billing_state)
            ]
            ev = evidence(
                None, a,
                also_agreed=tuple(f"same address: '{o.name}' ({o.parent_name or 'no parent'})"
                                  for o in same_addr),
                also_differed=("not on Bellhaven's website (strong match to no facility)",)
                + ((f"name resembles website community '{self.lookalike_of[a.account_id]}' "
                    "in another city or state (a lookalike only)",)
                   if a.account_id in self.lookalike_of else ()))
            if len(same_addr) == 1:
                other = same_addr[0]
                reason = (f"Under Bellhaven but not on the website, and {other.parent_name} "
                          f"has an account at the same address.")
                self._add(_record(
                    Tag.POSSIBLY_SOLD, None, a, reason, ev,
                    suggested=(Write(action="update", account_id=a.account_id, fields={
                        "chow_current_account": other.account_id,
                        "note": f"Possibly sold: not on Bellhaven's website, and "
                                f"'{other.name}' ({other.parent_name}) is at the same "
                                f"address. {money(a)}.",
                    }), _needs_review(a, reason))))
            elif len(same_addr) > 1:
                self._unresolved(None, (a, *same_addr),
                                 "Bellhaven account not on website with several other "
                                 "companies' accounts at its address")
            else:
                reason = ("Under Bellhaven in the CRM but not on the website, and no other "
                          "company has an account at its address.")
                self._add(_record(
                    Tag.NOT_ON_WEBSITE, None, a, reason, ev,
                    suggested=(_needs_review(a, reason),)))

    # Step 5 sanity check: acquired companies' accounts we never touched
    def _other_acquired_accounts(self) -> None:
        for a in self.locations:
            parent = self.parents.get(a.parent_id)
            if parent and parent.name.split()[0] in {"Harborview", "Cedar"} \
                    and a.account_id not in self.claimed:
                self.out.notices.append(f"{a.name} ({parent.name}) matches no website "
                                        "facility; left untouched")


