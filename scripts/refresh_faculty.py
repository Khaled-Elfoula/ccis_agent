"""Fetch and cache the five department pages and the official faculty directory.

Read-only: this script downloads HTML into db/cache/ and prints what it found. It never
writes the database. Run it before scripts/m8_sync.py when the pages may have changed.

    py scripts/refresh_faculty.py            # fetch everything (cached pages are refreshed)
    py scripts/refresh_faculty.py --offline  # parse what is already cached, fetch nothing

Allowed hosts, robots.txt and the polite client (our User-Agent, one request per second
per host, retries with backoff) come from scrapers.base. The budget is 5 list pages,
at most 12 directory listing pages, and one branch page.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scrapers import base, directory  # noqa: E402
from scrapers.sources import FACULTY_LISTS  # noqa: E402

MAX_DIRECTORY_PAGES = 12
BRANCH_PAGES = 1


def fetch_lists(force: bool = True) -> None:
    """Fetch and cache the five department list pages."""
    print("department pages:")
    for source in FACULTY_LISTS:
        try:
            fetched = base.fetch(source.id, source.url, force=force)
        except base.ScrapeError as exc:
            print(f"  {source.department}: FAILED {exc}")
            continue
        print(f"  {source.department}: {len(fetched.html):>7} bytes {source.url}")


def _walk(college: str, prefix: str, max_pages: int, force: bool) -> tuple[int, int | None]:
    """Fetch every page of one college filter; returns (rows, printed total)."""
    rows = 0
    total = None
    for page in range(max_pages):
        url = directory.page_url(college, page)
        try:
            fetched = base.fetch(f"{prefix}_p{page}", url, force=force)
        except base.ScrapeError as exc:
            print(f"  {prefix} page {page}: FAILED {exc}")
            break
        people = directory.parse_rows(fetched.html)
        total = directory.printed_total(fetched.html)
        rows += len(people)
        print(f"  {prefix} page {page}: {len(people)} rows (printed total {total})")
        if not people:
            break
        if total is not None and rows >= total:
            break
    return rows, total


def main(argv: list[str] | None = None) -> int:
    """Fetch the five list pages and the directory, and print the counts."""
    args = argv if argv is not None else sys.argv[1:]
    offline = "--offline" in args
    force = not offline
    if offline:
        print("offline: parsing the cached HTML only")

    fetch_lists(force=force)

    print("directory, main college (10):")
    main_rows, main_total = _walk(directory.COLLEGE_MAIN, "dir_main", MAX_DIRECTORY_PAGES, force)
    print(f"  main college: {main_rows} rows, printed total {main_total}")

    print("directory, branch college (592):")
    branch_rows, branch_total = _walk(
        directory.COLLEGE_BRANCH, "dir_branch", BRANCH_PAGES, force
    )
    print(f"  branch college: {branch_rows} rows, printed total {branch_total}")

    if main_total is not None and main_rows != main_total:
        print(f"MISMATCH: main college rows {main_rows} != printed total {main_total}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
