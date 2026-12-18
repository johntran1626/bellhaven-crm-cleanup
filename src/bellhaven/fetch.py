"""Step 1, Fetch: download the live website and the whole CRM into a new run folder.

Reads only. Never writes to the CRM. Any problem stops the run and no run folder is left behind.

Run with: make fetch   (or: python -m bellhaven.fetch)
"""

import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from bellhaven.models import CrmAccount, CrmContact, ScrapedFacility
from bellhaven.website import (
    WebsiteError,
    community_links,
    directory_info,
    home_total,
    parse_facility,
)

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "data" / "runs"
PAGE_SIZE = 50
MAX_PAGES = 1000

Get = Callable[[str], str]  # path (e.g. "/communities?page=2") -> response text


class FetchError(Exception):
    """A download was incomplete or inconsistent: stop rather than act on partial data."""


# ---------- HTTP ----------


def http_getter(base: str, token: str | None = None) -> Get:
    headers = {"User-Agent": "bellhaven-pipeline"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def get(path: str) -> str:
        req = urllib.request.Request(base.rstrip("/") + path, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body: bytes = resp.read()
                return body.decode("utf-8")
        except urllib.error.HTTPError as e:  # the message never includes the token
            raise FetchError(f"GET {path}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise FetchError(f"GET {path}: {e.reason}") from None

    return get


# ---------- website ----------


def fetch_website(get: Get) -> tuple[dict[str, str], list[ScrapedFacility]]:
    """Return (saved pages by file name, facilities). Directory and homepage links together."""
    files: dict[str, str] = {}
    home = get("/")
    files["home.html"] = home
    stated_total = home_total(home)

    first = get("/communities?page=1")
    n_pages, stated_listed = directory_info(first)
    listed: set[str] = set()
    for p in range(1, n_pages + 1):
        page = first if p == 1 else get(f"/communities?page={p}")
        if directory_info(page) != (n_pages, stated_listed):
            raise FetchError(f"directory page {p} disagrees about page count or total")
        files[f"communities_page{p}.html"] = page
        listed |= community_links(page)
    if len(listed) != stated_listed:
        raise FetchError(f"directory says {stated_listed} communities, found {len(listed)} links")

    slugs = listed | community_links(home)
    if len(slugs) != stated_total:
        raise FetchError(f"homepage says {stated_total} communities, found {len(slugs)} "
                         f"(directory {len(listed)} + homepage-only {len(slugs - listed)})")

    facilities = []
    for slug in sorted(slugs):
        page = get(f"/communities/{slug}")
        files[f"communities/{slug}.html"] = page
        facilities.append(parse_facility(slug, page, slug in listed))
    return files, facilities


# ---------- CRM ----------


def _fetch_all[M: BaseModel](get: Get, kind: str, model: type[M], id_field: str) -> list[M]:
    rows: list[dict[str, Any]] = []
    total: int | None = None
    for page in range(1, MAX_PAGES + 1):
        body = json.loads(get(f"/{kind}?page={page}&page_size={PAGE_SIZE}"))
        if total is not None and body["total"] != total:
            raise FetchError(f"{kind}: total changed while paging ({total} -> {body['total']})")
        total = body["total"]
        rows += body["data"]
        if not body["data"] or len(rows) >= total:
            break
    else:
        raise FetchError(f"{kind}: more than {MAX_PAGES} pages")
    ids = [r[id_field] for r in rows]
    if len(rows) != total or len(set(ids)) != len(ids):
        raise FetchError(f"{kind}: API total is {total}, fetched {len(rows)} "
                         f"({len(set(ids))} unique)")
    return [model(**r) for r in rows]


def fetch_crm(get: Get) -> tuple[list[CrmAccount], list[CrmContact]]:
    accounts = _fetch_all(get, "accounts", CrmAccount, "account_id")
    contacts = _fetch_all(get, "contacts", CrmContact, "contact_id")
    return accounts, contacts


# ---------- run folder ----------


def previous_run(runs: Path) -> Path | None:
    done = sorted(p for p in runs.glob("*") if (p / "manifest.json").exists())
    return done[-1] if done else None


def check_not_fewer(runs: Path, facilities: int, allow_fewer: bool) -> None:
    prev = previous_run(runs)
    if prev is None:
        return
    before = json.loads((prev / "manifest.json").read_text())["facilities"]
    if facilities < before and not allow_fewer:
        raise FetchError(f"website now lists {facilities} facilities, previous run "
                         f"{prev.name} had {before}. Check the website; rerun with "
                         "ALLOW_FEWER=yes only if the drop is real.")


def save_run(runs: Path, files: dict[str, str], accounts: list[CrmAccount],
             contacts: list[CrmContact], facilities: list[ScrapedFacility],
             now: datetime) -> Path:
    """Write everything into a hidden folder, then rename it: no half-written runs."""
    name = now.strftime("%Y-%m-%dT%H%M%SZ")
    final, tmp = runs / name, runs / f".{name}.partial"
    if final.exists():
        raise FetchError(f"run folder {final} already exists")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "website" / "communities").mkdir(parents=True)
    for rel, text in files.items():
        (tmp / "website" / rel).write_text(text)
    dump = json.dumps
    (tmp / "crm_accounts.json").write_text(dump([a.model_dump() for a in accounts], indent=1))
    (tmp / "crm_contacts.json").write_text(dump([c.model_dump() for c in contacts], indent=1))
    (tmp / "facilities.json").write_text(
        dump([f.model_dump() for f in facilities], indent=1))
    manifest = {
        "fetched_at": now.isoformat(),
        "facilities": len(facilities),
        "facilities_homepage_only": sorted(f.name for f in facilities
                                           if not f.listed_in_directory),
        "accounts": len(accounts),
        "contacts": len(contacts),
    }
    (tmp / "manifest.json").write_text(dump(manifest, indent=1))
    tmp.rename(final)
    return final


# ---------- entry point ----------


def load_config(env_file: Path = ROOT / ".env") -> dict[str, str]:
    config: dict[str, str] = {}
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                config[key.strip()] = value.strip()
    keys = ("WEBSITE_URL", "CRM_API_BASE", "CRM_API_TOKEN", "ALLOW_FEWER")
    config.update({k: os.environ[k] for k in keys if os.environ.get(k)})
    for key in ("WEBSITE_URL", "CRM_API_BASE", "CRM_API_TOKEN"):
        if not config.get(key):
            raise FetchError(f"{key} is not set (see .env.example)")
    return config


def run(site_get: Get, api_get: Get, runs: Path, allow_fewer: bool,
        now: datetime) -> Path:
    files, facilities = fetch_website(site_get)
    accounts, contacts = fetch_crm(api_get)
    check_not_fewer(runs, len(facilities), allow_fewer)
    return save_run(runs, files, accounts, contacts, facilities, now)


def main() -> int:
    try:
        cfg = load_config()
        folder = run(
            http_getter(cfg["WEBSITE_URL"]),
            http_getter(cfg["CRM_API_BASE"], cfg["CRM_API_TOKEN"]),
            RUNS,
            cfg.get("ALLOW_FEWER", "").lower() == "yes",
            datetime.now(UTC),
        )
    except (FetchError, WebsiteError) as e:
        print(f"FETCH STOPPED: {e}", file=sys.stderr)
        return 1
    m = json.loads((folder / "manifest.json").read_text())
    print(f"Saved run: {folder.relative_to(ROOT)}")
    print(f"  website facilities: {m['facilities']} "
          f"(homepage only: {', '.join(m['facilities_homepage_only']) or 'none'})")
    print(f"  CRM accounts:       {m['accounts']}")
    print(f"  CRM contacts:       {m['contacts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
