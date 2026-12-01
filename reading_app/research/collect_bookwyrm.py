"""Collect recent BookWyrm GitHub issues as reference material (research/README.md explains why and how they are used).

    python research/collect_bookwyrm.py            # writes research/bookwyrm_issues.jsonl (500 issues)

Uses the public search API without a token: 10 requests a minute, so it waits between pages.
Author names, avatars and profile links are never saved.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

REPO = "bookwyrm-social/bookwyrm"
OUT = Path(__file__).resolve().parent / "bookwyrm_issues.jsonl"


def fetch_page(page: int) -> list[dict]:
    query = urllib.parse.urlencode({"q": f"repo:{REPO} is:issue", "per_page": 100, "page": page, "sort": "created", "order": "desc"})
    request = urllib.request.Request(f"https://api.github.com/search/issues?{query}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "reading-app-research"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response).get("items", [])


def keep(issue: dict) -> dict:
    return {"number": issue["number"], "title": issue["title"], "body": (issue.get("body") or "")[:1500],
            "labels": [label["name"] for label in issue["labels"]], "state": issue["state"],
            "created_at": issue["created_at"][:10], "comments": issue["comments"]}


def main(pages: int = 5) -> None:
    rows: list[dict] = []
    for page in range(1, pages + 1):
        items = fetch_page(page)
        rows.extend(keep(i) for i in items)
        print(f"page {page}: {len(items)}")
        if len(items) < 100:
            break
        time.sleep(7)
    with OUT.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"saved {len(rows)} -> {OUT}")


if __name__ == "__main__":
    main()
