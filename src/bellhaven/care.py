"""Approved mapping: website care offerings to the CRM care_type (DECISIONS.md section 10)."""

CARE_MAP = {
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
}

# The only approved two-offering case: Assisted Living + Memory Support.
_TWO = frozenset({"Assisted Living", "Memory Support"})


def care_type_for(offerings: tuple[str, ...]) -> tuple[str, str]:
    """Return (care_type, note_suffix). Raises on anything the mapping doesn't cover."""
    unique = frozenset(offerings)
    if len(unique) == 1:
        (only,) = unique
        if only not in CARE_MAP:
            raise ValueError(f"no approved care_type for website offering {only!r}")
        return CARE_MAP[only], ""
    if unique == _TWO:
        return "Assisted Living", " Also offers Memory Support."
    raise ValueError(f"no approved care_type for website offerings {sorted(unique)}")
