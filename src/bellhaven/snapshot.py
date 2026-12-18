"""Load the saved "before" snapshot in data/raw/. Reads files only; no network."""

import html
import json
import re
from pathlib import Path

from bellhaven.models import CrmAccount, CrmContact, ScrapedFacility

RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

_FIELD = re.compile(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", re.S)
_CITY_LINE = re.compile(r"^(.*),\s*([A-Za-z ]+?)\s+(\d{5}(?:-\d{4})?)$")
_LINK = re.compile(r'href="/communities/([^"?]+)"')


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse_facility(slug: str, page: str, listed: bool) -> ScrapedFacility:
    h1 = re.search(r"<h1>(.*?)</h1>", page, re.S)
    if h1 is None:
        raise ValueError(f"{slug}: no <h1> name")
    fields = {_text(k): v for k, v in _FIELD.findall(page)}
    address_lines = [_text(x) for x in re.split(r"<br\s*/?>", fields["Address"])]
    if len(address_lines) != 2:
        raise ValueError(f"{slug}: address is not two lines: {address_lines}")
    m = _CITY_LINE.match(address_lines[1])
    if m is None:
        raise ValueError(f"{slug}: cannot read city/state/zip from {address_lines[1]!r}")
    badges = re.findall(r'<span class="badge">(.*?)</span>', fields["Care Offerings"])
    care = tuple(_text(b) for b in badges)
    return ScrapedFacility(
        slug=slug,
        name=_text(h1.group(1)),
        street=address_lines[0],
        city=m.group(1).strip(),
        state=m.group(2).strip(),
        zip=m.group(3),
        care_offerings=care,
        administrator=_text(fields.get("Administrator", "")),
        phone=_text(fields.get("Phone", "")),
        listed_in_directory=listed,
    )


def load_facilities(raw: Path = RAW) -> list[ScrapedFacility]:
    site = raw / "website"
    listed: set[str] = set()
    for page in sorted(site.glob("communities_page*.html")):
        listed |= set(_LINK.findall(page.read_text()))
    out = []
    for path in sorted((site / "communities").glob("*.html")):
        out.append(parse_facility(path.stem, path.read_text(), path.stem in listed))
    return out


def load_accounts(raw: Path = RAW) -> list[CrmAccount]:
    return [CrmAccount(**r) for r in json.loads((raw / "crm_accounts.json").read_text())]


def load_contacts(raw: Path = RAW) -> list[CrmContact]:
    return [CrmContact(**r) for r in json.loads((raw / "crm_contacts.json").read_text())]
