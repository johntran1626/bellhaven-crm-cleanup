"""An in-memory CRM for testing the write path. Never touches the network."""

from typing import Any

from bellhaven.apply import CrmError
from bellhaven.models import CrmAccount
from bellhaven.normalize import norm_zip

BLANK: dict[str, Any] = {
    "name": "", "parent_id": "", "parent_name": "", "billing_street": "", "billing_city": "",
    "billing_state": "", "billing_zip": "", "care_type": "", "status": "Active", "phone": "",
    "lifetime_revenue": 0, "outstanding_ar": 0, "chow_current_account": "",
    "duplicate_of_account": "", "note": "",
}


class FakeCrm:
    def __init__(self, accounts: list[CrmAccount]) -> None:
        self.accounts = {a.account_id: a for a in accounts}
        self.calls: list[tuple[str, str]] = []  # (method, account_id or "")
        self.fail: set[str] = set()  # "create" / "update": the next such call fails
        self.lose_reply: set[str] = set()  # the next such call succeeds, then the reply is lost
        self.ignore_field: str | None = None  # an update silently drops this field
        self._ids = 0
        self._clock = 0

    def _stamp(self) -> str:
        self._clock += 1
        return f"2026-12-20 00:00:{self._clock:02d}Z"

    def _parent_name(self, parent_id: str) -> str:
        return self.accounts[parent_id].name if parent_id in self.accounts else ""

    def writes(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] in ("create", "update")]

    def get(self, account_id: str) -> CrmAccount:
        self.calls.append(("get", account_id))
        if account_id not in self.accounts:
            raise CrmError(f"GET /accounts/{account_id}: HTTP 404")
        return self.accounts[account_id]

    def in_zip(self, zip_code: str) -> list[CrmAccount]:
        self.calls.append(("in_zip", zip_code))
        return [a for a in self.accounts.values() if norm_zip(a.billing_zip) == zip_code]

    def create(self, fields: dict[str, str]) -> str:
        self.calls.append(("create", ""))
        if "create" in self.fail:
            self.fail.discard("create")
            raise CrmError("POST /accounts: HTTP 500")
        self._ids += 1
        new_id = f"001FAKE{self._ids:011d}"
        row = {**BLANK, **fields, "account_id": new_id, "created_by_candidate": True,
               "updated_at": self._stamp()}
        row["parent_name"] = self._parent_name(row["parent_id"])
        self.accounts[new_id] = CrmAccount(**row)
        if "create" in self.lose_reply:
            self.lose_reply.discard("create")
            raise CrmError("POST /accounts: timed out")
        return new_id

    def update(self, account_id: str, fields: dict[str, str]) -> None:
        self.calls.append(("update", account_id))
        if "update" in self.fail:
            self.fail.discard("update")
            raise CrmError(f"PATCH /accounts/{account_id}: HTTP 500")
        changes: dict[str, Any] = {k: v for k, v in fields.items() if k != self.ignore_field}
        if "parent_id" in changes:
            changes["parent_name"] = self._parent_name(changes["parent_id"])
        changes["updated_at"] = self._stamp()
        self.accounts[account_id] = self.accounts[account_id].model_copy(update=changes)
        if "update" in self.lose_reply:
            self.lose_reply.discard("update")
            raise CrmError(f"PATCH /accounts/{account_id}: timed out")
