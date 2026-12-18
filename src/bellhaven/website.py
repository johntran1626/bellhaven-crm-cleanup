"""Read Bellhaven's website pages. Pure functions on HTML text; no network."""

import html
import re

from bellhaven.models import ScrapedFacility

_FIELD = re.compile(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", re.S)
_CITY_LINE = re.compile(r"^(.*),\s*([A-Za-z ]+?)\s+(\d{5}(?:-\d{4})?)$")
_LINK = re.compile(r'href="/communities/([^"?]+)"')
_PAGES = re.compile(r"Page\s+\d+\s+of\s+(\d+)")
_LISTED = re.compile(r"(\d+)\s+communities\s+listed")
_HOME_TOTAL = re.compile(r"serve\s+(\d+)\s+communities")


class WebsiteError(Exception):
    """The website did not look the way we expect: stop rather than guess."""


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def community_links(page: str) -> set[str]:
    return set(_LINK.findall(page))


def directory_info(page: str) -> tuple[int, int]:
    """(number of directory pages, number of communities the directory says it lists)."""
    pages, listed = _PAGES.search(page), _LISTED.search(page)
    if pages is None or listed is None:
        raise WebsiteError("directory page has no 'Page X of Y' or 'N communities listed'")
    return int(pages.group(1)), int(listed.group(1))


def home_total(page: str) -> int:
    """The number of communities the homepage says Bellhaven serves."""
    m = _HOME_TOTAL.search(page)
    if m is None:
        raise WebsiteError("homepage no longer says 'serve N communities'")
    return int(m.group(1))


def parse_facility(slug: str, page: str, listed: bool) -> ScrapedFacility:
    h1 = re.search(r"<h1>(.*?)</h1>", page, re.S)
    if h1 is None:
        raise WebsiteError(f"{slug}: no <h1> name")
    fields = {_text(k): v for k, v in _FIELD.findall(page)}
    for label in ("Address", "Care Offerings"):
        if label not in fields:
            raise WebsiteError(f"{slug}: no {label!r} field")
    address_lines = [_text(x) for x in re.split(r"<br\s*/?>", fields["Address"])]
    if len(address_lines) != 2:
        raise WebsiteError(f"{slug}: address is not two lines: {address_lines}")
    m = _CITY_LINE.match(address_lines[1])
    if m is None:
        raise WebsiteError(f"{slug}: cannot read city/state/zip from {address_lines[1]!r}")
    badges = re.findall(r'<span class="badge">(.*?)</span>', fields["Care Offerings"])
    return ScrapedFacility(
        slug=slug,
        name=_text(h1.group(1)),
        street=address_lines[0],
        city=m.group(1).strip(),
        state=m.group(2).strip(),
        zip=m.group(3),
        care_offerings=tuple(_text(b) for b in badges),
        administrator=_text(fields.get("Administrator", "")),
        phone=_text(fields.get("Phone", "")),
        listed_in_directory=listed,
    )
