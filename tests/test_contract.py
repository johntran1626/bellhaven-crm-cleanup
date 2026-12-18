"""The contract rules on result records and writes."""

import pytest
from pydantic import ValidationError

from bellhaven.care import care_type_for
from bellhaven.models import VERDICT_OF, Evidence, ResultRecord, Tag, Verdict, Write
from bellhaven.normalize import is_po_box, names_similar, norm_state, norm_street

EV = Evidence(agreed=(), differed=(), lifetime_revenue=0, outstanding_ar=0)
UPDATE = Write(action="update", account_id="A1", fields={"parent_id": "P", "note": "why"})


def record(tag: Tag, verdict: Verdict, **kw: object) -> ResultRecord:
    base: dict[str, object] = {
        "facility_name": "F", "account_id": "A1", "account_name": "A", "tag": tag,
        "verdict": verdict, "reason": "Because.", "evidence": EV,
    }
    base.update(kw)
    return ResultRecord.model_validate(base)


def test_every_tag_has_exactly_one_verdict() -> None:
    assert set(VERDICT_OF) == set(Tag)


def test_wrong_verdict_for_tag_is_rejected() -> None:
    with pytest.raises(ValidationError):
        record(Tag.REPARENT, Verdict.OK)


def test_ok_writes_nothing() -> None:
    with pytest.raises(ValidationError):
        record(Tag.NO_CHANGE, Verdict.OK, writes=(UPDATE,))


def test_fix_needs_writes() -> None:
    with pytest.raises(ValidationError):
        record(Tag.REPARENT, Verdict.FIX)
    assert record(Tag.REPARENT, Verdict.FIX, writes=(UPDATE,)).writes


def test_review_only_suggests() -> None:
    with pytest.raises(ValidationError):
        record(Tag.POSSIBLY_SOLD, Verdict.REVIEW, writes=(UPDATE,))
    assert record(Tag.NOT_ON_WEBSITE, Verdict.REVIEW).suggested_writes == ()


def test_only_create_has_no_account() -> None:
    with pytest.raises(ValidationError):
        record(Tag.REPARENT, Verdict.FIX, account_id=None, writes=(UPDATE,))


def test_every_write_needs_a_note() -> None:
    with pytest.raises(ValidationError):
        Write(action="update", account_id="A1", fields={"parent_id": "P"})


def test_billing_address_is_never_overwritten() -> None:
    with pytest.raises(ValidationError):
        Write(action="update", account_id="A1", fields={"billing_street": "x", "note": "n"})


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("1250 NW Franklin Street", "1250 Northwest Franklin St"),
        ("199 Barks Rd W", "199 Barks Road West"),
        ("3313 Wilmington Pike", "3313 Wilmington Pk"),
        ("1125 Logan Blvd", "1125 Logan Boulevard"),
    ],
)
def test_street_spellings_normalize_equal(a: str, b: str) -> None:
    assert norm_street(a) == norm_street(b)


def test_small_helpers() -> None:
    assert is_po_box("PO Box 517") and is_po_box("P.O. Box 9")
    assert not is_po_box("45 St Lawrence Dr")
    assert norm_state("Ohio") == "OH" and norm_state("oh") == "OH"
    assert names_similar("Bellhaven at Union Square", "Union Square Senior Living")
    assert not names_similar("Bellhaven of Batavia", "Bellhaven of Owosso")


@pytest.mark.parametrize(
    ("offerings", "care_type", "note"),
    [
        (("Short-Term Rehabilitation & Nursing",), "Skilled Nursing", ""),
        (("Assisted Living",), "Assisted Living", ""),
        (("Memory Support",), "Memory Care", ""),
        (("Assisted Living", "Memory Support"), "Assisted Living", " Also offers Memory Support."),
        (("Memory Support", "Assisted Living"), "Assisted Living", " Also offers Memory Support."),
    ],
)
def test_care_type_mapping(offerings: tuple[str, ...], care_type: str, note: str) -> None:
    assert care_type_for(offerings) == (care_type, note)


@pytest.mark.parametrize(
    "offerings",
    [("Independent Living",), ("Assisted Living", "Short-Term Rehabilitation & Nursing"), ()],
)
def test_unapproved_care_offerings_stop_the_run(offerings: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        care_type_for(offerings)
