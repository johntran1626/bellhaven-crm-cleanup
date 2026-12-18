"""Every branch of the CHOW rule."""

import pytest

from bellhaven.chow import ownership_action
from bellhaven.models import CrmAccount

BELL = "BELL_PARENT"
OTHER = "OTHER_PARENT"


def account(parent_id: str, revenue: int, ar: int) -> CrmAccount:
    return CrmAccount(
        account_id="A1", name="Test Facility", parent_id=parent_id, parent_name="",
        billing_street="1 Main St", billing_city="Town", billing_state="OH", billing_zip="44000",
        care_type="Assisted Living", status="Active", phone="", lifetime_revenue=revenue,
        outstanding_ar=ar, chow_current_account="", duplicate_of_account="", note="",
        created_by_candidate=False, updated_at="",
    )


@pytest.mark.parametrize(
    ("parent", "revenue", "ar", "expected"),
    [
        # Already under Bellhaven: CHOW never applies, even with revenue and AR.
        (BELL, 0, 0, "NO_CHANGE"),
        (BELL, 100_000, 5_000, "NO_CHANGE"),
        # Other owner: split only when BOTH revenue > 0 and AR > 0.
        (OTHER, 84_000, 12_400, "CHOW_SPLIT"),
        (OTHER, 47_000, 0, "REPARENT"),  # revenue only (Lima-like)
        (OTHER, 0, 5_000, "REPARENT"),  # AR only
        (OTHER, 0, 0, "REPARENT"),
        (OTHER, 50_000, -200, "REPARENT"),  # a credit balance is not AR > 0
        # No owner at all is treated like another owner.
        ("", 22_000, 0, "REPARENT"),
        ("", 10_000, 1, "CHOW_SPLIT"),
    ],
)
def test_ownership_action(parent: str, revenue: int, ar: int, expected: str) -> None:
    assert ownership_action(account(parent, revenue, ar), BELL) == expected
