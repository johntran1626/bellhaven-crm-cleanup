"""Step 1 (Fetch), tested offline: a fake website and fake CRM serve the saved snapshot."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from bellhaven.fetch import FetchError, fetch_crm, fetch_website, run
from bellhaven.snapshot import RAW, load_facilities
from bellhaven.website import WebsiteError

SITE = RAW / "website"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def site_pages() -> dict[str, str]:
    pages = {"/": (SITE / "home.html").read_text()}
    for p in SITE.glob("communities_page*.html"):
        n = p.stem.removeprefix("communities_page")
        pages[f"/communities?page={n}"] = p.read_text()
    for p in (SITE / "communities").glob("*.html"):
        pages[f"/communities/{p.stem}"] = p.read_text()
    return pages


def fake_site(pages: dict[str, str]) -> Callable[[str], str]:
    def get(path: str) -> str:
        if path not in pages:
            raise FetchError(f"GET {path}: HTTP 404")
        return pages[path]
    return get


def fake_api(drop_from_page: int | None = None, total_bump: int = 0) -> Callable[[str], str]:
    data: dict[str, list[Any]] = {
        "accounts": json.loads((RAW / "crm_accounts.json").read_text()),
        "contacts": json.loads((RAW / "crm_contacts.json").read_text()),
    }

    def get(path: str) -> str:
        url = urlparse(path)
        q = parse_qs(url.query)
        page, size = int(q["page"][0]), int(q["page_size"][0])
        rows = data[url.path.strip("/")]
        chunk = rows[(page - 1) * size: page * size]
        if drop_from_page == page:
            chunk = chunk[:-1]
        return json.dumps({"data": chunk, "page": page, "page_size": size,
                           "total": len(rows) + total_bump})
    return get


# ---------- website ----------


def test_full_site_gives_35_facilities_including_homepage_only_findlay() -> None:
    files, facilities = fetch_website(fake_site(site_pages()))
    assert len(facilities) == 35
    findlay = [f for f in facilities if f.slug == "bellhaven-meadows-of-findlay"]
    assert findlay and not findlay[0].listed_in_directory
    assert sum(f.listed_in_directory for f in facilities) == 34
    assert facilities == load_facilities()  # same answer as the saved snapshot
    assert "communities/bellhaven-of-goshen.html" in files


def test_a_failing_detail_page_stops_the_run() -> None:
    pages = site_pages()
    del pages["/communities/bellhaven-of-tiffin"]
    with pytest.raises(FetchError, match="bellhaven-of-tiffin"):
        fetch_website(fake_site(pages))


def test_a_missing_directory_page_stops_the_run() -> None:
    pages = site_pages()
    del pages["/communities?page=3"]
    with pytest.raises(FetchError):
        fetch_website(fake_site(pages))


def test_fewer_links_than_the_directory_states_stops_the_run() -> None:
    pages = site_pages()
    # Remove one community card from page 3, so the directory lists fewer than it says.
    page3 = pages["/communities?page=3"]
    pages["/communities?page=3"] = page3.replace("/communities/bellhaven-of-chesterton",
                                                 "/nowhere")
    with pytest.raises(FetchError, match="directory says 34"):
        fetch_website(fake_site(pages))


def test_fewer_communities_than_the_homepage_states_stops_the_run() -> None:
    pages = site_pages()
    pages["/"] = pages["/"].replace("serve 35 communities", "serve 36 communities")
    with pytest.raises(FetchError, match="homepage says 36"):
        fetch_website(fake_site(pages))


def test_a_homepage_without_its_total_stops_the_run() -> None:
    pages = site_pages()
    pages["/"] = pages["/"].replace("serve 35 communities", "serve many communities")
    with pytest.raises(WebsiteError):
        fetch_website(fake_site(pages))


# ---------- CRM ----------


def test_all_accounts_and_contacts_are_fetched() -> None:
    accounts, contacts = fetch_crm(fake_api())
    assert (len(accounts), len(contacts)) == (121, 67)


def test_a_short_page_stops_the_run() -> None:
    with pytest.raises(FetchError, match="fetched 120"):
        fetch_crm(fake_api(drop_from_page=2))


def test_fewer_rows_than_the_api_total_stops_the_run() -> None:
    with pytest.raises(FetchError, match="API total is 122"):
        fetch_crm(fake_api(total_bump=1))


# ---------- run folder ----------


def test_a_run_folder_has_the_snapshot_layout(tmp_path: Path) -> None:
    folder = run(fake_site(site_pages()), fake_api(), tmp_path, False, NOW)
    assert folder.name == "2026-12-18T120000Z"
    assert load_facilities(folder) == load_facilities()  # same layout as data/raw
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["facilities"] == 35 and manifest["accounts"] == 121
    assert manifest["facilities_homepage_only"] == ["Bellhaven Meadows of Findlay"]


def test_a_stopped_run_leaves_no_folder(tmp_path: Path) -> None:
    with pytest.raises(FetchError):
        run(fake_site(site_pages()), fake_api(drop_from_page=1), tmp_path, False, NOW)
    assert list(tmp_path.iterdir()) == []


def test_fewer_facilities_than_last_run_stops_unless_allowed(tmp_path: Path) -> None:
    run(fake_site(site_pages()), fake_api(), tmp_path, False, NOW)
    pages = site_pages()
    pages["/"] = (pages["/"].replace("serve 35 communities", "serve 34 communities")
                  .replace("/communities/bellhaven-meadows-of-findlay", "/gone"))
    later = datetime(2026, 12, 19, tzinfo=UTC)
    with pytest.raises(FetchError, match="previous run"):
        run(fake_site(pages), fake_api(), tmp_path, False, later)
    folder = run(fake_site(pages), fake_api(), tmp_path, True, later)
    assert json.loads((folder / "manifest.json").read_text())["facilities"] == 34
