"""Deterministic text clean-up so the same place written two ways compares equal."""

import re
from difflib import SequenceMatcher

STREET_WORDS = {
    "road": "rd",
    "street": "st",
    "avenue": "ave",
    "av": "ave",
    "boulevard": "blvd",
    "drive": "dr",
    "lane": "ln",
    "pike": "pike",
    "pk": "pike",
    "court": "ct",
    "place": "pl",
    "square": "sq",
    "parkway": "pkwy",
    "highway": "hwy",
    "saint": "st",  # "Saint Lawrence Dr" == "St Lawrence Dr"
    "circle": "cir",
    "terrace": "ter",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northwest": "nw",
    "northeast": "ne",
    "southwest": "sw",
    "southeast": "se",
}

STATE_CODES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}  # fmt: skip

# Words that say nothing about which facility this is.
NAME_FILLER = {"bellhaven", "the", "of", "at", "and"}

_PO_BOX = re.compile(r"^\s*p\.?\s*o\.?\s*box\b", re.IGNORECASE)
# A unit at the end of a street: "Suite 200", ", Ste. 4B", "Unit 3", "#12", "Bldg C", "Floor 2".
# The unit value must hold a digit or be one letter, so street names like "Floor Rd" stay whole.
_UNIT_VALUE = r"(?:[a-z]?\d[\w-]*|[a-z])"
_UNIT = re.compile(
    r"(?:,?\s+(?:suite|ste|unit|apt|apartment|bldg|building|floor|fl|room|rm)\.?\s*"
    + _UNIT_VALUE + r"|,?\s*#\s*[\w-]+)\s*$",
    re.IGNORECASE,
)


def _words(text: str) -> list[str]:
    text = text.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9 ]+", " ", text).split()


def is_po_box(street: str) -> bool:
    return bool(_PO_BOX.match(street))


def street_known(street: str) -> bool:
    """A blank street or a PO Box tells us nothing about where the building is."""
    return bool(street.strip()) and not is_po_box(street)


def strip_unit(street: str) -> str:
    """Drop a trailing unit ("Suite 200", "#12"): a unit is not part of the building's address."""
    previous = None
    while previous != street:
        previous, street = street, _UNIT.sub("", street)
    return street


def norm_street(street: str) -> str:
    return " ".join(STREET_WORDS.get(w, w) for w in _words(strip_unit(street)))


def norm_city(city: str) -> str:
    return " ".join(_words(city))


def norm_state(state: str) -> str:
    s = state.strip()
    return STATE_CODES.get(s.lower(), s.upper())


def norm_zip(zip_code: str) -> str:
    return zip_code.strip()[:5]


def norm_phone(phone: str) -> str:
    return re.sub(r"\D", "", phone)[-10:]


def name_core(name: str) -> tuple[str, ...]:
    return tuple(w for w in _words(name) if w not in NAME_FILLER)


def names_similar(a: str, b: str) -> bool:
    """Same core words, one name's core inside the other's, or nearly the same spelling."""
    ca, cb = name_core(a), name_core(b)
    if not ca or not cb:
        return False
    if set(ca) <= set(cb) or set(cb) <= set(ca):
        return True
    return SequenceMatcher(None, " ".join(ca), " ".join(cb)).ratio() >= 0.85


def name_closeness(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()
