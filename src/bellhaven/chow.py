"""The Change-of-Ownership (CHOW) rule. A hard gate, not a confidence signal."""

from typing import Literal

from bellhaven.models import CrmAccount

OwnershipAction = Literal["NO_CHANGE", "REPARENT", "CHOW_SPLIT"]


def ownership_action(account: CrmAccount, bellhaven_id: str) -> OwnershipAction:
    """What to do with an account that the website says Bellhaven owns.

    - Already under Bellhaven: NO_CHANGE (the CHOW rule does not apply).
    - Other owner or no owner, with revenue > 0 AND AR > 0: CHOW_SPLIT
      (leave the old account alone; create a new one under Bellhaven).
    - Otherwise: REPARENT the existing account.
    """
    if account.parent_id == bellhaven_id:
        return "NO_CHANGE"
    if account.lifetime_revenue > 0 and account.outstanding_ar > 0:
        return "CHOW_SPLIT"
    return "REPARENT"
