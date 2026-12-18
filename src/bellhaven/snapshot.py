"""Load a saved snapshot folder: data/raw/ ("before") or a run folder in data/runs/.

Both use the same layout:
  crm_accounts.json, crm_contacts.json
  website/home.html, website/communities_page<N>.html, website/communities/<slug>.html
Reads files only; no network.
"""

import json
from pathlib import Path

from bellhaven.models import CrmAccount, CrmContact, ScrapedFacility
from bellhaven.website import community_links, parse_facility

RAW = Path(__file__).resolve().parents[2] / "data" / "raw"


def load_facilities(folder: Path = RAW) -> list[ScrapedFacility]:
    site = folder / "website"
    listed: set[str] = set()
    for page in sorted(site.glob("communities_page*.html")):
        listed |= community_links(page.read_text())
    return [
        parse_facility(path.stem, path.read_text(), path.stem in listed)
        for path in sorted((site / "communities").glob("*.html"))
    ]


def load_accounts(folder: Path = RAW) -> list[CrmAccount]:
    return [CrmAccount(**r) for r in json.loads((folder / "crm_accounts.json").read_text())]


def load_contacts(folder: Path = RAW) -> list[CrmContact]:
    return [CrmContact(**r) for r in json.loads((folder / "crm_contacts.json").read_text())]
