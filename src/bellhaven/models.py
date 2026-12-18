"""The Contract: data shapes for CRM accounts, scraped facilities and result records.

Every rule in DECISIONS.md that can be checked on a single record is checked here,
so a record that breaks the contract cannot be built.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

AccountStatus = Literal["Active", "Inactive", "Needs Review"]


class CrmAccount(BaseModel):
    """One account exactly as the CRM API returns it. Unknown fields are an error."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: str
    name: str
    parent_id: str
    parent_name: str
    billing_street: str
    billing_city: str
    billing_state: str
    billing_zip: str
    care_type: str
    status: AccountStatus
    phone: str
    lifetime_revenue: int
    outstanding_ar: int
    chow_current_account: str
    duplicate_of_account: str
    note: str
    created_by_candidate: bool
    updated_at: str


class CrmContact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contact_id: str
    account_id: str
    name: str
    title: str
    email: str
    phone: str
    is_active: bool
    created_by_candidate: bool
    updated_at: str


class ScrapedFacility(BaseModel):
    """One community from Bellhaven's website."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: tuple[str, ...]
    administrator: str
    phone: str
    listed_in_directory: bool  # False = only linked from the homepage


class Verdict(StrEnum):
    OK = "OK"
    FIX = "FIX"
    REVIEW = "REVIEW"


class Tag(StrEnum):
    NO_CHANGE = "NO_CHANGE"
    NAME_ONLY_LOOKALIKE = "NAME_ONLY_LOOKALIKE"
    REPARENT = "REPARENT"
    RENAME = "RENAME"
    CHOW_SPLIT = "CHOW_SPLIT"
    CREATE = "CREATE"
    MARK_DUPLICATE = "MARK_DUPLICATE"
    WEAK_MATCH = "WEAK_MATCH"
    POSSIBLY_SOLD = "POSSIBLY_SOLD"
    NOT_ON_WEBSITE = "NOT_ON_WEBSITE"
    DUPLICATE_WITH_AR = "DUPLICATE_WITH_AR"


VERDICT_OF: dict[Tag, Verdict] = {
    Tag.NO_CHANGE: Verdict.OK,
    Tag.NAME_ONLY_LOOKALIKE: Verdict.OK,
    Tag.REPARENT: Verdict.FIX,
    Tag.RENAME: Verdict.FIX,
    Tag.CHOW_SPLIT: Verdict.FIX,
    Tag.CREATE: Verdict.FIX,
    Tag.MARK_DUPLICATE: Verdict.FIX,
    Tag.WEAK_MATCH: Verdict.REVIEW,
    Tag.POSSIBLY_SOLD: Verdict.REVIEW,
    Tag.NOT_ON_WEBSITE: Verdict.REVIEW,
    Tag.DUPLICATE_WITH_AR: Verdict.REVIEW,
}

# Stands in for the id of an account a CHOW_SPLIT creates; known only after the create call.
NEW_ACCOUNT_REF = "{new_account_id}"

PARENT_SUFFIX = " (Parent Account)"


def new_account_ref(account_id: str) -> str:
    """Placeholder, used in ANOTHER proposal, for the new account that account_id's CHOW_SPLIT
    creates. The write path fills it in once that split has been applied."""
    return f"{{new_account_for:{account_id}}}"


class Write(BaseModel):
    """One API call: create an account, or update fields on an existing one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["create", "update"]
    account_id: str | None  # None for create
    fields: dict[str, str]

    @model_validator(mode="after")
    def _check(self) -> "Write":
        if (self.action == "create") != (self.account_id is None):
            raise ValueError("create has no account_id; update needs one")
        if not self.fields.get("note", "").strip():
            raise ValueError("every write must include a note explaining why")
        for forbidden in ("billing_street", "billing_city", "billing_state", "billing_zip"):
            if self.action == "update" and forbidden in self.fields:
                raise ValueError(f"never overwrite billing addresses ({forbidden})")
        return self


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agreed: tuple[str, ...]
    differed: tuple[str, ...]
    lifetime_revenue: int | None  # None when there is no CRM account (CREATE)
    outstanding_ar: int | None


class ResultRecord(BaseModel):
    """The decision for one account (or one website facility with no account)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facility_name: str | None  # website name; None for CRM accounts not on the website
    account_id: str | None  # None for CREATE
    account_name: str | None
    tag: Tag
    verdict: Verdict
    reason: str
    evidence: Evidence
    writes: tuple[Write, ...] = ()
    suggested_writes: tuple[Write, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> "ResultRecord":
        if VERDICT_OF[self.tag] is not self.verdict:
            raise ValueError(f"{self.tag} must have verdict {VERDICT_OF[self.tag]}")
        if not self.reason.strip():
            raise ValueError("reason is required")
        if self.verdict is Verdict.OK and (self.writes or self.suggested_writes):
            raise ValueError("OK writes nothing")
        if self.verdict is Verdict.FIX and (not self.writes or self.suggested_writes):
            raise ValueError("FIX has writes and no suggestions")
        if self.verdict is Verdict.REVIEW and self.writes:
            raise ValueError("REVIEW only has suggested writes")
        if (self.tag is Tag.CREATE) != (self.account_id is None):
            raise ValueError("only CREATE has no account")
        return self


class Proposal(BaseModel):
    """One result record with a fixed id. Approval is tied to this id.

    The id is a fingerprint of the account, the tag and the exact writes, so changed writes mean
    a new id and a new approval.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: str
    record: ResultRecord
